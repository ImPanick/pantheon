// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/settings.js — Settings panel module (ES6)
// User-facing preferences: AI models, search, appearance

import uiModule from './ui.js';
import searchModule from './search.js';
import { byId } from './settings/dom.js';
import {
  NON_ADMIN_SETTINGS_PANEL_ID,
  getSettingsRegistryIssues,
  isAdminManagedSettingsTab,
  isAdminOnlySettingsTab,
  settingsPanelShownTo,
} from './settings/registry.js';
// `P23-03`: the one table — who may see the admin's panels, and why a tool's
// switch in Appearance cannot bring it back. Same specifier as `app.js`.
import { TOOL_VISIBILITY, hidesLine, onToolVisibilityApplied, toolOff, toolRefusal, viewerIsAdmin, viewerMayAdminister, viewerRunsInstance } from './ui_visibility.js';
import {
  collectMcpStdioFields,
  createMcpFieldEditor,
  createMcpToolRow,
  describeMcpEdit,
  describeServerRefusal,
  formatCommandLine,
} from './settings/mcpFields.js';
import { createMcpPresetPicker } from './settings/mcpPresets.js';
// `P22-22`: build a server in your workstation, and *Try* a tool.
import { mountBuildsSent, mountMcpBuild, mountMcpBuildDoor, mountToolTry, sentNotice } from './settings/mcpBuild.js';
import { bindSettingsSearch } from './settings/search.js';
import { mountInstanceLimits } from './settings/limits.js';   // `B2514`
import { NO_CHOICES, endsRow, endsText, lastsOptions, wireEnds } from './settings/tokenExpiry.js';   // `B2741`
import { bindSettingsSidebar } from './settings/sidebar.js';
import { turnOffHere as turnPushOffHere } from './settings/push.js';
import {
  activateSettingsPanel,
  getActiveSettingsTab,
  bindSettingsNavigation,
  renderSettingsNav,
} from './settings/navigation.js';
import {
  bindSettingsDrag,
  bindSettingsClose,
  bindOpenPromptModalLink,
  showSettingsModal,
  hideSettingsModal,
} from './settings/lifecycle.js';
import { sortModelIds } from './modelSort.js';
import { providerLogo } from './providers.js';
import { isAltGrEvent } from './platform.js';
import { bindMenuDismiss } from './escMenuStack.js';
import backStack from './backStack.js';   // `P23-01`: the Integrations door's `← Settings`
import { invalidateSettings } from './appConfig.js';
import { initProfile, noteStatus as noteProfileStatus } from './profileCard.js';   // `B2515`
import { initInstanceSettings } from './instanceSettings.js';   // `B2515`
// C-ERR: a refused response is read once, by the one reader.
import { readRefusal } from './workbench/refusal.js';
// H19: the Shortcuts panel reads the one registry instead of keeping a
// second copy that disagreed with it about `toggle_sidebar`.
import { KEYBIND_DEFAULTS, KEYBIND_LABELS, keybindLayers, mergeKeybinds } from './keyboard-shortcuts.js';
import { chevronIcon } from './icons.js';
import { mountHfToken, mountServers } from './servingSettings.js';   // `B1258`: the token's and the servers' one editor
// `B1564`: the chat's microphone, and whether this browser has speech
// recognition of its own, in the recorder's words (the same specifier as `app.js`'s).
import voiceRecorderModule, { browserSpeechRecognition, browserSpeechRefusal, NO_BROWSER_SPEECH,
  recordingExtension, recordingType } from './voiceRecorder.js';

let initialized = false;
let modalEl = null;
// `B1718`. What Settings → Voice re-reads each time it is opened.
const _voicePanelOpened = new Set();
let _authPolicy = { password_min_length: 8 };

/**
 * POST a settings patch, then drop the shared snapshot in appConfig.js.
 *
 * Every write in this file goes through here so no save path can forget the
 * invalidation — a stale settings object served for the rest of the session is
 * a worse bug than the duplicate fetches the cache removes. The invalidation is
 * in a `finally` because a request that throws on the way back may still have
 * been applied server-side.
 *
 * Reads in this file deliberately stay direct fetches: this panel is the writer
 * and edits what it reads, so it must see the authoritative state, not a cache.
 */
async function _postSettings(body) {
  let res;
  try {
    res = await fetch('/api/auth/settings', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
  } finally {
    invalidateSettings();
  }
  // `SET-M-6` (P23-03). This returned the response unchecked, and 22 of its 25
  // callers wrote *Saved* without looking: a non-admin's change answered 403
  // "Admin only" and the panel said Saved (the email switch even flipped its
  // status line). A refusal throws now, carrying the server's sentence — read
  // once, by C-ERR's reader — so every caller's existing `catch` runs and
  // `_notSaved(e)` says it.
  if (!res.ok) {
    const refusal = await readRefusal(res, 'Not saved.');
    const err = new Error(refusal.sentence);
    err.sentence = refusal.sentence;
    err.status = refusal.status;
    throw err;
  }
  return res;
}

/** What a failed save says: the server's sentence when it refused, else that
 *  it did not answer. Never an exception's own text (C-ERR). */
function _notSaved(e) {
  const said = String((e && e.sentence) || '').trim();
  if (!said) return 'Not saved: Pantheon did not answer.';
  return /[.!?]$/.test(said) ? said : said + '.';
}

const el = byId;
function esc(s) { return uiModule.esc(s); }
function safeRasterDataUrl(raw) {
  const value = String(raw || '').trim();
  return /^data:image\/(?:png|jpe?g|gif|webp);base64,[a-z0-9+/=\s]+$/i.test(value) ? value : '';
}

/* ── Settings shell coordination ── */
function onSettingsPanelActivated(tab) {
  // Appearance keeps its existing transparent preview behavior.
  document.body.classList.toggle('settings-appearance-open', tab === 'appearance');
  // `SET-U-11` (P23-03): *Peek* was on Appearance only, and it is as useful
  // on every panel (a switch in Agent Tools changes the sidebar too, live).
  syncAppearanceOpacity(true);

  // `B2242`. The Cache page reads the entries afresh each time it is opened.
  if (tab === 'reasoning-cache') _rcRenderEntries();

  // AI endpoints are intentionally refreshed only when entering the AI panel,
  // or the Voice panel (`B1718`), whose speech cards list endpoints too.
  if (tab === 'ai' || tab === 'voice') refreshAiModelEndpoints();
  // `B2510`. Same shape as the Agents tab: two settings read on activation.
  if (tab === 'ai') {
    import('./modelSwapSettings.js')
      .then((mod) => mod.open())
      .catch((e) => console.error('Model hand-offs failed to load', e));
  }
  // `B1718`: what the voice is doing now (a voice loading, one that cannot).
  if (tab === 'voice') _voicePanelOpened.forEach((fn) => { try { fn(); } catch (_) { /* its own line says */ } });

  // `B1229`: the switch as stored now, not as it was when Settings first drew.
  if (tab === 'forge') _readForgeModelHubs();

  // H04. Loaded on activation, not at boot: it makes three requests, one of
  // which walks the model cache on disk, and nobody opens Settings to look at
  // embeddings by accident. Dynamic import so a panel most people never open
  // costs nothing on first paint.
  if (tab === 'embeddings') {
    import('./embeddings.js')
      .then((mod) => mod.open())
      .catch((e) => console.error('Embeddings panel failed to load', e));
  }

  // `P17-09`. Same shape as embeddings and for the same reason: it fetches the
  // settings on activation, and a panel most installs never open should cost
  // nothing on first paint.
  if (tab === 'networks') {
    import('./networks.js')
      .then((mod) => mod.open())
      .catch((e) => console.error('Networks panel failed to load', e));
  }

  // `B2595`. Same shape: the linked telemetry sources, read on activation.
  if (tab === 'telemetry') {
    import('./telemetrySettings.js')
      .then((mod) => mod.open())
      .catch((e) => console.error('Telemetry panel failed to load', e));
  }

  // `P25-02`. Same shape: the person's git identity and hosts, read on activation.
  if (tab === 'git') {
    import('./gitSettings.js')
      .then((mod) => mod.open())
      .catch((e) => console.error('Git panel failed to load', e));
  }

  // `B2553`. Same shape: the groups the person is in, read on activation.
  if (tab === 'groups') {
    import('./groups.js')
      .then((mod) => mod.open())
      .catch((e) => console.error('Groups panel failed to load', e));
  }

  // `B1475`. Same shape: the person's own networks, read on activation.
  // `B2660`. Same shape: the hosts Apollo may reach, read on activation.
  if (tab === 'hosts') {
    import('./hostsSettings.js')
      .then((mod) => mod.open())
      .catch((e) => console.error('Host access panel failed to load', e));
  }

  if (tab === 'my-networks') {
    import('./personNetworks.js')
      .then((mod) => mod.open())
      .catch((e) => console.error('My networks panel failed to load', e));
    // `B2721`. And the person's map of what stands in them.
    import('./infrastructure.js')
      .then((mod) => mod.open())
      .catch((e) => console.error('Infrastructure map failed to load', e));
  }

  // `B1730`. Same shape: the person's own Conversation switch and voice.
  if (tab === 'conversation') {
    import('./conversationSettings.js')
      .then((mod) => mod.open())
      .catch((e) => console.error('Conversation panel failed to load', e));
  }

  // `P27-03`. Same shape: the person's own vault, read on activation.
  if (tab === 'vault') {
    import('./vaultSettings.js')
      .then((mod) => mod.open())
      .catch((e) => console.error('Vault panel failed to load', e));
  }

  // `P24-15`. Same shape: two settings read on activation.
  if (tab === 'agents') {
    import('./agentsSettings.js')
      .then((mod) => mod.open())
      .catch((e) => console.error('Agents panel failed to load', e));
  }

  // `B2555`. Same shape: how this person hears from their inbox, and the
  // push card (`B1832`) that moved here from Reminders, read on activation.
  if (tab === 'notifications') {
    import('./notificationSettings.js')
      .then((mod) => mod.open())
      .catch((e) => console.error('Notifications panel failed to load', e));
  }

  // `B2554`. Same shape: every share on this Pantheon, read on activation.
  if (tab === 'access') {
    import('./accessReview.js')
      .then((mod) => mod.open())
      .catch((e) => console.error('Access review failed to load', e));
  }

  // `B2745`, `B2747`. Same shape: the audit trail and where it is sent, read
  // on activation.
  if (tab === 'audit') {
    import('./auditTrail.js')
      .then((mod) => mod.open())
      .catch((e) => console.error('Audit trail failed to load', e));
  }

  // `P20-02`. Same shape again: it asks the workstation whether it answers,
  // which is a request to another machine, and nobody should pay for that by
  // opening Settings to change a theme.
  if (tab === 'workstation') {
    import('./workstation.js')
      .then((mod) => mod.open())
      .catch((e) => console.error('Workstation panel failed to load', e));
  }
}

function openAdminSettingsTab(tab) {
  if (window.adminModule && typeof window.adminModule.open === 'function') {
    window.adminModule.open(tab);
    return true;
  }
  return false;
}

/* ── Appearance-tab opacity slider ──
   Mirrors the Theme customizer's slider: fades the settings modal's
   background (and inner cards) via color-mix so the user can watch the
   rest of the UI react to toggles, while keeping text/controls crisp
   (no element opacity). Only shown/active on the Appearance tab. */
const _SETTINGS_PEEK = 55; // % opacity when the Peek toggle is on
function _applySettingsOpacity(on) {
  const content = modalEl && modalEl.querySelector('.settings-modal-content, .modal-content');
  if (!content) return;
  const cards = content.querySelectorAll('.admin-card');
  if (on) {
    const bgMix = `color-mix(in srgb, var(--bg) ${_SETTINGS_PEEK}%, transparent)`;
    const panelMix = `color-mix(in srgb, var(--panel) ${_SETTINGS_PEEK}%, transparent)`;
    content.style.setProperty('background', bgMix, 'important');
    content.style.setProperty('backdrop-filter', 'none', 'important');
    content.style.setProperty('-webkit-backdrop-filter', 'none', 'important');
    cards.forEach(c => {
      c.style.setProperty('background', panelMix, 'important');
      c.style.setProperty('backdrop-filter', 'none', 'important');
      c.style.setProperty('-webkit-backdrop-filter', 'none', 'important');
    });
  } else {
    content.style.removeProperty('background');
    content.style.removeProperty('backdrop-filter');
    content.style.removeProperty('-webkit-backdrop-filter');
    cards.forEach(c => {
      c.style.removeProperty('background');
      c.style.removeProperty('backdrop-filter');
      c.style.removeProperty('-webkit-backdrop-filter');
    });
  }
}

// Show/hide the Peek toggle while Settings is open and apply or clear the fade.
function syncAppearanceOpacity(active) {
  const toggle = el('settings-opacity-wrap');
  if (toggle) toggle.classList.toggle('hidden', !active);
  if (active) {
    _applySettingsOpacity(toggle ? toggle.classList.contains('active') : false);
  } else {
    _applySettingsOpacity(false); // clear the fade off the Appearance tab
  }
}

function initOpacityToggle() {
  const toggle = el('settings-opacity-wrap');
  if (!toggle || toggle.dataset.bound === '1') return;
  toggle.dataset.bound = '1';
  toggle.addEventListener('click', () => {
    const on = !toggle.classList.contains('active');
    toggle.classList.toggle('active', on);
    toggle.setAttribute('aria-pressed', on ? 'true' : 'false');
    _applySettingsOpacity(on);
  });
}

/* ═══════════════════════════════════════════
   AI TAB
   ═══════════════════════════════════════════ */

const _aiEndpointRefreshers = new Set();
let _aiEndpointRefreshInFlight = null;

async function _fetchModelEndpoints() {
  const epRes = await fetch('/api/model-endpoints', { credentials: 'same-origin' });
  const endpoints = await epRes.json();
  return Array.isArray(endpoints) ? endpoints : [];
}

function _endpointLabel(ep) {
  // `D-2026-10-07-02` §1: an enabled endpoint whose listing failed is
  // "down" — it offers no models until it answers.
  if (ep.status === 'down') return ep.name + ' (not answering)';
  return ep.name + (ep.online ? '' : ' (offline)');
}

/* `D-2026-10-07-02` §1. A saved model the endpoint does not list now is said
   where it is set: kept as the select's value (so nothing is saved over it
   unasked) and labelled, never shown as an ordinary choice. The select used
   to fall to its first option and look as if that were the setting. */
function _appendUnlistedOption(selectEl, value) {
  if (!selectEl || !value) return;
  if (Array.from(selectEl.options).some(function(o) { return o.value === value; })) return;
  const opt = document.createElement('option');
  opt.value = value;
  opt.textContent = String(value).split('/').pop() + ' (not listed now)';
  opt.dataset.unlisted = '1';
  selectEl.appendChild(opt);
}

function _fillEndpointSelect(selectEl, endpoints, selected, keepBlank) {
  if (!selectEl) return;
  const previous = selected !== undefined ? selected : selectEl.value;
  const blankText = keepBlank && selectEl.options[0] && selectEl.options[0].value === ''
    ? selectEl.options[0].textContent
    : null;
  while (selectEl.options.length) selectEl.remove(0);
  if (blankText !== null) {
    const blank = document.createElement('option');
    blank.value = '';
    blank.textContent = blankText;
    selectEl.appendChild(blank);
  }
  (endpoints || []).forEach(function(ep) {
    if (!ep.is_enabled) return;
    const opt = document.createElement('option');
    opt.value = ep.id;
    opt.textContent = _endpointLabel(ep);
    selectEl.appendChild(opt);
  });
  if (previous && Array.from(selectEl.options).some(function(o) { return o.value === previous; })) {
    selectEl.value = previous;
  } else if (blankText !== null) {
    selectEl.value = '';
  }
  _syncEndpointLogo(selectEl);
}

// Mirror the selected model's provider logo into a sibling <span id="<selectId>-logo">.
// Wires the change listener exactly once so we can call this every time the
// select is repopulated without piling on duplicate handlers.
function _syncModelLogo(selectEl) {
  if (!selectEl) return;
  const logoEl = document.getElementById(selectEl.id + '-logo');
  if (!logoEl) return;
  const apply = () => { logoEl.innerHTML = providerLogo(selectEl.value) || ''; };
  apply();
  if (!selectEl.dataset.logoSync) {
    selectEl.dataset.logoSync = '1';
    selectEl.addEventListener('change', apply);
  }
}

// Same idea but for endpoint dropdowns where the <option value="…">
// is an opaque endpoint UUID — fall back to the option's text label
// so providerLogo() can pattern-match (Anthropic, OpenAI, Ollama, …).
function _syncEndpointLogo(selectEl) {
  if (!selectEl) return;
  const logoEl = document.getElementById(selectEl.id + '-logo');
  if (!logoEl) return;
  const apply = () => {
    const opt = selectEl.options[selectEl.selectedIndex];
    const label = (opt && opt.textContent) || selectEl.value || '';
    logoEl.innerHTML = providerLogo(label) || '';
  };
  apply();
  if (!selectEl.dataset.epLogoSync) {
    selectEl.dataset.epLogoSync = '1';
    selectEl.addEventListener('change', apply);
  }
}

function _fillModelSelect(selectEl, models, selected, keepBlank) {
  if (!selectEl) return;
  const previous = selected !== undefined ? selected : selectEl.value;
  const blankText = keepBlank && selectEl.options[0] && selectEl.options[0].value === ''
    ? selectEl.options[0].textContent
    : null;
  while (selectEl.options.length) selectEl.remove(0);
  if (blankText !== null) {
    const blank = document.createElement('option');
    blank.value = '';
    blank.textContent = blankText;
    selectEl.appendChild(blank);
  }
  sortModelIds(models).forEach(function(m) {
    const opt = document.createElement('option');
    opt.value = m;
    opt.textContent = String(m).split('/').pop();
    selectEl.appendChild(opt);
  });
  _appendUnlistedOption(selectEl, previous);
  if (previous && Array.from(selectEl.options).some(function(o) { return o.value === previous; })) {
    selectEl.value = previous;
  } else if (blankText !== null) {
    selectEl.value = '';
  }
  _syncModelLogo(selectEl);
}

function _registerAiEndpointRefresh(fn) {
  _aiEndpointRefreshers.add(fn);
}

export async function refreshAiModelEndpoints() {
  if (_aiEndpointRefreshInFlight) return _aiEndpointRefreshInFlight;
  _aiEndpointRefreshInFlight = (async function() {
    try {
      const endpoints = await _fetchModelEndpoints();
      _aiEndpointRefreshers.forEach(function(fn) {
        try { fn(endpoints); } catch (e) { console.warn('[settings] endpoint refresh handler failed', e); }
      });
    } catch (e) {
      console.warn('[settings] failed to refresh model endpoints', e);
    } finally {
      _aiEndpointRefreshInFlight = null;
    }
  })();
  return _aiEndpointRefreshInFlight;
}

/* Shared fallback-chain widget — mirrors the Default Chat Model fallback UI
 * for other model cards (Utility, Vision, …). Pass in the container/button
 * IDs, the endpoints list, the settings key to persist under, and the
 * model-filter (for Vision we exclude non-chat-capable models).
 */
function _bindFallbackWidget(opts) {
  var fbContainer = el(opts.containerId);
  var addBtn = el(opts.addBtnId);
  var endpointsRef = opts.endpoints;       // mutable list reference
  var modelsFilter = opts.modelsFilter || function() { return true; };
  var settingKey = opts.settingKey;
  var current = opts.initial || [];        // [{endpoint_id, model}]

  if (!fbContainer || !addBtn) return { setEndpoints: function() {}, setInitial: function() {} };

  function enabledEps() { return (endpointsRef() || []).filter(function(e) { return e.is_enabled; }); }

  function fillModels(selectEl, epId, selected) {
    while (selectEl.options.length) selectEl.remove(0);
    var ep = (endpointsRef() || []).find(function(e) { return e.id === epId; });
    if (ep && ep.models) {
      sortModelIds(ep.models).forEach(function(m) {
        if (!modelsFilter(m, ep)) return;
        var o = document.createElement('option');
        o.value = m;
        o.textContent = m.split('/').pop();
        selectEl.appendChild(o);
      });
    }
    _appendUnlistedOption(selectEl, selected);   // `D-2026-10-07-02` §1
    if (selected) selectEl.value = selected;
  }

  async function save() {
    var clean = current.filter(function(f) { return f.endpoint_id && f.model; });
    var body = {};
    body[settingKey] = clean;
    try {
      await _postSettings(body);
    } catch (e) { uiModule.showError(_notSaved(e)); }
  }

  function render() {
    fbContainer.innerHTML = '';
    current.forEach(function(fb, idx) {
      var row = document.createElement('div');
      row.className = 'settings-fallback-row';

      var num = document.createElement('span');
      num.className = 'settings-fallback-num';
      num.textContent = (idx + 1) + '.';

      var epS = document.createElement('select');
      epS.className = 'settings-select';
      enabledEps().forEach(function(ep) {
        var o = document.createElement('option');
        o.value = ep.id;
        o.textContent = ep.name + (ep.online ? '' : ' (offline)');
        epS.appendChild(o);
      });
      var first = enabledEps()[0];
      epS.value = fb.endpoint_id || (first ? first.id : '');

      var mS = document.createElement('select');
      mS.className = 'settings-select';
      fillModels(mS, epS.value, fb.model);

      fb.endpoint_id = epS.value;
      fb.model = mS.value;

      epS.addEventListener('change', function() {
        fb.endpoint_id = epS.value;
        fillModels(mS, epS.value, '');
        fb.model = mS.value;
        save();
      });
      mS.addEventListener('change', function() { fb.model = mS.value; save(); });

      var rm = document.createElement('button');
      rm.type = 'button';
      rm.className = 'settings-fallback-remove';
      rm.title = 'Remove fallback';
      rm.innerHTML = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>';
      rm.addEventListener('click', function() {
        current.splice(idx, 1);
        render();
        save();
      });

      row.appendChild(num);
      row.appendChild(epS);
      row.appendChild(mS);
      row.appendChild(rm);
      fbContainer.appendChild(row);
    });
  }

  addBtn.addEventListener('click', function() {
    var first = enabledEps()[0];
    current.push({ endpoint_id: first ? first.id : '', model: '' });
    render();
    save();
  });

  render();

  return {
    setInitial: function(list) { current = (list || []).slice(); render(); },
    refresh: render,
  };
}

/* ── Default Chat Model ── */
async function initDefaultChat() {
  var epSel = el('set-defaultEpSelect');
  var modelSel = el('set-defaultModelSelect');
  var msg = el('set-defaultChatMsg');
  var _endpoints = [];

  // Fill any <select> with the models for a given endpoint id.
  function fillModels(selectEl, epId, selected) {
    var ep = _endpoints.find(function(e) { return e.id === epId; });
    _fillModelSelect(selectEl, ep ? ep.models : [], selected, false);
  }

  try {
    _endpoints = await _fetchModelEndpoints();
    _fillEndpointSelect(epSel, _endpoints, epSel.value, false);
  } catch (e) { console.warn('Failed to load endpoints for default chat', e); }

  function refreshModels(selectedModel) { fillModels(modelSel, epSel.value, selectedModel); }
  function refreshEndpointOptions(selectedEndpoint, selectedModel) {
    _fillEndpointSelect(epSel, _endpoints, selectedEndpoint !== undefined ? selectedEndpoint : epSel.value, false);
    refreshModels(selectedModel !== undefined ? selectedModel : modelSel.value);
  }

  try {
    var res = await fetch('/api/auth/settings', { credentials: 'same-origin' });
    var settings = await res.json();
    if (settings.default_endpoint_id) epSel.value = settings.default_endpoint_id;
    refreshModels(settings.default_model || '');
  } catch (e) { console.warn('Failed to load default chat settings', e); }

  epSel.addEventListener('change', function() { refreshModels(''); saveDefault(); });
  modelSel.addEventListener('change', saveDefault);

  async function saveDefault() {
    try {
      await _postSettings({
        default_endpoint_id: epSel.value,
        default_model: modelSel.value
      });
      msg.textContent = 'Saved'; msg.style.color = 'var(--fg)';
      setTimeout(function() { msg.textContent = ''; }, 2000);
    } catch (e) { msg.textContent = _notSaved(e); msg.style.color = 'var(--red)'; }
  }

  _registerAiEndpointRefresh(function(endpoints) {
    _endpoints = endpoints;
    refreshEndpointOptions(epSel.value, modelSel.value);
  });
}

/* ── H18: settings the model could change and a person could not ──
   Each of these is read by live code, settable by `manage_settings` under its
   exact key, and had **zero references under `static/`**. The row's own
   headline is the whole of it: the assistant could change them and you could
   not. */

/* Document writing style. The email style card next to this one says "keep
   this email-specific", which is exactly why a second key exists — greetings
   and sign-offs are wrong in a report — and the second key had no box. */
async function initDocStyle() {
  var box = el('set-doc-style');
  var msg = el('set-doc-style-msg');
  var saveBtn = el('set-doc-style-save');
  if (!box || !msg || !saveBtn) return;
  try {
    var res = await fetch('/api/auth/settings', { credentials: 'same-origin' });
    var settings = await res.json();
    box.value = settings.document_writing_style || '';
  } catch (e) { /* saving reports its own errors */ }
  saveBtn.addEventListener('click', async function() {
    saveBtn.disabled = true;
    try {
      await _postSettings({ document_writing_style: box.value });
      msg.textContent = box.value.trim() ? 'Saved.' : 'Cleared — the assistant will use its own judgement.';
      msg.style.color = 'var(--fg)';
    } catch (e) {
      msg.textContent = _notSaved(e);
      msg.style.color = 'var(--red)';
    } finally { saveBtn.disabled = false; }
  });
}

/* SafeSearch. Seventeen lines of documentation in DEFAULT_SETTINGS about three
   levels across six providers, and no control until now. */
async function initSafesearch() {
  var sel = el('set-searchSafesearch');
  if (!sel) return;
  try {
    var res = await fetch('/api/auth/settings', { credentials: 'same-origin' });
    var settings = await res.json();
    // A stored value that is not one of the three would leave the select on
    // its first option while the backend used something else — so only adopt
    // a value the control can actually represent.
    var v = settings.search_safesearch;
    if (v === 'strict' || v === 'moderate' || v === 'off') sel.value = v;
  } catch (e) { /* leaves the shipped default selected */ }
  sel.addEventListener('change', async function() {
    try { await _postSettings({ search_safesearch: sel.value }); }
    catch (e) { uiModule.showError(_notSaved(e)); }
  });
}

/* The agent's input budget. The trap: `agent_input_token_budget: 6000` is a
   SENTINEL meaning "scale to the model's window", not a cap of 6000, so a
   plain number box would let someone type 6000 meaning a cap and silently get
   auto. `context_budget.budget_is_explicit` is that rule; this is it with a
   face. 0 disables trimming entirely. */
const _AGENT_BUDGET_AUTO = 6000;
// 2026-12-06. The ceiling's old shipped default; stored, it reads as no ceiling
// (`context_budget.LEGACY_DEFAULT_HARD_MAX`).
const _AGENT_BUDGET_MAX_LEGACY = 200000;

async function initAgentBudget() {
  var mode = el('set-agentBudgetMode');
  var row = el('set-agentBudgetRow');
  var box = el('set-agentBudget');
  var maxBox = el('set-agentBudgetMax');
  var msg = el('set-agentMsg');
  if (!mode || !row || !box || !maxBox) return;

  function syncRow() { row.style.display = mode.value === 'fixed' ? '' : 'none'; }

  try {
    var res = await fetch('/api/auth/settings', { credentials: 'same-origin' });
    var settings = await res.json();
    var budget = settings.agent_input_token_budget;
    if (budget === 0) {
      mode.value = 'off';
    } else if (budget === undefined || budget === null || budget === _AGENT_BUDGET_AUTO) {
      mode.value = 'auto';
    } else {
      mode.value = 'fixed';
      box.value = budget;
    }
    // 2026-12-06. Empty is no ceiling: the scaled budget follows the model's
    // window. The old shipped 200000 was written back by every save, so it
    // reads as empty too (`context_budget.hard_max_is_explicit`).
    var hm = parseInt(settings.agent_input_token_hard_max, 10);
    maxBox.value = (hm > 0 && hm !== _AGENT_BUDGET_MAX_LEGACY) ? hm : '';
  } catch (e) { /* saving reports its own errors */ }
  syncRow();

  async function save() {
    syncRow();
    var payload = {};
    if (mode.value === 'off') {
      payload.agent_input_token_budget = 0;
    } else if (mode.value === 'auto') {
      payload.agent_input_token_budget = _AGENT_BUDGET_AUTO;
    } else {
      var n = parseInt(box.value, 10);
      if (isNaN(n) || n <= 0) { if (msg) { msg.textContent = 'Enter a token budget.'; msg.style.color = 'var(--red)'; } return; }
      // The sentinel is not available as a fixed value, and saying so beats
      // storing 6000 and quietly meaning something else. The same advice the
      // setting's own documentation gives.
      if (n === _AGENT_BUDGET_AUTO) {
        if (msg) { msg.textContent = _AGENT_BUDGET_AUTO + ' means "scale to the window". Use ' + (_AGENT_BUDGET_AUTO - 1) + ' for a fixed budget that size.'; msg.style.color = 'var(--red)'; }
        return;
      }
      payload.agent_input_token_budget = n;
      box.value = n;
    }
    var m = parseInt(maxBox.value, 10);
    if (String(maxBox.value || '').trim() === '' || (!isNaN(m) && m <= 0)) {
      payload.agent_input_token_hard_max = 0;
      maxBox.value = '';
    } else if (!isNaN(m) && m > 0) {
      if (m === _AGENT_BUDGET_MAX_LEGACY) {
        if (msg) { msg.textContent = _AGENT_BUDGET_MAX_LEGACY + ' was the old default and reads as no ceiling. Use ' + (_AGENT_BUDGET_MAX_LEGACY - 1) + ' for a ceiling that size.'; msg.style.color = 'var(--red)'; }
        return;
      }
      payload.agent_input_token_hard_max = m; maxBox.value = m;
    }
    try {
      await _postSettings(payload);
      if (msg) {
        msg.textContent = mode.value === 'off' ? 'No trimming — the whole chat is sent.'
          : mode.value === 'auto' ? 'Scaling to the model\u2019s window.'
          : 'Fixed at ' + payload.agent_input_token_budget + ' tokens.';
        msg.style.color = 'var(--fg)';
      }
    } catch (e) { if (msg) { msg.textContent = _notSaved(e); msg.style.color = 'var(--red)'; } }
  }

  mode.addEventListener('change', save);
  box.addEventListener('change', save);
  maxBox.addEventListener('change', save);
}

/* Endpoint + model for scheduled and background tasks. Same shape as the
   Utility model pair above, which is the point — this is the third of these
   and it is the one that had no panel. */
async function initTaskModel() {
  var epSel = el('set-taskEndpoint');
  var modelSel = el('set-taskModel');
  var msg = el('set-taskModelMsg');
  var overTasks = el('set-taskModelOverTasks');
  if (!epSel || !modelSel) return;
  var _endpoints = [];
  try {
    _endpoints = await _fetchModelEndpoints();
    _fillEndpointSelect(epSel, _endpoints, epSel.value, true);
  } catch (e) { console.warn('Failed to load endpoints for task model', e); }

  function refreshModels(selectedModel) {
    var ep = _endpoints.find(function(e) { return e.id === epSel.value; });
    _fillModelSelect(modelSel, ep ? ep.models : [], selectedModel, true);
  }

  try {
    var res = await fetch('/api/auth/settings', { credentials: 'same-origin' });
    var settings = await res.json();
    if (settings.task_endpoint_id) epSel.value = settings.task_endpoint_id;
    refreshModels(settings.task_model || '');
    // `B2100`: a real boolean, off unless saved on.
    if (overTasks) overTasks.checked = settings.task_model_over_task_choice === true;
  } catch (e) { /* the selects still work */ }

  async function saveOverTasks() {
    try {
      await _postSettings({ task_model_over_task_choice: !!overTasks.checked });
      if (msg) {
        msg.textContent = overTasks.checked
          ? 'Every task runs on this model, whatever model it picks.'
          : 'A task that picks a model runs on it; the rest run on this one.';
        msg.style.color = 'var(--fg)';
      }
    } catch (e) { if (msg) { msg.textContent = _notSaved(e); msg.style.color = 'var(--red)'; } }
  }

  async function save() {
    try {
      await _postSettings({ task_endpoint_id: epSel.value, task_model: modelSel.value });
      if (msg) {
        msg.textContent = epSel.value
          ? 'Scheduled work runs on ' + (modelSel.value || 'the endpoint default') + '.'
          : 'Scheduled work uses the default chat model.';
        msg.style.color = 'var(--fg)';
      }
    } catch (e) { if (msg) { msg.textContent = _notSaved(e); msg.style.color = 'var(--red)'; } }
  }

  epSel.addEventListener('change', function() { refreshModels(''); save(); });
  modelSel.addEventListener('change', save);
  if (overTasks) overTasks.addEventListener('change', saveOverTasks);
}

/* ── `B2241` · Reasoning cache ── */
// The person's own mode is a preference (`PUT /api/prefs/reasoning_cache`);
// the three models and the two numbers are the admin's settings. `B2242`:
// Automatic is the default, and the list under the controls is the Cache
// page (`GET /api/reasoning-cache`), each entry with a Forget.
var _RC_STATUS_WORDS = { live: 'Live', shadow: 'Learning', retired: 'Retired' };

function _rcWhen(iso) {
  if (!iso) return '';
  var d = new Date(iso.endsWith('Z') ? iso : iso + 'Z');
  return isNaN(d) ? '' : d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

function _rcEntryMeta(e, needed) {
  var bits = [e.scope_label || ''];
  if (e.status === 'shadow') bits.push(e.agreements + ' of ' + needed + ' agreements');
  if (e.served) bits.push('answered ' + e.served + (e.served === 1 ? ' time' : ' times'));
  if (e.tokens_saved) bits.push('about ' + Number(e.tokens_saved).toLocaleString() + ' tokens saved');
  if (e.status === 'retired' && e.retired_why) bits.push(e.retired_why);
  var used = _rcWhen(e.last_used_at);
  bits.push(used ? 'last used ' + used : 'kept ' + _rcWhen(e.created_at));
  return bits.filter(Boolean).join(' · ');
}

async function _rcRenderEntries() {
  var list = el('set-rcEntries');
  var status = el('set-rcStatus');
  if (!list) return;
  var data;
  try {
    var res = await fetch('/api/reasoning-cache', { credentials: 'same-origin' });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    data = await res.json();
  } catch (e) {
    if (status) status.textContent = 'The cache\'s entries could not be read just now.';
    return;
  }
  var t = data.totals || {};
  if (status) {
    status.textContent = (data.why || '') + (t.entries
      ? ' ' + t.entries + (t.entries === 1 ? ' entry, ' : ' entries, ') + (t.live || 0) + ' live'
        + (t.served ? ', ' + t.served + ' answers given' : '') + '.'
      : ' Nothing kept yet.');
  }
  list.textContent = '';
  (data.entries || []).forEach(function(e) {
    var li = document.createElement('li');
    li.className = 'rc-entry';
    var what = document.createElement('div');
    what.className = 'rc-entry-what';
    var badge = document.createElement('span');
    badge.className = 'rc-entry-status';
    badge.dataset.status = e.status;
    badge.textContent = _RC_STATUS_WORDS[e.status] || e.status;
    what.appendChild(badge);
    what.appendChild(document.createTextNode(e.applies_when || e.request || ''));
    what.title = e.request || '';
    var forget = document.createElement('button');
    forget.type = 'button';
    forget.className = 'rc-entry-forget';
    forget.textContent = 'Forget';
    forget.setAttribute('aria-label', 'Forget this entry: ' + (e.applies_when || ''));
    forget.addEventListener('click', async function() {
      if (forget.dataset.armed !== '1') {
        forget.dataset.armed = '1';
        forget.textContent = 'Forget it?';
        setTimeout(function() { forget.dataset.armed = ''; forget.textContent = 'Forget'; }, 4000);
        return;
      }
      forget.disabled = true;
      try {
        var res = await fetch(`/api/reasoning-cache/entries/${encodeURIComponent(e.id)}`,
          { method: 'DELETE', credentials: 'same-origin' });
        if (!res.ok && res.status !== 404) throw new Error('HTTP ' + res.status);
        _rcRenderEntries();
      } catch (err) {
        forget.disabled = false;
        if (status) status.textContent = _notSaved(err);
      }
    });
    var meta = document.createElement('div');
    meta.className = 'rc-entry-meta';
    meta.textContent = _rcEntryMeta(e, data.agreements_needed || 3);
    li.appendChild(what);
    li.appendChild(forget);
    li.appendChild(meta);
    list.appendChild(li);
  });
}

// `B2242`. The person's own half, on the Reasoning cache panel that everyone
// sees: their mode and the entries. The admin's half below stays on Agent Tools.
async function initReasoningCachePanel() {
  var modeSel = el('set-rcMode');
  var msg = el('set-rcModeMsg');
  if (!modeSel) return;
  function say(text, bad) {
    if (!msg) return;
    msg.textContent = text;
    msg.style.color = bad ? 'var(--red)' : 'var(--fg)';
  }
  try {
    var pref = await fetch('/api/prefs/reasoning_cache', { credentials: 'same-origin' });
    var body = await pref.json();
    modeSel.value = (body && body.value) || 'auto';
  } catch (e) { modeSel.value = 'auto'; }
  _rcRenderEntries();
  modeSel.addEventListener('change', async function() {
    try {
      var res = await fetch('/api/prefs/reasoning_cache', {
        method: 'PUT', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ value: modeSel.value }),
      });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      say(modeSel.value === 'off' ? 'The reasoning cache is off for you.'
        : modeSel.value === 'auto' ? 'The cache learns and checks by itself while its models are all local; the model still answers every turn.'
        : modeSel.value === 'shadow' ? 'Entries are built and checked; the model still answers every turn.'
        : 'An entry that has agreed with the model enough times answers in its place.');
      _rcRenderEntries();
    } catch (e) { say(_notSaved(e), true); }
  });
}

async function initReasoningCache() {
  var msg = el('set-rcMsg');
  if (!el('set-rcBuilderEndpoint')) return;
  function say(text, bad) {
    if (!msg) return;
    msg.textContent = text;
    msg.style.color = bad ? 'var(--red)' : 'var(--fg)';
  }

  var _endpoints = [];
  try { _endpoints = await _fetchModelEndpoints(); } catch (e) { console.warn('Failed to load endpoints for the reasoning cache', e); }
  var settings = {};
  try {
    var res = await fetch('/api/auth/settings', { credentials: 'same-origin' });
    settings = await res.json();
  } catch (e) { /* the controls still work */ }

  ['builder', 'target', 'judge'].forEach(function(role) {
    var cap = role.charAt(0).toUpperCase() + role.slice(1);
    var epSel = el('set-rc' + cap + 'Endpoint');
    var modelSel = el('set-rc' + cap + 'Model');
    if (!epSel || !modelSel) return;
    _fillEndpointSelect(epSel, _endpoints, settings['reasoning_cache_' + role + '_endpoint_id'] || '', true);
    if (epSel.options[0]) epSel.options[0].textContent = 'Same as utility';
    function refreshModels(selected) {
      var ep = _endpoints.find(function(x) { return x.id === epSel.value; });
      _fillModelSelect(modelSel, ep ? ep.models : [], selected, true);
      if (modelSel.options[0]) modelSel.options[0].textContent = 'Same as utility';
    }
    epSel.value = settings['reasoning_cache_' + role + '_endpoint_id'] || '';
    refreshModels(settings['reasoning_cache_' + role + '_model'] || '');
    async function save() {
      var out = {};
      out['reasoning_cache_' + role + '_endpoint_id'] = epSel.value;
      out['reasoning_cache_' + role + '_model'] = modelSel.value;
      try {
        await _postSettings(out);
        say('The ' + role + ' runs on ' + (epSel.value ? (modelSel.value || 'the endpoint default') : 'the utility model') + '.');
        _rcRenderEntries();
      } catch (e) { say(_notSaved(e), true); }
    }
    epSel.addEventListener('change', function() { refreshModels(''); save(); });
    modelSel.addEventListener('change', save);
  });

  [['set-rcMatch', 'reasoning_cache_match_percent'], ['set-rcAgreements', 'reasoning_cache_agreements']].forEach(function(pair) {
    var input = el(pair[0]);
    if (!input) return;
    if (settings[pair[1]] != null) input.value = settings[pair[1]];
    input.addEventListener('change', async function() {
      var out = {};
      out[pair[1]] = parseInt(input.value, 10);
      try {
        var saved = await _postSettings(out);
        if (saved && saved[pair[1]] != null) input.value = saved[pair[1]];
        say('Saved.');
      } catch (e) { say(_notSaved(e), true); }
    });
  });
}

/* ── Utility Model ── */
async function initUtilityModel() {
  var epSel = el('set-utilityEpSelect');
  var modelSel = el('set-utilityModelSelect');
  var msg = el('set-utilityChatMsg');
  var _endpoints = [];
  var fallbackWidget = null;
  if (epSel && epSel.options[0]) epSel.options[0].textContent = 'Same as chat';
  if (modelSel && modelSel.options[0]) modelSel.options[0].textContent = 'Same as chat';

  try {
    _endpoints = await _fetchModelEndpoints();
    _fillEndpointSelect(epSel, _endpoints, epSel.value, true);
  } catch (e) { console.warn('Failed to load endpoints for utility model', e); }

  function refreshModels(selectedModel) {
    var epId = epSel.value;
    var ep = _endpoints.find(function(e) { return e.id === epId; });
    _fillModelSelect(modelSel, ep ? ep.models : [], selectedModel, true);
  }

  try {
    var res = await fetch('/api/auth/settings', { credentials: 'same-origin' });
    var settings = await res.json();
    if (settings.utility_endpoint_id) epSel.value = settings.utility_endpoint_id;
    refreshModels(settings.utility_model || '');
    fallbackWidget = _bindFallbackWidget({
      containerId: 'set-utilityFallbacks',
      addBtnId: 'set-utilityAddFallback',
      endpoints: function() { return _endpoints; },
      settingKey: 'utility_model_fallbacks',
      initial: Array.isArray(settings.utility_model_fallbacks)
        ? settings.utility_model_fallbacks.map(function(f) { return { endpoint_id: (f && f.endpoint_id) || '', model: (f && f.model) || '' }; })
        : [],
    });
  } catch (e) { console.warn('Failed to load utility model settings', e); }

  // Persist whatever's currently selected. Empty endpoint or model → backend
  // transparently falls back to the chat model (mirrors the teacher panel:
  // no toggle, "—" means "unset, use chat").
  async function saveUtility() {
    try {
      await _postSettings({
        utility_endpoint_id: epSel.value || '',
        utility_model: modelSel.value || ''
      });
      msg.textContent = 'Saved'; msg.style.color = 'var(--fg)';
      setTimeout(function() { msg.textContent = ''; }, 1500);
    } catch (e) { msg.textContent = _notSaved(e); msg.style.color = 'var(--red)'; }
  }

  epSel.addEventListener('change', function() { refreshModels(''); saveUtility(); });
  modelSel.addEventListener('change', saveUtility);

  _registerAiEndpointRefresh(function(endpoints) {
    _endpoints = endpoints;
    _fillEndpointSelect(epSel, _endpoints, epSel.value, true);
    refreshModels(modelSel.value);
    if (fallbackWidget && fallbackWidget.refresh) fallbackWidget.refresh();
  });
}

/* ── Phone a friend (`B2590`) ── */
// The model a stuck one phones, stored as one `teacher_model` string,
// `model@endpoint_name`, so the backend's `_resolve_model` reads it directly;
// blank lets `src/phone_a_friend.py` pick the best other model, local first.
// The header switch is `friend_when_stuck` (a stuck run phones by itself);
// `teacher_enabled` is the older takeover of a turn that failed.
async function initTeacherModel() {
  var stuckToggle = el('set-friendWhenStuckToggle');
  var takeoverToggle = el('set-teacherEnabledToggle');
  var epSel = el('set-teacherEpSelect');
  var modelSel = el('set-teacherModelSelect');
  var msg = el('set-teacherChatMsg');
  if (!epSel || !modelSel) return;
  var _endpoints = [];

  try {
    _endpoints = await _fetchModelEndpoints();
    _fillEndpointSelect(epSel, _endpoints, epSel.value, true);
  } catch (e) { console.warn('Failed to load endpoints for the friend model', e); }

  function refreshModels(selectedModel) {
    var epId = epSel.value;
    var ep = _endpoints.find(function(e) { return e.id === epId; });
    _fillModelSelect(modelSel, ep ? ep.models : [], selectedModel, true);
  }

  // Dim the card while a stuck run won't phone by itself, as a "dormant"
  // cue; the pickers stay usable, since the model can still phone on its own.
  function syncEnabled() {
    var off = stuckToggle ? !stuckToggle.checked : false;
    var card = stuckToggle ? stuckToggle.closest('.admin-card') : null;
    if (card) card.style.opacity = off ? '0.7' : '';
  }

  try {
    var res = await fetch('/api/auth/settings', { credentials: 'same-origin' });
    var settings = await res.json();
    if (stuckToggle) stuckToggle.checked = settings.friend_when_stuck !== false;
    if (takeoverToggle) takeoverToggle.checked = !!settings.teacher_enabled;
    // `model@endpoint_name`, split on the LAST `@` so a model id that holds
    // one isn't mangled.
    var spec = settings.teacher_model || '';
    var savedModel = spec;
    var savedEpName = '';
    var at = spec.lastIndexOf('@');
    if (at >= 0) {
      savedModel = spec.slice(0, at);
      savedEpName = spec.slice(at + 1);
    }
    if (savedEpName) {
      var match = _endpoints.find(function(ep) {
        return ep.name && ep.name.toLowerCase().indexOf(savedEpName.toLowerCase()) >= 0;
      });
      if (match) epSel.value = match.id;
    }
    refreshModels(savedModel);
    syncEnabled();
  } catch (e) { console.warn('Failed to load the friend settings', e); }

  async function saveFriend() {
    try {
      var spec = '';
      if (epSel.value && modelSel.value) {
        var ep = _endpoints.find(function(e) { return e.id === epSel.value; });
        spec = ep ? (modelSel.value + '@' + ep.name) : modelSel.value;
      }
      var stuck = stuckToggle ? !!stuckToggle.checked : true;
      var takeover = takeoverToggle ? !!takeoverToggle.checked : false;
      await _postSettings({ friend_when_stuck: stuck, teacher_model: spec, teacher_enabled: takeover });
      msg.textContent = spec ? 'Saved' : 'Saved: the best other model is phoned';
      msg.style.color = 'var(--fg)';
      setTimeout(function() { msg.textContent = ''; }, 2000);
    } catch (e) { msg.textContent = _notSaved(e); msg.style.color = 'var(--red)'; }
  }

  if (stuckToggle) {
    stuckToggle.addEventListener('change', function() { syncEnabled(); saveFriend(); });
  }
  if (takeoverToggle) takeoverToggle.addEventListener('change', saveFriend);
  epSel.addEventListener('change', function() { refreshModels(''); saveFriend(); });
  modelSel.addEventListener('change', saveFriend);

  _registerAiEndpointRefresh(function(endpoints) {
    _endpoints = endpoints;
    _fillEndpointSelect(epSel, _endpoints, epSel.value, true);
    refreshModels(modelSel.value);
  });
}

/* ── Image Generation ── */
async function initImageSettings() {
  const modelSel = el('set-imgModelSelect');
  const qualSel = el('set-imgQualitySelect');
  const msg = el('set-imgSettingsMsg');
  const enabledToggle = el('set-imgEnabledToggle');
  const configWrap = modelSel ? modelSel.closest('div[style*="flex-direction"]') : null;
  try {
    const modelsRes = await fetch('/api/models', { credentials: 'same-origin' });
    const modelsData = await modelsRes.json();
    // Inpaint-compat allowlist — image gen here is scoped to inpainting only,
    // so DALL-E / GPT-Image-1 (no inpaint API) are excluded. Currently:
    //   - any model with 'inpaint' in the id
    //   - Stable Diffusion 3.5 Medium (inpaint via diffusers pipeline)
    const _isInpaintModel = (mid) => {
      const lower = String(mid || '').toLowerCase();
      return lower.includes('inpaint')
        || lower.includes('3.5-medium')
        || lower.includes('3-5-medium')
        || lower.includes('sd-3.5-med');
    };
    const imageModels = [];
    (modelsData.items || []).forEach(item => {
      (item.models || []).forEach(mid => {
        if (_isInpaintModel(mid)) imageModels.push(mid);
      });
    });
    sortModelIds(imageModels).forEach(mid => { const opt = document.createElement('option'); opt.value = mid; opt.textContent = mid; modelSel.appendChild(opt); });
    // `D-2026-10-07-02` §1: two built-in names used to be offered here,
    // `stable-diffusion-3.5-medium` and `stable-diffusion-inpainting`, marked
    // "(not detected)" — choices nothing had listed. Only listed models now;
    // a saved one that is not listed is labelled below.
  } catch (e) { console.warn('Failed to load models for image settings', e); }
  try {
    const settingsRes = await fetch('/api/auth/settings', { credentials: 'same-origin' });
    const settings = await settingsRes.json();
    _appendUnlistedOption(modelSel, settings.image_model || '');
    if (settings.image_model) modelSel.value = settings.image_model;
    if (settings.image_quality) qualSel.value = settings.image_quality;
    if (enabledToggle) enabledToggle.checked = settings.image_gen_enabled === true;
  } catch (e) { console.warn('Failed to load settings', e); }

  function syncImgDisabled() {
    var off = enabledToggle && !enabledToggle.checked;
    var card = enabledToggle ? enabledToggle.closest('.admin-card') : null;
    if (card) card.style.opacity = off ? '0.45' : '';
    if (configWrap) configWrap.style.pointerEvents = off ? 'none' : '';
  }
  syncImgDisabled();

  async function saveSettings() {
    try {
      const res = await _postSettings({ image_gen_enabled: enabledToggle ? enabledToggle.checked : false, image_model: modelSel.value, image_quality: qualSel.value });
      if (!res.ok) throw new Error(await res.text().catch(() => `HTTP ${res.status}`));
      msg.textContent = 'Saved'; msg.style.color = 'var(--fg)'; setTimeout(() => { msg.textContent = ''; }, 2000);
    } catch (e) { msg.textContent = _notSaved(e); msg.style.color = 'var(--red)'; }
  }
  modelSel.addEventListener('change', saveSettings);
  qualSel.addEventListener('change', saveSettings);
  if (enabledToggle) enabledToggle.addEventListener('change', function() { syncImgDisabled(); saveSettings(); });
}

/* ── Vision ── */
async function initVisionSettings() {
  const vlSel = el('set-vlModelSelect');
  const msg = el('set-visionSettingsMsg');
  const enabledToggle = el('set-visionEnabledToggle');
  const configWrap = vlSel ? vlSel.closest('div[style*="flex-direction"]') : null;
  var _visionEndpoints = [];
  var visionFallbackWidget = null;
  var _vlExclude = ['audio', 'realtime', 'tts', 'dall-e', 'embedding', 'search', 'whisper'];
  function _isVisionModel(mid) {
    var lower = String(mid || '').toLowerCase();
    return !_vlExclude.some(function(kw) { return lower.includes(kw); });
  }
  try {
    const modelsRes = await fetch('/api/models', { credentials: 'same-origin' });
    const modelsData = await modelsRes.json();
    const visionModels = [];
    (modelsData.items || []).forEach(item => {
      if (item.offline) return;
      (item.models || []).forEach(mid => {
        if (_isVisionModel(mid)) {
          visionModels.push(mid);
        }
      });
    });
    sortModelIds(visionModels).forEach(mid => {
      var opt = document.createElement('option'); opt.value = mid; opt.textContent = mid; vlSel.appendChild(opt);
    });
  } catch (e) { console.warn('Failed to load models for vision settings', e); }
  // Also pull the raw endpoint list so the fallback widget can resolve
  // endpoint-id → models the same way the other cards do.
  try {
    _visionEndpoints = await _fetchModelEndpoints();
  } catch (e) { console.warn('Failed to load endpoints for vision fallback', e); }
  try {
    const settingsRes = await fetch('/api/auth/settings', { credentials: 'same-origin' });
    const settings = await settingsRes.json();
    _appendUnlistedOption(vlSel, settings.vision_model || '');   // `D-2026-10-07-02` §1
    if (settings.vision_model) vlSel.value = settings.vision_model;
    _syncModelLogo(vlSel);
    if (enabledToggle) enabledToggle.checked = settings.vision_enabled !== false;
    visionFallbackWidget = _bindFallbackWidget({
      containerId: 'set-visionFallbacks',
      addBtnId: 'set-visionAddFallback',
      endpoints: function() { return _visionEndpoints; },
      // Vision fallback list filters to vision-capable models (same heuristic
      // as the primary select above — exclude audio/tts/embedding/etc.).
      modelsFilter: function(mid) { return _isVisionModel(mid); },
      settingKey: 'vision_model_fallbacks',
      initial: Array.isArray(settings.vision_model_fallbacks)
        ? settings.vision_model_fallbacks.map(function(f) { return { endpoint_id: (f && f.endpoint_id) || '', model: (f && f.model) || '' }; })
        : [],
    });
  } catch (e) { console.warn('Failed to load vision settings', e); }

  function syncVisionDisabled() {
    var off = enabledToggle && !enabledToggle.checked;
    var card = enabledToggle ? enabledToggle.closest('.admin-card') : null;
    if (card) card.style.opacity = off ? '0.45' : '';
    if (configWrap) configWrap.style.pointerEvents = off ? 'none' : '';
  }
  syncVisionDisabled();

  async function saveSettings() {
    try {
      await _postSettings({ vision_enabled: enabledToggle ? enabledToggle.checked : true, vision_model: vlSel.value });
      msg.textContent = 'Saved'; msg.style.color = 'var(--fg)'; setTimeout(() => { msg.textContent = ''; }, 2000);
    } catch (e) { msg.textContent = _notSaved(e); msg.style.color = 'var(--red)'; }
  }
  vlSel.addEventListener('change', saveSettings);
  if (enabledToggle) enabledToggle.addEventListener('change', function() { syncVisionDisabled(); saveSettings(); });

  _registerAiEndpointRefresh(function(endpoints) {
    _visionEndpoints = endpoints;
    if (visionFallbackWidget && visionFallbackWidget.refresh) visionFallbackWidget.refresh();
  });
}

/* ── Voice chat, and the voice it answers in (`B1718`) ──
   The Voice panel's second card (`static/index.html`). The voice is the one
   setting read-aloud used (`tts_provider` and its model, speaker and speed),
   chosen with one control: "None" saves `tts_enabled: false`, as "Off" does
   for speech to text. Beside it, the voice chat's own three settings and the
   read-aloud switch (`tts_read_aloud`), which choosing a voice for voice chat
   does not turn on (`src/settings.py`'s `_read_aloud_as_it_was` keeps it for
   an install that had it before the switch existed). Every change is
   saved through `_postSettings`; the composer's call button is told through
   the recorder's one reader of `/api/stt/stats` (`refreshSttProvider`). */
const _KOKORO_VOICES = ['af_heart', 'af_bella', 'af_nicole', 'af_sarah', 'am_adam', 'am_michael', 'bf_emma', 'bm_george'];
const _VOICE_PREVIEW = 'Hello. This is how replies sound in a voice chat.';

function _voiceNoteLine(note, text) {
  var line = document.createElement('div');
  line.textContent = text;
  note.appendChild(line);
  return line;
}

async function initTtsSettings() {
  var provSel = el('set-ttsProviderSelect');
  var note = el('set-ttsProviderNote');
  var modelSelect = el('set-ttsModelSelect');
  var modelInput = el('set-ttsModelInput');
  var voiceSelect = el('set-ttsVoiceSelect');
  var voiceInput = el('set-ttsVoiceInput');
  var voiceList = el('set-ttsVoiceList');
  var modelRow = el('set-ttsModelRow');
  var voiceRow = el('set-ttsVoiceRow');
  var speedSelect = el('set-ttsSpeedSelect');
  var speedRow = el('set-ttsSpeedRow');
  var ttsMsg = el('set-ttsSettingsMsg');
  var chatToggle = el('set-voiceChatEnabledToggle');
  var pauseSelect = el('set-voiceChatPauseSelect');
  var bargeToggle = el('set-voiceChatBargeInToggle');
  var readAloudToggle = el('set-ttsReadAloudToggle');
  // `B2636`. ElevenLabs: its key (written, never shown), and its model and
  // voice, listed from the key's account.
  var elevenKeyRow = el('set-ttsElevenKeyRow');
  var elevenKeyInput = el('set-ttsElevenKeyInput');
  var elevenKeySave = el('set-ttsElevenKeySave');
  var elevenKeyRemove = el('set-ttsElevenKeyRemove');
  var elevenModel = el('set-ttsElevenModelSelect');
  var elevenVoice = el('set-ttsElevenVoiceSelect');
  if (!provSel || !note) return;
  var endpointNames = {};
  var stats = null;   // `/api/tts/stats`, for the saved voice
  // What `/api/tts/elevenlabs` and its lists said, and the model and voice
  // saved before the lists came.
  var eleven = { key: null, voices: [], models: [], error: '' };
  var savedEleven = { model: '', voice: '' };

  function isEndpoint() { return provSel.value.startsWith('endpoint:'); }
  function isEleven() { return provSel.value === 'elevenlabs'; }
  function getModel() {
    if (isEleven()) return (elevenModel && elevenModel.value) || savedEleven.model || 'eleven_flash_v2_5';
    return isEndpoint() ? (modelSelect.value || 'tts-1') : (modelInput.value.trim() || 'tts-1');
  }
  function getVoice() {
    if (isEleven()) return (elevenVoice && elevenVoice.value) || savedEleven.voice || '';
    return isEndpoint() ? voiceSelect.value : voiceInput.value.trim();
  }

  function say(text, bad) {
    ttsMsg.textContent = text;
    ttsMsg.style.color = bad ? 'var(--red)' : 'var(--fg)';
    if (!bad) setTimeout(function() { if (ttsMsg.textContent === text) ttsMsg.textContent = ''; }, 2000);
  }

  function fillVoiceList() {
    if (!voiceList) return;
    var prov = provSel.value;
    var names = [];
    if (prov === 'piper') names = (stats && stats.provider === 'piper' && Array.isArray(stats.voices)) ? stats.voices : [];
    else if (prov === 'local') names = _KOKORO_VOICES;
    // `B1728`, `B1729`: every voice the engine speaking now has; Kokoro's
    // short list until the server has said.
    else if (prov === 'kokoro' || prov === 'auto' || prov === 'chatterbox') {
      names = (stats && Array.isArray(stats.voices) && (stats.provider === prov || stats.chosen === prov))
        ? stats.voices : (prov === 'chatterbox' ? ['default'] : _KOKORO_VOICES);
    }
    else if (prov === 'browser' && window.speechSynthesis) {
      try { names = window.speechSynthesis.getVoices().map(function(v) { return v.name; }); } catch (_) { names = []; }
    }
    voiceList.textContent = '';
    names.forEach(function(name) {
      var opt = document.createElement('option');
      opt.value = name;
      voiceList.appendChild(opt);
    });
    // `B1728`. An endpoint's speaker (`alloy`, the stored default) is no voice
    // of Kokoro's, Chatterbox's or Piper's, and the server says those with
    // the engine's own voice instead: the field shows that one, its
    // placeholder, rather than a name nothing here speaks with.
    var typed = voiceInput ? voiceInput.value.trim() : '';
    if (typed && prov !== 'browser' && !isEndpoint() && _endpointSpeakers.indexOf(typed) >= 0 && names.indexOf(typed) < 0) {
      voiceInput.value = '';
    }
  }
  var _endpointSpeakers = voiceSelect ? Array.from(voiceSelect.options).map(function(o) { return o.value; }) : [];

  function describe() {
    var prov = provSel.value;
    note.textContent = '';
    // `B1728`: "Automatic" is told by what it chose (`chosen`), and speaks
    // with what it found (`provider`).
    var current = stats && (stats.provider === prov || stats.chosen === prov);
    if (prov === 'disabled') {
      _voiceNoteLine(note, 'A voice chat shows the reply and says nothing.');
    } else if (prov === 'auto') {
      _voiceNoteLine(note, 'Chatterbox while it runs on this server’s GPU, else Kokoro on its processor, else Piper. '
        + 'Each speaks here, so a reply’s words stay on this machine.');
    } else if (prov === 'kokoro') {
      _voiceNoteLine(note, 'Kokoro speaks on this server’s own processor, about three times faster than it talks, '
        + 'so a reply’s words stay here.');
    } else if (prov === 'chatterbox') {
      _voiceNoteLine(note, 'Chatterbox speaks on this server’s GPU, in a container beside Pantheon '
        + '(COMPOSE_PROFILES=chatterbox with the NVIDIA overlay), so a reply’s words stay here.');
    } else if (prov === 'piper') {
      _voiceNoteLine(note, 'Piper speaks on this server’s own processor, so a reply’s words stay here.');
    } else if (prov === 'browser') {
      _voiceNoteLine(note, 'The browser speaks with the voices it has. In Chrome, the voices named Google are '
        + 'Google’s online service, so a reply’s words leave this machine for those.');
      if (!('speechSynthesis' in window)) _voiceNoteLine(note, 'This browser has no voices of its own.');
    } else if (prov === 'local') {
      _voiceNoteLine(note, 'Kokoro speaks on this server’s GPU, so a reply’s words stay here.');
    } else if (prov === 'elevenlabs') {
      _voiceNoteLine(note, 'ElevenLabs speaks on its own servers: a reply’s words go to ElevenLabs, and every '
        + 'character counts against the plan of the API key below. When it cannot speak (no key, no characters '
        + 'left), this server’s own voice does.');
      var k = eleven.key;
      if (k) {
        _voiceNoteLine(note, k.saved ? 'A key is saved.' : (k.from_env
          ? 'Using the key in ELEVENLABS_API_KEY on this server. A key saved here takes its place.'
          : 'No key saved yet, so this server’s own voice speaks.'));
      }
      if (eleven.error) _voiceNoteLine(note, eleven.error).classList.add('settings-voice-why');
      var sp = parseFloat(speedSelect.value) || 1;
      if (sp < 0.7 || sp > 1.2) _voiceNoteLine(note, 'ElevenLabs speaks between 0.7× and 1.2×, so this speed is said at the nearest.');
    } else if (isEndpoint()) {
      var name = endpointNames[prov.slice(9)];
      _voiceNoteLine(note, name
        ? 'Replies are sent to ' + name + ', an endpoint added under Added Models, at its /audio/speech.'
        : 'That endpoint is gone or switched off, so nothing is said. Choose another.');
    }
    if (!current || prov === 'disabled' || prov === 'browser') return;
    if (prov === 'elevenlabs' && stats.fallback_reason && !stats.unavailable_reason
        && !(eleven.key && !eleven.key.present)) {
      _voiceNoteLine(note, stats.fallback_reason).classList.add('settings-voice-why');
    }
    if (stats.unavailable_reason) {
      _voiceNoteLine(note, stats.unavailable_reason).classList.add('settings-voice-why');
    } else if (stats.provider === 'piper') {
      _voiceNoteLine(note, stats.voice_loaded ? 'Ready: ' + stats.voice + '.' : 'Loading ' + stats.voice + '…');
    } else if (stats.provider === 'kokoro') {
      var label = (stats.labels && stats.labels[stats.voice]) || stats.voice;
      _voiceNoteLine(note, (prov === 'auto' ? 'Speaking with Kokoro now: ' : 'Ready: ') + label + '. '
        + (stats.voice_loaded ? '' : 'It loads with the first sentence it says, a few seconds.'));
    } else if (stats.provider === 'chatterbox') {
      _voiceNoteLine(note, (prov === 'auto' ? 'Speaking with Chatterbox now' : 'Ready')
        + (stats.device ? ', on ' + stats.device : '') + '.');
    }
  }

  function updateVisibility() {
    var prov = provSel.value;
    modelRow.style.display = (isEndpoint() || isEleven()) ? 'flex' : 'none';
    voiceRow.style.display = prov === 'disabled' ? 'none' : 'flex';
    speedRow.style.display = prov === 'disabled' ? 'none' : 'flex';
    modelSelect.style.display = isEndpoint() ? '' : 'none';
    modelInput.style.display = 'none';
    voiceSelect.style.display = isEndpoint() ? '' : 'none';
    voiceInput.style.display = (isEndpoint() || isEleven()) ? 'none' : '';
    if (elevenKeyRow) elevenKeyRow.style.display = isEleven() ? 'flex' : 'none';
    if (elevenModel) elevenModel.style.display = isEleven() ? '' : 'none';
    if (elevenVoice) elevenVoice.style.display = isEleven() ? '' : 'none';
    if (elevenKeyRemove) elevenKeyRemove.style.display = (eleven.key && eleven.key.saved) ? '' : 'none';
    if (elevenKeyInput) elevenKeyInput.placeholder = (eleven.key && eleven.key.saved)
      ? 'A key is saved: paste another to replace it' : 'Paste your ElevenLabs API key';
    voiceInput.placeholder = prov === 'piper' ? ((stats && stats.default_voice) || 'en_US-ljspeech-medium')
      : (prov === 'local' || prov === 'kokoro' || prov === 'auto' ? 'af_heart'
        : (prov === 'chatterbox' ? 'default' : 'The system’s own voice'));
    fillVoiceList();
    describe();
  }

  function fillOptions(select, items, keep, empty) {
    if (!select) return;
    select.textContent = '';
    if (!items.length) {
      var none = document.createElement('option');
      none.value = '';
      none.textContent = empty;
      select.appendChild(none);
      return;
    }
    items.forEach(function(item) {
      var opt = document.createElement('option');
      opt.value = item.id;
      opt.textContent = item.label;
      select.appendChild(opt);
    });
    if (keep && items.some(function(i) { return i.id === keep; })) select.value = keep;
  }

  // `B2636`. The key's state, then (with a key) its account's voices and
  // models, into the two pickers; a refusal is said in the note.
  async function loadEleven(fresh) {
    eleven.error = '';
    try {
      var res = await fetch('/api/tts/elevenlabs', { credentials: 'same-origin' });
      if (!res.ok) throw new Error((await readRefusal(res, 'ElevenLabs could not be asked.')).sentence);
      eleven.key = (await res.json()).key || null;
    } catch (e) { eleven.key = null; eleven.error = String((e && e.message) || e); }
    var keepModel = (elevenModel && elevenModel.value) || savedEleven.model;
    var keepVoice = (elevenVoice && elevenVoice.value) || savedEleven.voice;
    eleven.voices = [];
    eleven.models = [];
    if (eleven.key && eleven.key.present) {
      try {
        var asked = await Promise.all([
          fetch('/api/tts/elevenlabs/voices' + (fresh ? '?fresh=1' : ''), { credentials: 'same-origin' }),
          fetch('/api/tts/elevenlabs/models', { credentials: 'same-origin' }),
        ]);
        if (asked[0].ok) eleven.voices = (await asked[0].json()).voices || [];
        else eleven.error = (await readRefusal(asked[0], 'ElevenLabs did not list its voices.')).sentence;
        if (asked[1].ok) eleven.models = (await asked[1].json()).models || [];
      } catch (e) { eleven.error = String((e && e.message) || e); }
    }
    var models = eleven.models.length ? eleven.models : [{ id: 'eleven_flash_v2_5', name: 'Eleven Flash v2.5' }];
    fillOptions(elevenModel, models.map(function(m) {
      return { id: m.id, label: m.name + (m.id === 'eleven_flash_v2_5' ? ' (fastest, cheapest)' : '') };
    }), keepModel, 'Eleven Flash v2.5');
    fillOptions(elevenVoice, eleven.voices.map(function(v) {
      var mine = ['cloned', 'generated', 'professional'].indexOf(v.category) >= 0;
      return { id: v.id, label: v.name + (mine ? ' (yours)' : '') + (v.description ? ', ' + v.description : '') };
    }), keepVoice, eleven.key && eleven.key.present ? 'No voices listed' : 'Save a key to list its voices');
    updateVisibility();
  }

  async function saveElevenKey() {
    var key = elevenKeyInput ? elevenKeyInput.value.trim() : '';
    if (!key) { say('Paste the API key first.', true); return; }
    elevenKeySave.disabled = true;
    try {
      var res = await fetch('/api/tts/elevenlabs/key', {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ api_key: key })
      });
      if (!res.ok) throw new Error((await readRefusal(res, 'The key was not saved.')).sentence);
      var body = await res.json();
      elevenKeyInput.value = '';
      await loadEleven(true);
      await saveTTS();
      if (body.warning) say('Key saved. ' + body.warning, true);
    } catch (e) {
      say(String((e && e.message) || e), true);
    } finally {
      elevenKeySave.disabled = false;
    }
  }

  async function removeElevenKey() {
    try {
      var res = await fetch('/api/tts/elevenlabs/key', { method: 'DELETE', credentials: 'same-origin' });
      if (!res.ok) throw new Error((await readRefusal(res, 'The key was not removed.')).sentence);
      await loadEleven(false);
      await readStats();
      updateVisibility();
      say('Key removed');
    } catch (e) { say(String((e && e.message) || e), true); }
  }

  var listed = [];
  function fillEndpoints(endpoints, keep) {
    listed = endpoints || [];
    if (keep === undefined) keep = provSel.value;
    Array.from(provSel.querySelectorAll('option[data-tts-endpoint]')).forEach(function(o) { o.remove(); });
    endpointNames = {};
    var ttsKeywords = ['tts', 'audio', 'speech'];
    (endpoints || []).forEach(function(ep) {
      if (!ep || !ep.is_enabled) return;
      var speaks = (ep.models || []).some(function(m) { return ttsKeywords.some(function(kw) { return String(m).toLowerCase().includes(kw); }); });
      if (!speaks) return;
      endpointNames[ep.id] = ep.name;
      var opt = document.createElement('option');
      opt.value = 'endpoint:' + ep.id;
      opt.textContent = 'Endpoint: ' + ep.name;
      opt.dataset.ttsEndpoint = '1';
      provSel.appendChild(opt);
    });
    if (keep && keep.startsWith('endpoint:') && !endpointNames[keep.slice(9)]) {
      var gone = document.createElement('option');
      gone.value = keep;
      gone.textContent = 'An endpoint that is gone or switched off';
      gone.dataset.ttsEndpoint = '1';
      provSel.appendChild(gone);
    }
    if (keep) provSel.value = keep;
  }

  async function readStats() {
    try {
      // `B1730`: the server's own voice, not the one this admin chose for
      // themselves in Settings → Conversation.
      var res = await fetch('/api/tts/stats?for=server', { credentials: 'same-origin' });
      stats = res.ok ? await res.json() : null;
    } catch (_) { stats = null; }
  }

  try { fillEndpoints(await _fetchModelEndpoints()); } catch (e) { console.warn('Failed to load endpoints for TTS', e); }

  try {
    var settingsRes = await fetch('/api/auth/settings', { credentials: 'same-origin' });
    var settings = await settingsRes.json();
    var provider = settings.tts_enabled === false ? 'disabled' : String(settings.tts_provider || 'disabled');
    fillEndpoints(listed, provider);
    if (provSel.value !== provider) provSel.value = 'disabled';
    if (settings.tts_model) { modelSelect.value = settings.tts_model; modelInput.value = settings.tts_model; }
    if (settings.tts_voice) { voiceSelect.value = settings.tts_voice; voiceInput.value = settings.tts_voice; }
    if (provider === 'elevenlabs') { savedEleven.model = settings.tts_model || ''; savedEleven.voice = settings.tts_voice || ''; }
    if (settings.tts_speed) {
      _appendUnlistedOption(speedSelect, String(settings.tts_speed));
      speedSelect.value = String(settings.tts_speed);
    }
    if (chatToggle) chatToggle.checked = settings.voice_chat_enabled !== false;
    if (pauseSelect && ['short', 'normal', 'relaxed'].indexOf(settings.voice_chat_pause) >= 0) pauseSelect.value = settings.voice_chat_pause;
    if (bargeToggle) bargeToggle.checked = settings.voice_chat_barge_in !== false;
    if (readAloudToggle) readAloudToggle.checked = settings.tts_read_aloud === true;
  } catch (e) { console.warn('Failed to load TTS settings', e); }

  async function saveTTS() {
    var prov = provSel.value;
    try {
      await _postSettings({ tts_enabled: prov !== 'disabled', tts_provider: prov, tts_model: getModel(),
                            tts_voice: getVoice() || (isEndpoint() ? 'alloy' : ''), tts_speed: speedSelect.value || '1' });
      say('Saved');
      if (window.aiTTSManager) window.aiTTSManager.checkAvailability();
      await readStats();
      updateVisibility();
    } catch (e) { say(_notSaved(e), true); }
  }

  async function saveAndClearCache() {
    await saveTTS();
    fetch('/api/tts/clear-cache', { method: 'POST', credentials: 'same-origin' }).catch(function(){});
  }

  async function saveChat(patch) {
    try {
      await _postSettings(patch);
      say('Saved');
      // The call button beside Send, from what the server now says.
      voiceRecorderModule.refreshSttProvider();
      if ('tts_read_aloud' in patch && window.aiTTSManager) window.aiTTSManager.checkAvailability();
    } catch (e) { say(_notSaved(e), true); }
  }

  provSel.addEventListener('change', function() {
    var prov = provSel.value;
    // The speaker belongs to the voice: Kokoro's and Piper's names are not
    // each other's, and the browser's are the system's.
    if (prov === 'local' || prov === 'kokoro') voiceInput.value = 'af_heart';
    else if (prov === 'auto') voiceInput.value = '';
    else if (prov === 'chatterbox') voiceInput.value = 'default';
    else if (prov === 'piper') voiceInput.value = '';
    else if (isEndpoint()) { voiceSelect.value = 'alloy'; modelSelect.value = 'tts-1'; }
    else if (prov === 'browser') voiceInput.value = '';
    updateVisibility();
    if (isEleven()) { loadEleven(false).then(saveTTS); return; }
    saveTTS();
  });
  modelSelect.addEventListener('change', saveAndClearCache);
  voiceSelect.addEventListener('change', saveAndClearCache);
  voiceInput.addEventListener('change', saveAndClearCache);
  speedSelect.addEventListener('change', saveAndClearCache);
  if (elevenModel) elevenModel.addEventListener('change', saveAndClearCache);
  if (elevenVoice) elevenVoice.addEventListener('change', saveAndClearCache);
  if (elevenKeySave) elevenKeySave.addEventListener('click', saveElevenKey);
  if (elevenKeyRemove) elevenKeyRemove.addEventListener('click', removeElevenKey);
  if (elevenKeyInput) elevenKeyInput.addEventListener('keydown', function(e) { if (e.key === 'Enter') { e.preventDefault(); saveElevenKey(); } });
  if (chatToggle) chatToggle.addEventListener('change', function() { saveChat({ voice_chat_enabled: chatToggle.checked }); });
  if (pauseSelect) pauseSelect.addEventListener('change', function() { saveChat({ voice_chat_pause: pauseSelect.value }); });
  if (bargeToggle) bargeToggle.addEventListener('change', function() { saveChat({ voice_chat_barge_in: bargeToggle.checked }); });
  if (readAloudToggle) readAloudToggle.addEventListener('change', function() { saveChat({ tts_read_aloud: readAloudToggle.checked }); });
  if (window.speechSynthesis && 'onvoiceschanged' in window.speechSynthesis) {
    try { window.speechSynthesis.addEventListener('voiceschanged', function() { if (provSel.value === 'browser') fillVoiceList(); }); } catch (_) { /* no voices to list */ }
  }
  _registerAiEndpointRefresh(function(endpoints) { fillEndpoints(endpoints); describe(); });
  _voicePanelOpened.add(function() {
    readStats().then(function() { return isEleven() ? loadEleven(false) : null; }).then(updateVisibility);
  });
  if (isEleven()) loadEleven(false);

  // Preview: the saved voice says a sentence, as a voice chat would.
  var previewBtn = el('set-ttsPreviewBtn');
  if (previewBtn) {
    var previewAudio = null;
    var previewPlaying = false;
    // Stop, pressed while it speaks: ends the sentence and says nothing of it
    // (a stop is not the voice failing).
    var stopPreview = null;
    function resetPreview() { previewPlaying = false; stopPreview = null; previewBtn.textContent = 'Hear the voice'; }

    previewBtn.addEventListener('click', async function() {
      if (previewPlaying) {
        if (stopPreview) stopPreview();
        return;
      }
      var prov = provSel.value;
      if (prov === 'disabled') { say('Choose a voice first.', true); return; }
      previewPlaying = true; previewBtn.textContent = 'Loading…';
      try {
        if (prov === 'browser') {
          if (!('speechSynthesis' in window)) throw new Error('This browser has no voices of its own.');
          var utt = new SpeechSynthesisUtterance(_VOICE_PREVIEW);
          var voiceVal = getVoice();
          if (voiceVal) {
            var voices = window.speechSynthesis.getVoices();
            var target = voiceVal.toLowerCase();
            var match = voices.find(function(v) { return v.name.toLowerCase() === target; }) ||
                        voices.find(function(v) { return v.name.toLowerCase().includes(target); });
            if (match) utt.voice = match;
          }
          utt.rate = parseFloat(speedSelect.value) || 1;
          previewBtn.textContent = 'Stop';
          var how = await new Promise(function(resolve, reject) {
            stopPreview = function() { resolve('stopped'); try { window.speechSynthesis.cancel(); } catch (_) { /* gone */ } };
            utt.onend = function() { resolve('said'); };
            utt.onerror = function(e) {
              if (e && (e.error === 'interrupted' || e.error === 'canceled')) resolve('stopped');
              else reject(new Error('The browser’s voice stopped: ' + (e && e.error)));
            };
            window.speechSynthesis.speak(utt);
          });
          if (how === 'said') say('That is the voice.');
        } else {
          var res = await fetch('/api/tts/synthesize', {
            method: 'POST', credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json' },
            // `B1730`: `engine: ''` is the server's voice, which this card
            // sets, never the one this admin chose for themselves.
            body: JSON.stringify({ text: _VOICE_PREVIEW, format: 'audio', engine: '', preview: true })
          });
          if (!res.ok) {
            var err = await res.json().catch(function() { return {}; });
            throw new Error((err.detail && err.detail.message) || 'This server could not say it.');
          }
          var blob = await res.blob();
          var url = URL.createObjectURL(blob);
          previewAudio = new Audio(url);
          previewBtn.textContent = 'Stop';
          var heard = await new Promise(function(resolve, reject) {
            var done = function() { URL.revokeObjectURL(url); previewAudio = null; };
            stopPreview = function() { if (previewAudio) previewAudio.pause(); done(); resolve('stopped'); };
            previewAudio.onended = function() { done(); resolve('said'); };
            previewAudio.onerror = function() { done(); reject(new Error('The sound would not play.')); };
            previewAudio.play().catch(function(e) {
              if (e && e.name === 'AbortError') return;   // a stop that landed first
              reject(e && e.name === 'NotAllowedError' ? new Error('The browser would not play sound on this page.') : e);
            });
          });
          if (heard === 'said') say('That is the voice.');
        }
      } catch (e) {
        say(String((e && e.message) || e), true);
      } finally {
        resetPreview();
        await readStats();
        describe();
      }
    });
  }

  updateVisibility();
  await readStats();
  updateVisibility();
}

/* ── Speech to Text (`B1564`) ──
   The card is `static/index.html`'s `set-stt*` block, which the fork arrived
   without: this function had wired it all along and returned on the missing
   select. Every provider the owner allowed (`D-2026-10-29-01` §3): an
   endpoint someone added, local Whisper behind the model-download switch
   (`B1565`), and the browser's own, said beside the choice to send the audio
   to Google in Chrome. One control: "Off" is `stt_enabled: false`, so a
   switch and a list can never say two things. Saved through `_postSettings`
   (admin-only, as the panel is); the chat's microphone is told through the
   recorder's own reader (`refreshSttProvider`), which asks the server. */
var _STT_LOCAL_SIZES = ['tiny', 'base', 'small', 'medium', 'large-v3'];

function _sttNoteLine(note, text) {
  var line = document.createElement('div');
  line.textContent = text;
  note.appendChild(line);
  return line;
}

async function initSttSettings() {
  var provSel = el('set-sttProviderSelect');
  var note = el('set-sttProviderNote');
  var modelSelect = el('set-sttModelSelect');
  var modelInput = el('set-sttModelInput');
  var modelRow = el('set-sttModelRow');
  var langRow = el('set-sttLangRow');
  var langInput = el('set-sttLangInput');
  var sttMsg = el('set-sttSettingsMsg');
  if (!provSel || !note) return;
  var endpointNames = {};
  var saved = { provider: 'disabled', enabled: false };
  var serverSays = '';   // why local Whisper is not running, from `/api/stt/stats`
  var serverState = '';   // `B1718`: loading, or ready and where it runs
  var downloadLine = '';   // the model-download switch, in `_envflagSourceLine`'s words

  function isEndpoint() { return provSel.value.startsWith('endpoint:'); }
  function getModel() {
    if (isEndpoint()) return modelInput.value.trim() || 'whisper-1';
    return modelSelect.value || 'base';
  }

  var listed = [];
  function fillEndpoints(endpoints, keep) {
    listed = endpoints || [];
    if (keep === undefined) keep = provSel.value;
    Array.from(provSel.querySelectorAll('option[data-stt-endpoint]')).forEach(function(o) { o.remove(); });
    endpointNames = {};
    (endpoints || []).forEach(function(ep) {
      if (!ep || !ep.is_enabled) return;
      endpointNames[ep.id] = ep.name;
      var opt = document.createElement('option');
      opt.value = 'endpoint:' + ep.id;
      opt.textContent = 'Endpoint: ' + ep.name;
      opt.dataset.sttEndpoint = '1';
      provSel.appendChild(opt);
    });
    // A saved endpoint that is gone or switched off stays the select's value,
    // said for what it is, rather than the list falling to "Off" and looking
    // like the setting (`D-2026-10-07-02` §1's rule for a model).
    if (keep && keep.startsWith('endpoint:') && !endpointNames[keep.slice(9)]) {
      var gone = document.createElement('option');
      gone.value = keep;
      gone.textContent = 'An endpoint that is gone or switched off';
      gone.dataset.sttEndpoint = '1';
      provSel.appendChild(gone);
    }
    if (keep) provSel.value = keep;
  }

  function describe() {
    var prov = provSel.value;
    note.textContent = '';
    if (prov === 'disabled') {
      _sttNoteLine(note, 'Off: there is no microphone beside Send, and a voice chat cannot hear.');
    } else if (prov === 'browser') {
      _sttNoteLine(note, 'In Chrome, the audio goes to Google to be turned into text, so it leaves this machine. '
        + 'Other browsers may send it to their own service.');
      if (!browserSpeechRecognition()) _sttNoteLine(note, NO_BROWSER_SPEECH);
    } else if (prov === 'local') {
      _sttNoteLine(note, 'Whisper runs on this server, so the audio stays here.');
      if (downloadLine) _sttNoteLine(note, 'Downloading its model: ' + downloadLine);
      if (serverSays && saved.enabled && saved.provider === 'local') _sttNoteLine(note, serverSays);
      // `B1718`: and, once it can run, whether it is ready.
      else if (serverState && saved.enabled && saved.provider === 'local') _sttNoteLine(note, serverState);
      var door = document.createElement('button');
      door.type = 'button';
      door.className = 'admin-btn-sm';
      door.textContent = 'System › Switches';
      door.title = 'The switch that lets Pantheon download a model';
      door.style.marginTop = '4px';
      door.addEventListener('click', function() {
        _openForgeDoor('settings:system', 'set-envflag-allow_model_download');
      });
      note.appendChild(door);
    } else if (isEndpoint()) {
      var name = endpointNames[prov.slice(9)];
      _sttNoteLine(note, name
        ? 'The recording is sent to ' + name + ', an endpoint added under Added Models, at its /audio/transcriptions.'
        : 'That endpoint is gone or switched off, so nothing is transcribed. Choose another.');
    }
  }

  function updateVisibility() {
    var prov = provSel.value;
    var showModel = prov === 'local' || isEndpoint();
    modelRow.style.display = showModel ? 'flex' : 'none';
    langRow.style.display = prov !== 'disabled' ? 'flex' : 'none';
    modelSelect.style.display = isEndpoint() ? 'none' : '';
    modelInput.style.display = isEndpoint() ? '' : 'none';
    langInput.placeholder = prov === 'browser'
      ? 'Blank uses the browser’s language, or e.g. en-GB'
      : 'Blank detects it, or e.g. en';
    describe();
  }

  async function readServer() {
    // Why local Whisper is not running, when it is the saved provider: the
    // download gate's refusal (`B1565`) or faster-whisper missing.
    serverSays = '';
    serverState = '';
    try {
      var res = await fetch('/api/stt/stats', { credentials: 'same-origin' });
      if (res.ok) {
        var st = await res.json();
        serverSays = String(st.unavailable_reason || '');
        if (st.model_loaded) {
          serverState = 'Ready: Whisper ' + st.model + (st.device === 'cuda' ? ' on the GPU.' : ' on the processor.');
        } else if (st.loading) {
          serverState = 'Loading Whisper ' + st.model + '… the first use waits for it.';
        }
      }
    } catch (_) { /* the line is left out; saving reports its own errors */ }
  }

  async function readDownloadSwitch() {
    try {
      var res = await fetch('/api/auth/settings/flag-sources', { credentials: 'same-origin' });
      if (!res.ok) return;
      var info = ((await res.json()).flags || {}).allow_model_download;
      downloadLine = info ? _envflagSourceLine(info) : '';
    } catch (_) { /* the line is left out */ }
  }

  try {
    fillEndpoints(await _fetchModelEndpoints());
  } catch (e) { console.warn('Failed to load endpoints for STT', e); }

  try {
    var settingsRes = await fetch('/api/auth/settings', { credentials: 'same-origin' });
    var settings = await settingsRes.json();
    saved.enabled = settings.stt_enabled === true;
    saved.provider = saved.enabled ? String(settings.stt_provider || 'disabled') : 'disabled';
    fillEndpoints(listed, saved.provider);
    if (provSel.value !== saved.provider) provSel.value = 'disabled';
    var model = String(settings.stt_model || '');
    if (_STT_LOCAL_SIZES.indexOf(model) >= 0) modelSelect.value = model;
    else if (model) modelInput.value = model;
    if (settings.stt_language) langInput.value = settings.stt_language;
  } catch (e) { console.warn('Failed to load STT settings', e); }

  async function saveSTT() {
    var prov = provSel.value;
    try {
      await _postSettings({ stt_enabled: prov !== 'disabled', stt_provider: prov,
                            stt_model: getModel(), stt_language: langInput.value.trim() });
      saved = { provider: prov, enabled: prov !== 'disabled' };
      sttMsg.textContent = 'Saved'; sttMsg.style.color = 'var(--fg)'; setTimeout(() => { sttMsg.textContent = ''; }, 2000);
      // The chat's microphone, from the server's answer rather than this
      // select's value: `refreshSttProvider` reads `/api/stt/stats` and
      // redraws the send button. `B1564`: it was set through
      // `window.voiceRecorderModule`, which nothing ever defined, so a change
      // here reached the chat only after a reload.
      voiceRecorderModule.refreshSttProvider();
      if (prov === 'local') { await readServer(); describe(); }
    } catch (e) { sttMsg.textContent = _notSaved(e); sttMsg.style.color = 'var(--red)'; }
  }

  provSel.addEventListener('change', function() {
    if (isEndpoint() && _STT_LOCAL_SIZES.indexOf(modelInput.value.trim()) >= 0) modelInput.value = '';
    updateVisibility();
    saveSTT();
  });
  modelSelect.addEventListener('change', saveSTT);
  modelInput.addEventListener('change', saveSTT);
  langInput.addEventListener('change', saveSTT);
  _registerAiEndpointRefresh(function(endpoints) { fillEndpoints(endpoints); describe(); });
  _voicePanelOpened.add(function() {
    if (saved.provider === 'local') readServer().then(describe);
  });

  // `B1718`. Test: a few seconds of the microphone, heard by what is saved
  // (what the composer's microphone and a voice chat use), and what it heard
  // said back — or the reason it could not, in the words dictation uses.
  var testBtn = el('set-sttTestBtn');
  var testOut = el('set-sttTestResult');
  if (testBtn && testOut) {
    testBtn.addEventListener('click', async function() {
      if (testBtn.disabled) return;
      var prov = saved.enabled ? saved.provider : 'disabled';
      if (prov === 'disabled') { testOut.textContent = 'Choose a provider first.'; return; }
      testBtn.disabled = true;
      testOut.textContent = 'Listening for four seconds: say something.';
      try {
        var heard = await _hearForTest(prov, langInput.value.trim(), 4000, function() {
          testOut.textContent = 'Writing out what was said…';
        });
        testOut.textContent = heard ? 'Heard: “' + heard + '”' : 'Nothing was heard. Check the microphone, and speak a little louder.';
      } catch (e) {
        testOut.textContent = String((e && e.message) || e);
      } finally {
        testBtn.disabled = false;
        if (prov === 'local') { await readServer(); describe(); }
      }
    });
  }

  // Drawn and listening before the two slower reads below: a choice made
  // while the switch's state is still being asked for is saved, not lost.
  updateVisibility();
  await Promise.all([saved.provider === 'local' ? readServer() : null, readDownloadSwitch()]);
  describe();
}

/** `B1718`. `ms` of the microphone, turned into words by `provider` (the
 *  saved one), for Settings → Voice's test. The browser's recognition is
 *  asked directly; every other provider through `POST /api/stt/transcribe`,
 *  with a recording of a kind this browser makes (`recordingType`). */
async function _hearForTest(provider, lang, ms, onWriting) {
  if (!window.isSecureContext) throw new Error('The microphone needs HTTPS here (or localhost).');
  if (provider === 'browser') {
    var Recognition = browserSpeechRecognition();
    if (!Recognition) throw new Error(NO_BROWSER_SPEECH);
    return await new Promise(function(resolve, reject) {
      var rec = new Recognition();
      var words = '';
      var why = '';
      var over = false;
      rec.continuous = true;
      rec.interimResults = false;
      rec.lang = lang || '';
      rec.onresult = function(ev) {
        for (var i = ev.resultIndex; i < ev.results.length; i++) {
          if (ev.results[i].isFinal) words += ev.results[i][0].transcript + ' ';
        }
      };
      rec.onerror = function(ev) { why = String((ev && ev.error) || ''); };
      rec.onend = function() {
        if (over) return;
        over = true;
        var said = browserSpeechRefusal(why);
        if (!words.trim() && said) reject(new Error(said)); else resolve(words.trim());
      };
      try { rec.start(); } catch (_) { reject(new Error(browserSpeechRefusal('not-allowed'))); return; }
      setTimeout(function() { if (onWriting) onWriting(); try { rec.stop(); } catch (_) { /* ended */ } }, ms);
      // A recognition that never says it ended does not hold the test forever.
      setTimeout(function() {
        if (over) return;
        over = true;
        try { rec.abort(); } catch (_) { /* gone */ }
        if (words.trim()) resolve(words.trim());
        else reject(new Error('The browser’s speech recognition did not answer.'));
      }, ms + 8000);
    });
  }
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) throw new Error('This browser cannot use a microphone.');
  var stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (e) {
    if (e && e.name === 'NotAllowedError') throw new Error('The browser would not let this page use the microphone. Allow it for this site.');
    if (e && e.name === 'NotFoundError') throw new Error('No microphone was found.');
    throw new Error('The microphone could not be opened: ' + ((e && e.message) || e) + '.');
  }
  var blob;
  try {
    var asked = recordingType();
    var recorder = asked ? new MediaRecorder(stream, { mimeType: asked }) : new MediaRecorder(stream);
    var chunks = [];
    recorder.ondataavailable = function(ev) { if (ev.data && ev.data.size) chunks.push(ev.data); };
    var stopped = new Promise(function(resolve) { recorder.onstop = resolve; });
    recorder.start();
    await new Promise(function(resolve) { setTimeout(resolve, ms); });
    recorder.stop();
    await stopped;
    blob = new Blob(chunks, { type: String(recorder.mimeType || asked || 'audio/webm').split(';')[0] });
  } finally {
    stream.getTracks().forEach(function(t) { t.stop(); });
  }
  if (onWriting) onWriting();
  var form = new FormData();
  form.append('file', blob, 'test.' + recordingExtension(blob.type));
  var res = await fetch('/api/stt/transcribe', { method: 'POST', credentials: 'same-origin', body: form });
  if (!res.ok) {
    var err = await res.json().catch(function() { return {}; });
    throw new Error((err.detail && err.detail.message) || 'It could not be turned into words.');
  }
  return String((await res.json()).text || '').trim();
}

/* ═══════════════════════════════════════════
   SEARCH TAB
   ═══════════════════════════════════════════ */

var _LINK = function(href, text) {
  return '<a href="' + href + '" target="_blank" rel="noopener noreferrer" style="color:var(--accent, var(--red));text-decoration:underline;">' + text + '</a>';
};
var _searchProviderHints = {
  searxng: 'Private, self-hosted instance. Leave URL empty to use the SEARXNG_INSTANCE env var.',
  duckduckgo: 'No API key needed, but rate-limited — heavy use can return empty results. Configure a fallback below.',
  brave: 'Get your API key from ' + _LINK('https://brave.com/search/api/', 'brave.com/search/api'),
  google_pse: 'Requires a Google API key and a Programmable Search Engine ID (CX). Create one at ' + _LINK('https://programmablesearchengine.google.com/', 'programmablesearchengine.google.com'),
  tavily: 'AI-optimized search. 1,000 free credits/month at ' + _LINK('https://tavily.com/', 'tavily.com'),
  serper: 'Google results via API. 2,500 free queries at ' + _LINK('https://serper.dev/', 'serper.dev'),
  you_com: 'Web Search API with fresh results and page snippets. Get a key at ' + _LINK('https://you.com/apis', 'you.com/apis'),
  disabled: 'Web search and deep research tools will be unavailable.',
};
var _searchNeedsKey = { brave: 1, google_pse: 1, tavily: 1, serper: 1, you_com: 1 };
var _searchLabels = {
  searxng: 'SearXNG', duckduckgo: 'DuckDuckGo', brave: 'Brave Search',
  google_pse: 'Google PSE', tavily: 'Tavily', serper: 'Serper', you_com: 'You.com', disabled: 'Disabled',
};
var _searchKeyFields = {
  brave: 'brave_api_key', google_pse: 'google_pse_key',
  tavily: 'tavily_api_key', serper: 'serper_api_key',
  you_com: 'you_com_api_key',
};

async function initSearchSettings() {
  var provSel = el('set-searchProvider');
  var countSel = el('set-searchResultCount');
  var countCustomInput = el('set-searchResultCountCustom');
  var urlInput = el('set-searchUrl');
  var urlRow = el('set-searchUrlRow');
  var keyInput = el('set-searchApiKey');
  var keyRow = el('set-searchKeyRow');
  var cxInput = el('set-searchCx');
  var cxRow = el('set-searchCxRow');
  var hint = el('set-searchHint');
  var msg = el('set-searchMsg');
  var enginesRow = el('set-searchEnginesRow');
  var _settings = {};

  // `B3080`. The engines SearXNG passes a search to: who sees it, and what each
  // one said last. An engine that upstream dropped, or that is refusing, was
  // invisible here, and every search it lost read as "nothing found".
  async function renderSearchEngines() {
    var list = el('set-searchEngines');
    var note = el('set-searchEnginesNote');
    if (!list || !note) return;
    var d;
    try {
      var r = await fetch('/api/search/engines', { credentials: 'same-origin' });
      if (!r.ok) throw new Error(String(r.status));
      d = await r.json();
    } catch (e) {
      list.textContent = '';
      note.textContent = 'The engine list could not be read.';
      return;
    }
    list.textContent = '';
    (d.engines || []).forEach(function(en) {
      var row = document.createElement('label');
      row.className = 'search-engine-row' + (en.state === 'blocked' || en.state === 'gone' ? ' is-off' : '');
      var box = document.createElement('input');
      box.type = 'checkbox';
      box.checked = !!en.chosen;
      box.value = en.name;
      box.addEventListener('change', saveSearchEngines);
      var name = document.createElement('span');
      name.className = 'search-engine-name';
      name.textContent = en.label;
      var said = document.createElement('span');
      said.className = 'search-engine-said';
      said.textContent = en.words || (en.chosen ? 'not asked yet, press Test' : '');
      row.append(box, name, said);
      list.appendChild(row);
    });
    note.textContent = d.reachable
      ? 'SearXNG has no index of its own. The engines ticked here see your searches, without your name or address on them.'
      : 'SearXNG did not say which engines it has, so only the chosen ones are listed.';
  }

  async function saveSearchEngines() {
    var picked = Array.prototype.map.call(
      document.querySelectorAll('#set-searchEngines input:checked'), function(b) { return b.value; });
    if (!picked.length) {
      msg.textContent = 'Keep at least one engine, or pick Disabled above to switch search off.';
      msg.style.color = 'var(--red)';
      renderSearchEngines();
      return;
    }
    try {
      await _postSettings({ searxng_engines: picked.join(',') });
      msg.textContent = 'Saved'; msg.style.color = 'var(--fg)';
    } catch (e) { msg.textContent = _notSaved(e); msg.style.color = 'var(--red)'; }
    renderSearchEngines();
  }

  function keyFieldFor(prov) { return _searchKeyFields[prov] || ''; }

  function loadKeyForProvider(prov) {
    var field = keyFieldFor(prov);
    keyInput.value = field ? (_settings[field] || _settings.search_api_key || '') : '';
  }

  function updateVisibility() {
    var prov = provSel.value;
    urlRow.style.display = prov === 'searxng' ? 'flex' : 'none';
    if (enginesRow) enginesRow.style.display = prov === 'searxng' ? 'flex' : 'none';
    keyRow.style.display = _searchNeedsKey[prov] ? 'flex' : 'none';
    cxRow.style.display = prov === 'google_pse' ? 'flex' : 'none';
    hint.innerHTML = _searchProviderHints[prov] || '';
    if (prov === 'brave') keyInput.placeholder = 'Brave API key';
    else if (prov === 'google_pse') keyInput.placeholder = 'Google API key';
    else if (prov === 'tavily') keyInput.placeholder = 'Tavily API key';
    else if (prov === 'serper') keyInput.placeholder = 'Serper API key';
    else if (prov === 'you_com') keyInput.placeholder = 'You.com API key';
    else keyInput.placeholder = 'API key';
    loadKeyForProvider(prov);
  }

  function updateCountDisplay() {
    var val = _settings.search_result_count || 5;
    var presets = ['3', '5', '10', '20'];
    if (presets.includes(String(val))) {
      countSel.value = String(val);
      countCustomInput.style.display = 'none';
    } else {
      countSel.value = 'custom';
      countCustomInput.value = Math.max(1, Math.min(100, val));
      countCustomInput.style.display = 'block';
    }
  }

  try {
    var res = await fetch('/api/auth/settings', { credentials: 'same-origin' });
    _settings = await res.json();
    if (_settings.search_provider) provSel.value = _settings.search_provider;
    updateCountDisplay();
    if (_settings.search_url) urlInput.value = _settings.search_url;
    if (_settings.google_pse_cx) cxInput.value = _settings.google_pse_cx;
  } catch (e) { console.warn('Failed to load search settings', e); }

  countSel.addEventListener('change', function() {
    if (this.value === 'custom') {
      countCustomInput.style.display = 'block';
      countCustomInput.focus();
    } else {
      countCustomInput.style.display = 'none';
    }
  });

  updateVisibility();
  renderSearchEngines();

  async function refreshStatus() {
    try {
      var sRes = await fetch('/api/auth/settings', { credentials: 'same-origin' });
      var s = await sRes.json();
      _settings = s;
      var active = s.search_provider || 'searxng';
      var label = _searchLabels[active] || active;
      var extra = '';
      var kf = keyFieldFor(active);
      var hasKey = kf ? ((s[kf] || '').trim() || (s.search_api_key || '').trim()) : false;
      if (_searchNeedsKey[active]) {
        extra = hasKey ? ' (key set)' : ' (no key)';
      } else if (active === 'searxng' && (s.search_url || '').trim()) {
        extra = ' (' + s.search_url + ')';
      }
      var count = s.search_result_count || 5;
      msg.textContent = 'Active: ' + label + extra + ' \u00b7 ' + count + ' results';
      msg.style.color = active === 'disabled' ? 'var(--red)' : (_searchNeedsKey[active] && !hasKey) ? 'var(--red)' : 'var(--fg)';
    } catch (e) { /* ignore */ }
  }
  refreshStatus();

  async function saveSearch() {
    try {
      var prov = provSel.value;
      var resultCount;
      if (countSel.value === 'custom') {
        var customVal = parseInt(countCustomInput.value, 10);
        if (isNaN(customVal) || customVal < 1 || customVal > 100) {
          resultCount = _settings.search_result_count || 5;
        } else {
          resultCount = customVal;
        }
      } else {
        resultCount = parseInt(countSel.value, 10);
      }
      var payload = {
        search_provider: prov,
        search_result_count: resultCount,
        search_url: urlInput.value.trim(),
        google_pse_cx: cxInput.value.trim(),
      };
      var kf = keyFieldFor(prov);
      if (kf) {
        payload[kf] = keyInput.value.trim();
        _settings[kf] = keyInput.value.trim();
      }
      await _postSettings(payload);
      msg.textContent = 'Saved'; msg.style.color = 'var(--fg)';
      setTimeout(refreshStatus, 2000);
      if (searchModule && searchModule.refresh) searchModule.refresh();
    } catch (e) { msg.textContent = _notSaved(e); msg.style.color = 'var(--red)'; }
  }

  provSel.addEventListener('change', function() { updateVisibility(); saveSearch(); _syncSearchPicker(); });
  countSel.addEventListener('change', saveSearch);
  urlInput.addEventListener('change', saveSearch);
  keyInput.addEventListener('change', saveSearch);
  cxInput.addEventListener('change', saveSearch);

  // ── Provider picker with logos (mirrors the hidden <select>) ──
  var picker = el('search-provider-picker');
  var pickerBtn = el('search-provider-btn');
  var pickerMenu = el('search-provider-menu');
  var pickerCurrent = picker ? picker.querySelector('.adm-provider-current') : null;
  function _searchProviderLogoSvg(key) {
    return _SEARCH_PROVIDER_LOGOS[key] || '';
  }
  function _renderSearchPickerMenu() {
    if (!pickerMenu) return;
    pickerMenu.innerHTML = Array.from(provSel.options).map(function(o) {
      var logo = _searchProviderLogoSvg(o.dataset.searchLogo);
      var active = o.value === provSel.value ? ' active' : '';
      return '<div class="adm-provider-item' + active + '" role="option" data-value="' + o.value.replace(/"/g, '&quot;') + '">' +
        '<span class="adm-provider-logo">' + logo + '</span>' +
        '<span>' + o.textContent + '</span>' +
      '</div>';
    }).join('');
  }
  function _syncSearchPicker() {
    if (!pickerCurrent) return;
    var opt = provSel.selectedOptions[0] || provSel.options[0];
    var logo = _searchProviderLogoSvg(opt.dataset.searchLogo);
    pickerCurrent.querySelector('.adm-provider-logo').innerHTML = logo;
    pickerCurrent.querySelector('.adm-provider-name').textContent = opt.textContent;
  }
  if (picker && pickerBtn && pickerMenu && pickerCurrent) {
    _renderSearchPickerMenu();
    _syncSearchPicker();
    pickerBtn.addEventListener('click', function(e) {
      e.stopPropagation();
      pickerMenu.classList.toggle('hidden');
    });
    pickerMenu.addEventListener('click', function(e) {
      var item = e.target.closest('.adm-provider-item');
      if (!item) return;
      provSel.value = item.dataset.value;
      provSel.dispatchEvent(new Event('change', { bubbles: true }));
      pickerMenu.classList.add('hidden');
      _renderSearchPickerMenu();
    });
    document.addEventListener('click', function(e) {
      if (!picker.contains(e.target)) pickerMenu.classList.add('hidden');
    });
  }

  // ── Fallback chain ──
  // Stored as an ordered array of provider IDs (primary not included).
  // When the primary fails or hits rate-limit, the backend walks this
  // list in order trying each one.
  var fbWrap = el('set-searchFallbackChain');
  function _availableFallbackOptions() {
    var primary = provSel.value;
    var chain = _settings.search_fallback_chain || [];
    var inChain = new Set(chain.concat([primary, 'disabled']));
    return Array.from(provSel.options)
      .map(function(o) { return { value: o.value, label: o.textContent, logo: o.dataset.searchLogo }; })
      .filter(function(o) { return !inChain.has(o.value); });
  }
  var addBtn = el('set-searchAddFallback');
  var TRASH_SVG = '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>';
  function _renderFallbackChain() {
    if (!fbWrap) return;
    var chain = (_settings.search_fallback_chain || []).slice();
    fbWrap.innerHTML = '';
    chain.forEach(function(p, idx) {
      var row = document.createElement('div');
      row.className = 'settings-fallback-row';

      var num = document.createElement('span');
      num.className = 'settings-fallback-num';
      num.textContent = (idx + 1) + '.';
      row.appendChild(num);

      // Inline logo so the row identifies its provider at a glance even
      // before opening the dropdown. The <select> below still drives
      // selection; we just mirror its value into the logo span.
      var logoWrap = document.createElement('span');
      logoWrap.style.cssText = 'display:inline-flex;align-items:center;justify-content:center;width:18px;height:18px;flex-shrink:0;color:var(--fg);';
      var setLogo = function(val) {
        var srcOpt = Array.from(provSel.options).find(function(o) { return o.value === val; });
        logoWrap.innerHTML = srcOpt ? _searchProviderLogoSvg(srcOpt.dataset.searchLogo) : '';
      };
      setLogo(p);
      row.appendChild(logoWrap);

      var sel = document.createElement('select');
      sel.className = 'settings-select';
      // Options: this row's current value + every other provider not yet in the chain (and not the primary or 'disabled').
      var primary = provSel.value;
      var others = new Set(chain.filter(function(x) { return x !== p; }).concat([primary, 'disabled']));
      Array.from(provSel.options).forEach(function(o) {
        if (o.value !== p && others.has(o.value)) return;
        var opt = document.createElement('option');
        opt.value = o.value;
        opt.textContent = o.textContent;
        sel.appendChild(opt);
      });
      sel.value = p;
      sel.addEventListener('change', function() {
        setLogo(sel.value);
        var next = (_settings.search_fallback_chain || []).slice();
        next[idx] = sel.value;
        _saveFallbackChain(next);
      });
      row.appendChild(sel);

      var rm = document.createElement('button');
      rm.type = 'button';
      rm.className = 'settings-fallback-remove';
      rm.title = 'Remove fallback';
      rm.innerHTML = TRASH_SVG;
      rm.addEventListener('click', function() {
        var next = (_settings.search_fallback_chain || []).filter(function(x, i) { return i !== idx; });
        _saveFallbackChain(next);
      });
      row.appendChild(rm);

      fbWrap.appendChild(row);
    });
    // Add-fallback button: disabled when there are no remaining providers to add.
    if (addBtn) {
      var hasMore = _availableFallbackOptions().length > 0;
      addBtn.style.display = hasMore ? '' : 'none';
    }
  }
  if (addBtn && !addBtn._wired) {
    addBtn._wired = true;
    addBtn.addEventListener('click', function() {
      var avail = _availableFallbackOptions();
      if (!avail.length) return;
      var next = (_settings.search_fallback_chain || []).slice();
      next.push(avail[0].value);
      _saveFallbackChain(next);
    });
  }
  async function _saveFallbackChain(chain) {
    _settings.search_fallback_chain = chain;
    try {
      await _postSettings({ search_fallback_chain: chain });
      msg.textContent = 'Saved'; msg.style.color = 'var(--fg)';
      setTimeout(refreshStatus, 2000);
    } catch (e) { msg.textContent = _notSaved(e); msg.style.color = 'var(--red)'; }
    _renderFallbackChain();
  }
  _renderFallbackChain();
  // Re-render whenever the primary changes (it gets filtered out of "Add").
  provSel.addEventListener('change', _renderFallbackChain);

  // ── Test button ── runs a one-off query against the configured provider.
  var testBtn = el('set-searchTestBtn');
  if (testBtn) {
    testBtn.addEventListener('click', async function() {
      var prov = provSel.value;
      if (!prov || prov === 'disabled') {
        msg.textContent = 'Pick a provider first';
        msg.style.color = 'var(--red)';
        return;
      }
      // Persist current form values first so the test uses what's on screen.
      await saveSearch();
      testBtn.disabled = true;
      var origHtml = testBtn.innerHTML;
      var wp = null;
      try {
        var sp = window.spinnerModule || (await import('./spinner.js')).default;
        wp = sp.createWhirlpool(11);
        wp.element.style.cssText = 'display:inline-flex;width:11px;height:11px;margin:0 4px 0 0;';
        testBtn.innerHTML = '';
        testBtn.appendChild(wp.element);
        testBtn.appendChild(document.createTextNode('Testing'));
      } catch (_) {
        testBtn.innerHTML = origHtml.replace(/>Test\s*$/, '>Testing...');
      }
      msg.textContent = '';
      var t0 = performance.now();
      try {
        var fd = new FormData();
        fd.append('query', 'solar system planets');
        fd.append('provider', prov);
        fd.append('count', '3');
        var r = await fetch('/api/search/query', { method: 'POST', body: fd, credentials: 'same-origin' });
        var d = await r.json();
        var ms = Math.round(performance.now() - t0);
        if (d.error) {
          msg.textContent = '✗ ' + d.error + ' (' + ms + 'ms)';
          msg.style.color = 'var(--red)';
        } else if (!d.results || !d.results.length) {
          msg.textContent = '⚠ No results returned (' + ms + 'ms)';
          msg.style.color = 'var(--red)';
        } else {
          var topTitle = (d.results[0].title || d.results[0].url || '').slice(0, 60);
          msg.textContent = '✓ ' + d.results.length + ' result' + (d.results.length === 1 ? '' : 's') + ' · ' + ms + 'ms · top: ' + topTitle;
          msg.style.color = 'var(--fg)';
        }
      } catch (e) {
        msg.textContent = '✗ Test failed: ' + (e && e.message ? e.message : e);
        msg.style.color = 'var(--red)';
      } finally {
        if (wp) { try { wp.destroy(); } catch (_) {} }
        testBtn.disabled = false; testBtn.innerHTML = origHtml;
        if (prov === 'searxng') renderSearchEngines();   // `B3080`: what each engine just said
      }
    });
  }
}

// SVG logos for each search provider (16×16 viewBox normalised to 24×24).
var _SEARCH_PROVIDER_LOGOS = {
  searxng:   '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M10 4a6 6 0 1 0 0 12 6 6 0 0 0 0-12zm0-2a8 8 0 1 1-4.93 14.32l-3.4 3.4a1 1 0 1 1-1.4-1.4l3.4-3.4A8 8 0 0 1 10 2zM13 8.5L11.5 10 13 11.5l-1 1L10.5 11 9 12.5l-1-1L9.5 10 8 8.5l1-1L10.5 9 12 7.5z"/></svg>',
  duckduckgo:'<svg viewBox="0 0 24 24" fill="currentColor"><path d="M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20zm-1.5 5.5a1.2 1.2 0 1 1 0 2.4 1.2 1.2 0 0 1 0-2.4zm5 0a1.2 1.2 0 1 1 0 2.4 1.2 1.2 0 0 1 0-2.4zM12 13c-1.5 0-3.6.8-3.6 2.5C8.4 17.2 10.4 18 12 18s3.6-.8 3.6-2.5C15.6 13.8 13.5 13 12 13z"/></svg>',
  brave:     '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M19 4l-1.5 1L15 3l-3 .5L9 3 6.5 5 5 4 3 7l1.5 2L4 12l3 5 4 3 1 1 1-1 4-3 3-5-.5-3L21 7l-2-3zM12 17l-2.5-2 .5-3-2-1.5 2-1.5L11 7l3-1 3 1-.5 2 2 1.5-2 1.5.5 3L14.5 17 12 17z"/></svg>',
  google_pse:'<svg viewBox="0 0 24 24" fill="currentColor"><path d="M21.35 11.1H12v3.2h5.35c-.5 2.4-2.55 4-5.35 4-3.25 0-5.9-2.65-5.9-5.9s2.65-5.9 5.9-5.9c1.55 0 2.95.55 4.05 1.55l2.4-2.4C16.85 4.05 14.55 3 12 3 7 3 3 7 3 12s4 9 9 9c5.2 0 8.65-3.65 8.65-8.8 0-.4-.05-.7-.3-1.1z"/></svg>',
  tavily:    '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M12 2L2 8.5l4 2.5v6l6 3.5 6-3.5v-6l4-2.5L12 2zm-4 9.5L12 14l4-2.5V16l-4 2.5L8 16v-4.5z"/></svg>',
  serper:    '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M11 4a7 7 0 1 0 4.2 12.6l4.5 4.5 1.4-1.4-4.5-4.5A7 7 0 0 0 11 4zm0 2a5 5 0 1 1 0 10 5 5 0 0 1 0-10zm-1 2v2H8v2h2v2h2v-2h2V10h-2V8h-2z"/></svg>',
  you_com:   '<svg viewBox="0 0 24 24" fill="currentColor"><path d="M4 5h3.2l4.8 7 4.8-7H20l-6.4 9V19h-3.2v-5L4 5z"/></svg>',
  disabled:  '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><circle cx="12" cy="12" r="9"/><line x1="6" y1="6" x2="18" y2="18"/></svg>',
};

/* ── Deep Research Model (AI tab) ── */
async function initResearchSettings() {
  var epSel = el('set-researchEndpoint');
  var modelSel = el('set-researchModel');
  // `DR-5`. The light work model: empty is the model above.
  var lightEpSel = el('set-researchLightEndpoint');
  var lightModelSel = el('set-researchLightModel');
  var tokensInput = el('set-researchMaxTokens');
  var extractTimeoutInput = el('set-researchExtractTimeout');
  var planTimeoutInput = el('set-researchPlanTimeout');     // H18
  var queryTimeoutInput = el('set-researchQueryTimeout');   // H18
  var extractConcurrencyInput = el('set-researchExtractConcurrency');
  var runTimeoutInput = el('set-researchRunTimeout');
  // `DR-3`. Researchers at once, and the paid-token cap on them.
  var parallelSel = el('set-researchParallel');
  var parallelCapInput = el('set-researchParallelCap');
  // `DR-1` / `DR-2`. Switches saved the moment they change.
  var researchSwitches = [
    ['set-researchVerify', 'research_verify_report', true],
    ['set-researchRerank', 'research_semantic_rerank', true],
    ['set-researchFanout', 'research_search_fanout', true],
    ['set-researchLibrary', 'research_use_library', false],
  ];
  var academicBoxes = Array.prototype.slice.call(
    document.querySelectorAll('[data-research-academic]'));
  var msg = el('set-researchMsg');
  var endpoints = [];

  try {
    endpoints = await _fetchModelEndpoints();
    _fillEndpointSelect(epSel, endpoints, epSel.value, true);
    if (lightEpSel) _fillEndpointSelect(lightEpSel, endpoints, lightEpSel.value, true);
  } catch (e) { console.warn('Failed to load endpoints for research', e); }

  function refreshLightModels(selectedModel) {
    if (!lightEpSel || !lightModelSel) return;
    var ep = endpoints.find(function(e) { return e.id === lightEpSel.value; });
    _fillModelSelect(lightModelSel, ep ? ep.models : [], selectedModel, true);
    [lightEpSel, lightModelSel].forEach(function(s) {
      if (s.options[0] && s.options[0].value === '') s.options[0].textContent = 'Same as above';
    });
  }

  function refreshModels(selectedModel) {
    var epId = epSel.value;
    var ep = endpoints.find(function(e) { return e.id === epId; });
    _fillModelSelect(modelSel, ep ? ep.models : [], selectedModel, true);
    _sayFallback();
  }

  // `B1504`. Left empty, the Research Model is not "the chat model": the
  // resolver reads Research, then Utility, then the default chat model
  // (`endpoint_resolver._configured_entry("research")`). The empty choice and
  // the line under the card name the one that runs — from the settings this
  // card reads, then from the Utility and Default Chat cards on this same
  // panel whenever one of them changes, so a change made there shows here
  // without a reload.
  var _fb = { utility: ['', ''], chat: ['', ''] };   // [endpoint id, model]
  function _pairLabel(pair) {
    var ep = endpoints.find(function(e) { return e.id === pair[0]; });
    return (ep ? _endpointLabel(ep) : pair[0]) + ' / ' + (pair[1] ? String(pair[1]).split('/').pop() : 'auto');
  }
  function _sayFallback() {
    var f = _fb.utility[0]
      ? { option: 'Same as utility', said: 'Runs on the utility model: ' + _pairLabel(_fb.utility) + '.' }
      : { option: 'Same as chat',
          said: _fb.chat[0] ? 'Runs on the chat model: ' + _pairLabel(_fb.chat) + '.' : 'Runs on the chat model.' };
    [epSel, modelSel].forEach(function(s) {
      if (s && s.options[0] && s.options[0].value === '') s.options[0].textContent = f.option;
    });
    return f;
  }
  [['utility', 'set-utilityEpSelect', 'set-utilityModelSelect'],
   ['chat', 'set-defaultEpSelect', 'set-defaultModelSelect']].forEach(function(row) {
    [row[1], row[2]].forEach(function(id) {
      var s = el(id);
      if (!s) return;
      s.addEventListener('change', function() {
        // After the card's own handler has refilled its model list.
        setTimeout(function() {
          var e = el(row[1]), m = el(row[2]);
          _fb[row[0]] = [(e && e.value) || '', (m && m.value) || ''];
          _sayFallback();
          if (!epSel.value) showStatus();
        }, 0);
      });
    });
  });

  try {
    var res = await fetch('/api/auth/settings', { credentials: 'same-origin' });
    var settings = await res.json();
    _fb.utility = [settings.utility_endpoint_id || '', settings.utility_model || ''];   // `B1504`
    _fb.chat = [settings.default_endpoint_id || '', settings.default_model || ''];
    if (settings.research_endpoint_id) epSel.value = settings.research_endpoint_id;
    refreshModels(settings.research_model || '');
    if (lightEpSel && settings.research_light_endpoint_id) lightEpSel.value = settings.research_light_endpoint_id;
    refreshLightModels(settings.research_light_model || '');
    if (settings.research_max_tokens) tokensInput.value = settings.research_max_tokens;
    if (settings.research_extraction_timeout_seconds) extractTimeoutInput.value = settings.research_extraction_timeout_seconds;
    // H18. Two lightweight LLM calls happen before any search starts, and
    // both were tunable only by hand-editing settings.json.
    if (settings.research_planning_timeout_seconds) planTimeoutInput.value = settings.research_planning_timeout_seconds;
    if (settings.research_query_timeout_seconds) queryTimeoutInput.value = settings.research_query_timeout_seconds;
    if (settings.research_extraction_concurrency) extractConcurrencyInput.value = settings.research_extraction_concurrency;
    if (settings.research_run_timeout_seconds !== undefined && settings.research_run_timeout_seconds !== null) {
      runTimeoutInput.value = settings.research_run_timeout_seconds;
    }
    researchSwitches.forEach(function(row) {
      var box = el(row[0]);
      if (box) box.checked = settings[row[1]] === undefined || settings[row[1]] === null ? row[2] : !!settings[row[1]];
    });
    if (parallelSel) parallelSel.value = settings.research_parallel || 'auto';
    if (parallelCapInput && settings.research_parallel_token_cap !== undefined && settings.research_parallel_token_cap !== null) {
      parallelCapInput.value = settings.research_parallel_token_cap;
    }
    var academic = Array.isArray(settings.research_academic_sources) ? settings.research_academic_sources : [];
    academicBoxes.forEach(function(box) {
      box.checked = academic.indexOf(box.getAttribute('data-research-academic')) !== -1;
    });
  } catch (e) { console.warn('Failed to load research settings', e); }

  function showStatus() {
    var parts = [];
    if (epSel.value) {
      var epName = epSel.options[epSel.selectedIndex].textContent;
      var mName = modelSel.value ? modelSel.value.split('/').pop() : 'auto';
      parts.push(epName + ' / ' + mName);
    } else {
      parts.push(_sayFallback().said);   // `B1504`: what runs, not "chat defaults"
    }
    if (lightEpSel && lightEpSel.value) {
      var lName = lightEpSel.options[lightEpSel.selectedIndex].textContent;
      parts.push('Light work: ' + lName + ' / ' + (lightModelSel.value ? lightModelSel.value.split('/').pop() : 'auto'));
    }
    if (tokensInput.value) {
      parts.push('Max tokens: ' + tokensInput.value);
    }
    if (extractTimeoutInput.value) {
      parts.push('Extract: ' + extractTimeoutInput.value + 's');
    }
    if (extractConcurrencyInput.value) {
      parts.push('Parallel: ' + extractConcurrencyInput.value);
    }
    if (runTimeoutInput.value !== '') {
      var rtv = parseInt(runTimeoutInput.value, 10);
      if (!isNaN(rtv)) {
        parts.push(rtv === 0 ? 'Max time: no limit' : 'Max time: ' + rtv + 's');
      }
    }
    msg.textContent = parts.join(' · ');
    msg.style.color = 'var(--fg)';
  }
  showStatus();

  async function saveResearch() {
    var payload = {
      research_endpoint_id: epSel.value,
      research_model: modelSel.value,
    };
    if (lightEpSel && lightModelSel) {
      payload.research_light_endpoint_id = lightEpSel.value;
      payload.research_light_model = lightEpSel.value ? lightModelSel.value : '';
    }
    var tv = parseInt(tokensInput.value, 10);
    if (tv && tv >= 1024) payload.research_max_tokens = tv;
    var et = parseInt(extractTimeoutInput.value, 10);
    if (et && et >= 15 && et <= 3600) payload.research_extraction_timeout_seconds = et;
    // Same 15..3600 window as the extraction timeout beside them: below 15 a
    // slow local model cannot finish a single call, and above an hour the
    // run-level timeout is the thing that will stop it anyway.
    var pt = parseInt(planTimeoutInput.value, 10);
    if (pt && pt >= 15 && pt <= 3600) payload.research_planning_timeout_seconds = pt;
    var qt = parseInt(queryTimeoutInput.value, 10);
    if (qt && qt >= 15 && qt <= 3600) payload.research_query_timeout_seconds = qt;
    var ec = parseInt(extractConcurrencyInput.value, 10);
    if (ec && ec >= 1 && ec <= 12) payload.research_extraction_concurrency = ec;
    if (runTimeoutInput.value !== '') {
      var rt = parseInt(runTimeoutInput.value, 10);
      // 0 = no limit (disables the hard timeout); otherwise 60s..86400s (24h)
      if (!isNaN(rt) && (rt === 0 || (rt >= 60 && rt <= 86400))) {
        payload.research_run_timeout_seconds = rt;
      }
    }
    researchSwitches.forEach(function(row) {
      var box = el(row[0]);
      if (box) payload[row[1]] = !!box.checked;
    });
    if (parallelSel && parallelSel.value) payload.research_parallel = parallelSel.value;
    if (parallelCapInput && parallelCapInput.value !== '') {
      var pc = parseInt(parallelCapInput.value, 10);
      if (!isNaN(pc) && pc >= 0 && pc <= 1000000000) payload.research_parallel_token_cap = pc;
    }
    if (academicBoxes.length) {
      payload.research_academic_sources = academicBoxes
        .filter(function(box) { return box.checked; })
        .map(function(box) { return box.getAttribute('data-research-academic'); });
    }
    try {
      await _postSettings(payload);
      msg.textContent = 'Saved'; msg.style.color = 'var(--fg)';
      setTimeout(showStatus, 2000);
    } catch (e) { msg.textContent = _notSaved(e); msg.style.color = 'var(--red)'; }
  }

  epSel.addEventListener('change', async function() {
    refreshModels('');
    saveResearch();
  });
  modelSel.addEventListener('change', saveResearch);
  if (lightEpSel) lightEpSel.addEventListener('change', function() { refreshLightModels(''); saveResearch(); });
  if (lightModelSel) lightModelSel.addEventListener('change', saveResearch);
  tokensInput.addEventListener('change', saveResearch);
  extractTimeoutInput.addEventListener('change', saveResearch);
  planTimeoutInput.addEventListener('change', saveResearch);    // H18
  queryTimeoutInput.addEventListener('change', saveResearch);   // H18
  extractConcurrencyInput.addEventListener('change', saveResearch);
  runTimeoutInput.addEventListener('change', saveResearch);
  researchSwitches.forEach(function(row) {
    var box = el(row[0]);
    if (box) box.addEventListener('change', saveResearch);
  });
  academicBoxes.forEach(function(box) { box.addEventListener('change', saveResearch); });

  _registerAiEndpointRefresh(function(nextEndpoints) {
    endpoints = nextEndpoints;
    _fillEndpointSelect(epSel, endpoints, epSel.value, true);
    refreshModels(modelSel.value);
  });
}

/* ── Deep Research Search (Search tab) ── */
async function initResearchSearchSettings() {
  var searchSel = el('set-researchSearch');
  var msg = el('set-researchSearchMsg');
  var logoEl = el('set-researchSearch-logo');

  function updateSearchLogo() {
    if (!logoEl) return;
    var opt = searchSel.selectedOptions[0];
    var key = opt && opt.dataset ? opt.dataset.searchLogo : '';
    logoEl.innerHTML = key ? (_SEARCH_PROVIDER_LOGOS[key] || '') : '';
  }

  function updateSearchOptions(settings) {
    var options = searchSel.querySelectorAll('option');
    options.forEach(function(opt) {
      var prov = opt.value;
      if (!prov) return;
      var kf = _searchKeyFields[prov];
      if (!kf) return;
      var hasKey = ((settings[kf] || '').trim() || (settings.search_api_key || '').trim());
      if (!hasKey) {
        opt.textContent = (_searchLabels[prov] || prov) + ' (no key)';
        opt.style.color = 'var(--red)';
      } else {
        opt.textContent = _searchLabels[prov] || prov;
        opt.style.color = '';
      }
    });
  }

  try {
    var res = await fetch('/api/auth/settings', { credentials: 'same-origin' });
    var settings = await res.json();
    if (settings.research_search_provider) searchSel.value = settings.research_search_provider;
    updateSearchOptions(settings);
    updateSearchLogo();
  } catch (e) { console.warn('Failed to load research search settings', e); }

  async function saveResearchSearch() {
    try {
      await _postSettings({ research_search_provider: searchSel.value });
      msg.textContent = 'Saved'; msg.style.color = 'var(--fg)';
      setTimeout(function() { msg.textContent = ''; }, 2000);
    } catch (e) { msg.textContent = _notSaved(e); msg.style.color = 'var(--red)'; }
  }

  searchSel.addEventListener('change', function() { updateSearchLogo(); saveResearchSearch(); });
}

/* ── Holding agent email for approval (H18 / B42) ──
   `agent_email_confirm` had no control in `static/` at all, and
   `manage_settings` could set it — so the only party able to remove the gate
   was the one the gate exists to gate. `B42` takes that away from the agent,
   which only works as a trade if the person can reach the switch. */
async function initEmailConfirm() {
  var input = el('set-emailConfirm');
  var msg = el('set-emailConfirmMsg');
  if (!input || !msg) return;

  function describe(on) {
    return on
      ? 'On — agent email waits above the message box until you approve it.'
      : 'Off — the agent sends email directly, without showing you first.';
  }

  try {
    var res = await fetch('/api/auth/settings', { credentials: 'same-origin' });
    var settings = await res.json();
    // `!== undefined` rather than truthiness: `false` is a real value here and
    // reading it as "missing, use the default" would show the gate as on while
    // mail went out unapproved — the worst direction for this particular
    // control to be wrong in.
    input.checked = settings.agent_email_confirm !== undefined
      ? !!settings.agent_email_confirm : true;
  } catch (e) { /* saving reports its own errors */ }

  input.addEventListener('change', async function() {
    try {
      await _postSettings({ agent_email_confirm: !!input.checked });
      msg.textContent = describe(input.checked);
      msg.style.color = 'var(--fg)';
    } catch (e) {
      // Put the switch back: a control that looks changed and did not save is
      // worse here than one that visibly refused.
      input.checked = !input.checked;
      msg.textContent = _notSaved(e) + ' Left unchanged.';
      msg.style.color = 'var(--red)';
    }
  });

  msg.textContent = describe(input.checked);
}

/* ── Forge (`B1229`) ──
   The owner, 2026-10-07: "hugging face should be toggleable inside the admin
   settings, along with how the LLM is served etc." One switch,
   `forge_model_hubs` (`src/model_hubs.py`), shipped off; and doors to where
   every serving setting already lives, so none of them has a second copy.
   The switch is read again each time the panel is shown — the agent's
   `manage_settings` can change it — and a save tells an open Forge, whose
   line saying the hubs are off follows it (`cookbook.js` `_syncHubsLine`). */
async function _readForgeModelHubs() {
  const input = el('set-forgeModelHubs');
  if (!input) return null;
  try {
    const res = await fetch('/api/auth/settings', { credentials: 'same-origin' });
    if (!res.ok) return null;
    const settings = await res.json();
    // `=== true`: the server reads only a stored `true` as on.
    input.checked = settings.forge_model_hubs === true;
    return input.checked;
  } catch (_) { return null; }
}

function _openForgeDoor(where, focusId) {
  const [kind, tab] = String(where || '').split(':');
  if (kind === 'settings') {
    const button = modalEl && modalEl.querySelector(`[data-settings-tab="${tab}"]`);
    if (button) button.click();
    // `B1258`: a door to one control lands on it (the System panel draws its
    // switches after a fetch, so it is asked for until it is there).
    if (focusId) {
      let tries = 0;
      const land = () => {
        const target = document.getElementById(focusId);
        if (target) {
          try { target.scrollIntoView({ block: 'center' }); } catch (_) {}
          target.focus();
        } else if (++tries < 20) {
          setTimeout(land, 100);
        }
      };
      land();
    }
    return;
  }
  if (kind === 'forge') {
    const forge = window.cookbookModule;
    if (!forge || typeof forge.open !== 'function') return;
    if (typeof forge.isVisible === 'function' && forge.isVisible()) {
      // Already open under Settings (its door to here says `← Forge`): show
      // the tab and step back to it.
      forge.open({ tab });
      close();
      return;
    }
    backStack.noteOpener('cookbook-modal', 'settings-modal', 'forge');
    forge.open({ tab });
    return;
  }
  if (kind === 'tasks') {
    backStack.noteOpener('tasks-modal', 'settings-modal', 'forge');
    const door = document.getElementById('tool-tasks-btn');
    if (door) door.click();
  }
}

async function initForgeSettings() {
  const input = el('set-forgeModelHubs');
  const msg = el('set-forgeModelHubsMsg');
  if (!input || !msg) return;
  if (input.dataset.bound !== '1') {
    input.dataset.bound = '1';
    input.addEventListener('change', async () => {
      const on = !!input.checked;
      try {
        await _postSettings({ forge_model_hubs: on });
        msg.textContent = 'Saved.';
        msg.style.color = '';
        try {
          document.dispatchEvent(new CustomEvent('pantheon:forge-hubs-changed', { detail: { on } }));
        } catch (_) {}
      } catch (e) {
        // A switch that looks changed and did not save is the wrong way round
        // for a `Law 16` gate in either direction.
        input.checked = !on;
        msg.textContent = _notSaved(e) + ' Left unchanged.';
        msg.style.color = 'var(--red)';
      }
    });
    const panel = modalEl && modalEl.querySelector('[data-settings-panel="forge"]');
    (panel ? panel.querySelectorAll('[data-forge-door]') : []).forEach((button) => {
      button.addEventListener('click', () => _openForgeDoor(button.dataset.forgeDoor, button.dataset.forgeFocus));
    });
    // `B1258` (1). The Hugging Face token's one editor, at its home.
    _forgeHfToken = mountHfToken(el('set-forgeHfToken'), { inputId: 'set-forgeHfTokenInput' });
    // `B1258` (1), the Servers card: the servers' one editor, at its home.
    _forgeServers = mountServers(el('set-forgeServers'), { idPrefix: 'set-forge' });
  } else {
    if (_forgeHfToken) _forgeHfToken.refresh();
    if (_forgeServers) _forgeServers.then((ed) => ed && ed.refresh && ed.refresh());
  }
  await Promise.all([_readForgeModelHubs(), _readForgeModelDownload()]);
}

let _forgeHfToken = null;
let _forgeServers = null;   // a promise of the servers' editor (`B1258`)

/* `B1258` (3). `allow_model_download` read beside the Forge's switch: the two
   Hugging Face switches, said together. Its control is the System panel's
   tri-state (`B95`); this is the same answer `_envflagSourceLine` gives there. */
async function _readForgeModelDownload() {
  const out = el('set-forgeModelDownload');
  if (!out) return;
  try {
    const res = await fetch('/api/auth/settings/flag-sources', { credentials: 'same-origin' });
    if (!res.ok) throw new Error(String(res.status));
    const info = ((await res.json()).flags || {}).allow_model_download;
    out.textContent = info ? _envflagSourceLine(info) : 'not reported.';
  } catch (_) {
    out.textContent = 'could not be read.';
  }
}

/* ── How often the inbox is checked (`B1152`, f-mail) ──
   `email_inbox_check_minutes` (`B1137`: the background check that runs "when
   mail arrives" with nobody looking) had no field; an operator who wanted it
   off or faster had to know the key. The server clamps it (0 – 1440,
   `int_setting_ranges`) and the field reads back what was kept rather than
   holding a second copy of the range. */
async function initInboxCheckInterval() {
  var input = el('set-emailInboxCheck');
  var msg = el('set-emailInboxCheckMsg');
  if (!input || !msg) return;
  var kept = null;

  function describe(n) {
    if (n > 0) return 'Every ' + (n === 1 ? 'minute' : n + ' minutes') + '.';
    return 'Off. A workflow that starts when mail arrives runs only when the Email window lists the inbox.';
  }
  function show(n) {
    kept = n;
    input.value = String(n);
    msg.textContent = describe(n);
    msg.style.color = '';
  }
  async function read() {
    var res = await fetch('/api/auth/settings', { credentials: 'same-origin' });
    var settings = await res.json();
    var n = Number(settings.email_inbox_check_minutes);
    return Number.isFinite(n) ? n : null;
  }

  try {
    var n = await read();
    if (n !== null) show(n);
  } catch (e) { /* saving reports its own errors */ }

  input.addEventListener('change', async function() {
    var asked = Number(input.value);
    if (input.value.trim() === '' || !Number.isInteger(asked)) {
      if (kept !== null) input.value = String(kept);
      msg.textContent = 'A whole number of minutes; 0 turns it off.';
      msg.style.color = 'var(--red)';
      return;
    }
    try {
      var res = await _postSettings({ email_inbox_check_minutes: asked });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      var stored = await read();
      if (stored === null) throw new Error('not read back');
      show(stored);
      if (stored !== asked) msg.textContent += ' (' + asked + ' is outside the range, so it was kept at ' + stored + '.)';
    } catch (e) {
      if (kept !== null) input.value = String(kept);
      msg.textContent = _notSaved(e) + ' Left unchanged.';
      msg.style.color = 'var(--red)';
    }
  });
}

/* ── How long records are kept (`B1539`) ──
   `events_retention_days` (`P14-01`) and `auth_events_retention_days` (`B685`)
   had no field: an operator who wanted a year of the access trail had to know
   both keys. Each field's range comes from the server
   (`GET /api/auth/settings/ranges`, `int_setting_ranges`), which also clamps
   a save, so the page holds no second copy of the numbers; it reads back what
   was kept. A blank audit window is *unset* — it follows the other one. */
async function initRetentionWindows() {
  var fields = [
    { key: 'events_retention_days', input: el('set-eventsRetention'), msg: el('set-eventsRetentionMsg') },
    { key: 'auth_events_retention_days', input: el('set-authEventsRetention'), msg: el('set-authEventsRetentionMsg') },
  ].filter(function(f) { return f.input && f.msg; });
  if (!fields.length) return;
  var ranges = {};
  var unsettable = [];
  try {
    var r = await fetch('/api/auth/settings/ranges', { credentials: 'same-origin' });
    if (r.ok) {
      var d = await r.json();
      ranges = (d && d.ranges) || {};
      unsettable = (d && d.unset_by_null) || [];
    }
  } catch (e) { /* the fields still save; the server still clamps */ }

  function rangeText(key) {
    var b = ranges[key];
    return b ? ' Allowed: ' + b[0] + ' to ' + Number(b[1]).toLocaleString() + ' days.' : '';
  }
  function describe(f, n) {
    if (n === null) return 'Follows usage and activity.' + rangeText(f.key);
    if (n === 0) return 'Kept forever.' + rangeText(f.key);
    return 'Kept ' + n + (n === 1 ? ' day.' : ' days.') + rangeText(f.key);
  }
  function show(f, n) {
    f.kept = n;
    f.input.value = n === null ? '' : String(n);
    f.msg.textContent = describe(f, n);
    f.msg.style.color = '';
  }
  function kept(settings, key) {
    var v = settings[key];
    if (v === null || v === undefined || v === '') return null;
    var n = Number(v);
    return Number.isFinite(n) ? n : null;
  }
  async function read() {
    var res = await fetch('/api/auth/settings', { credentials: 'same-origin' });
    return res.json();
  }

  try {
    var settings = await read();
    fields.forEach(function(f) { show(f, kept(settings, f.key)); });
  } catch (e) { /* saving reports its own errors */ }

  fields.forEach(function(f) {
    var b = ranges[f.key];
    if (b) { f.input.min = String(b[0]); f.input.max = String(b[1]); }
    f.input.addEventListener('change', async function() {
      var blank = f.input.value.trim() === '';
      var asked = blank ? null : Number(f.input.value);
      if ((blank && unsettable.indexOf(f.key) < 0) || (!blank && !Number.isInteger(asked))) {
        f.input.value = f.kept === null || f.kept === undefined ? '' : String(f.kept);
        f.msg.textContent = 'A whole number of days; 0 keeps everything.' + rangeText(f.key);
        f.msg.style.color = 'var(--red)';
        return;
      }
      try {
        var body = {};
        body[f.key] = asked;
        await _postSettings(body);
        var stored = kept(await read(), f.key);
        show(f, stored);
        if (asked !== null && stored !== asked) {
          f.msg.textContent += ' (' + asked + ' is outside the range, so it was kept at ' + stored + '.)';
        }
      } catch (e) {
        f.input.value = f.kept === null || f.kept === undefined ? '' : String(f.kept);
        f.msg.textContent = _notSaved(e) + ' Left unchanged.';
        f.msg.style.color = 'var(--red)';
      }
    });
  });
}

/* ── Switches a deploy can also set (B95) ──
   `metrics_enabled`, `searxng_widen_engines` and `allow_model_download` had no
   field, no toggle and no label anywhere in `static/` — measured 2026-09-15 by
   grepping every `.js` and `.html` for all three names, zero hits. The only way
   to write one was `POST /api/auth/settings` from a terminal. `B90` fixed the
   half where an environment variable could beat a stored `false`; this is the
   half where nobody could store one.

   Three states, and the third is not decoration. All three ship `null`, so
   "nothing stored" is distinguishable from "stored no" (`B90`,
   `D-2026-09-15-01`) — and a two-state checkbox that wrote `false` on first
   paint would put a choice nobody made on disk for every operator who opens
   this panel, which is `B90` arriving from the front end. `null` is a value the
   control can select, and selecting it is how you take your answer back. */
const _ENVFLAG_LABELS = {
  allow_model_download: {
    title: 'Download models from the internet',
    // `B1565`: the same switch governs local speech-to-text's Whisper model.
    sub: 'Lets Pantheon fetch a local model from Hugging Face on first use — the embedding model, and Whisper for local speech-to-text. Off ships off — with no local embedding server and no permission, memory stays unavailable rather than reaching out, and local speech-to-text says the model is missing.',
  },
  searxng_widen_engines: {
    title: 'Let a failed search retry with this instance’s default engines',
    sub: 'Pinning engines is a choice about who sees your query. With this on, a failed search may retry without the pin and hand the query to whatever the instance defaults to.',
  },
  metrics_enabled: {
    title: 'Serve /metrics for a Prometheus scrape',
    sub: 'Off ships off. A monitoring endpoint nobody configured is attack surface nobody asked for; the scrape has no destination to permit.',
  },
};

/* Which of the three options is the stored value? `null` is a real, selectable
   answer here and not "missing, use the default" — that is the whole difference
   between this control and a checkbox, and the reason the two-branch
   `stored === true ? 'on' : 'off'` a checkbox would need is wrong: it turns
   *unset* into a stored *no* the moment anybody opens the panel (`B90`). */
function _envflagSelected(stored) {
  if (stored === true) return 'on';
  if (stored === false) return 'off';
  return 'unset';
}

function _envflagStoredValue(choice) {
  if (choice === 'on') return true;
  if (choice === 'off') return false;
  return null;
}

// `COPY-U-44` (P23-03): which layer answers, then what it says — no more.
function _envflagSourceLine(info) {
  const yes = info.effective ? 'on' : 'off';
  if (info.source === 'settings') {
    let line = 'Set here: ' + yes + '.';
    if (info.env_set) {
      line += ' ' + info.env_name + ' says ' + (info.env_says ? 'on' : 'off') + '; this wins.';
    }
    return line;
  }
  if (info.source === 'environment') {
    return 'From the environment: ' + info.env_name + ' says ' + yes + '.';
  }
  return 'Shipped default: ' + yes + '. ' + info.env_name + ' is not set.';
}

async function initEnvBackedFlags() {
  const rows = el('settings-envflags-rows');
  const msg = el('set-envflagsMsg');
  if (!rows || !msg) return;

  async function render() {
    let flags;
    try {
      const res = await fetch('/api/auth/settings/flag-sources', { credentials: 'same-origin' });
      if (!res.ok) throw new Error(String(res.status));
      flags = (await res.json()).flags || {};
    } catch (e) {
      // Non-admins get a 403 here. Say nothing rather than showing an empty
      // card that reads as a bug.
      rows.innerHTML = '';
      return;
    }
    rows.innerHTML = '';
    Object.keys(flags).forEach(function(key) {
      const info = flags[key];
      const meta = _ENVFLAG_LABELS[key] || { title: key, sub: '' };
      const wrap = document.createElement('div');
      wrap.style.margin = '0 0 14px';
      const row = document.createElement('div');
      row.className = 'settings-row';
      const label = document.createElement('label');
      label.className = 'settings-label';
      label.setAttribute('for', 'set-envflag-' + key);
      label.textContent = meta.title;
      const sel = document.createElement('select');
      sel.className = 'settings-select';
      sel.id = 'set-envflag-' + key;
      [['unset', 'Use ' + info.env_name + ' or the default'],
       ['on', 'Yes'],
       ['off', 'No']].forEach(function(pair) {
        const opt = document.createElement('option');
        opt.value = pair[0];
        opt.textContent = pair[1];
        sel.appendChild(opt);
      });
      // `!== undefined` is not enough: `null` IS the stored value that means
      // unset, and `false` is a real answer. Three values, three branches.
      sel.value = _envflagSelected(info.stored);
      row.appendChild(label);
      row.appendChild(sel);
      const sub = document.createElement('div');
      sub.className = 'admin-toggle-sub';
      sub.style.cssText = 'margin:-2px 0 2px;font-size:11px;opacity:0.6;line-height:1.4';
      sub.textContent = meta.sub;
      const src = document.createElement('div');
      src.className = 'admin-toggle-sub';
      src.style.cssText = 'margin:2px 0 0;font-size:11px;opacity:0.85;line-height:1.4';
      src.textContent = _envflagSourceLine(info);
      wrap.appendChild(row);
      wrap.appendChild(sub);
      wrap.appendChild(src);
      rows.appendChild(wrap);

      sel.addEventListener('change', async function() {
        const previous = _envflagSelected(info.stored);
        const value = _envflagStoredValue(sel.value);
        const body = {};
        body[key] = value;
        try {
          const res = await _postSettings(body);
          if (!res || !res.ok) throw new Error(res ? String(res.status) : 'no response');
          msg.textContent = 'Saved.';
          msg.style.color = 'var(--fg)';
          await render();
        } catch (e) {
          // Put it back. A control that looks changed and did not save is
          // worse than one that visibly refused — and this group contains a
          // permission to reach a third party.
          sel.value = previous;
          msg.textContent = _notSaved(e) + ' Left unchanged.';
          msg.style.color = 'var(--red)';
        }
      });
    });
  }

  await render();
}

/* ── Limits (`B2514`, re-opening `P12-07`) ──
   Every key in `LIMIT_RANGES` — upload sizes, the upload pace, the sign-in
   throttles, the character budgets of a message — could be written through
   `POST /api/auth/settings` and from nowhere in this page. The card draws one
   row per key from `GET /api/auth/settings/limit-sources`; the rows and their
   rules live in `settings/limits.js`. The six sign-in throttles are in the
   page's markup rather than drawn, because the agent's refusal to change them
   (`_SELF_RESTRAINT_WHERE` in `src/agent_tools/admin_tools.py`) names these
   controls by id — so they are handed over here by that id. */
async function initInstanceLimits() {
  const host = el('settings-limits-rows');
  if (!host) return;
  const placed = {
    auth_login_rate_limit: el('set-limit-auth_login_rate_limit'),
    auth_login_rate_window_seconds: el('set-limit-auth_login_rate_window_seconds'),
    auth_signup_rate_limit: el('set-limit-auth_signup_rate_limit'),
    auth_signup_rate_window_seconds: el('set-limit-auth_signup_rate_window_seconds'),
    auth_setup_rate_limit: el('set-limit-auth_setup_rate_limit'),
    auth_setup_rate_window_seconds: el('set-limit-auth_setup_rate_window_seconds'),
  };
  await mountInstanceLimits({
    host,
    msg: el('set-limitsMsg'),
    placed,
    async load() {
      const res = await fetch('/api/auth/settings/limit-sources', { credentials: 'same-origin' });
      if (!res.ok) throw new Error(String(res.status));
      return res.json();
    },
    save: (body) => _postSettings(body),
    notSaved: _notSaved,
  });
}

/* ── Nightly skill audit (H16) ──
   Three knobs read by a `while True` loop in `app.py` and absent from
   `DEFAULT_SETTINGS`, which is the allowlist `POST /api/auth/settings`
   iterates — so every save dropped them silently and the only writer was
   hand-editing `data/settings.json`. Declaring them was the fix; this is the
   switch. */
async function initSkillAudit() {
  var onInput = el('set-skillAuditOn');
  var hourInput = el('set-skillAuditHour');
  var batchInput = el('set-skillAuditBatch');
  var msg = el('set-skillAuditMsg');
  if (!onInput || !hourInput || !batchInput || !msg) return;

  function clampInt(raw, lo, hi, dflt) {
    var n = parseInt(raw, 10);
    if (isNaN(n)) return dflt;
    return Math.max(lo, Math.min(n, hi));
  }

  function describe(on, hour, batch) {
    if (!on) return 'Off — skills are only checked when you ask.';
    var h = String(hour).padStart(2, '0');
    return batch + ' skill' + (batch === 1 ? '' : 's') + ' a night, from ' + h + ':00.';
  }

  try {
    var res = await fetch('/api/auth/settings', { credentials: 'same-origin' });
    var settings = await res.json();
    // These keys are always present now, so `!==  undefined` rather than
    // truthiness: `skill_audit_nightly: false` is a real value and reading it
    // as "missing, use the default" would turn the audit back on.
    onInput.checked = settings.skill_audit_nightly !== undefined
      ? !!settings.skill_audit_nightly : true;
    if (settings.skill_audit_hour !== undefined) hourInput.value = settings.skill_audit_hour;
    if (settings.skill_audit_batch !== undefined) batchInput.value = settings.skill_audit_batch;
  } catch (e) { /* the controls still work; saving reports its own errors */ }

  async function save() {
    // Clamped to the same range the server clamps to, and written back into
    // the field, so the number on screen is the number that will run.
    var hour = clampInt(hourInput.value, 0, 23, 2);
    var batch = clampInt(batchInput.value, 1, 100, 8);
    hourInput.value = hour;
    batchInput.value = batch;
    try {
      await _postSettings({
        skill_audit_nightly: !!onInput.checked,
        skill_audit_hour: hour,
        skill_audit_batch: batch,
      });
      msg.textContent = describe(onInput.checked, hour, batch);
      msg.style.color = 'var(--fg)';
    } catch (e) {
      msg.textContent = _notSaved(e);
      msg.style.color = 'var(--red)';
    }
  }

  onInput.addEventListener('change', save);
  hourInput.addEventListener('change', save);
  batchInput.addEventListener('change', save);
  msg.textContent = describe(onInput.checked,
                             clampInt(hourInput.value, 0, 23, 2),
                             clampInt(batchInput.value, 1, 100, 8));
}

/* ── Agent Settings (AI tab) ── */
async function initAgentSettings() {
  var toolsInput = el('set-agentMaxTools');
  var roundsInput = el('set-agentMaxRounds');
  var verInput = el('set-agentVerifier');   // H16
  var ceilInput = el('set-localMaxTokens'); // P3-21
  var msg = el('set-agentMsg');
  if (!toolsInput) return;

  try {
    var res = await fetch('/api/auth/settings', { credentials: 'same-origin' });
    var settings = await res.json();
    if (settings.agent_max_tool_calls) toolsInput.value = settings.agent_max_tool_calls;
    if (roundsInput && settings.agent_max_rounds) roundsInput.value = settings.agent_max_rounds;
    // H16. `!!` on a value the server now always sends, rather than a
    // truthiness test on a key that used to be absent from every response.
    if (verInput) verInput.checked = !!settings.agent_verifier_subagent;
    // P3-21. Blank means "not configured" and the loop uses its own default;
    // writing 1000000 into the box on load would turn a default into a typed
    // value the first time anything else on this card saves, which is the
    // materialised-default trap `setting_is_explicit` exists for. The
    // placeholder carries the default instead.
    if (ceilInput && settings.local_inference_max_tokens !== undefined &&
        settings.local_inference_max_tokens !== 1000000) {
      ceilInput.value = settings.local_inference_max_tokens;
    }
  } catch (e) {}

  // Clamp + coerce a raw input to an int in [lo, hi]; falls back to `dflt`
  // when blank/non-numeric. Mirrors the server-side validation.
  function clampInt(raw, lo, hi, dflt) {
    var n = parseInt(raw, 10);
    if (isNaN(n)) return dflt;
    return Math.max(lo, Math.min(n, hi));
  }

  async function save() {
    var tools = clampInt(toolsInput.value, 0, 1000, 0);
    var rounds = roundsInput ? clampInt(roundsInput.value, 1, 200, 20) : null;
    toolsInput.value = tools;                       // reflect the clamped value
    if (roundsInput) roundsInput.value = rounds;
    var payload = { agent_max_tool_calls: tools };
    if (rounds != null) payload.agent_max_rounds = rounds;
    if (verInput) payload.agent_verifier_subagent = !!verInput.checked;   // H16
    // P3-21. A blank box is not a zero: zero is the documented "no lift" value
    // and blank means "leave the machine ceiling at its default", so only a
    // number is ever sent.
    var ceiling = null;
    if (ceilInput && String(ceilInput.value).trim() !== '') {
      ceiling = clampInt(ceilInput.value, 0, 10000000, 1000000);
      ceilInput.value = ceiling;                    // reflect the clamped value
      payload.local_inference_max_tokens = ceiling;
    }
    try {
      await _postSettings(payload);
      // `P7-10`. The composer says these two limits beside the mode toggle;
      // tell it they moved rather than leave it on the old numbers until the
      // next model or chat change.
      try { document.dispatchEvent(new CustomEvent('pantheon:agent-limits-changed')); } catch (_) {}
      // `B1241` (round 2): "Saved", as the other cards say it. The line
      // read the fields back ("Unlimited tool calls · 20 steps/message")
      // under the fields that already say it.
      msg.textContent = 'Saved';
      msg.style.color = 'var(--fg)';
      setTimeout(() => { if (msg.textContent === 'Saved') msg.textContent = ''; }, 2000);
    } catch (e) { msg.textContent = _notSaved(e); msg.style.color = 'var(--red)'; }
  }

  toolsInput.addEventListener('change', save);
  if (roundsInput) roundsInput.addEventListener('change', save);
  if (verInput) verInput.addEventListener('change', save);   // H16
  if (ceilInput) ceilInput.addEventListener('change', save);  // P3-21
  // `B1241` (round 2): nothing on load — the card's own fields say the
  // limits; the line beneath them said "Unlimited tool calls · 20
  // steps/message" a second time (measured on `a936b5c`).
  msg.textContent = '';
}

/* ═══════════════════════════════════════════
   APPEARANCE TAB
   ═══════════════════════════════════════════ */
function initAppearance() {
  syncAppearanceCheckboxes();
  syncPrivacyCheckboxes();

  modalEl.querySelectorAll('[data-ui-key]').forEach(function(chk) {
    chk.addEventListener('change', async function() {
      var key = chk.dataset.uiKey;

      if (window.UI_VIS_ADMIN_ONLY && window.UI_VIS_ADMIN_ONLY.has(key) && !chk.checked && !window._isAdmin) {
        chk.checked = true;
        if (uiModule && uiModule.showToast) {
          uiModule.showToast('Only admins can hide Settings.');
        }
        return;
      }

      // Hiding the Settings cog removes the only visible way to re-open this
      // panel. Warn the user and remind them about the `/settings` slash
      // command so they don't lock themselves out.
      if (key === 'sidebar-settings-btn' && !chk.checked) {
        var ok = true;
        try {
          ok = await (uiModule && uiModule.styledConfirm
            ? uiModule.styledConfirm(
                'Hide the Settings cog? Type /settings to get it back.',
                { confirmText: 'Hide', cancelText: 'Cancel' }
              )
            : Promise.resolve(window.confirm('Hide the Settings cog? Type /settings to get it back.')));
        } catch (_) { ok = false; }
        if (!ok) {
          chk.checked = true;
          return;
        }
        if (uiModule && uiModule.showToast) {
          uiModule.showToast('Hidden. /settings brings it back.', 5000);
        }
      }

      var s = window.loadUIVis();
      s[key] = chk.checked;
      window.saveUIVis(s);
      window.applyUIVis(s);
    });
  });

  // The Appearance panel also carries `#set-replay-tours` ("Show again"), and
  // it is wired in `tourAutoplay.js` rather than here on purpose: that module
  // owns the `first-run-tours` preference and the per-tour seen markers, and
  // importing it from this file would close a cycle — settings.js →
  // tourAutoplay.js → slashCommands.js → settings.js. `P3-11` is this
  // project's record of what module-identity trouble costs.

  modalEl.querySelectorAll('[data-privacy-key]').forEach(function(chk) {
    chk.addEventListener('change', function() {
      if (chk.dataset.privacyKey !== 'sensitive-blur') return;
      localStorage.setItem('pantheon-sensitive-blur', chk.checked ? 'on' : 'off');
      window.dispatchEvent(new CustomEvent('pantheon-sensitive-blur-change', {
        detail: { enabled: chk.checked }
      }));
    });
  });

  // `SET-U-5` (P23-03): the door to where colours, font and text size are.
  // The Theme row's own press, so a Theme hidden in this browser says so
  // (`ui_visibility.js`'s door guard) rather than opening.
  var themeDoor = modalEl.querySelector('#set-open-theme');
  if (themeDoor) {
    themeDoor.addEventListener('click', function() {
      var btn = document.getElementById('tool-theme-btn');
      if (btn) btn.click();
    });
  }

  // Per-section reset buttons (arrow-circle-back icon in each card's h2).
  // Removes only the keys belonging to this section from the persisted
  // visibility map so other sections keep their user settings.
  modalEl.querySelectorAll('[data-vis-reset]').forEach(function(btn) {
    btn.addEventListener('click', function() {
      var card = btn.closest('.admin-card');
      if (!card) return;
      var keys = Array.from(card.querySelectorAll('[data-ui-key]'))
        .map(function(c) { return c.dataset.uiKey; })
        .filter(Boolean);
      if (!keys.length) return;
      var s = window.loadUIVis ? window.loadUIVis() : {};
      keys.forEach(function(k) { delete s[k]; });
      if (window.saveUIVis) window.saveUIVis(s);
      syncAppearanceCheckboxes();
      syncPrivacyCheckboxes();
      if (window.applyUIVis) window.applyUIVis(s);
    });
  });
}

function syncAppearanceCheckboxes() {
  var s = window.loadUIVis ? window.loadUIVis() : {};
  var defaultOff = window.UI_VIS_DEFAULT_OFF || new Set();
  modalEl.querySelectorAll('[data-ui-key]').forEach(function(chk) {
    var key = chk.dataset.uiKey;
    chk.checked = key in s ? s[key] !== false : !defaultOff.has(key);
    _syncToolSwitchWhy(chk, key);
    _syncToolSwitchKeeps(chk, key);
  });
}

/* `B1194`. A row whose switch leaves something standing says so, in the words
   the admin's rows use (`hidesLine`, the one table): *Library* hides documents,
   and archived chats are under Chats → manage. */
function _syncToolSwitchKeeps(chk, key) {
  var tool = _UI_KEY_TOOL[key];
  if (!tool || !TOOL_VISIBILITY[tool].keeps) return;
  var row = chk.closest ? chk.closest('.vis-row') : null;
  var label = row ? row.querySelector('.vis-label') : null;
  if (!label || label.querySelector('.vis-keeps')) return;
  var hint = document.createElement('span');
  hint.className = 'vis-hint vis-keeps';
  hint.textContent = hidesLine({ ui: key });
  label.appendChild(hint);
}

/* `P23-03`. A row in *Show in this browser* whose tool an admin switched off —
   for everyone, for this person, or because it is for admins — cannot bring it
   back (an admin's off outranks a browser's on). The switch says so instead of
   flipping and changing nothing: it is disabled, and the row carries the
   server's sentence. */
var _UI_KEY_TOOL = Object.fromEntries(Object.entries(TOOL_VISIBILITY)
  .filter(function(e) { return !!e[1].ui; })
  .map(function(e) { return [e[1].ui, e[0]]; }));

// A switch an admin flips applies on their own page at once (`SET-M-12`); the
// rows above follow it while Settings is open.
//
// `B1595`. So does who is looking. `syncAdminVisibility` ran once, when Settings
// opened, and a Settings opened before the person's status had answered — a
// loaded server takes seconds over `/api/auth/status` — drew an admin's and an
// operator's panels as a member's and kept them hidden until it was opened
// again: the Forge tab never appeared to the admin who had opened it. The
// status arrives through the applier, so the panels follow it here.
onToolVisibilityApplied(function() { if (modalEl) { syncAppearanceCheckboxes(); syncAdminVisibility(); } });

function _syncToolSwitchWhy(chk, key) {
  var tool = _UI_KEY_TOOL[key];
  if (!tool) return;
  var off = toolOff(tool);
  var locked = off === 'everyone' || off === 'admin' || off === 'person';
  chk.disabled = locked;
  // The switch is a drawn track beside the hidden checkbox; it says it is
  // not this browser's to flip by fading, as a disabled control does.
  var track = chk.nextElementSibling;
  if (track && track.style) track.style.opacity = locked ? '0.4' : '';
  var row = chk.closest ? chk.closest('.vis-row') : null;
  if (!row) return;
  var why = row.querySelector('.vis-why');
  if (!locked) { if (why) why.remove(); row.removeAttribute('title'); return; }
  var said = toolRefusal(tool);
  if (!why) {
    why = document.createElement('span');
    why.className = 'vis-hint vis-why';
    var label = row.querySelector('.vis-label');
    // Beside the name, before the line under it (`B1194`'s `.vis-keeps`).
    var keeps = row.querySelector('.vis-keeps');
    if (label && keeps) label.insertBefore(why, keeps);
    else if (label) label.appendChild(why);
  }
  why.textContent = off === 'everyone' ? 'Off for everyone'
    : off === 'admin' ? 'Admins only' : 'Off for your account';
  row.setAttribute('title', said);
}

function syncPrivacyCheckboxes() {
  modalEl.querySelectorAll('[data-privacy-key="sensitive-blur"]').forEach(function(chk) {
    chk.checked = localStorage.getItem('pantheon-sensitive-blur') === 'on';
  });
}

/* ═══════════════════════════════════════════
   SHORTCUTS TAB
   ═══════════════════════════════════════════ */

// `H19`. Was a second copy of the keybind table, and it disagreed with the
// one that runs: this file said `toggle_sidebar: 'ctrl+b'`, the dispatcher
// says `ctrl+alt+b`, and the panel showed the wrong key to anyone who looked.
// Imported now. The panel keeps its own ICONS and CATEGORIES, which are
// presentation and belong here; the combos and labels are behaviour and do not.
const SHORTCUT_DEFAULTS = KEYBIND_DEFAULTS;

const SHORTCUT_ICONS = {
  search:         '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><circle cx="10" cy="10" r="7"/><path d="M21 21l-4.35-4.35"/></svg>',
  toggle_sidebar: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><line x1="3" y1="6" x2="21" y2="6"/><line x1="3" y1="12" x2="21" y2="12"/><line x1="3" y1="18" x2="21" y2="18"/></svg>',
  toggle_workspace: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><line x1="14" y1="4" x2="14" y2="20"/></svg>',
  new_session:    '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>',
  fav_session:    '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M19 21l-7-5-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z"/></svg>',
  delete_session: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg>',
  cancel:         '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>',
  tts:            '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/></svg>',
  incognito:      '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><line x1="8" y1="16" x2="16" y2="8"/><line x1="8" y1="8" x2="16" y2="16"/></svg>',
  settings:       '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>',
  // `B948`. The Plan button's own clipboard-and-tick, at the panel's 14px.
  plan_mode:      '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 5H7a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2h-2"/><rect x="9" y="3" width="6" height="4" rx="1"/><path d="m9 13 1.5 1.5L14 11"/></svg>',
  focus_input:    '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>',
  open_calendar:  '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>',
  open_compare:   '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="7" height="16" rx="1.5"/><rect x="14" y="4" width="7" height="16" rx="1.5"/><path d="M10 8h4"/><path d="M10 16h4"/></svg>',
  open_cookbook:  '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></svg>',
  open_research:  '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="8"/><path d="M21 21l-4.35-4.35"/><line x1="11" y1="8" x2="11" y2="14"/><line x1="8" y1="11" x2="14" y2="11"/></svg>',
  open_gallery:   '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="M21 15l-5-5L5 21"/></svg>',
  open_library:   '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>',
  open_memory:    '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2a7 7 0 0 1 7 7c0 2.4-1.2 4.5-3 5.7V17a2 2 0 0 1-2 2h-4a2 2 0 0 1-2-2v-2.3C6.2 13.5 5 11.4 5 9a7 7 0 0 1 7-7z"/><line x1="10" y1="22" x2="14" y2="22"/></svg>',
  open_notes:     '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 3h10l4 4v14H5z"/><path d="M15 3v5h5"/><path d="M8 17.5 15.5 10l2.5 2.5L10.5 20H8z"/></svg>',
  open_tasks:     '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/><path d="M9 16l2 2 4-4"/></svg>',
  open_theme:     '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M12 2a10 10 0 0 0 0 20 5 5 0 0 0 5-5 3 3 0 0 0-3-3h-2a3 3 0 0 1-3-3 5 5 0 0 1 5-5"/></svg>',
};

const SHORTCUT_LABELS = KEYBIND_LABELS;   // `H19` — one table, not three

const SHORTCUT_CATEGORIES = [
  { name: 'Navigation', keys: ['search', 'toggle_sidebar', 'toggle_workspace', 'focus_input', 'settings'] },
  { name: 'Chats', keys: ['new_session', 'fav_session', 'delete_session'] },
  { name: 'Tools', keys: ['plan_mode', 'incognito', 'tts', 'cancel'] },
  { name: 'Open Tools', keys: ['open_calendar', 'open_compare', 'open_cookbook', 'open_research', 'open_gallery', 'open_library', 'open_memory', 'open_notes', 'open_tasks', 'open_theme'] },
  // `H20`. Rebindable like the rest, and it genuinely works: the editor reads
  // `_pantheonKeybinds.doc_find` rather than hardcoding Ctrl+F, so a combo set
  // here takes effect. A `readOnly: true` flag was here first and was removed —
  // the renderer does not implement one, so it would have been a lie in the
  // data that nothing enforced.
  //
  // What is NOT true of this entry is that the global dispatcher binds it. It
  // does not, deliberately: Ctrl+F outside a document belongs to the browser,
  // and the find bar only opens when the editor pane has focus.
  { name: 'Documents', keys: ['doc_find'] },
];

function _formatKeyCaps(combo) {
  return combo.split('+').map(p => {
    let label;
    if (p === 'ctrl') label = 'Ctrl';
    else if (p === 'alt') label = 'Alt';
    else if (p === 'shift') label = 'Shift';
    else if (p === 'meta') label = 'Cmd';
    else if (p === 'escape') label = 'Esc';
    else if (p === ',') label = ',';
    else if (p === '/') label = '/';
    else if (p === 'space') label = 'Space';
    else label = p.charAt(0).toUpperCase() + p.slice(1);
    // `B951`. A stored combo is the person's own, but it reaches the markup
    // through the same template shape as the integration list, so it is
    // escaped the same way.
    return `<kbd>${esc(label)}</kbd>`;
  }).join('');
}

function _comboFromEvent(e) {
  // Drop a stray AltGr keystroke (e.g. AltGr+E to type €) so it isn't recorded
  // as a bogus ctrl+alt+<char> binding — onKey ignores empty combos. See
  // platform.js for the macOS carve-out and Windows trade-off.
  if (isAltGrEvent(e)) return '';
  const parts = [];
  if (e.ctrlKey || e.metaKey) parts.push('ctrl');
  if (e.altKey) parts.push('alt');
  if (e.shiftKey) parts.push('shift');
  const key = e.key.toLowerCase();
  if (!['control', 'alt', 'shift', 'meta'].includes(key)) {
    parts.push(key === ' ' ? 'space' : key);
  }
  return parts.join('+');
}

async function initShortcuts() {
  const listEl = el('shortcuts-list');
  const resetBtn = el('shortcuts-reset-btn');
  if (!listEl) return;

  // `B1196`, `D-2026-10-25-04` §2. Keybinds were instance settings only, so a
  // non-admin's rebind was refused "Admin only." and nobody but an admin could
  // set a key. An admin's change is still the instance's — the platform's
  // default; anyone else's is their own (`/api/prefs/keybinds`) and wins for
  // them. "Default" in this panel is what a change goes back to: the built-in
  // table for an admin, the admin's defaults for everyone else.
  const personal = !viewerIsAdmin();
  let layers = { instance: {}, mine: {} };
  try { layers = await keybindLayers(); } catch (e) {}
  const fallback = personal
    ? mergeKeybinds(SHORTCUT_DEFAULTS, { instance: layers.instance })
    : { ...SHORTCUT_DEFAULTS };
  let keybinds = mergeKeybinds(SHORTCUT_DEFAULTS, personal ? layers : { instance: layers.instance });
  const scope = el('shortcuts-scope');
  if (scope) {
    scope.textContent = personal
      ? 'These are yours. An administrator sets the defaults; Reset puts yours back to them.'
      : 'You are an administrator: these are everyone\'s defaults. A person can change their own.';
  }

  function _findConflicts() {
    const comboMap = {};
    for (const [action, combo] of Object.entries(keybinds)) {
      if (!comboMap[combo]) comboMap[combo] = [];
      comboMap[combo].push(action);
    }
    const conflicts = new Set();
    for (const actions of Object.values(comboMap)) {
      if (actions.length > 1) actions.forEach(a => conflicts.add(a));
    }
    return conflicts;
  }

  function render() {
    listEl.innerHTML = '';
    const conflicts = _findConflicts();

    for (const cat of SHORTCUT_CATEGORIES) {
      const catHeader = document.createElement('div');
      catHeader.className = 'shortcut-category';
      catHeader.textContent = cat.name;
      listEl.appendChild(catHeader);

      for (const action of cat.keys) {
        if (!(action in keybinds)) continue;
        const combo = keybinds[action];
        // Unbound shortcuts (empty combo) still render so the user can
        // assign one \u2014 they show a "Set" affordance instead of keycaps.
        const label = SHORTCUT_LABELS[action] || action;
        const icon = SHORTCUT_ICONS[action] || '';
        const isCustom = combo !== (fallback[action] || '');
        const hasConflict = combo && conflicts.has(action);
        const row = document.createElement('div');
        row.className = 'shortcut-row' + (hasConflict ? ' shortcut-conflict' : '');
        row.dataset.action = action;
        const keyContent = combo ? _formatKeyCaps(combo) : '<span class="shortcut-unset">Set</span>';
        row.innerHTML = `
          <span class="shortcut-label"><span class="shortcut-icon">${icon}</span>${esc(label)}${hasConflict ? '<span class="shortcut-warn" title="Duplicate shortcut">!</span>' : ''}</span>
          <div class="shortcut-controls">
            <span class="shortcut-hint" hidden></span>
            <button class="shortcut-key${combo ? '' : ' shortcut-key-unset'}" data-action="${action}" title="Click to rebind">${keyContent}</button>
            <button class="shortcut-action-btn ${isCustom ? 'is-reset' : ''}" data-action="${action}" title="${isCustom ? 'Reset to default' : 'Confirm'}" style="${isCustom ? '' : 'visibility:hidden'}">
              ${isCustom
                ? '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="1 4 1 10 7 10"/><path d="M3.51 15a9 9 0 1 0 2.13-9.36L1 10"/></svg>'
                : '\u2713'}
            </button>
          </div>
        `;
        listEl.appendChild(row);
      }
    }

    listEl.querySelectorAll('.shortcut-key').forEach(btn => {
      btn.addEventListener('click', () => startRebind(btn));
    });

    listEl.querySelectorAll('.shortcut-action-btn.is-reset').forEach(btn => {
      btn.addEventListener('click', () => {
        const action = btn.dataset.action;
        keybinds[action] = fallback[action];
        saveKeybinds();
        render();
      });
    });
  }

  function startRebind(btn) {
    const action = btn.dataset.action;
    const row = btn.closest('.shortcut-row');
    const actionBtn = row.querySelector('.shortcut-action-btn');
    const hintEl = row.querySelector('.shortcut-hint');

    // Remove any other active rebind
    listEl.querySelectorAll('.shortcut-key.listening').forEach(b => {
      b.classList.remove('listening');
      b.innerHTML = _formatKeyCaps(keybinds[b.dataset.action]);
      const otherRow = b.closest('.shortcut-row');
      const otherAction = otherRow.querySelector('.shortcut-action-btn');
      if (otherAction && !otherAction.classList.contains('is-reset')) otherAction.style.visibility = 'hidden';
    });

    btn.classList.add('listening');
    btn.textContent = 'Press keys...';
    // Show confirm button
    actionBtn.textContent = '\u2713';
    actionBtn.classList.remove('is-reset');
    actionBtn.style.visibility = 'visible';
    actionBtn.title = 'Confirm';
    // Hint: tell the user how to commit / cancel the rebind.
    if (hintEl) {
      hintEl.hidden = false;
      hintEl.textContent = 'press a key';
    }

    let pendingCombo = null;

    // Wire confirm button
    const confirmHandler = () => {
      if (pendingCombo) {
        keybinds[action] = pendingCombo;
        saveKeybinds();
      }
      cleanup();
      render();
    };
    actionBtn.addEventListener('click', confirmHandler, { once: true });

    function onKey(e) {
      e.preventDefault();
      e.stopPropagation();

      if (e.key === 'Escape') {
        cleanup();
        btn.innerHTML = _formatKeyCaps(keybinds[action]);
        const isCustom = keybinds[action] !== fallback[action];
        if (isCustom) {
          actionBtn.innerHTML = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="1 4 1 10 7 10"/><path d="M3.51 15a9 9 0 1 0 2.13-9.36L1 10"/></svg>';
          actionBtn.classList.add('is-reset');
          actionBtn.title = 'Reset to default';
        } else {
          actionBtn.style.visibility = 'hidden';
        }
        return;
      }

      // Enter commits the previewed combo (same as clicking \u2713). Only acts
      // as commit once a combo has been captured \u2014 otherwise it would just
      // try to bind Enter itself.
      if (e.key === 'Enter' && pendingCombo) {
        confirmHandler();
        return;
      }

      const combo = _comboFromEvent(e);
      if (!combo || combo === 'ctrl' || combo === 'alt' || combo === 'shift' || combo === 'ctrl+alt' || combo === 'ctrl+shift' || combo === 'alt+shift' || combo === 'ctrl+alt+shift') return;

      // Preview the combo, wait for confirm
      pendingCombo = combo;
      btn.innerHTML = _formatKeyCaps(combo);
      // Now that a combo is captured, prompt to commit with Enter.
      if (hintEl) hintEl.textContent = '\u21B5 Enter to save';
    }

    function cleanup() {
      btn.classList.remove('listening');
      if (hintEl) { hintEl.hidden = true; hintEl.textContent = ''; }
      document.removeEventListener('keydown', onKey, true);
      actionBtn.removeEventListener('click', confirmHandler);
    }

    document.addEventListener('keydown', onKey, true);
  }

  async function saveKeybinds() {
    try {
      if (personal) {
        // Only what differs from the admin's defaults is the person's own, so
        // a default an admin changes later still reaches them where they did
        // not choose otherwise.
        const own = {};
        for (const [action, combo] of Object.entries(keybinds)) {
          if (combo !== fallback[action]) own[action] = combo;
        }
        const res = await fetch('/api/prefs/keybinds', {
          method: 'PUT', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ value: own }),
        });
        if (!res.ok) {
          const refusal = await readRefusal(res, 'Not saved.');
          const err = new Error(refusal.sentence);
          err.sentence = refusal.sentence;
          throw err;
        }
      } else {
        await _postSettings({ keybinds });
      }
      // Update global keybinds so they take effect immediately
      window._pantheonKeybinds = { ...keybinds };
      if (uiModule && uiModule.showToast) uiModule.showToast(personal ? 'Shortcut saved for you' : 'Shortcut saved');
    } catch (e) {
      uiModule.showError(_notSaved(e));
    }
  }

  if (resetBtn) {
    resetBtn.addEventListener('click', async () => {
      keybinds = { ...fallback };
      render();
      await saveKeybinds();
      if (uiModule && uiModule.showToast) uiModule.showToast('Shortcuts reset to defaults');
    });
  }

  render();
}

/* ═══════════════════════════════════════════
   INIT & REFRESH
   ═══════════════════════════════════════════ */
function initAccount() {
  // Populate user info
  fetch('/api/auth/status', { credentials: 'same-origin' })
    .then(r => r.json())
    .then(d => {
      const nameEl = el('settings-account-username');
      const roleEl = el('settings-account-role');
      const avatarEl = el('settings-account-avatar');
      if (nameEl) nameEl.textContent = d.username || 'Unknown';
      if (roleEl) roleEl.textContent = d.is_admin ? 'Admin' : 'User';
      if (avatarEl) {
        const initial = (d.username || '?')[0].toUpperCase();
        avatarEl.textContent = initial;
      }
      noteProfileStatus(d);   // `B2515`: the picture and chosen name, where set
    }).catch(() => {});
  initProfile();   // `B2515`: the Profile card under it

  // Update password placeholder and policy from server
  fetch('/api/auth/policy', { credentials: 'same-origin' })
    .then(r => r.ok ? r.json() : null)
    .then(policy => {
      if (!policy) return;
      _authPolicy = policy;
      const pwNew = el('settings-pw-new');
      if (pwNew) pwNew.placeholder = `New password (min ${policy.password_min_length})`;
    }).catch(() => {});

  // Change password
  const saveBtn = el('settings-pw-save');
  const msgEl = el('settings-pw-msg');
  if (saveBtn) {
    saveBtn.addEventListener('click', async () => {
      const cur = el('settings-pw-current').value;
      const nw = el('settings-pw-new').value;
      const conf = el('settings-pw-confirm').value;
      msgEl.style.color = '';
      if (!cur || !nw) { msgEl.textContent = 'Fill in all fields'; msgEl.style.color = 'var(--red)'; return; }
      if (nw.length < _authPolicy.password_min_length) { msgEl.textContent = `Min ${_authPolicy.password_min_length} characters`; msgEl.style.color = 'var(--red)'; return; }
      if (nw !== conf) { msgEl.textContent = 'Passwords don\'t match'; msgEl.style.color = 'var(--red)'; return; }
      saveBtn.disabled = true;
      try {
        const res = await fetch('/api/auth/change-password', {
          method: 'POST', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ current_password: cur, new_password: nw })
        });
        if (!res.ok) { const d = await res.json(); throw new Error(d.detail || 'Failed'); }
        msgEl.style.color = 'var(--green)';
        msgEl.textContent = 'Password updated';
        el('settings-pw-current').value = '';
        el('settings-pw-new').value = '';
        el('settings-pw-confirm').value = '';
      } catch (e) {
        msgEl.style.color = 'var(--red)';
        msgEl.textContent = e.message;
      } finally {
        saveBtn.disabled = false;
      }
    });
  }

  // ── Your data (`B2450`): close the account and erase everything ──
  const myDataDel = el('settings-mydata-delete');
  if (myDataDel) {
    myDataDel.addEventListener('click', async () => {
      const msg = el('settings-mydata-msg');
      const pw = el('settings-mydata-password').value;
      msg.style.color = '';
      if (!pw) { msg.textContent = 'Type your password first'; msg.style.color = 'var(--red)'; return; }
      if (!await uiModule.styledConfirm('Close your account and erase every chat, memory, document and file of yours? This can\'t be undone. Download your data first if you want a copy.', { confirmText: 'Close and erase', danger: true })) return;
      myDataDel.disabled = true;
      try {
        const res = await fetch('/api/auth/me/delete', {
          method: 'POST', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ password: pw })
        });
        if (!res.ok) { const d = await res.json().catch(() => ({})); throw new Error(d.detail || 'Failed'); }
        window.location.href = '/login';
      } catch (e) {
        msg.style.color = 'var(--red)';
        msg.textContent = e.message;
        myDataDel.disabled = false;
      }
    });
  }

  // ── Two-Factor Authentication ──
  const tfaContent = el('settings-2fa-content');
  if (tfaContent) {
    async function render2FA() {
      try {
        const res = await fetch('/api/auth/2fa/status', { credentials: 'same-origin' });
        const data = await res.json();
        if (data.enabled) {
          // 2FA is ON — show disable option
          tfaContent.innerHTML = `
            <div style="display:flex;align-items:center;gap:8px;margin-bottom:10px;">
              <span style="color:var(--color-save-green, #4caf50);font-size:12px;font-weight:600;">&#x2713; Enabled</span>
              <span style="font-size:11px;opacity:0.5;">Authenticator app required on login</span>
            </div>
            <input id="tfa-disable-pw" type="password" placeholder="Enter password to disable" autocomplete="current-password" style="padding:6px 8px;background:var(--bg);border:1px solid var(--border);border-radius:4px;color:var(--fg);font-family:inherit;font-size:12px;width:100%;box-sizing:border-box;margin-bottom:6px;">
            <div class="settings-row" style="justify-content:flex-end;">
              <span id="tfa-msg" style="font-size:11px;margin-right:auto;"></span>
              <button class="admin-btn-add" id="tfa-disable-btn" style="opacity:0.7;">Disable 2FA</button>
            </div>`;
          el('tfa-disable-btn').addEventListener('click', async () => {
            const pw = el('tfa-disable-pw').value;
            const msg = el('tfa-msg');
            if (!pw) { msg.textContent = 'Enter your password'; msg.style.color = 'var(--red)'; return; }
            try {
              const r = await fetch('/api/auth/2fa/disable', {
                method: 'POST', credentials: 'same-origin',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ password: pw })
              });
              if (!r.ok) { const d = await r.json(); throw new Error(d.detail || 'Failed'); }
              render2FA();
            } catch (e) { msg.textContent = e.message; msg.style.color = 'var(--red)'; }
          });
        } else {
          // 2FA is OFF — show setup button
          tfaContent.innerHTML = `
            <div style="font-size:12px;opacity:0.6;margin-bottom:8px;">Add an extra layer of security with an authenticator app (Aegis, Google Authenticator, etc.)</div>
            <div class="settings-row" style="justify-content:flex-end;">
              <span id="tfa-msg" style="font-size:11px;margin-right:auto;"></span>
              <button class="admin-btn-add" id="tfa-setup-btn">Set Up 2FA</button>
            </div>`;
          el('tfa-setup-btn').addEventListener('click', async () => {
            const msg = el('tfa-msg');
            try {
              const r = await fetch('/api/auth/2fa/setup', { method: 'POST', credentials: 'same-origin' });
              if (!r.ok) { const d = await r.json(); throw new Error(d.detail || 'Failed'); }
              const setup = await r.json();
              const qrCode = safeRasterDataUrl(setup.qr_code);
              // Show QR code + manual secret + verify input
              tfaContent.innerHTML = `
                <div style="text-align:center;margin-bottom:12px;">
                  ${qrCode ? `<img src="${esc(qrCode)}" alt="QR Code" style="border-radius:8px;max-width:200px;">` : ''}
                </div>
                <div style="font-size:11px;opacity:0.5;text-align:center;margin-bottom:8px;">
                  Scan with your authenticator app, or enter manually:
                </div>
                <div style="font-family:monospace;font-size:12px;text-align:center;padding:6px;background:var(--bg);border:1px solid var(--border);border-radius:4px;margin-bottom:12px;word-break:break-all;user-select:all;cursor:text;">${esc(setup.secret)}</div>
                <input id="tfa-verify-code" type="text" placeholder="Enter 6-digit code to verify" autocomplete="one-time-code" inputmode="numeric" maxlength="8" style="width:100%;padding:8px;background:var(--bg);border:1px solid var(--border);border-radius:4px;color:var(--fg);font-family:inherit;font-size:13px;box-sizing:border-box;text-align:center;letter-spacing:3px;margin-bottom:6px;">
                <div class="settings-row" style="justify-content:flex-end;">
                  <span id="tfa-msg" style="font-size:11px;margin-right:auto;"></span>
                  <button class="admin-btn-add" id="tfa-cancel-btn" style="opacity:0.5;">Cancel</button>
                  <button class="admin-btn-add" id="tfa-verify-btn">Verify & Enable</button>
                </div>`;
              el('tfa-verify-code').focus();
              el('tfa-cancel-btn').addEventListener('click', () => render2FA());
              el('tfa-verify-btn').addEventListener('click', async () => {
                const code = el('tfa-verify-code').value.trim();
                const vmsg = el('tfa-msg');
                if (!code) { vmsg.textContent = 'Enter the code'; vmsg.style.color = 'var(--red)'; return; }
                try {
                  const vr = await fetch('/api/auth/2fa/confirm', {
                    method: 'POST', credentials: 'same-origin',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ code })
                  });
                  if (!vr.ok) { const d = await vr.json(); throw new Error(d.detail || 'Invalid code'); }
                  const result = await vr.json();
                  // Show backup codes
                  const codes = result.backup_codes || [];
                  tfaContent.innerHTML = `
                    <div style="color:var(--color-save-green, #4caf50);font-size:13px;font-weight:600;margin-bottom:8px;">&#x2713; 2FA Enabled!</div>
                    <div style="font-size:12px;opacity:0.7;margin-bottom:8px;">Save these backup codes somewhere safe. Each can be used once if you lose your authenticator:</div>
                    <div style="font-family:monospace;font-size:12px;padding:8px;background:var(--bg);border:1px solid var(--border);border-radius:4px;columns:2;column-gap:16px;margin-bottom:8px;">${codes.map(c => '<div style="margin-bottom:2px;">' + c + '</div>').join('')}</div>
                    <button class="admin-btn-add" id="tfa-done-btn">Done</button>`;
                  el('tfa-done-btn').addEventListener('click', () => render2FA());
                } catch (e) { vmsg.textContent = e.message; vmsg.style.color = 'var(--red)'; }
              });
            } catch (e) { msg.textContent = e.message; msg.style.color = 'var(--red)'; }
          });
        }
      } catch (_) {
        tfaContent.innerHTML = '<div style="font-size:11px;opacity:0.4;">Could not load 2FA status</div>';
      }
    }
    render2FA();
  }

  // ── `B2456`: Single sign-on links ──
  const ssoCard = el('settings-sso-card');
  const ssoContent = el('settings-sso-content');
  if (ssoCard && ssoContent) {
    async function renderSsoLinks() {
      let data;
      try {
        const res = await fetch('/api/auth/sso/links', { credentials: 'same-origin' });
        if (!res.ok) return;
        data = await res.json();
      } catch (_) { return; }
      const providers = data.providers || [];
      const linked = new Set(data.linked || []);
      ssoCard.hidden = !providers.length && !linked.size;
      ssoContent.textContent = '';
      const names = { oidc: 'single sign-on', saml: 'single sign-on (SAML)' };
      for (const p of providers) names[p.kind] = p.name;
      for (const kind of ['oidc', 'saml']) {
        const offered = providers.some(p => p.kind === kind);
        if (!offered && !linked.has(kind)) continue;
        const row = document.createElement('div');
        row.className = 'settings-row';
        row.style.alignItems = 'center';
        const label = document.createElement('span');
        label.style.cssText = 'font-size:12px;margin-right:auto;';
        label.textContent = linked.has(kind) ? `${names[kind]}: linked` : `${names[kind]}: not linked`;
        row.appendChild(label);
        const btn = document.createElement('button');
        btn.className = 'admin-btn-add';
        if (linked.has(kind)) {
          btn.textContent = 'Unlink';
          btn.addEventListener('click', async () => {
            btn.disabled = true;
            try {
              await fetch(`/api/auth/sso/links/${kind}`, { method: 'DELETE', credentials: 'same-origin' });
            } catch (_) { /* the list below shows what stuck */ }
            renderSsoLinks();
          });
        } else {
          btn.textContent = 'Link';
          btn.addEventListener('click', () => { window.location.href = `/api/auth/sso/${kind}/start?link=1`; });
        }
        row.appendChild(btn);
        ssoContent.appendChild(row);
      }
    }
    renderSsoLinks();
  }

  // Logout
  const logoutBtn = el('settings-logout-btn');
  if (logoutBtn) {
    logoutBtn.addEventListener('mouseenter', () => { logoutBtn.style.opacity = '1'; logoutBtn.style.borderColor = 'var(--red)'; logoutBtn.style.color = 'var(--red)'; });
    logoutBtn.addEventListener('mouseleave', () => { logoutBtn.style.opacity = ''; logoutBtn.style.borderColor = ''; logoutBtn.style.color = ''; });
    logoutBtn.addEventListener('click', async () => {
      // `B1832`: the next person to sign in on this browser must not get this
      // account's approvals on its lock screen. Asked while still signed in.
      try { await turnPushOffHere(); } catch (_) {}
      try { await fetch('/api/auth/logout', { method: 'POST' }); } catch (_) {}
      // SECURITY: wipe all client-side state on logout so the next user that
      // signs in on this browser doesn't inherit the previous account's
      // session id, last-used model, draft chat input, or any cached lists.
      // Keep "pantheon-last-user" so the login form remembers the username
      // (if "Remember me" was on). Without this the chat composer pre-loaded
      // the previous user's last model into a fresh session, which read as
      // cross-account leakage.
      try {
        const _keepKeys = new Set(['pantheon-last-user']);
        const _toRemove = [];
        for (let i = 0; i < localStorage.length; i++) {
          const k = localStorage.key(i);
          if (k && !_keepKeys.has(k)) _toRemove.push(k);
        }
        _toRemove.forEach(k => localStorage.removeItem(k));
        sessionStorage.clear();
      } catch (_) {}
      window.location.href = '/login';
    });
  }
}

/**
 * `P9-02`. Draw the navigation from the registry as soon as this module is
 * evaluated.
 *
 * NOT in `initAll()`, and the reason is a real call path rather than caution:
 * `initAll` runs lazily on the first `settingsModule.open()`, and five call
 * sites reach past that API entirely — `calendar.js` (four, all of them
 * un-hiding `#settings-modal` and clicking `[data-settings-tab="integrations"]`)
 * and `emailLibrary.js`'s `_openSettingsTab`. A nav built inside `initAll` would not exist for
 * any of them, so opening Settings from the calendar would show an empty
 * sidebar until something else had opened it the long way first.
 *
 * `settings.js` is a `<script type="module">`, which is deferred, so the modal's
 * markup is parsed by the time this line runs.
 */
renderSettingsNav(el('settings-modal'));

/**
 * `P9-02`. Say a registry/DOM mismatch out loud, in the sidebar it is about.
 *
 * Deliberately not a toast: this is a build-time mistake in this repository,
 * not something the person using the app did, and the useful place for it is
 * beside the navigation that is missing an entry — where whoever added the
 * panel will be standing. It is drawn with `P9-07`'s shared error state so it
 * looks like every other failure in the product rather than inventing a
 * sixteenth way to say something went wrong.
 */
function _reportSettingsRegistryIssues(modal, issues) {
  const list = modal && modal.querySelector('.settings-nav-list');
  if (!list) return;
  const existing = list.querySelector('.settings-registry-issues');
  if (existing) existing.remove();
  const box = document.createElement('div');
  box.className = 'settings-registry-issues';
  uiModule.renderEmptyState(box, {
    kind: 'error',
    title: 'Settings is missing an entry',
    message: 'A panel in the page has no entry in the settings registry, so it cannot be found by search.',
    reason: issues.join('\n'),
    icon: null,
  });
  list.appendChild(box);
}

/**
 * `P22-21`. Settings → Integrations moved to the Workbench's MCP & Integrations
 * room, with its ids. Every way into it — this panel's nav entry (through
 * `admin.js`), `open('integrations')` from the Email panel's button and the
 * Google sign-in's return, the calendar's links that press the nav entry —
 * comes through `open`, and `open` sends it here. The module is the page's own
 * instance of `workbench.js` (`app.js` and `tasks.js` spell it the same way).
 */
function _openIntegrationsRoom(from) {
  // `P23-01` (C-NAV): opened from Settings, the room says `← Settings` and
  // closing it re-raises Settings on the panel it was on.
  if (from) backStack.noteOpener('workbench-modal', from);
  return import('./workbench/workbench.js')
    .then((wb) => wb.openWorkbench(from ? { room: 'integrations', from } : { room: 'integrations' }))
    .catch((e) => {
      console.error('The Workbench did not load:', e);
      uiModule.showError('The Workbench did not load. Reload the page and try again.');
    });
}

function initAll() {
  modalEl = el('settings-modal');
  // Idempotent, and cheap. The nav was drawn at module load; redrawing here
  // means a test or a caller that builds the modal late still gets one.
  renderSettingsNav(modalEl);

  bindSettingsNavigation(modalEl, {
    openAdminTab: openAdminSettingsTab,
    onPanelActivated: onSettingsPanelActivated,
  });

  bindSettingsSearch(modalEl, {
    bindMenuDismiss,
    isAdmin: () => viewerIsAdmin(),
    runsInstance: () => viewerRunsInstance(),   // `B1563`
    openPanel(tab) {
      const button = modalEl.querySelector(`[data-settings-tab="${tab}"]`);
      if (button) button.click();
    },
  });

  bindSettingsSidebar(modalEl);

  // `P9-02` / `Law 15`. This self-check has run on every init since it was
  // written and reported into `console.warn`, where nobody reads it — and it
  // was right the whole time: `networks` had a tab and a panel and no registry
  // entry, so the operator's network allowlist was unfindable in Settings
  // search. The nav is now generated, so a *tab* can no longer drift; a
  // **panel** still can, because the panels are markup, and that is the half
  // that goes wrong when someone adds a panel and forgets the entry. It now
  // says so on the screen it is about.
  const registryIssues = getSettingsRegistryIssues(modalEl);
  if (registryIssues.length) {
    console.warn('Settings registry/DOM mismatch:', registryIssues);
    _reportSettingsRegistryIssues(modalEl, registryIssues);
  }

  bindSettingsDrag(modalEl);

  bindSettingsClose(modalEl, {
    closeSettings: close,
    isTouchInsideModal: () => uiModule.isTouchInsideModal(),
  });

  bindOpenPromptModalLink({
    getModal: () => modalEl,
    closeSettings: close,
  });

  initOpacityToggle();
  initialized = true;
  // `SET-M-8` (P23-03). Every one of these reads or writes an admin-only
  // route; for a signed-in non-admin they were sixteen 403s on every Settings
  // open, behind panels the nav no longer offers them.
  //
  // `B1525`. The check read the table's state as it stood, and before
  // `/api/auth/status` has answered that is unknown — so Settings opened in
  // that window ran all of them for a guest too. `viewerMayAdminister` waits
  // for the status the page has asked for (at most twenty seconds, `B1525`) and answers
  // no only for a viewer the server called a non-admin, as `admin.js`
  // `_initData` asks it.
  viewerMayAdminister().then((may) => {
    if (!may) return;
    initDefaultChat();
    initTeacherModel();
    initUtilityModel();
    initImageSettings();
    initVisionSettings();
    initTtsSettings();
    initSttSettings();
    initSearchSettings();
    initResearchSettings();
    initResearchSearchSettings();
    initAgentSettings();
    initSkillAudit();   // H16
    initEmailConfirm();   // H18 / B42
    initForgeSettings();   // `B1229`
    initInboxCheckInterval();   // `B1152` (f-mail)
    initRetentionWindows();   // `B1539`
    initInstanceSettings();   // `B2515`: the settings that had no field
    initEnvBackedFlags();   // B95
    initInstanceLimits();   // `B2514`
    initAgentBudget();   // H18
    initTaskModel();     // H18
    initReasoningCache();   // `B2241`: the models and numbers, an admin's
    initDocStyle();      // H18
    initSafesearch();    // H18
    initReminderSettings();
  });
  initAppearance();
  initShortcuts();
  initAccount();
  initReasoningCachePanel();   // `B2242`: everyone's own mode and entries
  initIntegrations();
  initEmailSettings();
  initEmailAccountsSettings();
  initUnifiedIntegrations();
  // `P22-21`. The Integrations panel's door to the room it moved to.
  const door = el('settings-open-integrations-room');
  if (door && door.dataset.bound !== '1') {
    door.dataset.bound = '1';
    door.addEventListener('click', () => _openIntegrationsRoom());
  }
}

function notifyIntegrationsChanged() {
  try {
    window.dispatchEvent(new CustomEvent('pantheon-integrations-changed'));
  } catch (_) {}
}

async function initReminderSettings() {
  const root = el('settings-modal');
  if (!root || !root.querySelector('[data-settings-panel="reminders"]')) return;

  // Public URL field. P18-04: no longer only deep-links — it is now the
  // operator-settable source for OAuth redirect URIs too, which is what a
  // setting called `app_public_url` always looked like it did.
  const pubUrlIn = el('set-app-public-url');
  const pubUrlMsg = el('set-app-public-url-msg');
  if (pubUrlIn) {
    try {
      const r = await fetch('/api/auth/settings', { credentials: 'same-origin' });
      const s = await r.json();
      pubUrlIn.value = s.app_public_url || '';
    } catch (_) {}
    let pubDebounce;
    pubUrlIn.addEventListener('input', () => {
      clearTimeout(pubDebounce);
      pubDebounce = setTimeout(async () => {
        try {
          const val = pubUrlIn.value.trim().replace(/\/+$/, '');
          await _postSettings({ app_public_url: val });
          if (pubUrlMsg) {
            pubUrlMsg.textContent = val ? 'Saved' : 'Cleared (deep-links disabled)';
            pubUrlMsg.style.color = 'var(--green,#50fa7b)';
            setTimeout(() => { pubUrlMsg.textContent = ''; }, 2000);
          }
        } catch (e) {
          if (pubUrlMsg) { pubUrlMsg.textContent = _notSaved(e); pubUrlMsg.style.color = 'var(--red)'; }
        }
      }, 600);
    });
  }

  const channelSel = el('set-reminder-channel');
  const emailOpt = el('set-reminder-channel-email-opt');
  const ntfyOpt = el('set-reminder-channel-ntfy-opt');
  const webhookOpt = el('set-reminder-channel-webhook-opt');
  const hint = el('set-reminder-channel-hint');
  const llmToggle = el('set-reminder-llm-toggle');
  // "Integrations" link in the channel-hint copy. Jumps to the
  // Integrations tab so the user can configure the underlying accounts
  // (email, ntfy server) the channel dropdown depends on. Idempotent.
  const openIntgBtn = el('set-reminders-open-integrations');
  if (openIntgBtn && !openIntgBtn.dataset.wired) {
    openIntgBtn.dataset.wired = '1';
    openIntgBtn.addEventListener('click', (e) => {
      e.preventDefault();
      const target = modalEl?.querySelector('[data-settings-tab="integrations"]');
      if (target) target.click();
    });
  }
  if (!channelSel || !llmToggle) return;

  // Detect configured email accounts. The legacy single-account
  // `/api/email/config` endpoint was a no-op stub for most installs;
  // the real per-account list lives at `/api/email/accounts` and is
  // what the Integrations panel manages. Treat the email channel as
  // configured if there's at least one account with SMTP set.
  let emailAccounts = [];
  const smtpAccountReady = (account) => !!(
    account.smtp_host
    && account.smtp_user
    && (account.has_smtp_password || account.oauth_provider === 'google')
  );
  try {
    const res = await fetch('/api/email/accounts', { credentials: 'same-origin' });
    if (res.ok) {
      const d = await res.json();
      emailAccounts = (d.accounts || []).filter(smtpAccountReady);
    }
  } catch (_) {}
  let smtpConfigured = emailAccounts.length > 0;

  if (!smtpConfigured && emailOpt) {
    emailOpt.disabled = true;
    emailOpt.textContent = 'Email (add an account in MCP & Integrations)';
  }

  // Detect whether ntfy integration exists — try admin endpoint, fall back to
  // checking if an ntfy integration was saved in settings (non-admin users).
  let ntfyConfigured = false;
  try {
    const res = await fetch('/api/auth/integrations', { credentials: 'same-origin' });
    if (res.ok) {
      const data = await res.json();
      // `P27-02`: the reminder channel is everyone's, so only a shared
      // connection can carry it — one admin's own reaches only their notes.
      ntfyConfigured = (data.integrations || []).some(
        i => (i.preset === 'ntfy' || (i.name || '').toLowerCase() === 'ntfy') && i.enabled !== false && i.base_url && i.shared !== false
      );
    }
  } catch (_) {}
  // If admin check failed, check if ntfy was previously selected (trust the saved setting)
  if (!ntfyConfigured) {
    try {
      const res = await fetch('/api/auth/settings', { credentials: 'same-origin' });
      const s = await res.json();
      if (s.reminder_channel === 'ntfy') ntfyConfigured = true;
    } catch (_) {}
  }

  if (!ntfyConfigured && ntfyOpt) {
    ntfyOpt.disabled = true;
    ntfyOpt.textContent = 'ntfy (add it in MCP & Integrations first)';
  }

  // Webhook: available whenever at least one integration with a base_url exists.
  // The user picks which integration to target and supplies a payload template.
  let allIntegrations = [];
  let webhookConfigured = false;
  try {
    const res = await fetch('/api/auth/integrations', { credentials: 'same-origin' });
    if (res.ok) {
      const data = await res.json();
      allIntegrations = (data.integrations || []).filter(i => i.base_url && i.enabled !== false && i.shared !== false);
      webhookConfigured = allIntegrations.length > 0;
    }
  } catch (_) {}
  if (!webhookConfigured && webhookOpt) {
    webhookOpt.disabled = true;
    webhookOpt.textContent = 'Webhook (add an Integration first)';
  }

  const emailFromRow = el('set-reminder-email-from-row');
  const emailAcctSel = el('set-reminder-email-account');
  const emailToRow = el('set-reminder-email-to-row');
  const emailToIn = el('set-reminder-email-to');
  const ntfyTopicRow = el('set-reminder-ntfy-topic-row');
  const ntfyTopicIn = el('set-reminder-ntfy-topic');
  const webhookIntgRow = el('set-reminder-webhook-intg-row');
  const webhookIntgSel = el('set-reminder-webhook-intg');
  const webhookTemplateRow = el('set-reminder-webhook-template-row');
  const webhookTemplateIn = el('set-reminder-webhook-template');

  function populateReminderEmailAccounts(selectedId = '') {
    if (!emailAcctSel) return;
    emailAcctSel.innerHTML = emailAccounts.map(a =>
      `<option value="${esc(a.id)}">${esc(a.name || a.from_address || a.imap_user || 'Unnamed')}${a.is_default ? ' (default)' : ''}</option>`
    ).join('');
    const fallback = (emailAccounts.find(a => a.is_default) || emailAccounts[0] || {}).id || '';
    emailAcctSel.value = (selectedId && emailAccounts.some(a => a.id === selectedId)) ? selectedId : fallback;
  }

  function populateWebhookIntegrations(selectedId = '') {
    if (!webhookIntgSel) return;
    webhookIntgSel.innerHTML = allIntegrations.length
      ? allIntegrations.map(i => `<option value="${esc(i.id)}">${esc(i.name || i.id)}</option>`).join('')
      : '<option value="">No integrations yet</option>';
    if (selectedId && allIntegrations.some(i => i.id === selectedId)) webhookIntgSel.value = selectedId;
  }

  function applyReminderChannelAvailability() {
    if (emailOpt) {
      emailOpt.disabled = !smtpConfigured;
      emailOpt.textContent = smtpConfigured ? 'Email' : 'Email (add an account in MCP & Integrations)';
    }
    if (ntfyOpt) {
      ntfyOpt.disabled = !ntfyConfigured;
      ntfyOpt.textContent = ntfyConfigured ? 'ntfy' : 'ntfy (add it in MCP & Integrations first)';
    }
    if (webhookOpt) {
      webhookOpt.disabled = !webhookConfigured;
      webhookOpt.textContent = webhookConfigured ? 'Webhook' : 'Webhook (add an Integration first)';
    }
  }

  async function refreshReminderChannelAvailability() {
    const currentChannel = channelSel.value || 'browser';
    const currentEmailAccount = emailAcctSel?.value || '';
    const currentWebhookIntg = webhookIntgSel?.value || '';
    try {
      const res = await fetch('/api/email/accounts', { credentials: 'same-origin' });
      if (res.ok) {
        const d = await res.json();
        emailAccounts = (d.accounts || []).filter(smtpAccountReady);
      }
    } catch (_) {}
    smtpConfigured = emailAccounts.length > 0;

    ntfyConfigured = false;
    try {
      const res = await fetch('/api/auth/integrations', { credentials: 'same-origin' });
      if (res.ok) {
        const data = await res.json();
        ntfyConfigured = (data.integrations || []).some(
          i => (i.preset === 'ntfy' || (i.name || '').toLowerCase() === 'ntfy') && i.enabled !== false && i.base_url && i.shared !== false
        );
        allIntegrations = (data.integrations || []).filter(i => i.base_url && i.enabled !== false && i.shared !== false);
        webhookConfigured = allIntegrations.length > 0;
      }
    } catch (_) {}
    if (!ntfyConfigured) {
      try {
        const res = await fetch('/api/auth/settings', { credentials: 'same-origin' });
        const s = await res.json();
        if (s.reminder_channel === 'ntfy') ntfyConfigured = true;
      } catch (_) {}
    }

    applyReminderChannelAvailability();
    populateReminderEmailAccounts(currentEmailAccount);
    populateWebhookIntegrations(currentWebhookIntg);
    if (currentChannel === 'email' && !smtpConfigured) channelSel.value = 'browser';
    else if (currentChannel === 'ntfy' && !ntfyConfigured) channelSel.value = 'browser';
    else if (currentChannel === 'webhook' && !webhookConfigured) channelSel.value = 'browser';
    else channelSel.value = currentChannel;
    if (hint) hint.textContent = CHANNEL_HINTS[channelSel.value] || '';
    syncChannelRows();
  }

  // Populate the "Send from" picker with all configured email accounts.
  populateReminderEmailAccounts();

  function syncChannelRows() {
    const isEmail = channelSel.value === 'email';
    const isWebhook = channelSel.value === 'webhook';
    if (emailFromRow) emailFromRow.style.display = (isEmail && emailAccounts.length > 1) ? 'flex' : 'none';
    if (emailToRow) emailToRow.style.display = isEmail ? 'flex' : 'none';
    if (ntfyTopicRow) ntfyTopicRow.style.display = channelSel.value === 'ntfy' ? 'flex' : 'none';
    if (webhookIntgRow) webhookIntgRow.style.display = isWebhook ? 'flex' : 'none';
    if (webhookTemplateRow) webhookTemplateRow.style.display = isWebhook ? 'flex' : 'none';
  }

  // Browser notifications fire on EVERY reminder (see
  // routes/note_routes.py — the in-app notif is always queued
  // regardless of channel). The hint should make that clear so
  // users don't think they have to choose between channels.
  const CHANNEL_HINTS = {
    browser: 'Reminders appear as browser notifications inside Pantheon.',
    email: 'Reminders are emailed and shown as a browser notification.',
    ntfy: 'Reminders are pushed via ntfy AND shown as a browser notification.',
    webhook: 'Reminders are POSTed to the selected integration AND shown as a browser notification. Use {{title}} and {{message}} in the payload template.',
  };

  applyReminderChannelAvailability();
  if (!channelSel.dataset.integrationRefreshWired) {
    channelSel.dataset.integrationRefreshWired = '1';
    window.addEventListener('pantheon-integrations-changed', () => {
      refreshReminderChannelAvailability().catch(e => console.warn('Failed to refresh reminder channels', e));
    });
  }

  // Default payload templates for known presets — auto-filled when the user
  // picks a matching integration so they don't have to write JSON from scratch.
  // Defined here (before the load block) so both the load path and the change
  // handler can reference it.
  const WEBHOOK_PRESET_TEMPLATES = {
    discord_webhook: '{"embeds": [{"title": "{{title}}", "description": "{{message}}", "color": 5793266}]}',
  };

  try {
    const res = await fetch('/api/auth/settings', { credentials: 'same-origin' });
    const s = await res.json();
    let savedChannel = s.reminder_channel || 'browser';
    if (savedChannel === 'email' && !smtpConfigured) savedChannel = 'browser';
    if (savedChannel === 'ntfy' && !ntfyConfigured) savedChannel = 'browser';
    if (savedChannel === 'webhook' && !webhookConfigured) savedChannel = 'browser';
    channelSel.value = savedChannel;
    llmToggle.checked = !!s.reminder_llm_synthesis;
    // Persona dropdown — populate from built-in PROMPT_TEMPLATES (characters)
    // plus any custom character preset. Selected value persists to
    // reminder_llm_persona (backend hook lives in src/notes.py once
    // /api/notes/fire-reminder lands).
    const personaSel = el('set-reminder-llm-persona');
    if (personaSel) {
      try {
        const presetsMod = await import('./presets.js');
        const tpl = presetsMod.PROMPT_TEMPLATES || [];
        const chars = tpl.filter(t => t.isCharacter);
        for (const c of chars) {
          const opt = document.createElement('option');
          opt.value = c.id;
          opt.textContent = c.name;
          personaSel.appendChild(opt);
        }
        // Custom character (single-slot preset)
        try {
          const all = (presetsMod.getAllPresets && presetsMod.getAllPresets()) || {};
          if (all.custom && all.custom.character_name) {
            const opt = document.createElement('option');
            opt.value = 'custom';
            opt.textContent = all.custom.character_name + ' (custom)';
            personaSel.appendChild(opt);
          }
        } catch (_) {}
      } catch (_) {}
      personaSel.value = s.reminder_llm_persona || '';
      personaSel.addEventListener('change', () => {
        save({ reminder_llm_persona: personaSel.value });
      });
    }
    if (emailToIn) emailToIn.value = s.reminder_email_to || '';
    if (ntfyTopicIn) ntfyTopicIn.value = s.reminder_ntfy_topic || 'Reminders';
    populateWebhookIntegrations(s.reminder_webhook_integration_id || '');
    if (webhookTemplateIn) {
      webhookTemplateIn.value = s.reminder_webhook_payload_template || '';
      // If an integration is already selected but no template was ever saved,
      // auto-fill with the preset default so the first test works out of the box.
      if (!webhookTemplateIn.value && webhookIntgSel?.value) {
        const intg = allIntegrations.find(i => i.id === webhookIntgSel.value);
        const tpl = WEBHOOK_PRESET_TEMPLATES[intg?.preset] || '';
        if (tpl) { webhookTemplateIn.value = tpl; save({ reminder_webhook_payload_template: tpl }); }
      }
    }
    // Restore the previously-picked email account (if any), otherwise
    // default to the account flagged is_default in the integrations
    // list. Falls through to the first option if neither exists.
    if (emailAcctSel) {
      const savedId = s.reminder_email_account_id;
      populateReminderEmailAccounts(savedId || '');
      if (emailAcctSel.value && emailAcctSel.value !== (savedId || '')) {
        save({ reminder_email_account_id: emailAcctSel.value || '' });
      }
    }
    if (hint) hint.textContent = CHANNEL_HINTS[channelSel.value] || '';
    syncChannelRows();
  } catch (e) { console.warn('Failed to load reminder settings', e); }

  async function save(patch) {
    try {
      await _postSettings(patch);
    } catch (e) { uiModule.showError(_notSaved(e)); }
  }

  channelSel.addEventListener('change', () => {
    if (hint) hint.textContent = CHANNEL_HINTS[channelSel.value] || '';
    syncChannelRows();
    save({ reminder_channel: channelSel.value });
    // Email reminder bell visibility tracks this — broadcast so the
    // email library can re-evaluate without waiting for a re-open.
    try { window.dispatchEvent(new CustomEvent('pantheon-reminder-channel-changed', { detail: { channel: channelSel.value } })); } catch (_) {}
  });
  if (emailToIn) {
    let emailDebounce;
    emailToIn.addEventListener('input', () => {
      clearTimeout(emailDebounce);
      emailDebounce = setTimeout(() => save({ reminder_email_to: emailToIn.value.trim() }), 600);
    });
  }
  if (emailAcctSel) {
    emailAcctSel.addEventListener('change', () => {
      save({ reminder_email_account_id: emailAcctSel.value || '' });
    });
  }
  if (ntfyTopicIn) {
    let topicDebounce;
    ntfyTopicIn.addEventListener('input', () => {
      clearTimeout(topicDebounce);
      topicDebounce = setTimeout(() => save({ reminder_ntfy_topic: ntfyTopicIn.value.trim() || 'reminders' }), 600);
    });
  }
  if (webhookIntgSel) {
    webhookIntgSel.addEventListener('change', () => {
      save({ reminder_webhook_integration_id: webhookIntgSel.value || '' });
      // If the template is empty and we recognise the integration's preset,
      // pre-fill with a sensible default so users can test immediately.
      if (webhookTemplateIn && !webhookTemplateIn.value.trim()) {
        const intg = allIntegrations.find(i => i.id === webhookIntgSel.value);
        const tpl = WEBHOOK_PRESET_TEMPLATES[intg?.preset] || '';
        if (tpl) {
          webhookTemplateIn.value = tpl;
          save({ reminder_webhook_payload_template: tpl });
        }
      }
    });
  }
  if (webhookTemplateIn) {
    let templateDebounce;
    webhookTemplateIn.addEventListener('input', () => {
      clearTimeout(templateDebounce);
      templateDebounce = setTimeout(() => save({ reminder_webhook_payload_template: webhookTemplateIn.value.trim() }), 600);
    });
  }
  // Dim the whole AI Synthesis card when off (matches Vision/Utility/etc.).
  function syncSynthesisDim() {
    const card = llmToggle.closest('.admin-card');
    if (card) card.style.opacity = llmToggle.checked ? '' : '0.45';
    // `B1714`. The persona is read only when a model writes the reminder
    // (`note_routes`' `reminder_llm_synthesis` gate), so with the switch off
    // a choice here changed nothing and nothing said so.
    const personaMsg = el('set-reminder-llm-persona-msg');
    if (personaMsg) personaMsg.textContent = llmToggle.checked
      ? '' : 'Used only while this card is switched on.';
  }
  syncSynthesisDim();
  llmToggle.addEventListener('change', () => {
    syncSynthesisDim();
    save({ reminder_llm_synthesis: llmToggle.checked });
  });

  // Test button
  const testBtn = el('set-reminder-test-btn');
  const testMsg = el('set-reminder-test-msg');
  if (testBtn) {
    testBtn.addEventListener('click', async () => {
      testBtn.disabled = true;
      if (testMsg) { testMsg.textContent = 'Sending'; testMsg.style.color = 'var(--fg)'; }
      // Whirlpool loader right next to the "Sending" text while it sends.
      let _testSpin = null;
      try {
        const _sp = (await import('./spinner.js')).default;
        _testSpin = _sp.createWhirlpool(14);
        _testSpin.element.style.cssText = 'width:14px;height:14px;margin:0 0 0 7px;display:inline-block;vertical-align:middle;';
        (testMsg || testBtn).insertAdjacentElement('afterend', _testSpin.element);
      } catch (_) {}
      const _stopTestSpin = () => { try { _testSpin && _testSpin.stop(); _testSpin && _testSpin.element.remove(); } catch (_) {} };
      try {
        // Persona picker is in a different scope (Reminders init), look it up
        // by id so we can pass whatever is currently selected on screen.
        const personaSel = el('set-reminder-llm-persona');
        const res = await fetch('/api/notes/fire-reminder', {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            note_id: 'test-' + Date.now(),
            title: 'Test Reminder',
            body: 'This is a test reminder to verify your settings are working.',
            channel: channelSel.value,
            // Mirror the in-UI AI Synthesis toggle + persona so the test never
            // races a pending save and lets the user preview changes before
            // hitting Save.
            llm_synthesis: !!(llmToggle && llmToggle.checked),
            llm_persona: (personaSel && personaSel.value) || '',
            ...(channelSel.value === 'email' ? {
              // `B1461`: the account picked on screen, so a test sends from it.
              email_account_id: el('set-reminder-email-account')?.value || '',
            } : {}),
            ...(channelSel.value === 'webhook' ? {
              webhook_integration_id: webhookIntgSel?.value || '',
              webhook_payload_template: webhookTemplateIn?.value.trim() || '',
            } : {}),
          }),
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || 'Server error');
        if (channelSel.value === 'email' && !data.email_sent) {
          throw new Error(data.email_error || 'Email reminder was not sent');
        }
        if (channelSel.value === 'ntfy' && !data.ntfy_sent) {
          throw new Error(data.ntfy_error || 'ntfy reminder was not sent');
        }
        if (channelSel.value === 'webhook' && !data.webhook_sent) {
          const activeChannel = data.channel ? ` (server used channel: "${data.channel}")` : '';
          throw new Error((data.webhook_error || 'Webhook reminder was not sent') + activeChannel);
        }
        let status = 'Delivered via ' + channelSel.value;
        if (data.synthesis) status += ' (AI: "' + data.synthesis.slice(0, 60) + '...")';
        if (data.email_sent) status += ' — email sent';
        if (data.ntfy_sent) status += ' — ntfy sent';
        if (data.webhook_sent) status += ' — webhook sent';
        if (testMsg) { testMsg.textContent = status; testMsg.style.color = 'var(--green, #50fa7b)'; }
        // Also fire a browser notification so user can see it
        if ('Notification' in window && Notification.permission === 'granted') {
          try {
            new Notification('Test Reminder', {
              body: data.synthesis || 'This is a test reminder.',
              tag: 'reminder-test',
              // P0-13: was `/static/favicon.ico`, a file this app never had (a 404, so no icon).
              icon: '/static/icons/icon-192.png',
            });
          } catch {}
        }
      } catch (e) {
        if (testMsg) { testMsg.textContent = 'Failed: ' + e.message; testMsg.style.color = 'var(--red)'; }
      } finally {
        _stopTestSpin();
        testBtn.disabled = false;
      }
    });
  }
}

async function initEmailAccountsSettings() {
  const root = el('settings-modal');
  if (!root || !root.querySelector('[data-settings-panel="email"]')) return;

  el('set-email-open-library-settings')?.addEventListener('click', async () => {
    try {
      const mod = await import('./emailLibrary.js?v=20261009approvalcensus');
      if (typeof mod.openEmailLibrarySettings === 'function') {
        await mod.openEmailLibrarySettings();
      }
    } catch (e) {
      console.warn('Failed to open Email settings page', e);
    }
  });
  const manageBtn = el('set-email-open-integrations');
  if (manageBtn && manageBtn.dataset.bound !== '1') {
    manageBtn.dataset.bound = '1';
    manageBtn.addEventListener('click', () => open('integrations'));
  }
  const tasksBtn = el('set-email-open-tasks');
  if (tasksBtn && tasksBtn.dataset.bound !== '1') {
    tasksBtn.dataset.bound = '1';
    tasksBtn.addEventListener('click', async () => {
      try {
        const mod = await import('./tasks.js?v=20261009census');
        const openTasks = mod.openTasks || (mod.default && mod.default.openTasks);
        if (typeof openTasks === 'function') openTasks(null, { filter: 'Email' });
        else document.getElementById('tool-tasks-btn')?.click();
      } catch (_) {
        document.getElementById('tool-tasks-btn')?.click();
      }
    });
  }
  // `B69`. Roughly 370 lines lived here: a complete second email-account form,
  // reaching `set-email-accounts-list`, `-form`, `-msg` and `-add-btn`. None of
  // those four ids exists in `static/index.html`, and nothing creates them — so
  // `el()` returned `null`, the guard below returned, and the whole block did
  // nothing on every page load since the fork.
  //
  // **It arrived dead.** Upstream `ea2778d9` — *"Move email account management
  // to integrations"* — removed the markup and left the JavaScript; at the fork
  // point `b4d1293` the markup count is already 0 and the reference count is 1.
  // A migration that moved the hard part and stopped before the last step,
  // which is the pattern this fork's README is about.
  //
  // **The cost was measured, not argued.** `P18-01` and the first pass of
  // `P18-07` both landed in it, with tests passing against code the browser
  // never ran, and `static/js/ui.js` and `static/js/settings/lifecycle.js` had
  // each grown a `'#unified-intg-form, #set-email-accounts-form'` fallback —
  // the shape of code written around a corpse.
  //
  // The live form is `showEmailForm` in the integrations panel. The three
  // buttons above this comment are wired and stay; only the unreachable half
  // is gone.
}

async function initEmailSettings() {
  const root = el('settings-modal');
  if (!root || !root.querySelector('[data-settings-panel="email"]')) return;

  const styleKey = () => {
    const account = String(window.__pantheonActiveEmailAccount || '').trim();
    return account ? `pantheon-email-writing-style:${account}` : 'pantheon-email-writing-style';
  };
  const styleEl = el('set-email-style');
  const emailAccountSuffix = () => {
    const account = String(window.__pantheonActiveEmailAccount || '').trim();
    return account ? `?account_id=${encodeURIComponent(account)}` : '';
  };

  // The account/CardDAV config endpoints can be slow when remote mail servers
  // are cold. Populate the Writing Style box independently so saved prose does
  // not appear seconds after the panel opens.
  try {
    const cachedStyle = localStorage.getItem(styleKey());
    if (styleEl && cachedStyle !== null && !styleEl.value) styleEl.value = cachedStyle;
  } catch (_) {}

  const loadWritingStyle = async () => {
    try {
      const res = await fetch(`/api/email/style${emailAccountSuffix()}`);
      const data = await res.json();
      const style = data.style || '';
      if (styleEl) styleEl.value = style;
      try { localStorage.setItem(styleKey(), style); } catch (_) {}
    } catch (_) {}
  };
  loadWritingStyle();

  // Load current email config
  try {
    const res = await fetch('/api/email/config');
    const cfg = await res.json();
    if (el('set-email-imap-host')) el('set-email-imap-host').value = cfg.imap_host || '';
    if (el('set-email-imap-port')) el('set-email-imap-port').value = cfg.imap_port || '';
    if (el('set-email-imap-user')) el('set-email-imap-user').value = cfg.imap_user || '';
    if (el('set-email-imap-pass')) el('set-email-imap-pass').value = ''; // never prefill
    if (el('set-email-smtp-host')) el('set-email-smtp-host').value = cfg.smtp_host || '';
    if (el('set-email-smtp-port')) el('set-email-smtp-port').value = cfg.smtp_port || '';
    if (el('set-email-smtp-user')) el('set-email-smtp-user').value = cfg.smtp_user || '';
    if (el('set-email-smtp-pass')) el('set-email-smtp-pass').value = '';
    if (el('set-email-from')) el('set-email-from').value = cfg.from_address || '';
  } catch (_) {}

  // Load contacts config
  //
  // H07: DEAD, and deliberately kept rather than deleted so the next reader is
  // not the third person to work this out. `set-carddav-url`, `-user`, `-pass`,
  // `-save` and `-msg` have NO markup anywhere in the product — the live
  // CardDAV form is `uf-carddav-*`, built as a template literal in the
  // integrations panel below. So this fetch runs on every settings open,
  // spends a round trip, and assigns to nothing; the `set-carddav-save`
  // handler further down is bound to a button that does not exist. Nothing
  // caught it because `check-wiring.py` only read literal `getElementById`,
  // and this file reaches for elements through `byId`. It reads them now
  // (blind spot 4), and this block is five of the 124 entries in the
  // inventory that produced. Do not build the missing markup: that would be a
  // second CardDAV form, which Law 14 exists to prevent.
  // `B1192`: and it asked an admin-only route on every Settings open, a
  // non-admin's included. It asks only when there is a field to fill.
  if (el('set-carddav-url')) {
    try {
      const res = await fetch('/api/contacts/config');
      const cfg = await res.json();
      if (el('set-carddav-url')) el('set-carddav-url').value = cfg.url || '';
      if (el('set-carddav-user')) el('set-carddav-user').value = cfg.username || '';
      if (el('set-carddav-pass')) el('set-carddav-pass').value = '';
    } catch (_) {}
  }

  // Save email config
  el('set-email-save')?.addEventListener('click', async () => {
    const msg = el('set-email-msg');
    if (msg) msg.textContent = 'Saving...';
    const data = {
      imap_host: el('set-email-imap-host').value,
      imap_port: parseInt(el('set-email-imap-port').value) || 0,
      imap_user: el('set-email-imap-user').value,
      smtp_host: el('set-email-smtp-host').value,
      smtp_port: parseInt(el('set-email-smtp-port').value) || 0,
      smtp_user: el('set-email-smtp-user').value,
      email_from: el('set-email-from').value,
    };
    const imapPass = el('set-email-imap-pass').value;
    const smtpPass = el('set-email-smtp-pass').value;
    if (imapPass) data.imap_password = imapPass;
    if (smtpPass) data.smtp_password = smtpPass;
    try {
      const res = await fetch('/api/email/config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(data),
      });
      const result = await res.json();
      if (msg) msg.textContent = result.success ? '✓ Saved' : (result.error || 'Failed');
      setTimeout(() => { if (msg) msg.textContent = ''; }, 3000);
    } catch (e) {
      if (msg) msg.textContent = 'Failed';
    }
  });

  // Save CardDAV config
  el('set-carddav-save')?.addEventListener('click', async () => {
    const msg = el('set-carddav-msg');
    if (msg) msg.textContent = 'Saving...';
    const data = {
      carddav_url: el('set-carddav-url').value,
      carddav_username: el('set-carddav-user').value,
    };
    const pass = el('set-carddav-pass').value;
    if (pass) data.carddav_password = pass;
    try {
      const res = await fetch('/api/contacts/config', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(data),
      });
      const result = await res.json();
      if (msg) msg.textContent = result.success ? '✓ Saved' : (result.error || 'Failed');
      setTimeout(() => { if (msg) msg.textContent = ''; }, 3000);
    } catch (e) {
      if (msg) msg.textContent = 'Failed';
    }
  });

  // Extract writing style
  el('set-email-style-extract')?.addEventListener('click', async () => {
    const btn = el('set-email-style-extract');
    const msg = el('set-email-style-msg');
    btn.disabled = true;
    // Render whirlpool + label inside the status area (same pattern as
    // the "Find" / network-discover button in Add Models).
    let wp = null;
    if (msg) {
      msg.className = '';
      msg.innerHTML = '';
      try {
        const sp = window.spinnerModule || (await import('./spinner.js')).default;
        wp = sp.createWhirlpool(16);
        wp.element.style.cssText = 'display:inline-block;vertical-align:middle;margin:0 8px 0 0;';
        const wrap = document.createElement('span');
        wrap.style.cssText = 'display:inline-flex;align-items:center;';
        wrap.appendChild(wp.element);
        const txt = document.createElement('span');
        txt.textContent = 'Analyzing your sent emails…';
        txt.style.cssText = 'font-size:12px;opacity:0.7;';
        wrap.appendChild(txt);
        msg.appendChild(wrap);
      } catch (_) {
        msg.textContent = 'Analyzing your sent emails…';
      }
    }
    try {
      const res = await fetch(`/api/email/extract-style${emailAccountSuffix()}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ sample_count: 15 }),
      });
      const data = await res.json();
      if (data.success && data.style) {
        if (styleEl) styleEl.value = data.style;
        try { localStorage.setItem(styleKey(), data.style); } catch (_) {}
        if (msg) msg.textContent = '✓ Style extracted';
      } else {
        if (msg) msg.textContent = data.error || 'Failed';
      }
    } catch (e) {
      if (msg) msg.textContent = 'Failed to extract';
    } finally {
      if (wp && wp.destroy) { try { wp.destroy(); } catch (_) {} }
      btn.disabled = false;
      setTimeout(() => { if (msg) msg.textContent = ''; }, 5000);
    }
  });

  // Save writing style manually
  el('set-email-style-save')?.addEventListener('click', async () => {
    const msg = el('set-email-style-msg');
    if (msg) msg.textContent = 'Saving...';
    try {
      const style = styleEl ? styleEl.value : '';
      const res = await fetch(`/api/email/style${emailAccountSuffix()}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ style }),
      });
      const result = await res.json();
      if (result.success) {
        try { localStorage.setItem(styleKey(), style); } catch (_) {}
      }
      if (msg) msg.textContent = result.success ? '✓ Saved' : 'Failed';
      setTimeout(() => { if (msg) msg.textContent = ''; }, 3000);
    } catch (e) {
      if (msg) msg.textContent = 'Failed';
    }
  });
}

async function initIntegrations() {
  const listEl = el('integrations-list');
  const formCard = el('integration-form-card');
  const addBtn = el('intg-add-btn');
  if (!listEl || !formCard) return;

  const presetSel = el('intg-preset');
  const nameIn = el('intg-name');
  const urlIn = el('intg-url');
  const authTypeSel = el('intg-auth-type');
  const authHeaderRow = el('intg-auth-header-row');
  const authHeaderIn = el('intg-auth-header');
  const keyIn = el('intg-key');
  const descIn = el('intg-description');
  const saveBtn = el('intg-save-btn');
  const cancelBtn = el('intg-cancel-btn');
  const testBtn = el('intg-test-btn');
  const statusEl = el('intg-status');
  const formTitle = el('integration-form-title');

  let editingId = null;
  let presets = {};

  // Presets where the secret is embedded in the URL — no separate key or
  // auth header is used, so hiding those fields avoids confusion.
  const URL_AUTH_PRESETS = ['discord_webhook'];

  // Toggle auth header + key row visibility based on auth type and preset.
  function syncAuthRow() {
    const v = authTypeSel.value;
    authHeaderRow.style.display = (v === 'header' || v === 'query') ? 'flex' : 'none';
    if (v === 'query') authHeaderIn.placeholder = 'api_key';
    else authHeaderIn.placeholder = 'X-Auth-Token';
    const keyRow = keyIn?.closest('.settings-row');
    if (keyRow) keyRow.style.display = URL_AUTH_PRESETS.includes(presetSel?.value) ? 'none' : '';
  }
  authTypeSel.addEventListener('change', syncAuthRow);

  // Load presets
  try {
    const res = await fetch('/api/auth/integrations/presets', { credentials: 'same-origin' });
    if (res.ok) {
      const data = await res.json();
      presets = data.presets || {};
      for (const [key, preset] of Object.entries(presets)) {
        const opt = document.createElement('option');
        opt.value = key;
        opt.textContent = preset.name || key;
        presetSel.appendChild(opt);
      }
    }
  } catch (e) {}

  // Preset auto-fill
  presetSel.addEventListener('change', () => {
    const p = presets[presetSel.value];
    if (!p) return;
    nameIn.value = p.name || '';
    authTypeSel.value = p.auth_type || 'none';
    authHeaderIn.value = p.auth_header || '';
    descIn.value = p.description || '';
    syncAuthRow();
  });

  // Render list
  async function renderList() {
    try {
      const res = await fetch('/api/auth/integrations', { credentials: 'same-origin' });
      if (!res.ok) { listEl.innerHTML = '<div style="padding:12px;opacity:0.5;font-size:12px;">Admin access required</div>'; return; }
      const data = await res.json();
      const items = data.integrations || [];
      if (!items.length) {
        listEl.innerHTML = '<div style="padding:12px;opacity:0.5;font-size:12px;text-align:center;">No integrations yet</div>';
        return;
      }
      listEl.innerHTML = items.map(i => `
        <div class="admin-card" style="display:flex;align-items:center;gap:10px;margin-bottom:6px;">
          <div style="flex:1;min-width:0;">
            <div style="font-size:13px;font-weight:600;">${esc(i.name || i.id)}</div>
            <div style="font-size:11px;opacity:0.5;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(i.base_url || '')}</div>
          </div>
          <div style="display:flex;gap:4px;flex-shrink:0;">
            <button class="admin-btn-sm intg-edit-btn" data-id="${esc(i.id)}" style="font-size:11px;">Edit</button>
            <button class="admin-btn-sm intg-del-btn" data-id="${esc(i.id)}" style="font-size:11px;opacity:0.6;">Del</button>
          </div>
        </div>
      `).join('');
      listEl.querySelectorAll('.intg-edit-btn').forEach(b => b.addEventListener('click', () => startEdit(b.dataset.id)));
      listEl.querySelectorAll('.intg-del-btn').forEach(b => b.addEventListener('click', () => doDelete(b.dataset.id)));
    } catch (e) { listEl.innerHTML = '<div style="padding:12px;color:var(--red);font-size:12px;">Failed to load</div>'; }
  }

  // Start editing
  async function startEdit(id) {
    editingId = id;
    formTitle.textContent = 'Edit Integration';
    // Fetch full data (with unmasked key from a dedicated edit fetch — we'll just load what we have)
    try {
      const res = await fetch('/api/auth/integrations', { credentials: 'same-origin' });
      const data = await res.json();
      const item = (data.integrations || []).find(i => i.id === id);
      if (!item) return;
      presetSel.value = item.preset || '';
      nameIn.value = item.name || '';
      urlIn.value = item.base_url || '';
      authTypeSel.value = item.auth_type || 'none';
      authHeaderIn.value = item.auth_header || '';
      keyIn.value = ''; // masked — user re-enters if changing
      keyIn.placeholder = item.api_key ? 'Leave blank to keep current' : 'API key or token';
      descIn.value = item.description || '';
      syncAuthRow();
      formCard.style.display = '';
    } catch (e) {}
  }

  // Show add form
  addBtn.addEventListener('click', () => {
    editingId = null;
    formTitle.textContent = 'Add Integration';
    presetSel.value = '';
    nameIn.value = '';
    urlIn.value = '';
    authTypeSel.value = 'header';
    authHeaderIn.value = '';
    keyIn.value = '';
    keyIn.placeholder = 'API key or token';
    descIn.value = '';
    statusEl.textContent = '';
    syncAuthRow();
    formCard.style.display = '';
  });

  cancelBtn.addEventListener('click', () => {
    formCard.style.display = 'none';
    statusEl.textContent = '';
  });

  // Save
  saveBtn.addEventListener('click', async () => {
    const payload = {
      name: nameIn.value.trim(),
      base_url: urlIn.value.trim().replace(/\/+$/, ''),
      auth_type: authTypeSel.value,
      auth_header: authHeaderIn.value.trim(),
      description: descIn.value.trim(),
    };
    if (presetSel.value) payload.preset = presetSel.value;
    if (keyIn.value.trim()) payload.api_key = keyIn.value.trim();
    if (!payload.name) { statusEl.textContent = 'Name required'; statusEl.style.color = 'var(--red)'; return; }
    if (!payload.base_url) { statusEl.textContent = 'URL required'; statusEl.style.color = 'var(--red)'; return; }

    try {
      const url = editingId ? `/api/auth/integrations/${editingId}` : '/api/auth/integrations';
      const method = editingId ? 'PUT' : 'POST';
      const res = await fetch(url, { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload), credentials: 'same-origin' });
      if (res.ok) {
        statusEl.textContent = 'Saved';
        statusEl.style.color = 'var(--green, #98c379)';
        formCard.style.display = 'none';
        await renderList();
        notifyIntegrationsChanged();
      } else {
        const err = await res.json().catch(() => ({}));
        statusEl.textContent = err.detail || 'Save failed';
        statusEl.style.color = 'var(--red)';
      }
    } catch (e) {
      statusEl.textContent = 'Error saving';
      statusEl.style.color = 'var(--red)';
    }
  });

  // Test
  testBtn.addEventListener('click', async () => {
    if (!editingId) { statusEl.textContent = 'Save first, then test'; statusEl.style.color = 'var(--fg)'; return; }
    statusEl.textContent = 'Testing...';
    statusEl.style.color = 'var(--fg)';
    try {
      const res = await fetch(`/api/auth/integrations/${editingId}/test`, { method: 'POST', credentials: 'same-origin' });
      const data = await res.json();
      statusEl.textContent = data.message || (data.ok ? 'OK' : 'Failed');
      statusEl.style.color = data.ok ? 'var(--green, #98c379)' : 'var(--red)';
    } catch (e) {
      statusEl.textContent = 'Connection failed';
      statusEl.style.color = 'var(--red)';
    }
  });

  // Delete
  async function doDelete(id) {
    if (!await window.styledConfirm('Delete this integration?', { confirmText: 'Delete', danger: true })) return;
    try {
      await fetch(`/api/auth/integrations/${id}`, { method: 'DELETE', credentials: 'same-origin' });
      if (editingId === id) { formCard.style.display = 'none'; editingId = null; }
      await renderList();
      notifyIntegrationsChanged();
    } catch (e) {}
  }

  syncAuthRow();
  renderList();
}

/* ══ Unified Integrations ══ */

const INTG_TYPES = {
  api:     { label: 'API',     icon: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>' },
  caldav:  { label: 'CalDAV',  icon: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>' },
  contacts: { label: 'Contacts', icon: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg>' },
  carddav: { label: 'CardDAV', icon: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg>' },
  email:   { label: 'Email',   icon: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="4" width="20" height="16" rx="2"/><path d="m22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7"/></svg>' },
  mcp:     { label: 'MCP',     icon: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2L2 7l10 5 10-5-10-5z"/><path d="M2 17l10 5 10-5"/><path d="M2 12l10 5 10-5"/></svg>' },
  codex:   { label: 'Codex',   icon: '<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><path d="M22.282 9.821a5.985 5.985 0 0 0-.516-4.91 6.046 6.046 0 0 0-6.51-2.9A6.065 6.065 0 0 0 10.696.453a6.023 6.023 0 0 0-5.75 4.172 6.061 6.061 0 0 0-3.946 2.945 6.024 6.024 0 0 0 .742 7.099 5.98 5.98 0 0 0 .516 4.911 6.046 6.046 0 0 0 6.51 2.9A5.996 5.996 0 0 0 13.26 23.547a6.023 6.023 0 0 0 5.75-4.172 6.061 6.061 0 0 0 3.946-2.945 6.024 6.024 0 0 0-.674-6.609zM13.26 21.047a4.508 4.508 0 0 1-2.886-1.041l.143-.082 4.793-2.769a.777.777 0 0 0 .391-.676V10.34l2.026 1.17a.072.072 0 0 1 .039.061v5.596a4.532 4.532 0 0 1-4.506 4.48zM3.968 17.64a4.473 4.473 0 0 1-.537-3.018l.143.086 4.793 2.769a.79.79 0 0 0 .782 0l5.852-3.379v2.34a.072.072 0 0 1-.029.062l-4.845 2.796a4.532 4.532 0 0 1-6.159-1.656zM2.804 7.922a4.49 4.49 0 0 1 2.348-1.973V11.6a.778.778 0 0 0 .391.676l5.852 3.378-2.026 1.17a.072.072 0 0 1-.068 0L4.456 14.03a4.532 4.532 0 0 1-1.652-6.108zm16.423 3.823L13.375 8.367l2.026-1.17a.072.072 0 0 1 .068 0l4.845 2.796a4.525 4.525 0 0 1-.7 8.08V12.42a.778.778 0 0 0-.387-.676zm2.015-3.025l-.143-.086-4.793-2.769a.79.79 0 0 0-.782 0L9.672 9.243V6.903a.072.072 0 0 1 .029-.062l4.845-2.796a4.525 4.525 0 0 1 6.696 4.675zM8.598 12.66L6.57 11.49a.072.072 0 0 1-.039-.061V5.833a4.525 4.525 0 0 1 7.413-3.48l-.143.082-4.793 2.769a.777.777 0 0 0-.391.676l-.019 6.78zm1.1-2.379l2.607-1.505 2.607 1.505v3.01l-2.607 1.505-2.607-1.505z"/></svg>' },
  claude:  { label: 'Claude',  icon: '<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><path d="M17.3041 3.541h-3.6718l6.696 16.918H24Zm-10.6082 0L0 20.459h3.7442l1.3693-3.5527h7.0052l1.3693 3.5528h3.7442L10.5363 3.5409Zm-.3712 10.2232 2.2914-5.9456 2.2914 5.9456Z"/></svg>' },
  // `SET-U-9` (P23-03). A token that is neither agent's was listed nowhere —
  // the companion app's, a script's — so it could be neither seen nor revoked.
  token:   { label: 'API token', icon: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="15" r="4"/><path d="M10.85 12.15 19 4"/><path d="m18 5 2 2"/><path d="m15 8 2 2"/></svg>' },
  // `B1713`. The companion bridge (`companion/`) mints a pairing code for a
  // phone on the LAN; its only door was a bare page at /api/companion/pair.
  phone:   { label: 'Phone', icon: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="6" y="2" width="12" height="20" rx="2"/><line x1="11" y1="18" x2="13" y2="18"/></svg>' },
  vault:   { label: 'Vault',   icon: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>' },
  // `P27-01`. The person's own logins (Settings → Vault) and git hosts
  // (Settings → Git), listed with everything else an agent can reach. Their
  // own panels edit them; this room shows, opens and removes.
  login:   { label: 'Login',   icon: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="7.5" cy="15.5" r="5.5"/><path d="m21 2-9.6 9.6"/><path d="m15.5 7.5 3 3L22 7l-3-3"/></svg>' },
  githost: { label: 'Git',     icon: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="6" cy="5" r="2"/><circle cx="6" cy="19" r="2"/><circle cx="18" cy="9" r="2"/><path d="M6 7v10"/><path d="M18 11c0 4-6 3-11.4 6.4"/></svg>' },
};

// `P27-01`. How a login may be used, in the words Settings → Vault uses.
const LOGIN_USE_WORDS = { ask: 'asks each time', chat: 'asks once per chat', allowed: 'agents may use it' };

// Config shared by the Codex Agent and Claude Agent forms. Both use the same
// scope-gated /api/codex/* backend; this just parameterizes the UI label,
// default token name, and the per-agent install commands.
const AGENT_CONFIGS = {
  codex: {
    label: 'Codex Agent',
    word: 'Codex',
    namePrefix: 'codex agent',
    defaultName: 'Codex Agent',
    pluginPath: '/api/codex/plugin.zip',
    setupDescription: 'Downloads a plugin bundle and registers it.',
    buildSetup: (origin, token) => `export PANTHEON_URL=${origin}
export PANTHEON_API_TOKEN='${token}'
mkdir -p ~/plugins
curl -fsSL -H "Authorization: Bearer $PANTHEON_API_TOKEN" "$PANTHEON_URL/api/codex/plugin.zip" -o /tmp/pantheon-codex-plugin.zip
python3 -m zipfile -e /tmp/pantheon-codex-plugin.zip ~/plugins
python3 - <<'PY'
import json
from pathlib import Path

p = Path.home() / ".agents" / "plugins" / "marketplace.json"
p.parent.mkdir(parents=True, exist_ok=True)
if p.exists():
    data = json.loads(p.read_text())
else:
    data = {"name": "personal", "interface": {"displayName": "Personal"}, "plugins": []}

data.setdefault("name", "personal")
data.setdefault("interface", {}).setdefault("displayName", "Personal")
plugins = data.setdefault("plugins", [])
entry = {
    "name": "pantheon",
    "source": {"source": "local", "path": "./plugins/pantheon"},
    "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
    "category": "Productivity",
}
data["plugins"] = [item for item in plugins if item.get("name") != "pantheon"] + [entry]
p.write_text(json.dumps(data, indent=2) + "\\n")
PY
codex plugin add pantheon@personal
python3 ~/plugins/pantheon/scripts/pantheon_api.py capabilities`,
  },
  claude: {
    label: 'Claude Agent',
    word: 'Claude',
    namePrefix: 'claude agent',
    defaultName: 'Claude Agent',
    pluginPath: '/api/claude/plugin.zip',
    setupDescription: 'Downloads a plugin bundle and registers it.',
    buildSetup: (origin, token) => `export PANTHEON_URL=${origin}
export PANTHEON_API_TOKEN='${token}'
mkdir -p ~/.claude
curl -fsSL -H "Authorization: Bearer $PANTHEON_API_TOKEN" "$PANTHEON_URL/api/claude/plugin.zip" -o /tmp/pantheon-claude-skill.zip
python3 -m zipfile -e /tmp/pantheon-claude-skill.zip ~/.claude/
python3 ~/.claude/skills/pantheon/scripts/pantheon_api.py capabilities`,
  },
};

let _unifiedInited = false;

async function initUnifiedIntegrations() {
  if (_unifiedInited) return;
  _unifiedInited = true;

  const listEl = el('unified-integrations-list');
  const formEl = el('unified-intg-form');
  const addBtn = el('unified-intg-add-btn');
  if (!listEl) return;
  let integrationNotice = '';

  // Hide the "+ Add Integration" button whenever the per-type create form
  // is open so it doesn't compete visually with the in-progress form.
  // Many call sites toggle formEl.style.display directly; observe instead
  // of patching every one of them.
  if (formEl && addBtn && addBtn.parentElement && !formEl._addBtnObserved) {
    formEl._addBtnObserved = true;
    const addBtnWrap = addBtn.parentElement;
    const _syncAddBtnWrap = () => {
      const formOpen = formEl.style.display && formEl.style.display !== 'none';
      addBtnWrap.style.display = formOpen ? 'none' : '';
    };
    new MutationObserver(_syncAddBtnWrap).observe(formEl, { attributes: true, attributeFilter: ['style'] });
    _syncAddBtnWrap();
  }

  function _openEmailSettings() {
    open('email');
  }

  async function fetchAll() {
    // `B1192`. Five of these lists are an admin's — contacts, MCP servers,
    // vault and tokens — and a non-admin's room asked for them and was
    // answered 403 each time. Not asked now; the room shows that person their
    // own (email, calendars, logins, git). `B1573`: and their API connections,
    // which are anyone's to own.
    const admin = await viewerMayAdminister();
    const adminList = (url, empty) => (admin
      ? fetch(url, { credentials: 'same-origin' }).then(r => r.ok ? r.json() : empty).catch(() => empty)
      : Promise.resolve(empty));
    const [apiRes, calRes, cardRes, contactsRes, emailAccountsRes, mcpRes, vaultRes, tokenRes, calendarsRes, loginsRes, gitRes] = await Promise.all([
      fetch('/api/auth/integrations', { credentials: 'same-origin' }).then(r => r.ok ? r.json() : { integrations: [] }).catch(() => ({ integrations: [] })),
      fetch('/api/calendar/config/accounts', { credentials: 'same-origin' }).then(r => r.ok ? r.json() : { accounts: [] }).catch(() => ({ accounts: [] })),
      adminList('/api/contacts/config', {}),
      adminList('/api/contacts/list', { contacts: [], count: 0 }),
      fetch('/api/email/accounts', { credentials: 'same-origin' }).then(r => r.ok ? r.json() : { accounts: [] }).catch(() => ({ accounts: [] })),
      adminList('/api/mcp/servers', []),
      adminList('/api/vault/config', {}),
      adminList('/api/tokens', []),
      fetch('/api/calendar/calendars', { credentials: 'same-origin' }).then(r => r.ok ? r.json() : { calendars: [] }).catch(() => ({ calendars: [] })),
      // `P27-01`. The caller's own: never a password or a token in either answer.
      fetch('/api/vault/mine', { credentials: 'same-origin' }).then(r => r.ok ? r.json() : { items: [] }).catch(() => ({ items: [] })),
      fetch('/api/git', { credentials: 'same-origin' }).then(r => r.ok ? r.json() : { hosts: [] }).catch(() => ({ hosts: [] })),
    ]);
    const items = [];
    // API integrations
    for (const intg of (apiRes.integrations || [])) {
      // `P27-02`: whose it is. Another admin's shared one is read-only here.
      // `B1573`: and a member's own says where it is called from.
      const whose = intg.mine ? (intg.shared ? ' · shared with everyone'
        : (intg.called_from === 'workstation' ? ' · called from your workstation' : ''))
        : (intg.owner ? ` · shared by ${intg.owner}` : ' · shared');
      items.push({ type: 'api', id: intg.id, name: intg.name || 'Unnamed', detail: (intg.base_url || '') + whose, enabled: intg.enabled !== false, data: intg, readOnly: intg.read_only === true });
    }
    // CalDAV — one card per account
    for (const acc of (calRes.accounts || [])) {
      items.push({ type: 'caldav', id: acc.id, name: acc.label || 'Calendar (CalDAV)', detail: acc.url, enabled: true, data: acc });
    }
    // Contacts import first, then the optional CardDAV sync account.
    const contactCount = Number(contactsRes.count || (contactsRes.contacts || []).length || 0);
    if (contactCount > 0) {
      items.push({
        type: 'contacts',
        id: '__contacts__',
        name: 'Contacts Import',
        detail: `${contactCount} contact${contactCount === 1 ? '' : 's'}`,
        enabled: true,
        data: contactsRes,
      });
    }
    if (cardRes.url) {
      items.push({
        type: 'carddav',
        id: '__carddav__',
        name: 'Contacts (CardDAV)',
        detail: cardRes.url,
        enabled: true,
        data: cardRes,
      });
    }
    // Email — one entry per EmailAccount row
    for (const acc of (emailAccountsRes.accounts || [])) {
      const label = acc.name + (acc.is_default ? ' (default)' : '');
      const detail = [acc.from_address || acc.imap_user, acc.imap_host].filter(Boolean).join(' — ');
      items.push({ type: 'email', id: acc.id, name: label, detail, enabled: acc.enabled !== false, data: acc });
    }
    // MCP servers
    const mcpList = Array.isArray(mcpRes) ? mcpRes : (mcpRes.servers || []);
    for (const srv of mcpList) {
      const statusText = srv.needs_oauth ? 'needs auth' : srv.status === 'connected' ? `${srv.enabled_tool_count}/${srv.tool_count} tools` : srv.status === 'error' ? 'error' : 'disconnected';
      items.push({ type: 'mcp', id: srv.id || srv.name, name: srv.name || 'MCP Server', detail: statusText, enabled: srv.is_enabled !== false, data: srv });
    }
    for (const tok of (Array.isArray(tokenRes) ? tokenRes : [])) {
      const scopes = tok.scopes || [];
      const lowerName = (tok.name || '').toLowerCase();
      let agentType = null;
      if (lowerName.startsWith('claude agent')) agentType = 'claude';
      else if (lowerName.startsWith('codex agent')) agentType = 'codex';
      else if (scopes.some(s => String(s || '').startsWith('todos:') || String(s || '').startsWith('email:') || String(s || '').startsWith('documents:'))) {
        // Legacy / un-prefixed scoped tokens fall back to Codex for backwards compat.
        agentType = 'codex';
      }
      const ends = endsText(tok);   // `B2741`
      const detail = `${ends ? `${ends.charAt(0).toUpperCase()}${ends.slice(1)} · ` : ''}${tok.token_prefix || 'token'}... - ${scopes.join(', ') || 'chat'}`;
      if (!agentType) {
        // `SET-U-9` (P23-03): every other token, listed so it can be revoked.
        items.push({ type: 'token', id: tok.id, name: tok.name || 'API token', detail, enabled: !tok.expired, data: tok });
        continue;
      }
      items.push({ type: agentType, id: tok.id, name: tok.name || (agentType === 'claude' ? 'Claude Agent' : 'Codex Agent'), detail, enabled: !tok.expired, data: tok });
    }
    // `P27-01`. Logins the agent signs in with, by name, and the git hosts it
    // pushes to as the person — each with how and when it was last used.
    for (const it of (loginsRes.items || [])) {
      const used = it.last_used_at ? `used ${String(it.last_used_at).slice(0, 10)}${it.last_used_by ? ` by ${it.last_used_by}` : ''}` : 'not used yet';
      const detail = [it.username ? `as ${it.username}` : '', (it.addresses || []).join(', '),
        LOGIN_USE_WORDS[it.use] || LOGIN_USE_WORDS.ask, used, loginsRes.locked ? 'vault locked' : ''].filter(Boolean).join(' · ');
      items.push({ type: 'login', id: it.id, name: it.label, detail, enabled: !loginsRes.locked, data: it });
    }
    for (const h of (gitRes.hosts || [])) {
      items.push({ type: 'githost', id: h.host, name: h.host, detail: `token as ${h.username}${h.since ? ` · set ${String(h.since).slice(0, 10)}` : ''}`, enabled: true, data: h });
    }
    // Vaultwarden removed as an integration option.
    return items;
  }

  function renderCard(item) {
    const t = INTG_TYPES[item.type] || INTG_TYPES.api;
    // `P10-06`. The name is the card's keyboard control. A click anywhere on
    // the card opens the integration's own page — for an MCP server, its tool
    // list and `P8-48`'s wording editor — and the card was a click-only
    // `<div>`, so from a keyboard the only thing on it was Remove (measured
    // 2026-09-27). The card cannot be the button: it holds that Remove button
    // (`P10-02`'s rule). Pressing the name IS a click on the card: it bubbles
    // to the handler in `renderList`, which skips only `.intg-del-btn`.
    //
    // `B951`. Every value from the server goes through the module's `esc` (the
    // canonical `uiModule.esc`): the name and the detail were interpolated raw.
    // They are not ours to trust — an MCP server's name can be set by the agent
    // (`manage_mcp add`), an integration's base URL and a mail or calendar
    // account's label and host by whoever typed them — and the CSP stops a
    // script but not a fake link or form drawn into Settings. The id and the
    // type ride in attributes, so they are escaped too.
    // Static enabled/disabled indicator — same dot every integration
    // type gets. (The clickable glow-on-test variant for email was
    // removed earlier; this matches the API/CalDAV/MCP pattern.)
    const statusDot = item.enabled
      ? '<span style="width:8px;height:8px;border-radius:50%;background:var(--color-success,#50fa7b);flex-shrink:0;--notif-glow:var(--color-success,#50fa7b);animation:cookbook-notif-pulse 2s ease-in-out infinite;" title="Active"></span>'
      : '<span style="width:8px;height:8px;border-radius:50%;background:var(--fg);opacity:0.3;flex-shrink:0" title="Disabled"></span>';
    return `<div class="intg-card" data-intg-id="${esc(item.id)}" data-intg-type="${esc(item.type)}" style="display:flex;align-items:center;gap:10px;padding:8px 10px;border:1px solid var(--border);border-radius:8px;background:color-mix(in srgb, var(--fg) 3%, transparent);margin-bottom:6px;cursor:pointer;transition:all 0.15s;" title="Click to edit">
      <span style="color:var(--accent, var(--red));flex-shrink:0">${t.icon}</span>
      <div style="flex:1;min-width:0">
        <div style="font-size:12px;font-weight:600;display:flex;align-items:center;gap:6px"><button type="button" class="intg-card-open">${esc(item.name)}</button> <span style="font-size:9px;text-transform:uppercase;letter-spacing:0.5px;padding:1px 5px;border:1px solid color-mix(in srgb, var(--accent, var(--red)) 50%, transparent);border-radius:3px;color:var(--accent, var(--red));background:color-mix(in srgb, var(--accent, var(--red)) 12%, transparent);">${t.label}</span></div>
        <div style="font-size:11px;opacity:0.5;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(item.detail || '')}</div>
      </div>
      ${statusDot}
      ${item.readOnly ? '' : `<button class="admin-btn-sm intg-del-btn" data-intg-id="${esc(item.id)}" data-intg-type="${esc(item.type)}" data-intg-name="${esc(item.name || '')}" title="Remove" style="background:none;border:none;padding:4px;cursor:pointer;color:var(--red);opacity:0.55;display:inline-flex;align-items:center;justify-content:center;">
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg>
      </button>`}
    </div>`;
  }

  async function renderList() {
    const items = await fetchAll();
    const noticeHtml = integrationNotice ? `
      <div class="intg-followup-note" style="display:flex;align-items:center;gap:8px;padding:8px 10px;margin-bottom:8px;border:1px solid color-mix(in srgb, var(--accent, var(--red)) 35%, transparent);border-left:3px solid var(--accent, var(--red));border-radius:5px;background:color-mix(in srgb, var(--accent, var(--red)) 8%, transparent);font-size:11px;">
        <span style="flex:1;line-height:1.35">${integrationNotice}</span>
        <button type="button" class="admin-btn-sm intg-open-email-settings" style="white-space:nowrap;">Email settings</button>
      </div>` : '';
    if (items.length === 0) {
      listEl.innerHTML = noticeHtml + '<div style="padding:12px;opacity:0.5;font-size:12px;text-align:center">No integrations yet</div>';
    } else {
      listEl.innerHTML = noticeHtml + items.map(renderCard).join('');
    }
    listEl.querySelector('.intg-open-email-settings')?.addEventListener('click', (e) => {
      e.stopPropagation();
      _openEmailSettings();
    });
    // `B1130`. An admin is told, at the top of the list, when people have sent
    // MCP servers for registration; Review opens Add MCP Server, where they are.
    if (window._isAdmin) {
      fetch('/api/mcp/builds-sent', { credentials: 'same-origin' })
        .then((r) => (r.ok ? r.json() : { sent: [] }))
        .then((d) => {
          listEl.querySelector('.intg-sent-note')?.remove();
          const note = sentNotice(d && d.sent, () => showForm('mcp', 'new'));
          if (note) listEl.prepend(note);
        })
        .catch(() => {});
    }
    // Wire edit clicks
    listEl.querySelectorAll('.intg-card').forEach(card => {
      card.addEventListener('click', (e) => {
        if (e.target.closest('.intg-del-btn')) return;
        const type = card.dataset.intgType;
        const id = card.dataset.intgId;
        // Toggle a class instead of mutating inline borderColor — the
        // inline border shorthand made the reset unreliable, leaving
        // stale accent borders on previously-clicked cards.
        listEl.querySelectorAll('.intg-card.intg-card-active').forEach(c => c.classList.remove('intg-card-active'));
        card.classList.add('intg-card-active');
        showForm(type, id);
      });
    });
    // Wire delete
    listEl.querySelectorAll('.intg-del-btn').forEach(btn => {
      btn.addEventListener('click', async (e) => {
        e.stopPropagation();
        const intgName = btn.dataset.intgName || 'this integration';
        if (!await window.styledConfirm(`Remove "${intgName}"?`, { confirmText: 'Remove', danger: true })) return;
        const type = btn.dataset.intgType;
        const id = btn.dataset.intgId;
        try {
          if (type === 'api') await fetch(`/api/auth/integrations/${id}`, { method: 'DELETE', credentials: 'same-origin' });
          else if (type === 'caldav') await fetch(`/api/calendar/config/accounts/${id}`, { method: 'DELETE', credentials: 'same-origin' });
          else if (type === 'contacts') {
            await fetch('/api/contacts/clear', { method: 'DELETE', credentials: 'same-origin' });
          }
          else if (type === 'carddav') {
            await fetch('/api/contacts/config', { method: 'PUT', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ carddav_url: '', carddav_username: '', carddav_password: '' }) });
          }
          else if (type === 'email') await fetch(`/api/email/accounts/${id}`, { method: 'DELETE', credentials: 'same-origin' });
          else if (type === 'mcp') {
            // `B864`. The server's switched-off tools go with it, and one
            // added again starts with every tool on — the route says which,
            // in its own sentence, and that is shown rather than lost.
            // `B1527`: so do its tool overrides (read-only answers and
            // descriptions), said in the same sentence.
            const r = await fetch(`/api/mcp/servers/${id}`, { method: 'DELETE', credentials: 'same-origin' });
            const out = r.ok ? await r.json().catch(() => ({})) : {};
            const droppedSomething = (out.dropped_disabled_tools || []).length
              || Object.keys(out.dropped_tool_overrides || {}).length;
            if (droppedSomething && out.message) uiModule.showToast(out.message, 9000);
          }
          else if (type === 'codex' || type === 'claude' || type === 'token') await fetch(`/api/tokens/${id}`, { method: 'DELETE', credentials: 'same-origin' });
          else if (type === 'vault') await fetch('/api/vault/logout', { method: 'POST', credentials: 'same-origin' });
          else if (type === 'login') await fetch(`/api/vault/mine/items/${encodeURIComponent(id)}`, { method: 'DELETE', credentials: 'same-origin' });
          else if (type === 'githost') await fetch('/api/git', { method: 'PUT', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ hosts: { [id]: null } }) });
        } catch (_) {}
        formEl.style.display = 'none';
        await renderList();
        notifyIntegrationsChanged();
      });
    });
  }

  function showForm(type, editId) {
    formEl.style.display = '';
    if (type === 'api') showApiForm(editId);
    else if (type === 'caldav') showCalDavForm(editId);
    else if (type === 'contacts' || type === 'carddav') showCardDavForm();
    else if (type === 'email') showEmailForm(editId);
    else if (type === 'mcp') showMcpForm(editId);
    else if (type === 'codex') showAgentForm('codex', editId);
    else if (type === 'claude') showAgentForm('claude', editId);
    else if (type === 'vault') showVaultForm();
    // `SET-U-9`: a token row is listed to be seen and revoked; `B1193`: a new
    // one is made here, with a name, what it may do, and the secret shown once.
    // `B2741`: opening one that exists shows when it ends, and gives it longer.
    else if (type === 'token') { if (editId === 'new') showTokenForm(); else showTokenEnds(editId); }
    else if (type === 'phone') showPhonePairForm();
    // `P27-01`. A login and a git host are edited in their own panels.
    else if (type === 'login') { formEl.style.display = 'none'; open('vault'); }
    else if (type === 'githost') { formEl.style.display = 'none'; open('git'); }
  }

  // ── API token form ──
  // `B1193`. `P23-03` listed every `/api/tokens` row as *API token* with
  // Remove, and the only tokens this room could make were the two agents'. A
  // plain one — the companion app's, a script's, a Prometheus scrape's
  // (`metrics:read`) — is made here: a name, what it may do (the server's own
  // list, `GET /api/tokens/profiles`, rather than a fourth copy of it), and
  // the secret, shown once, because the server keeps only its hash.
  async function showTokenForm() {
    let scopes = ['chat'];
    let days = NO_CHOICES;
    try {
      const r = await fetch('/api/tokens/profiles', { credentials: 'same-origin' });
      if (r.ok) {
        const d = await r.json();
        if (Array.isArray(d.allowed_scopes) && d.allowed_scopes.length) scopes = d.allowed_scopes;
        if (d.days) days = d.days;
      }
    } catch (_) { /* the one scope every token has answers */ }
    const btn = 'display:inline-flex;align-items:center;gap:5px;background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));';
    formEl.innerHTML = `
      <div class="admin-card" style="margin-top:8px">
        <h2 style="font-size:13px;display:flex;align-items:center;gap:6px;"><span style="display:inline-flex;color:var(--accent, var(--red));">${INTG_TYPES.token.icon}</span>API token</h2>
        <div class="settings-col">
          <div class="settings-row"><label class="settings-label" for="uf-token-name">Name</label><input id="uf-token-name" class="settings-input" maxlength="100" placeholder="What will use it: a script, a scrape, a phone"></div>
          <div class="settings-row" style="align-items:flex-start;">
            <span class="settings-label">It may</span>
            <div id="uf-token-scopes" role="group" aria-label="What the token may do" style="display:flex;flex-wrap:wrap;gap:4px 12px;">
              ${scopes.map((s) => `<label style="display:inline-flex;align-items:center;gap:4px;font-size:12px;"><input type="checkbox" class="uf-token-scope" value="${esc(s)}"${s === 'chat' ? ' checked' : ''}>${esc(s)}</label>`).join('')}
            </div>
          </div>
          ${days.choices.length ? `<div class="settings-row"><label class="settings-label" for="uf-token-days">Lasts</label><select id="uf-token-days" class="settings-select">${lastsOptions(days)}</select></div>` : ''}
          <div id="uf-token-reveal" class="settings-row" style="display:none;flex-direction:column;align-items:stretch;gap:4px;">
            <div style="font-size:11px;">Copy it now. It is not shown again: Pantheon keeps only a hash of it.</div>
            <code id="uf-token-value" style="user-select:all;word-break:break-all;font-size:12px;"></code>
          </div>
          <div class="settings-row" style="margin-top:10px;align-items:center;justify-content:flex-end;gap:6px;">
            <span id="uf-token-msg" role="status" style="font-size:11px;flex:1;margin-right:8px"></span>
            <button type="button" class="admin-btn-add" id="uf-token-create" style="${btn}font-weight:600;">Create</button>
            <button type="button" class="admin-btn-add" id="uf-token-cancel" style="${btn}">Close</button>
          </div>
        </div>
      </div>`;
    const msg = el('uf-token-msg');
    const say = (text, bad) => { msg.textContent = text; msg.style.color = bad ? 'var(--red)' : ''; };
    el('uf-token-cancel').addEventListener('click', () => { formEl.style.display = 'none'; formEl.innerHTML = ''; });
    const create = el('uf-token-create');
    create.addEventListener('click', async () => {
      const name = el('uf-token-name').value.trim();
      if (!name) { say('Give it a name, so you can tell it apart when you revoke it.', true); return; }
      const chosen = [...formEl.querySelectorAll('.uf-token-scope')].filter((c) => c.checked).map((c) => c.value);
      if (!chosen.length) { say('Choose at least one thing it may do.', true); return; }
      create.disabled = true;
      const fd = new FormData();
      fd.append('name', name);
      fd.append('scopes', chosen.join(','));
      const lasts = el('uf-token-days');
      if (lasts) fd.append('expires_in_days', lasts.value);
      try {
        const r = await fetch('/api/tokens', { method: 'POST', credentials: 'same-origin', body: fd });
        if (!r.ok) {
          say((await readRefusal(r, 'Not created.')).sentence, true);
          create.disabled = false;
          return;
        }
        const d = await r.json();
        el('uf-token-value').textContent = d.token || '';
        el('uf-token-reveal').style.display = 'flex';
        create.style.display = 'none';
        el('uf-token-name').disabled = true;
        if (lasts) lasts.disabled = true;
        formEl.querySelectorAll('.uf-token-scope').forEach((c) => { c.disabled = true; });
        say(`Created "${d.name || name}". It may: ${(d.scopes || chosen).join(', ')}.${d.expires_at ? ` It ${endsText(d)}.` : ''}`);
        await renderList();
      } catch (e) {
        say('Not created: Pantheon did not answer.', true);
        create.disabled = false;
      }
    });
  }

  // `B2741`. One token that exists: what it may do, when it ends, and longer.
  async function showTokenEnds(id) {
    const [tokens, days] = await Promise.all([
      fetch('/api/tokens', { credentials: 'same-origin' }).then((r) => (r.ok ? r.json() : [])).catch(() => []),
      tokenDays(),
    ]);
    const tok = tokens.find((t) => String(t.id) === String(id));
    if (!tok) { formEl.style.display = 'none'; return; }
    formEl.innerHTML = `
      <div class="admin-card" style="margin-top:8px">
        <h2 style="font-size:13px;display:flex;align-items:center;gap:6px;"><span style="display:inline-flex;color:var(--accent, var(--red));">${INTG_TYPES.token.icon}</span>${esc(tok.name || 'API token')}</h2>
        <div class="settings-col">
          <div class="settings-row"><span class="settings-label">It may</span><span style="font-size:12px;">${esc((tok.scopes || []).join(', ') || 'chat')}</span></div>
          ${endsRow(tok, days)}
          <div class="settings-row" style="margin-top:10px;align-items:center;justify-content:flex-end;gap:6px;">
            <span id="uf-token-msg" role="status" style="font-size:11px;flex:1;margin-right:8px"></span>
            <button type="button" class="admin-btn-add" id="uf-token-cancel" style="display:inline-flex;align-items:center;gap:5px;background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));">Close</button>
          </div>
        </div>
      </div>`;
    const msg = el('uf-token-msg');
    el('uf-token-cancel').addEventListener('click', () => { formEl.style.display = 'none'; formEl.innerHTML = ''; });
    wireEnds(formEl, tok, (text, bad) => { msg.textContent = text; msg.style.color = bad ? 'var(--red)' : ''; }, renderList);
  }

  async function tokenDays() {
    try {
      const r = await fetch('/api/tokens/profiles', { credentials: 'same-origin' });
      if (r.ok) return (await r.json()).days || NO_CHOICES;
    } catch (_) { /* no menu, then: the date still shows */ }
    return NO_CHOICES;
  }

  // ── Pair a phone ──
  // `B1713`. `POST /api/companion/pair?format=json` was built for "an in-app
  // pairing screen" and nothing in the app called it: the only way to pair
  // was to type /api/companion/pair into the address bar. Here: one press
  // mints the code (a chat-scoped token, listed above as an API token so it
  // can be revoked), and the QR and the details the phone needs are shown
  // once. The server says which address it advertises; nothing is guessed.
  function showPhonePairForm() {
    const btn = 'display:inline-flex;align-items:center;gap:5px;background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));';
    formEl.innerHTML = `
      <div class="admin-card" style="margin-top:8px">
        <h2 style="font-size:13px;display:flex;align-items:center;gap:6px;"><span style="display:inline-flex;color:var(--accent, var(--red));">${INTG_TYPES.phone.icon}</span>Pair a phone</h2>
        <div class="settings-col">
          <div class="admin-toggle-sub">Makes a one-time pairing code for the Pantheon companion app on a phone on this network. The code is a token that may chat as you. It is listed here as an API token, so you can revoke it like any other.</div>
          <div id="uf-pair-result" style="display:none;flex-direction:column;align-items:center;gap:8px;margin-top:10px;">
            <img id="uf-pair-qr" alt="Pairing QR code" width="220" height="220" style="display:none;background:#fff;padding:8px;border-radius:8px;">
            <div id="uf-pair-noqr" class="admin-toggle-sub" style="display:none;">No QR code could be drawn here. Enter the details below in the app instead.</div>
            <dl id="uf-pair-details" style="display:grid;grid-template-columns:auto 1fr;gap:4px 10px;margin:0;font-size:12px;width:100%;"></dl>
            <div class="admin-toggle-sub">Shown once. Pantheon keeps only a hash of the token. The phone must reach this address, so Pantheon has to listen on your network, not only on this computer.</div>
          </div>
          <div class="settings-row" style="margin-top:10px;align-items:center;justify-content:flex-end;gap:6px;">
            <span id="uf-pair-msg" role="status" style="font-size:11px;flex:1;margin-right:8px"></span>
            <button type="button" class="admin-btn-add" id="uf-pair-create" style="${btn}font-weight:600;">Make a pairing code</button>
            <button type="button" class="admin-btn-add" id="uf-pair-cancel" style="${btn}">Close</button>
          </div>
        </div>
      </div>`;
    const msg = el('uf-pair-msg');
    const say = (text, bad) => { msg.textContent = text; msg.style.color = bad ? 'var(--red)' : ''; };
    el('uf-pair-cancel').addEventListener('click', () => { formEl.style.display = 'none'; formEl.innerHTML = ''; });
    const create = el('uf-pair-create');
    create.addEventListener('click', async () => {
      create.disabled = true;
      say('');
      try {
        const r = await fetch('/api/companion/pair?format=json', { method: 'POST', credentials: 'same-origin' });
        if (!r.ok) {
          say((await readRefusal(r, 'No code was made.')).sentence, true);
          create.disabled = false;
          return;
        }
        const d = await r.json();
        const qr = el('uf-pair-qr');
        if (typeof d.qr === 'string' && d.qr.startsWith('data:image/png;base64,')) {
          qr.src = d.qr; qr.style.display = '';
        } else {
          el('uf-pair-noqr').style.display = '';
        }
        const others = Array.isArray(d.hosts) ? d.hosts.filter((h) => h && h !== d.host) : [];
        const rows = [['Address', d.host], ['Port', d.port], ['Token', d.token]];
        if (others.length) rows.push(['Also answers on', others.join(', ')]);
        el('uf-pair-details').innerHTML = rows.map(([k, v]) =>
          `<dt style="opacity:0.6;">${esc(k)}</dt><dd style="margin:0;"><code style="user-select:all;word-break:break-all;">${esc(String(v ?? ''))}</code></dd>`).join('');
        el('uf-pair-result').style.display = 'flex';
        create.style.display = 'none';
        say('Scan it with the companion app.');
        await renderList();
      } catch (e) {
        say('No code was made: Pantheon did not answer.', true);
        create.disabled = false;
      }
    });
  }

  // ── API form ──
  async function showApiForm(editId) {
    let presets = {};
    try {
      const r = await fetch('/api/auth/integrations/presets', { credentials: 'same-origin' });
      if (r.ok) { const d = await r.json(); presets = d.presets || {}; }
    } catch (_) {}
    const presetEntries = Object.entries(presets);
    // Same `?` hint helper as the email form. Native title tooltip,
    // tabbable for keyboard users. Inline-styled so it doesn't need
    // a CSS dependency.
    const _apiHint = (tip) =>
      `<span class="uf-hint" title="${esc(tip.replace(/<[^>]+>/g, ''))}" aria-label="${esc(tip.replace(/<[^>]+>/g, ''))}" tabindex="0" `
      + `style="display:inline-block;width:13px;height:13px;border-radius:50%;`
      + `border:1px solid currentColor;font-size:9px;line-height:11px;text-align:center;`
      + `opacity:0.45;margin-left:5px;cursor:help;vertical-align:1px;font-weight:600;">?</span>`;
    // Real <select> instead of <datalist>: datalists are silently
    // suppressed in Firefox when autocomplete="off" is on the input,
    // and they're patchy on mobile browsers. A native select renders
    // the same everywhere and makes the available options visible
    // without needing the user to type.
    const sortedPresets = presetEntries.sort((a, b) => (a[1].name || a[0]).localeCompare(b[1].name || b[0]));
    const selectOpts = sortedPresets
      .map(([k, p]) => `<option value="${k}">${esc(p.name || k)}</option>`)
      .join('');
    // Letter-in-brand-color logo for each API preset; outline plug icon for
    // "Custom (no preset)". Matches the email-provider dropdown pattern.
    const _apiLetter = (letter, bg) => `<svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true" style="flex-shrink:0"><circle cx="12" cy="12" r="11" fill="${bg}"/><text x="12" y="16.5" font-size="13" font-weight="700" text-anchor="middle" fill="#fff" font-family="system-ui,sans-serif">${letter}</text></svg>`;
    const _apiCustomIco = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="flex-shrink:0;opacity:0.7"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>';
    const API_PRESET_LOGO = {
      miniflux:        _apiLetter('M', '#214c87'),
      gitea:           _apiLetter('G', '#609926'),
      linkding:        _apiLetter('L', '#1f2937'),
      home_assistant:  _apiLetter('H', '#41bdf5'),
      ntfy:            _apiLetter('n', '#317f43'),
      vaultwarden:     _apiLetter('V', '#175ddc'),
      freshrss:        _apiLetter('R', '#ef6c00'),
    };
    const _apiIconFor = (k) => {
      if (!k) return _apiCustomIco;
      if (API_PRESET_LOGO[k]) return API_PRESET_LOGO[k];
      const first = (presets[k]?.name || k).trim().charAt(0).toUpperCase() || '?';
      return _apiLetter(first, '#6b7280');
    };
    const _apiRows = [['', 'Custom (no preset)'], ...sortedPresets.map(([k, p]) => [k, p.name || k])]
      .map(([k, label]) => `<button type="button" class="ufapi-option" data-value="${esc(k)}" style="display:flex;align-items:center;gap:10px;width:100%;padding:8px 10px;background:transparent;border:0;color:var(--fg);font:inherit;cursor:pointer;text-align:left;">${_apiIconFor(k)}<span>${esc(label)}</span></button>`).join('');
    formEl.innerHTML = `
      <div class="admin-card" style="margin-top:8px">
        <h2 style="font-size:13px;display:flex;align-items:center;gap:6px;"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="color:var(--accent, var(--red));flex-shrink:0;"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>API Integration</h2>
        <div class="settings-col">
          <div class="settings-row"><label class="settings-label">Preset</label>
            <div style="position:relative;flex:1;min-width:0;">
              <select id="uf-api-preset" tabindex="-1" aria-hidden="true" style="position:absolute;width:1px;height:1px;opacity:0;pointer-events:none;"><option value="">Custom (no preset)</option>${selectOpts}</select>
              <button type="button" id="uf-api-preset-trigger" class="settings-select" style="display:flex;align-items:center;gap:10px;cursor:pointer;text-align:left;width:100%;padding-right:24px;position:relative;">
                <span class="ufapi-icon" style="display:inline-flex;align-items:center;">${_apiCustomIco}</span>
                <span class="ufapi-label" style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">Custom (no preset)</span>
                <span aria-hidden="true" style="position:absolute;right:8px;top:50%;transform:translateY(-50%);opacity:0.5;font-size:10px;pointer-events:none;">▾</span>
              </button>
              <div id="uf-api-preset-menu" style="display:none;position:absolute;top:calc(100% + 2px);left:0;right:0;z-index:1000;background:var(--panel);border:1px solid var(--border);border-radius:6px;max-height:340px;overflow-y:auto;box-shadow:0 6px 18px rgba(0,0,0,0.25);">${_apiRows}</div>
            </div>
          </div>
          <div class="settings-row"><label class="settings-label">Name</label><input id="uf-api-name" class="settings-input" placeholder="My Service"></div>
          <div class="settings-row"><label class="settings-label">Base URL</label><input id="uf-api-url" class="settings-input" placeholder="http://localhost:8080"></div>
          <div id="uf-api-ntfy-hint" style="display:none;font-size:11px;line-height:1.35;opacity:0.68;margin:-2px 0 2px 106px;"></div>
          <div class="settings-row"><label class="settings-label">Auth${_apiHint('How this service expects the credential to be sent. <b>Bearer</b> = sends "Authorization: Bearer YOUR_KEY" (most modern APIs, ntfy, OpenAI-style). <b>Header</b> = sends YOUR_KEY verbatim under a header name you choose (Miniflux uses X-Auth-Token). <b>Basic</b> = HTTP basic auth (user:pass). <b>None</b> = the API is open / no auth.')}</label><select id="uf-api-auth" class="settings-input"><option value="bearer">Bearer (most common)</option><option value="header">Header</option><option value="basic">Basic</option><option value="none">None</option></select></div>
          <div class="settings-row" id="uf-api-header-row"><label class="settings-label">Header${_apiHint('The HTTP header name the key goes under (Miniflux: X-Auth-Token; most others: Authorization). Only used when Auth = Header.')}</label><input id="uf-api-header" class="settings-input" placeholder="X-Auth-Token"></div>
          <div class="settings-row"><label class="settings-label">API Key${_apiHint('The secret token the service issued you (generated in its admin panel / settings). Used to prove your identity on each request. Required for any Auth mode except None.')}</label><input id="uf-api-key" class="settings-input" type="password" placeholder="Token/key"></div>
          <div class="settings-row" id="uf-api-shared-row"><label class="settings-label" for="uf-api-shared">Shared</label><label style="display:flex;align-items:center;gap:6px;flex:1;min-width:0;font-size:12px;"><input type="checkbox" id="uf-api-shared" aria-describedby="uf-api-shared-sub"><span id="uf-api-shared-sub">Everyone on this server may use it — their agents, reminders and briefs — and only you can change it. Off: yours alone.</span></label></div>
          <div id="uf-api-readonly" class="admin-toggle-sub" role="note" hidden></div>
          <div class="settings-row" style="margin-top:10px;align-items:center;justify-content:flex-end;gap:6px;">
            <span id="uf-api-msg" style="font-size:11px;flex:1;margin-right:8px"></span>
            <button class="admin-btn-add" id="uf-api-test" style="display:inline-flex;align-items:center;gap:5px;background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));">Test</button>
            <button class="admin-btn-add" id="uf-api-save" style="display:inline-flex;align-items:center;gap:5px;background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));font-weight:600;">Save</button>
            <button class="admin-btn-add" id="uf-api-cancel" style="display:inline-flex;align-items:center;gap:5px;background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));">Cancel</button>
          </div>
        </div>
      </div>`;
    // Custom preset dropdown wire-up (hidden select stays as data source).
    (() => {
      const trig = el('uf-api-preset-trigger');
      const menu = el('uf-api-preset-menu');
      const sel = el('uf-api-preset');
      if (!trig || !menu || !sel) return;
      const lbl = trig.querySelector('.ufapi-label');
      const ico = trig.querySelector('.ufapi-icon');
      const _setFromKey = (k) => {
        const row = menu.querySelector(`.ufapi-option[data-value="${k}"]`);
        const text = row?.querySelector('span')?.textContent || 'Custom (no preset)';
        if (lbl) lbl.textContent = text;
        if (ico) ico.innerHTML = _apiIconFor(k);
      };
      // Menu is reused (hidden, not recreated). close() hides it and tears down
      // its outside-click listener + Escape-stack entry; bindMenuDismiss is
      // re-registered fresh on each open (see _open).
      let _close = () => { menu.style.display = 'none'; };
      const _open = () => {
        menu.style.display = 'block';
        const tRect = trig.getBoundingClientRect();
        const mRect = menu.getBoundingClientRect();
        const below = window.innerHeight - tRect.bottom;
        const above = tRect.top;
        if (mRect.height > below && above > below) { menu.style.top = 'auto'; menu.style.bottom = 'calc(100% + 2px)'; }
        else { menu.style.top = 'calc(100% + 2px)'; menu.style.bottom = 'auto'; }
        _close = bindMenuDismiss(menu, () => { menu.style.display = 'none'; }, (ev) => !menu.contains(ev.target) && ev.target !== trig);
      };
      trig.addEventListener('click', (e) => { e.stopPropagation(); menu.style.display === 'block' ? _close() : _open(); });
      menu.querySelectorAll('.ufapi-option').forEach(btn => {
        btn.addEventListener('mouseenter', () => { btn.style.background = 'color-mix(in srgb, var(--fg) 8%, transparent)'; });
        btn.addEventListener('mouseleave', () => { btn.style.background = 'transparent'; });
        btn.addEventListener('click', (e) => {
          e.stopPropagation();
          const k = btn.dataset.value || '';
          sel.value = k;
          _setFromKey(k);
          _close();
          sel.dispatchEvent(new Event('change', { bubbles: true }));
        });
      });
      _setFromKey(sel.value || '');
    })();

    const preset = el('uf-api-preset'), name = el('uf-api-name'), url = el('uf-api-url'), auth = el('uf-api-auth'), header = el('uf-api-header'), key = el('uf-api-key'), ntfyHint = el('uf-api-ntfy-hint');
    const shared = el('uf-api-shared');
    let _editId = editId && editId !== 'new' ? editId : null;
    const note = el('uf-api-readonly');
    const say = (text) => { if (note) { note.textContent = text; note.hidden = !text; } };
    let listing = null;
    try {
      const r = await fetch('/api/auth/integrations', { credentials: 'same-origin' });
      listing = r.ok ? await r.json() : null;
    } catch (_) {}
    // `B1573`. Only someone the server calls for shares a connection; a
    // member's is theirs alone, called from their workstation.
    if (listing && listing.may_share === false) {
      const row = el('uf-api-shared-row');
      if (row) row.hidden = true;
      if (!_editId) say('Yours alone: your agents call it from your workstation, and the server makes no request for it.');
    }
    // Load existing
    if (_editId && listing) {
      const item = (listing.integrations || []).find(i => i.id === _editId);
      if (item) {
        name.value = item.name || ''; url.value = item.base_url || ''; auth.value = item.auth_type || 'none'; header.value = item.auth_header || '';
        if (shared) shared.checked = item.shared === true;
        // `P27-02`. Another person's shared connection: theirs to change,
        // so the form says whose and offers Test only.
        if (item.read_only) {
          [preset, name, url, auth, header, key, shared].forEach((f) => { if (f) f.disabled = true; });
          const trig = el('uf-api-preset-trigger');
          if (trig) trig.disabled = true;
          // `B1573`: a member's agents do not call a shared one, and the
          // server tests it only for an admin.
          say(item.your_agents
            ? `Shared by ${item.owner || 'an admin'}: you and your agents may use it; only ${item.owner || 'they'} can change or remove it.`
            : `Shared by ${item.owner || 'an admin'}: the server uses it for reminders and briefs. Your agents call only your own connections, from your workstation. Only ${item.owner || 'they'} can change or remove it.`);
          el('uf-api-save').hidden = true;
          if (!item.your_agents) el('uf-api-test').hidden = true;
        } else if (item.called_from === 'workstation') {
          say(item.your_agents
            ? 'Yours alone: your agents call it from your workstation, and the server makes no request for it. Test asks it from there too.'
            : 'Yours alone, called from your workstation — and this account has none turned on, so your agents cannot call it yet. Ask an admin for one.');
        }
      }
    }
    // Native <select>: the option `value` is the preset key directly, so
    // no typed-name → key lookup is needed (datalist-era leftover).
    const _applyPreset = () => {
      const p = presets[preset.value];
      const isNtfy = preset.value === 'ntfy' || (p && (p.name || '').toLowerCase() === 'ntfy');
      const isUrlAuth = preset.value === 'discord_webhook'; // secret embedded in URL — no key/auth fields needed
      if (ntfyHint) {
        ntfyHint.style.display = isNtfy ? 'block' : 'none';
        if (isNtfy) {
          ntfyHint.innerHTML = 'Enter the ntfy server URL Pantheon can reach. Examples: <code>http://127.0.0.1:8091</code>, <code>http://100.x.y.z:8091</code>, or <code>https://ntfy.example.com</code>.';
        }
      }
      if (url) {
        url.placeholder = isNtfy ? 'http://127.0.0.1:8091' : isUrlAuth ? 'https://discord.com/api/webhooks/...' : 'http://localhost:8080';
      }
      // For presets that embed the secret in the URL, hide auth/key/header rows
      // so users aren't confused into thinking they need to fill them in.
      const keyRow = key?.closest('.settings-row');
      const authRow = auth?.closest('.settings-row');
      const headerRow = el('uf-api-header-row');
      if (keyRow) keyRow.style.display = isUrlAuth ? 'none' : '';
      if (authRow) authRow.style.display = isUrlAuth ? 'none' : '';
      if (headerRow) headerRow.style.display = isUrlAuth ? 'none' : '';
      if (!p) return;
      name.value = p.name || '';
      auth.value = p.auth_type || 'none';
      header.value = p.auth_header || '';
    };
    preset.addEventListener('change', _applyPreset);
    _applyPreset();
    el('uf-api-cancel').addEventListener('click', () => { formEl.style.display = 'none'; });
    el('uf-api-save').addEventListener('click', async () => {
      const presetKey = preset.value || undefined;
      const nameValue = name.value.trim();
      const urlValue = url.value.trim();
      if (!nameValue) { el('uf-api-msg').textContent = 'Name required'; el('uf-api-msg').style.color = 'var(--red)'; return; }
      if (!urlValue) { el('uf-api-msg').textContent = 'Base URL required'; el('uf-api-msg').style.color = 'var(--red)'; return; }
      const body = { name: nameValue, base_url: urlValue, auth_type: auth.value, auth_header: header.value, preset: presetKey };
      if (key.value) body.api_key = key.value;
      if (shared) body.shared = shared.checked === true;   // `P27-02`
      try {
        const u = _editId ? `/api/auth/integrations/${_editId}` : '/api/auth/integrations';
        const m = _editId ? 'PUT' : 'POST';
        const r = await fetch(u, { method: m, credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
        if (!r.ok) {
          // `P27-02`: the server's sentence (whose it is), not "Failed".
          const err = await r.json().catch(() => ({}));
          el('uf-api-msg').textContent = (typeof err.detail === 'string' && err.detail) || 'Failed';
          el('uf-api-msg').style.color = 'var(--red)';
          return;
        }
        const saved = await r.json().catch(() => null);
        // If this was a create, capture the new ID so Test works
        // immediately without needing a form reopen. The POST response
        // shape is {ok, integration: {id, ...}} — saved.id at the top
        // level would silently miss, leaving Test perpetually stuck on
        // "Save first" until the form was reopened.
        if (!_editId && saved) _editId = saved.integration?.id || saved.id;
        el('uf-api-msg').textContent = 'Saved'; el('uf-api-msg').style.color = 'var(--green,#50fa7b)';
        await renderList();
        notifyIntegrationsChanged();
      } catch (_) { el('uf-api-msg').textContent = 'Failed'; el('uf-api-msg').style.color = 'var(--red)'; }
    });
    el('uf-api-test').addEventListener('click', async () => {
      if (!_editId) { el('uf-api-msg').textContent = 'Save first'; return; }
      try {
        const r = await fetch(`/api/auth/integrations/${_editId}/test`, { method: 'POST', credentials: 'same-origin' });
        const d = await r.json();
        // Backend returns {ok: bool, message: str}
        if (d.ok) {
          el('uf-api-msg').textContent = d.message || 'Connected';
          el('uf-api-msg').style.color = 'var(--green,#50fa7b)';
        } else {
          el('uf-api-msg').textContent = (d.message || d.error || d.detail || `HTTP ${r.status}`).slice(0, 360);
          el('uf-api-msg').style.color = 'var(--red)';
        }
      } catch (e) { el('uf-api-msg').textContent = 'Error: ' + e.message; el('uf-api-msg').style.color = 'var(--red)'; }
    });
  }

  // ── CalDAV form (supports add + edit per account) ──
  async function showCalDavForm(editId) {
    const isNew = !editId || editId === 'new';
    formEl.innerHTML = `
      <div class="admin-card" style="margin-top:8px">
        <h2 style="font-size:13px;display:flex;align-items:center;gap:6px;"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="color:var(--accent, var(--red));flex-shrink:0;"><rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>${isNew ? 'Add CalDAV Calendar' : 'Edit CalDAV Calendar'}</h2>
        <div class="settings-col">
          <div class="settings-row"><label class="settings-label">Label</label><input id="uf-caldav-label" class="settings-input" placeholder="e.g. Work, Personal"></div>
          <div class="settings-row"><label class="settings-label">Server URL</label><input id="uf-caldav-url" class="settings-input" placeholder="https://www.google.com/calendar/dav/you@gmail.com/user/"></div>
          <div class="settings-row"><label class="settings-label">Username</label><input id="uf-caldav-user" class="settings-input" placeholder="you@example.com"></div>
          <div class="settings-row"><label class="settings-label">Password</label><input id="uf-caldav-pass" class="settings-input" type="password" placeholder="${isNew ? '' : 'Leave blank to keep existing'}"></div>
          <div class="settings-row" style="margin-top:10px;align-items:center;justify-content:flex-end;gap:6px;">
            <span id="uf-caldav-msg" style="font-size:11px;flex:1;margin-right:8px"></span>
            <button class="admin-btn-add" id="uf-caldav-test" style="display:inline-flex;align-items:center;gap:5px;background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));">Test</button>
            <button class="admin-btn-add" id="uf-caldav-save" style="display:inline-flex;align-items:center;gap:5px;background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));font-weight:600;">Save</button>
            <button class="admin-btn-add" id="uf-caldav-cancel" style="display:inline-flex;align-items:center;gap:5px;background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));">Cancel</button>
          </div>
        </div>
      </div>`;

    if (!isNew) {
      try {
        const r = await fetch('/api/calendar/config/accounts', { credentials: 'same-origin' });
        const d = await r.json();
        const acc = (d.accounts || []).find(a => a.id === editId);
        if (acc) {
          el('uf-caldav-label').value = acc.label || '';
          el('uf-caldav-url').value = acc.url || '';
          el('uf-caldav-user').value = acc.username || '';
        }
      } catch (_) {}
    }

    el('uf-caldav-cancel').addEventListener('click', () => { formEl.style.display = 'none'; });

    const _runCalDavTest = async () => {
      const body = {
        url: el('uf-caldav-url').value.trim(),
        username: el('uf-caldav-user').value.trim(),
        password: el('uf-caldav-pass').value,
      };
      if (!isNew && !body.password) body.account_id = editId;
      try {
        const r = await fetch('/api/calendar/test', {
          method: 'POST', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        });
        return await r.json();
      } catch (e) {
        return { ok: false, error: 'Network error: ' + e.message };
      }
    };

    const _setCalDavMsg = (text, ok) => {
      const msg = el('uf-caldav-msg');
      msg.textContent = text;
      msg.style.color = ok ? 'var(--green, #50fa7b)' : 'var(--red)';
    };

    el('uf-caldav-save').addEventListener('click', async () => {
      _setCalDavMsg('Testing…', true);
      el('uf-caldav-msg').style.color = '';
      const d = await _runCalDavTest();
      if (!d.ok) {
        _setCalDavMsg(d.error || 'Connection failed — not saved', false);
        return;
      }
      try {
        const payload = {
          label: el('uf-caldav-label').value.trim(),
          url: el('uf-caldav-url').value.trim(),
          username: el('uf-caldav-user').value.trim(),
          password: el('uf-caldav-pass').value,
        };
        let resp;
        if (isNew) {
          resp = await fetch('/api/calendar/config/accounts', {
            method: 'POST', credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
          });
        } else {
          resp = await fetch(`/api/calendar/config/accounts/${editId}`, {
            method: 'PUT', credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
          });
        }
        if (!resp.ok) {
          const err = await resp.json().catch(() => ({}));
          _setCalDavMsg(err.detail || 'Save failed', false);
          return;
        }
        _setCalDavMsg('Saved', true);
        formEl.style.display = 'none';
        await renderList();
        notifyIntegrationsChanged();
      } catch (_) {
        _setCalDavMsg('Save failed', false);
      }
    });

    el('uf-caldav-test').addEventListener('click', async () => {
      _setCalDavMsg('Testing…', true);
      el('uf-caldav-msg').style.color = '';
      const d = await _runCalDavTest();
      _setCalDavMsg(d.ok ? 'Connected' : (d.error || 'Failed'), d.ok);
    });
  }

  // ── CardDAV form + contacts manager ──
  async function showCardDavForm() {
    // H07. Which layer each CardDAV field came from. This exists because the
    // fix it accompanies is otherwise indistinguishable from a broken delete:
    // before H07, Remove wrote three empty strings and the reader took them as
    // real values, so an operator's env credentials died silently. Now blank
    // means unset and the environment answers again — which means pressing
    // Remove on a host that sets CARDDAV_URL leaves the field populated. That
    // is correct (a web form cannot unset a variable in the server's process
    // environment) and it is baffling without a sentence saying so.
    // textContent throughout: this renders a server-supplied value.
    function _renderCarddavEnvNote(sources) {
      const note = el('uf-carddav-env-note');
      if (!note) return;
      const LABELS = {
        carddav_url: 'URL',
        carddav_username: 'Username',
        carddav_password: 'Password',
      };
      const fromEnv = Object.keys(LABELS).filter((k) => (sources || {})[k] === 'environment');
      if (!fromEnv.length) { note.style.display = 'none'; note.textContent = ''; return; }
      const names = fromEnv.map((k) => LABELS[k]);
      const list = names.length === 1
        ? names[0]
        : names.slice(0, -1).join(', ') + ' and ' + names[names.length - 1];
      note.textContent = list + (names.length === 1 ? ' comes' : ' come')
        + ' from this server\u2019s environment. Saving a value here overrides it;'
        + ' Remove clears what is saved and the environment answers again.';
      note.style.display = '';
    }

    formEl.innerHTML = `
      <div class="admin-card" style="margin-top:8px">
        <h2 style="font-size:13px;display:flex;align-items:center;gap:6px;"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="color:var(--accent, var(--red));flex-shrink:0;"><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg>Contacts (CardDAV)</h2>
        <div class="settings-col">
          <div class="settings-row"><label class="settings-label">URL</label><input id="uf-carddav-url" class="settings-input" placeholder="http://localhost:5232/user/contacts/"></div>
          <div class="settings-row"><label class="settings-label">Username</label><input id="uf-carddav-user" class="settings-input"></div>
          <div class="settings-row"><label class="settings-label">Password</label><input id="uf-carddav-pass" class="settings-input" type="password"></div>
          <div id="uf-carddav-env-note" class="settings-row" style="display:none;font-size:11px;opacity:0.65;line-height:1.4;margin-top:2px;"></div>
          <div class="settings-row" style="margin-top:10px;align-items:center;justify-content:flex-end;gap:6px;">
            <span id="uf-carddav-msg" style="font-size:11px;flex:1;margin-right:8px"></span>
            <button class="admin-btn-add" id="uf-carddav-save" style="display:inline-flex;align-items:center;gap:5px;background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));font-weight:600;">
              <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>
              Save
            </button>
            <button class="admin-btn-add" id="uf-carddav-cancel" style="display:inline-flex;align-items:center;gap:5px;background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));">
              <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
              Cancel
            </button>
          </div>
        </div>
      </div>
      <div class="admin-card contacts-manager" style="margin-top:8px">
        <div style="display:flex;align-items:center;gap:8px;margin-bottom:6px;">
          <h2 style="font-size:13px;margin:0;display:flex;align-items:center;gap:6px;"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="color:var(--accent, var(--red));flex-shrink:0;"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>Contacts Import <span id="cm-count" style="opacity:0.5;font-weight:normal;font-size:11px;"></span></h2>
          <button class="admin-btn-sm" id="cm-import-btn" style="margin-left:auto;">Import</button>
          <button class="admin-btn-sm" id="cm-export-vcf-btn">Export .vcf</button>
          <button class="admin-btn-sm" id="cm-export-csv-btn">Export .csv</button>
          <button class="admin-btn-sm" id="cm-add-toggle">+ Add</button>
          <input type="file" id="cm-import-file" accept=".vcf,.csv,text/vcard,text/csv" multiple style="display:none">
        </div>
        <div id="cm-add-row" class="contacts-add-row" style="display:none;flex-direction:column;gap:4px;">
          <input id="cm-add-name" class="settings-input" placeholder="Name">
          <input id="cm-add-email" class="settings-input" placeholder="email@example.com">
          <input id="cm-add-phone" class="settings-input" placeholder="Phone (optional)">
          <input id="cm-add-address" class="settings-input" placeholder="Address (optional)">
          <div style="display:flex;gap:6px;justify-content:flex-end;"><button class="admin-btn-sm" id="cm-add-save">Save</button></div>
        </div>
        <input type="text" id="cm-search" class="settings-input" placeholder="Search contacts (name, email, phone, address)" style="margin-top:6px;">
        <div id="cm-list" class="contacts-list"><div style="opacity:0.4;font-size:11px;padding:8px 2px;">Loading…</div></div>
      </div>`;
    try {
      const r = await fetch('/api/contacts/config', { credentials: 'same-origin' }); const d = await r.json();
      el('uf-carddav-url').value = d.url || ''; el('uf-carddav-user').value = d.username || '';
      // Server masks the password as '***' when one is saved (or '' when
      // none). Surface that state via the input's placeholder so users
      // can tell their password is already on file without us echoing it.
      const passInput = el('uf-carddav-pass');
      if (passInput && d.password) passInput.placeholder = '(unchanged)';
      _renderCarddavEnvNote(d.sources);
    } catch (_) {}
    el('uf-carddav-cancel').addEventListener('click', () => { formEl.style.display = 'none'; });
    el('uf-carddav-save').addEventListener('click', async () => {
      const body = { carddav_url: el('uf-carddav-url').value, carddav_username: el('uf-carddav-user').value };
      if (el('uf-carddav-pass').value) body.carddav_password = el('uf-carddav-pass').value;
      try {
        await fetch('/api/contacts/config', { method: 'PUT', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
        el('uf-carddav-msg').textContent = 'Saved';
        el('uf-carddav-msg').style.color = 'var(--green, #50fa7b)';
        // Refresh both the sub-panel (contacts manager) AND the
        // outer integrations list so the CardDAV row appears
        // immediately instead of waiting for a page reload.
        await _renderContactsManager();
        await renderList();
        notifyIntegrationsChanged();
      } catch (_) {
        el('uf-carddav-msg').textContent = 'Failed';
        el('uf-carddav-msg').style.color = 'var(--red)';
      }
    });
    // Add-row toggle + save
    el('cm-add-toggle')?.addEventListener('click', () => {
      const row = el('cm-add-row');
      const open = row.style.display !== 'none';
      row.style.display = open ? 'none' : 'flex';
      if (!open) el('cm-add-name')?.focus();
    });
    el('cm-add-save')?.addEventListener('click', async () => {
      const name = el('cm-add-name').value.trim();
      const email = el('cm-add-email').value.trim();
      const phone = el('cm-add-phone')?.value.trim() || '';
      const address = el('cm-add-address')?.value.trim() || '';
      // Need at least a name or email; address-only entries without a
      // name aren't useful as a contact.
      if (!name && !email) { (name ? el('cm-add-email') : el('cm-add-name')).focus(); return; }
      try {
        await fetch('/api/contacts/add', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name, email, phone, address }) });
      } catch (_) {}
      el('cm-add-name').value = '';
      el('cm-add-email').value = '';
      if (el('cm-add-phone')) el('cm-add-phone').value = '';
      if (el('cm-add-address')) el('cm-add-address').value = '';
      el('cm-add-row').style.display = 'none';
      await _renderContactsManager();
    });
    const _downloadContacts = async (format) => {
      const btn = el(format === 'csv' ? 'cm-export-csv-btn' : 'cm-export-vcf-btn');
      const orig = btn ? btn.textContent : '';
      if (btn) { btn.textContent = 'Exporting...'; btn.disabled = true; }
      try {
        const res = await fetch(`/api/contacts/export?format=${encodeURIComponent(format)}`, { credentials: 'same-origin' });
        if (!res.ok) throw new Error('Export failed');
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = format === 'csv' ? 'pantheon-contacts.csv' : 'pantheon-contacts.vcf';
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      } catch (_) {
        uiModule.showError ? uiModule.showError('Export failed') : alert('Export failed');
      } finally {
        if (btn) { btn.textContent = orig; btn.disabled = false; }
      }
    };
    el('cm-export-vcf-btn')?.addEventListener('click', () => _downloadContacts('vcf'));
    el('cm-export-csv-btn')?.addEventListener('click', () => _downloadContacts('csv'));

    // Import .vcf/.csv — read each selected file as text, concatenate by type,
    // then POST. Imported CardDAV contacts immediately feed email autocomplete
    // because compose searches /api/contacts/search.
    el('cm-import-btn')?.addEventListener('click', () => el('cm-import-file')?.click());
    el('cm-import-file')?.addEventListener('change', async (e) => {
      const files = Array.from(e.target.files || []);
      if (!files.length) return;
      const btn = el('cm-import-btn');
      const orig = btn ? btn.textContent : '';
      if (btn) { btn.textContent = 'Importing…'; btn.disabled = true; }
      try {
        const texts = await Promise.all(files.map(f => f.text()));
        const vcfParts = [];
        const csvParts = [];
        texts.forEach((text, idx) => {
          const name = (files[idx]?.name || '').toLowerCase();
          if (name.endsWith('.csv') || !String(text || '').toUpperCase().includes('BEGIN:VCARD')) csvParts.push(text);
          else vcfParts.push(text);
        });
        let imported = 0, total = 0, failed = 0;
        const _postImport = async (body) => {
          const r = await fetch('/api/contacts/import', {
            method: 'POST', credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
          });
          const d = await r.json();
          if (d.error) throw new Error(d.error);
          imported += Number(d.imported || 0);
          total += Number(d.total || 0);
          failed += Number(d.failed || 0);
        };
        if (vcfParts.length) await _postImport({ vcf: vcfParts.join('\n') });
        if (csvParts.length) await _postImport({ csv: csvParts.join('\n') });
        if (!vcfParts.length && !csvParts.length) throw new Error('No contact data found');
        const msg = `Imported ${imported}/${total}` + (failed ? ` (${failed} failed)` : '');
        uiModule.showToast ? uiModule.showToast(msg) : null;
      } catch (err) {
        uiModule.showError ? uiModule.showError(err?.message || 'Import failed') : alert(err?.message || 'Import failed');
      } finally {
        if (btn) { btn.textContent = orig; btn.disabled = false; }
        e.target.value = '';
        await _renderContactsManager();
      }
    });
    await _renderContactsManager();
  }

  // Render the contacts list inside the manager card with inline edit +
  // delete. Each row: name + emails; pencil flips to editable inputs.
  async function _renderContactsManager() {
    const list = el('cm-list');
    if (!list) return;
    let contacts = [];
    try {
      const r = await fetch('/api/contacts/list', { credentials: 'same-origin' });
      const d = await r.json();
      contacts = d.contacts || [];
    } catch (_) {
      list.innerHTML = '<div style="opacity:0.5;font-size:11px;padding:8px 2px;">Failed to load contacts (check CardDAV config above).</div>';
      return;
    }
    const cnt = el('cm-count');
    if (cnt) cnt.textContent = contacts.length ? `(${contacts.length})` : '';
    if (!contacts.length) {
      list.innerHTML = '<div style="opacity:0.4;font-size:11px;padding:8px 2px;">No contacts yet.</div>';
      return;
    }
    // Sort by name for a stable list.
    contacts.sort((a, b) => (a.name || '').localeCompare(b.name || ''));

    // Live filter — search across name/emails/phones/address.
    const searchInput = el('cm-search');
    const q = (searchInput?.value || '').trim().toLowerCase();
    const filtered = !q ? contacts : contacts.filter(c => {
      const hay = [
        c.name || '',
        (c.emails || []).join(' '),
        (c.phones || []).join(' '),
        c.address || '',
      ].join(' ').toLowerCase();
      return hay.includes(q);
    });
    if (cnt) cnt.textContent = contacts.length ? `(${filtered.length}/${contacts.length})` : '';

    if (!filtered.length) {
      list.innerHTML = `<div style="opacity:0.4;font-size:11px;padding:8px 2px;">${q ? 'No matches.' : 'No contacts yet.'}</div>`;
    } else {
      list.innerHTML = filtered.map(c => {
        const emails = (c.emails || []).join(', ');
        const phones = (c.phones || []).join(', ');
        const address = c.address || '';
        const sub = [emails, phones, address].filter(Boolean).join(' · ');
        return `<div class="contact-row" data-uid="${esc(c.uid)}">
          <div class="contact-row-view" style="display:flex;align-items:center;gap:8px;">
            <div style="flex:1;min-width:0;">
              <div class="contact-name" style="font-size:12px;font-weight:600;">${esc(c.name || '(no name)')}</div>
              <div class="contact-sub" style="font-size:10px;opacity:0.55;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(sub)}</div>
            </div>
            <button class="admin-btn-sm contact-edit" title="Edit" style="display:inline-flex;align-items:center;gap:4px;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 35%, var(--border));">
              <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/><path d="M18.5 2.5a2.12 2.12 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"/></svg>
              Edit
            </button>
            <button class="admin-btn-sm contact-del" title="Delete" style="opacity:0.85;display:inline-flex;align-items:center;gap:4px;">
              <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg>
              Delete
            </button>
          </div>
          <div class="contact-row-edit" style="display:none;flex-direction:column;gap:4px;">
            <input class="settings-input contact-edit-name" value="${esc(c.name || '')}" placeholder="Name">
            <input class="settings-input contact-edit-emails" value="${esc(emails)}" placeholder="email1, email2">
            <input class="settings-input contact-edit-phones" value="${esc(phones)}" placeholder="phone1, phone2">
            <input class="settings-input contact-edit-address" value="${esc(address)}" placeholder="Address">
            <div style="display:flex;gap:6px;"><button class="admin-btn-sm contact-save">Save</button><button class="admin-btn-sm contact-cancel" style="opacity:0.7;">Cancel</button></div>
          </div>
        </div>`;
      }).join('');
    }

    // Wire the search input — debounced so we don't refetch on every key.
    if (searchInput && !searchInput._wired) {
      searchInput._wired = true;
      let _t;
      searchInput.addEventListener('input', () => {
        clearTimeout(_t);
        _t = setTimeout(() => _renderContactsManager(), 80);
      });
    }
    // Stash latest contacts so the search input doesn't have to refetch.
    list._lastContacts = contacts;
    // Wire each row's edit / delete / save / cancel.
    list.querySelectorAll('.contact-row').forEach(row => {
      const uid = row.dataset.uid;
      const view = row.querySelector('.contact-row-view');
      const editForm = row.querySelector('.contact-row-edit');
      row.querySelector('.contact-edit')?.addEventListener('click', () => {
        view.style.display = 'none';
        editForm.style.display = 'flex';
      });
      row.querySelector('.contact-cancel')?.addEventListener('click', () => {
        editForm.style.display = 'none';
        view.style.display = 'flex';
      });
      row.querySelector('.contact-save')?.addEventListener('click', async () => {
        const body = {
          name: row.querySelector('.contact-edit-name').value.trim(),
          emails: row.querySelector('.contact-edit-emails').value.split(',').map(s => s.trim()).filter(Boolean),
          phones: row.querySelector('.contact-edit-phones').value.split(',').map(s => s.trim()).filter(Boolean),
          address: row.querySelector('.contact-edit-address')?.value.trim() || '',
        };
        try {
          await fetch('/api/contacts/' + encodeURIComponent(uid), { method: 'PUT', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
        } catch (_) {}
        await _renderContactsManager();
      });
      row.querySelector('.contact-del')?.addEventListener('click', async () => {
        const ok = uiModule.styledConfirm
          ? await uiModule.styledConfirm('Delete this contact?', { confirmText: 'Delete', danger: true })
          : window.confirm('Delete this contact?');
        if (!ok) return;
        try {
          await fetch('/api/contacts/' + encodeURIComponent(uid), { method: 'DELETE', credentials: 'same-origin' });
        } catch (_) {}
        await _renderContactsManager();
      });
    });
  }

  // ── Email form (multi-account) ──
  // When editId is a real account id, edit that row. When editId is falsy or 'new',
  // create a fresh account. Posts to /api/email/accounts, never to the legacy
  // /api/email/config which would overwrite the default.
  async function showEmailForm(editId) {
    const isEdit = editId && editId !== 'new' && editId !== '__email__';
    let existing = null;
    if (isEdit) {
      try {
        const r = await fetch('/api/email/accounts', { credentials: 'same-origin' });
        const d = await r.json();
        existing = (d.accounts || []).find(a => a.id === editId) || null;
      } catch (_) {}
    }
    const placeholderPass = (isEdit && existing) ? '(leave blank to keep current)' : '';
    // Small `?` indicator next to each label (native title tooltip).
    const _hint = (tip) =>
      `<span class="uf-hint" title="${esc(tip)}" aria-label="${esc(tip)}" tabindex="0" `
      + `style="display:inline-block;width:13px;height:13px;border-radius:50%;`
      + `border:1px solid currentColor;font-size:9px;line-height:11px;text-align:center;`
      + `opacity:0.45;margin-left:5px;cursor:help;vertical-align:1px;font-weight:600;">?</span>`;
    // Provider presets — picking one auto-fills IMAP + SMTP host/port.
    // Dovecot is IMAP-only here; the host is intentionally blank because
    // it may be remote (DNS, LAN, Tailscale), not localhost.
    const PROVIDERS = {
      gmail:    { label: 'Gmail',                   emailEx: 'you@gmail.com',     imap: { host: 'imap.gmail.com',           port: 993, starttls: false }, smtp: { host: 'smtp.gmail.com',     port: 465 } },
      google_workspace: { label: 'Google Workspace / .edu', emailEx: 'you@yourschool.edu', imap: { host: 'imap.gmail.com', port: 993, starttls: false }, smtp: { host: 'smtp.gmail.com', port: 587 }, oauth: 'google' },
      migadu:   { label: 'Migadu',                  emailEx: 'you@yourdomain.com', imap: { host: 'imap.migadu.com',          port: 993, starttls: false }, smtp: { host: 'smtp.migadu.com',    port: 465 } },
      icloud:   { label: 'iCloud',                  emailEx: 'you@icloud.com',    imap: { host: 'imap.mail.me.com',         port: 993, starttls: false }, smtp: { host: 'smtp.mail.me.com',   port: 587 } },
      outlook:  { label: 'Outlook / Office 365',    emailEx: 'you@outlook.com',   imap: { host: 'outlook.office365.com',    port: 993, starttls: false }, smtp: { host: 'smtp.office365.com', port: 587 } },
      fastmail: { label: 'Fastmail',                emailEx: 'you@fastmail.com',  imap: { host: 'imap.fastmail.com',        port: 993, starttls: false }, smtp: { host: 'smtp.fastmail.com',  port: 465 } },
      yahoo:    { label: 'Yahoo',                   emailEx: 'you@yahoo.com',     imap: { host: 'imap.mail.yahoo.com',      port: 993, starttls: false }, smtp: { host: 'smtp.mail.yahoo.com', port: 465 } },
      dovecot:  { label: 'Dovecot IMAP (no SMTP)',  emailEx: 'you@example.com',   imap: { host: '',                         port: 31143, starttls: false }, smtp: { host: '',                   port: 465 } },
    };
    const _providerOptions = Object.entries(PROVIDERS)
      .map(([k, v]) => `<option value="${k}">${esc(v.label)}</option>`).join('');
    // Provider logos — small SVGs the custom dropdown renders next to each
    // option. Letter-in-brand-color circle for known providers; outline
    // envelope for "Custom…". Inline SVG (no external assets, no emoji).
    const _letterLogo = (letter, bg) => `<svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true" style="flex-shrink:0"><circle cx="12" cy="12" r="11" fill="${bg}"/><text x="12" y="16.5" font-size="13" font-weight="700" text-anchor="middle" fill="#fff" font-family="system-ui,sans-serif">${letter}</text></svg>`;
    const _customLogo = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="flex-shrink:0;opacity:0.7"><rect x="2" y="4" width="20" height="16" rx="2"/><path d="m22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7"/></svg>';
    const PROV_LOGO = {
      '':       _customLogo,
      gmail:    _letterLogo('G', '#ea4335'),
      google_workspace: _letterLogo('G', '#ea4335'),
      migadu:   _letterLogo('M', '#3aa39d'),
      icloud:   _letterLogo('i', '#3693f3'),
      outlook:  _letterLogo('O', '#0078d4'),
      fastmail: _letterLogo('F', '#4a5fbb'),
      yahoo:    _letterLogo('Y', '#6001d2'),
      dovecot:  _letterLogo('D', '#6b7280'),
    };
    const _provOptionRows = [['', 'Custom…'], ...Object.entries(PROVIDERS).map(([k, v]) => [k, v.label])]
      .map(([k, label]) => `<button type="button" class="ufp-option" data-value="${esc(k)}" style="display:flex;align-items:center;gap:8px;width:100%;padding:8px 10px;background:transparent;border:0;color:var(--fg);font:inherit;cursor:pointer;text-align:left;">${PROV_LOGO[k] || _customLogo}<span>${esc(label)}</span></button>`).join('');
    const _smtpSecurity = (acct) => acct?.smtp_security || ((parseInt(acct?.smtp_port || 465) === 587) ? 'starttls' : 'ssl');
    formEl.innerHTML = `
      <div class="admin-card" style="margin-top:8px">
        <h2 style="font-size:13px">${isEdit ? 'Edit' : 'Add'} Email Account</h2>
        <div class="settings-col">
          <div class="settings-row"><label class="settings-label">Provider${_hint('Pick a known provider to auto-fill the IMAP and SMTP host/port. Choose Custom to type your own.')}</label>
            <div class="ufp-wrap" style="position:relative;flex:1;min-width:0;">
              <select id="uf-email-provider" tabindex="-1" aria-hidden="true" style="position:absolute;width:1px;height:1px;opacity:0;pointer-events:none;"><option value="">Custom…</option>${_providerOptions}</select>
              <button type="button" id="uf-email-provider-trigger" class="settings-select" style="display:flex;align-items:center;gap:8px;cursor:pointer;text-align:left;width:100%;padding-right:24px;position:relative;">
                <span class="ufp-icon" style="display:inline-flex;align-items:center;">${PROV_LOGO['']}</span>
                <span class="ufp-label" style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">Custom…</span>
                <span aria-hidden="true" style="position:absolute;right:8px;top:50%;transform:translateY(-50%);opacity:0.5;font-size:10px;pointer-events:none;">▾</span>
              </button>
              <div id="uf-email-provider-menu" style="display:none;position:absolute;top:calc(100% + 2px);left:0;right:0;z-index:1000;background:var(--panel);border:1px solid var(--border);border-radius:6px;max-height:280px;overflow-y:auto;box-shadow:0 6px 18px rgba(0,0,0,0.25);">${_provOptionRows}</div>
            </div>
          </div>
          <div id="uf-email-provider-note" style="display:none;font-size:11px;line-height:1.5;padding:8px 10px;margin:2px 0 4px;border:1px solid color-mix(in srgb, var(--fg) 15%, transparent);border-left:3px solid var(--accent, var(--red));border-radius:4px;background:color-mix(in srgb, var(--fg) 4%, transparent);"></div>
          <div id="uf-oauth-section" style="display:none;margin:8px 0;padding:10px;border:1px solid var(--border);border-radius:6px;background:color-mix(in srgb,var(--accent,#50fa7b) 6%,transparent)">
            <div id="uf-oauth-title" style="font-size:11px;font-weight:600;margin-bottom:6px">Sign in — no password needed</div>
            <div id="uf-oauth-status" style="font-size:11px;opacity:0.7;margin-bottom:6px"></div>
            <button type="button" id="uf-oauth-btn" class="admin-btn-add" style="font-size:11px">Connect</button>
            <div id="uf-oauth-setup" style="display:none;font-size:11px;line-height:1.65;margin-top:10px"></div>
            <div id="uf-oauth-alt" style="display:none;font-size:11px;margin-top:10px;padding-top:8px;border-top:1px solid var(--border);opacity:0.85"></div>
            <div id="uf-oauth-redirect" style="display:none;font-size:10px;line-height:1.6;margin-top:8px;opacity:0.85"></div>
          </div>
          <div id="uf-manual">
          <div class="settings-row"><label class="settings-label">Name${_hint('Optional label for this account (e.g. “Work” or “Personal”). Leave blank to use the email address.')}</label><input id="uf-email-name" class="settings-input" placeholder="(optional — leave blank to use email)"></div>
          <div class="settings-row"><label class="settings-label">Email${_hint('Your email address. Used as the From: header on outgoing mail and as the display label when Name is blank.')}</label><input id="uf-email-from" class="settings-input" placeholder="you@example.com"></div>
          <div class="settings-row"><label class="settings-label">Display Name${_hint('Your name as it appears in the From: field of emails you send, e.g. Jane Smith. Auto-filled from Google during OAuth.')}</label><input id="uf-display-name" class="settings-input" placeholder="Your Name"></div>
          <div style="font-size:11px;font-weight:600;opacity:0.6;margin:4px 0 2px;display:flex;align-items:center;gap:5px;"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="color:var(--accent, var(--red));flex-shrink:0;" aria-hidden="true"><polyline points="22 12 16 12 14 15 10 15 8 12 2 12"/><path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/></svg>IMAP (Receiving)</div>
          <div class="settings-row"><label class="settings-label">Host${_hint('Your IMAP server, e.g. imap.gmail.com, imap.migadu.com, a LAN host, or a Tailscale IP for Dovecot.')}</label><input id="uf-imap-host" class="settings-input" placeholder="imap.example.com"></div>
          <div class="settings-row"><label class="settings-label">Port${_hint('993 for IMAPS (most providers), 143 for plain or STARTTLS. Local servers often use a custom port like 31143.')}</label><input id="uf-imap-port" class="settings-input" type="number" placeholder="993" style="max-width:100px"></div>
          <div class="settings-row"><label class="settings-label">Username${_hint('Yes — your full email address goes here too (e.g. you@gmail.com). Same as the Email field above for almost every provider.')}</label><input id="uf-imap-user" class="settings-input" placeholder="you@example.com"></div>
          <div class="uf-password-section"><div class="settings-row"><label class="settings-label">Password${_hint('For Gmail, iCloud, and Yahoo: paste your App Password (NOT your normal account password). For Migadu and Fastmail, your mailbox password usually works. Outlook / Office 365 takes no password at all — use Sign in with Microsoft.')}</label><input id="uf-imap-pass" class="settings-input" type="password" placeholder="${placeholderPass}"></div></div>
          <div class="settings-row"><label class="settings-label">STARTTLS${_hint('Turn ON for port 143/587 to upgrade plain to TLS. Turn OFF for port 993 (IMAPS — already encrypted) or a local server with no TLS configured.')}</label><label class="admin-switch" style="margin-left:0"><input type="checkbox" id="uf-imap-starttls" checked><span class="admin-slider"></span></label></div>
          <div style="font-size:11px;font-weight:600;opacity:0.6;margin:8px 0 2px;display:flex;align-items:center;gap:5px;"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="color:var(--accent, var(--red));flex-shrink:0;" aria-hidden="true"><line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/></svg>SMTP (Sending) <span style="font-weight:normal;opacity:0.7">— optional, leave blank for read-only</span></div>
          <div class="settings-row"><label class="settings-label">Host${_hint('Your outgoing-mail server, e.g. smtp.gmail.com. Leave blank to make this account read-only.')}</label><input id="uf-smtp-host" class="settings-input" placeholder="smtp.example.com"></div>
          <div class="settings-row"><label class="settings-label">Port${_hint('465 for SSL/SMTPS, 587 for STARTTLS. 25 is usually blocked by ISPs.')}</label><input id="uf-smtp-port" class="settings-input" type="number" placeholder="465" style="max-width:100px"></div>
          <div class="settings-row"><label class="settings-label">Security${_hint('SSL for port 465, STARTTLS for port 587, or None for local SMTP bridges such as Proton Mail Bridge.')}</label><select id="uf-smtp-security" class="settings-select"><option value="ssl">SSL</option><option value="starttls">STARTTLS</option><option value="none">None</option></select></div>
          <div class="settings-row"><label class="settings-label">Same as IMAP${_hint('Use the IMAP username and password for SMTP too (right for almost every provider). Turn off to enter separate SMTP credentials.')}</label><label class="admin-switch" style="margin-left:0"><input type="checkbox" id="uf-smtp-same" checked><span class="admin-slider"></span></label></div>
          <div class="settings-row uf-smtp-creds"><label class="settings-label">Username${_hint('Usually the same as your IMAP username (your email address).')}</label><input id="uf-smtp-user" class="settings-input"></div>
          <div class="settings-row uf-smtp-creds"><label class="settings-label">Password${_hint('Your SMTP password — often the same as your IMAP password. Outlook / Office 365 takes no password at all — use Sign in with Microsoft.')}</label><input id="uf-smtp-pass" class="settings-input" type="password" placeholder="${placeholderPass}"></div>
          </div>
          <div class="settings-row" style="margin-top:4px"><label class="settings-label">Default${_hint('Use this account whenever no specific account is chosen.')}</label><label class="admin-switch" style="margin-left:0"><input type="checkbox" id="uf-email-default"><span class="admin-slider"></span></label><span style="font-size:10px;opacity:0.5;margin-left:6px">Used when nothing else is selected</span></div>
          <div class="settings-row" style="margin-top:10px;align-items:center;justify-content:flex-end;gap:6px;">
            <span id="uf-email-msg" style="font-size:11px;flex:1;margin-right:8px"></span>
            <button class="admin-btn-add" id="uf-email-test" style="display:inline-flex;align-items:center;gap:5px;background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));">
              <span class="uf-email-test-ico" style="display:inline-flex;width:11px;height:11px;align-items:center;justify-content:center;">
                <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="22 4 12 14.01 9 11.01"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg>
              </span>
              Test
            </button>
            <button class="admin-btn-add" id="uf-email-save" style="display:inline-flex;align-items:center;gap:5px;background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));font-weight:600;">
              <span class="uf-email-save-ico" style="display:inline-flex;width:11px;height:11px;align-items:center;justify-content:center;">
                <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>
              </span>
              <span class="uf-email-save-label">${isEdit ? 'Save' : 'Create'}</span>
            </button>
            <button class="admin-btn-add" id="uf-email-cancel" style="display:inline-flex;align-items:center;gap:5px;background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));">
              <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
              Cancel
            </button>
          </div>
        </div>
      </div>`;

    // Provider-specific helper notes — surfaces for providers that
    // require an app-specific password (Gmail killed basic IMAP auth
    // in 2022; iCloud + Yahoo follow the same model). The Generate
    // button opens the right page in a new tab and copies the URL for
    // mobile / cross-device flows.
    const PROVIDER_NOTES = {
      gmail: {
        title: 'Gmail needs an App Password',
        body: 'Your regular Google password won\'t work for IMAP. Generate a 16-character App Password (requires 2-Step Verification enabled) and paste it as the Password.',
        // `B73`. No `url` here on purpose. Gmail has a provider record and
        // `app_password_url` on that record is where this URL lives — one
        // spelling, server-side, already on the wire. `_renderProviderNote`
        // resolves it through `_oauthFor`, which is how every other part of
        // this panel gets from a host to a record. Entries below keep a
        // literal because they have no record to read (`icloud`, `yahoo`) or
        // because their link is not an app-password link at all (`outlook`).
      },
      icloud: {
        title: 'iCloud needs an App-Specific Password',
        body: 'Sign in to your Apple ID, go to Sign-In and Security → App-Specific Passwords, and generate one (requires 2FA on your Apple ID).',
        url: 'https://account.apple.com/account/manage',
      },
      yahoo: {
        title: 'Yahoo needs an App Password',
        body: 'Generate an App Password from Yahoo Account Security (requires 2-Step Verification enabled) and paste it as the Password.',
        url: 'https://login.yahoo.com/account/security/app-passwords',
      },
      outlook: {
        // P18-05. This said "Pantheon does not support Microsoft OAuth/Graph
        // mail yet, so this preset is only a placeholder". That stopped being
        // true when Microsoft became a provider record, and a panel that still
        // says a working feature does not exist is worse than one that says
        // nothing.
        title: 'Outlook / Office 365 signs in with Microsoft',
        // `P18-08`. This used to name the two environment variables. It was
        // the third place they were spelled — after the record and the
        // walkthrough that renders from it — and a variable name in the
        // browser is a rule in two languages (`Law 13`). It is also redundant:
        // the walkthrough appears directly below this note and says the same
        // thing with a copy button. So the note says what a person needs to
        // know *here*, and the steps live in one place.
        body: 'Microsoft has disabled normal mailbox passwords for IMAP and SMTP, so the password box below will not work for these accounts — use the Sign in with Microsoft button instead. If the button is greyed out, the setup steps appear beside it: one person does them once and everybody on this install gets the button.',
        url: 'https://learn.microsoft.com/entra/identity-platform/quickstart-register-app',
        linkLabel: 'How to register the app',
      },
    };
    const noteEl = el('uf-email-provider-note');
    // `B59`. Was a fifth implementation of copy-to-clipboard, and one of the
    // two that had the order right. The mechanism is `uiModule.copyText` now;
    // what stays here is the empty-string guard, which is this caller's rule
    // rather than the helper's — a copy button with nothing to copy should
    // report failure, not succeed at copying nothing.
    const _copyProviderUrl = async (text) => {
      const value = String(text || '');
      if (!value) return false;
      return uiModule.copyText(value);
    };

    // `P18-08`. One handler, attached to every container that renders a
    // `.uf-prov-copy`. It used to be wired to the provider-note box alone and
    // checked `noteEl.contains()`, so a copy button anywhere else silently did
    // nothing — which is what the setup walkthrough's buttons would have done.
    // A second copy path would have been `Law 14`; a second *wiring* of the
    // same path is the same mistake one layer down.
    const _wireProviderCopy = (host) => {
      if (!host || host._ufProviderCopyWired) return;
      host._ufProviderCopyWired = true;
      host.addEventListener('click', async (e) => {
        const copyBtn = e.target.closest?.('.uf-prov-copy');
        if (!copyBtn || !host.contains(copyBtn)) return;
        e.preventDefault();
        e.stopPropagation();
        const url = copyBtn.dataset.url || '';
        const orig = copyBtn.innerHTML;
        const ok = await _copyProviderUrl(url);
        if (!ok) {
          uiModule.showError?.('Copy failed');
          return;
        }
        uiModule.showToast?.('Copied');
        copyBtn.innerHTML = '<svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg> Copied';
        setTimeout(() => {
          if (copyBtn.isConnected) copyBtn.innerHTML = orig;
        }, 1500);
      });
    };
    _wireProviderCopy(noteEl);
    _wireProviderCopy(el('uf-oauth-setup'));
    // `B73`. Where an app password comes from is a fact about the PROVIDER,
    // and the provider record is where it is written (`src/providers.py`,
    // served by `routes/email_routes.py`'s `_provider_payload`). This table is keyed by preset
    // and it is the older of the two mechanisms, so the rule is: the record
    // answers wherever there is a record, and the literal below is the answer
    // for presets that have none. Nothing new had to be listed to get from a
    // preset to its record — the preset already carries the IMAP host and
    // `_oauthFor` already maps a host to a record (`Law 14`).
    const _presetAppPasswordUrl = (key) => {
      const host = (PROVIDERS[key] && PROVIDERS[key].imap && PROVIDERS[key].imap.host) || '';
      const record = _oauthFor(host);
      // `microsoft` deliberately carries an empty `app_password_url` — basic
      // auth is bricked up in Exchange Online — so an empty string here is an
      // answer, not a miss, and the `outlook` entry's own link (which is a
      // *register an application* link, not an app-password one) survives it.
      return (record && record.app_password_url) || '';
    };

    // The preset whose note is on screen, so the note can be re-rendered when
    // the provider records arrive after it (the fetch below is async and the
    // panel is usable before it resolves).
    let _noteKey = '';
    const _renderProviderNote = (key) => {
      _noteKey = key;
      const n = PROVIDER_NOTES[key];
      if (!n) { noteEl.style.display = 'none'; noteEl.innerHTML = ''; return; }
      const url = _presetAppPasswordUrl(key) || n.url || '';
      noteEl.style.display = '';
      // No link row when there is no URL to link to. The title and body still
      // say what the person has to do; a dead button would say it worse.
      const linkRow = url ? `
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
          <a href="${esc(url)}" target="_blank" rel="noopener noreferrer" class="admin-btn-sm" style="background:var(--red);border-color:var(--red);color:#fff;text-decoration:none;display:inline-flex;align-items:center;gap:5px;font-weight:600;">
            <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/><polyline points="15 3 21 3 21 9"/><line x1="10" y1="14" x2="21" y2="3"/></svg>
            ${esc(n.linkLabel || 'Generate App Password')}
          </a>
          <button type="button" class="admin-btn-sm uf-prov-copy" data-url="${esc(url)}" style="opacity:0.7;display:inline-flex;align-items:center;gap:5px;">
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>
            Copy link
          </button>
        </div>` : '';
      noteEl.innerHTML = `
        <div style="font-weight:600;margin-bottom:3px;">${esc(n.title)}</div>
        <div style="opacity:0.8;margin-bottom:6px;">${esc(n.body)}</div>${linkRow}`;
    };

    // What the note is showing right now, read off the rendered markup rather
    // than kept in a second variable beside it. `_renderOauthAlternative` asks
    // this so the same URL is not printed twice a few pixels apart (`Law 15`).
    //
    // One condition, deliberately. This was written with a `display === 'none'`
    // check as well, and a mutation that deleted it survived: hiding the note
    // also empties it (the no-entry path above sets `innerHTML = ''`), so the
    // second condition could never have a different answer from the first.
    // A branch no test can move is a branch nobody can trust, so the invariant
    // it was guarding is pinned by a test instead
    // (`test_hiding_the_note_empties_it`).
    const _noteAppPasswordUrl = () =>
      noteEl?.querySelector?.('.uf-prov-copy')?.dataset?.url || '';

    // Show/hide the OAuth section and password fields based on provider selection.
    // P18-01/04/07. This is the form a person opens — and for one commit it
    // was not the one being fixed: the same work first landed in a second,
    // unmounted copy that `B69` has since deleted.
    //
    // Whether a mailbox can be linked with one button is a fact about the HOST,
    // not about which dropdown row was clicked. The server already decides it
    // that way, and this file used to decide it from an `oauth:` marker on one
    // of eight presets — so picking **Gmail** filled in `imap.gmail.com` and
    // showed nothing while **Google Workspace** filled in the same host and
    // showed the button (`Law 13`).
    let _oauthProviders = [];
    const _oauthFor = (host) => {
      const h = String(host || '').trim().toLowerCase().replace(/\.+$/, '');
      if (!h) return null;
      return _oauthProviders.find(p => (p.imap_hosts || []).includes(h)) || null;
    };

    // `P18-08`. The operator's half of enrollment, in the panel rather than in
    // a document nobody opens.
    //
    // **The end user's half was already one button.** `P18-01` made it appear,
    // `P18-07` made it the whole interaction, `P18-05` made a second provider
    // data. What stayed hard was the step before any of that: somebody has to
    // register an application, and the only instructions were in `.env.example`
    // and a docs file — neither of which is open when the button is greyed out
    // and the panel says only *set these two variables*. That sentence names
    // the destination and none of the journey (`Law 15`).
    //
    // Everything here comes from the served record, so a provider added later
    // gets a correct walkthrough without anybody writing one. The copy buttons
    // reuse `.uf-prov-copy`, already wired on this panel — one clipboard path,
    // not a second that drifts (`Law 14`).
    const _copyRow = (label, value, hint) => `
      <div style="margin:6px 0">
        <div style="opacity:0.7;margin-bottom:2px">${esc(label)}</div>
        <div style="display:flex;align-items:flex-start;gap:6px">
          <code style="user-select:all;word-break:break-all;white-space:pre-wrap;flex:1;font-size:10px">${esc(value)}</code>
          <button type="button" class="uf-prov-copy admin-btn-add"
                  data-url="${esc(value)}" style="font-size:10px;flex-shrink:0">Copy</button>
        </div>
        ${hint ? `<div style="opacity:0.6;font-size:10px;margin-top:2px">${esc(hint)}</div>` : ''}
      </div>`;

    function _renderOauthSetup(provider, linked) {
      const box = el('uf-oauth-setup');
      if (!box) return;
      // Configured, or already linked: the walkthrough is finished work and
      // showing it again is the panel talking over itself.
      if (!provider || provider.configured || linked) {
        box.style.display = 'none';
        box.innerHTML = '';
        return;
      }
      const missing = provider.missing_env || provider.env_vars || [];
      const partly = missing.length < (provider.env_vars || []).length;
      const envBlock = missing.map(n => `${n}=`).join('\n');
      const steps = [];
      if (provider.setup_url) {
        steps.push(`<li>Register an application:
          <a href="${esc(provider.setup_url)}" target="_blank" rel="noopener noreferrer"
             style="color:var(--accent, var(--red))">${esc(provider.setup_url)}</a></li>`);
      }
      steps.push(`<li>Add this exact redirect URI to it — character for character,
        or you get <code>redirect_uri_mismatch</code>, which names the problem and
        not the answer.${_copyRow('Redirect URI', provider.redirect_uri || '')}</li>`);
      if ((provider.scopes || []).length) {
        steps.push(`<li>Grant these permissions (scopes):${
          _copyRow('Scopes', (provider.scopes || []).join(' '),
                   'Space-separated, exactly as shown.')}</li>`);
      }
      steps.push(`<li>Put ${missing.length > 1 ? 'these' : 'this'} in your
        <code>.env</code> and restart Pantheon:${
        _copyRow(missing.length > 1 ? 'Environment variables' : 'Environment variable',
                 envBlock, 'Paste the value after the = sign.')}</li>`);

      box.innerHTML = `
        <div style="font-weight:600;margin-bottom:4px">
          ${partly ? 'Almost there' : 'One-time setup, by whoever runs this install'}
        </div>
        <div style="opacity:0.75;margin-bottom:6px">
          ${partly
            ? `${esc(missing.join(' and '))} ${missing.length > 1 ? 'are' : 'is'} still missing.`
            : `Do this once and everybody on this install gets the button.`}
        </div>
        <ol style="margin:0;padding-left:18px">${steps.join('')}</ol>`;
      box.style.display = '';
    }

    // `P18-09`. Sticky: `_syncOauthUI` runs on every keystroke in the host
    // field, so a non-sticky reveal would close again as the person typed.
    let _manualRevealed = false;

    function _renderOauthAlternative(provider, linked) {
      const box = el('uf-oauth-alt');
      if (!box) return;
      if (!provider || linked || !provider.password_auth || _manualRevealed) {
        box.style.display = 'none';
        box.innerHTML = '';
        return;
      }
      // `B73`. Two mechanisms told a person where an app password comes from,
      // and for a Gmail preset both were on screen at once with the same URL
      // in each. They do different jobs — the note says *this provider needs
      // an app password*, this block says *you can skip the OAuth ceremony* —
      // so neither goes away; what goes away is the second printing of the
      // URL. The note above carries the link and the copy button, so when it
      // is already showing this URL, say the sentence without repeating it.
      const alreadySaid = _noteAppPasswordUrl() === provider.app_password_url;
      const where = provider.app_password_url && !alreadySaid
        ? ` You generate one at <a href="${esc(provider.app_password_url)}" target="_blank"
             rel="noopener noreferrer" style="color:var(--accent, var(--red))">${
               esc(provider.app_password_url)}</a>.`
        : '';
      box.innerHTML = `
        <div style="opacity:0.75;margin-bottom:5px">
          Do not want to register an application? ${esc(provider.label)} still accepts an
          app password, and nothing on this install has to be set up first.${where}
        </div>
        <button type="button" id="uf-oauth-alt-btn" class="admin-btn-add"
                style="font-size:11px">Use an app password instead</button>`;
      box.style.display = '';
      const btn = el('uf-oauth-alt-btn');
      if (btn) {
        btn.addEventListener('click', () => {
          _manualRevealed = true;
          _syncOauthUI();
          el('uf-imap-pass')?.focus();
        });
      }
    }

    function _syncOauthUI() {
      const provider = _oauthFor(el('uf-imap-host').value);
      // P18-05. `=== 'google'` here, against a `provider` resolved from the
      // host. A Microsoft-linked account matched the host, failed this, and
      // would have rendered as "Connect" with the password fields back — the
      // same rule answered two ways, which is the defect `Law 13` names and
      // the one this row exists to remove.
      const linked = !!(existing && provider && existing.oauth_provider === provider.id);
      el('uf-oauth-section').style.display = provider ? '' : 'none';
      // The password fields stay while OAuth is merely *offered*. Hiding them
      // the moment Gmail qualified would delete the app-password path from the
      // mailboxes most likely to use it (`Law 1`). They go once it is linked.
      formEl.querySelectorAll('.uf-password-section').forEach(r => {
        r.style.display = linked ? 'none' : '';
      });
      // P18-07. One button means the fields are gone: every value in this block
      // is filled by the callback from the Google identity.
      //
      // **`P18-09`. The three lines above were inert and said so out loud.**
      // `.uf-password-section` lives INSIDE `#uf-manual`, so setting the child
      // to visible and then the parent to `none` hides it anyway — the comment
      // names the exact thing it is protecting against and the next statement
      // does that thing. Choosing Gmail therefore deleted the app-password
      // path, which for a self-hosted install on its own network is the
      // thirty-second road, and left only *register an application with Google
      // Cloud Console*. `_manualRevealed` is the way back, and it is sticky
      // because this function re-runs on every keystroke in the host field.
      const manual = el('uf-manual');
      if (manual) {
        manual.style.display = (provider && !linked && !_manualRevealed) ? 'none' : '';
      }
      _renderOauthAlternative(provider, linked);
      if (!provider) return;

      const btn = el('uf-oauth-btn');
      const status = el('uf-oauth-status');
      const title = el('uf-oauth-title');
      if (title) title.textContent = `Sign in with ${provider.label} — no password needed`;
      // A button that cannot work says so BEFORE it is pressed: `.env.example`
      // ships both Google credentials commented out, and pressing it used to
      // save the account and then navigate to a raw 400.
      btn.disabled = !provider.configured;
      btn.style.opacity = provider.configured ? '' : '0.5';
      btn.style.cursor = provider.configured ? '' : 'not-allowed';
      btn.textContent = linked ? `Reconnect with ${provider.label}` : `Connect with ${provider.label}`;
      // P18-05. `note` is the record's own sentence about this provider —
      // Microsoft's says a mailbox password cannot work here at all, which is
      // the single most useful thing to read before typing one. Appended
      // rather than replacing, so the connection state still leads.
      const base = !provider.configured
        ? provider.setup_hint
        : (linked
            ? `\u2713 Connected via ${provider.label}`
            : 'Not connected — click below to authorize. Your password is never stored.');
      status.textContent = provider.note ? `${base} ${provider.note}` : base;
      _renderOauthSetup(provider, linked);

      // P18-04. The exact string to register with Google. Before it was shown,
      // the only way to learn it was to run the flow and read it back out of a
      // `redirect_uri_mismatch` — a setup step discoverable only by failing.
      const uriEl = el('uf-oauth-redirect');
      if (uriEl && provider.redirect_uri) {
        const derived = provider.redirect_uri_source === 'request'
          || provider.redirect_uri_source === 'default';
        uriEl.innerHTML =
          `Register this redirect URI with ${esc(provider.label)}:<br>`
          + `<code style="user-select:all;word-break:break-all">${esc(provider.redirect_uri)}</code><br>`
          + `<span style="opacity:0.65">from <code>${esc(provider.redirect_uri_source)}</code>`
          + (derived ? ' — behind a reverse proxy set the Public App URL in Settings instead' : '')
          + (provider.public_url_overridden
              ? ' — your Public App URL setting is overridden by an environment variable'
              : '')
          + '</span>';
        uriEl.style.display = '';
      } else if (uriEl) {
        uriEl.style.display = 'none';
      }
    }

    el('uf-imap-host').addEventListener('input', _syncOauthUI);
    fetch('/api/email/oauth/providers', { credentials: 'same-origin' })
      .then(r => r.json())
      .then(d => {
        _oauthProviders = (d && d.providers) || [];
        // `B73`. The note's URL comes off a record, and the records land here.
        // Without this the Gmail note rendered before this resolved would keep
        // the no-URL shape for the life of the panel.
        if (_noteKey) _renderProviderNote(_noteKey);
        _syncOauthUI();
      })
      .catch(() => { /* no providers: the section simply never appears */ });

    // Custom dropdown wire-up — the native <select> stays in the DOM as the
    // data source and accessibility target, but the visible UI is a button +
    // popup so each provider row can render with its SVG logo. Selecting an
    // option updates select.value and dispatches a `change` event so the
    // existing autofill handler below runs unchanged.
    (() => {
      const trigger = el('uf-email-provider-trigger');
      const menu = el('uf-email-provider-menu');
      const sel = el('uf-email-provider');
      if (!trigger || !menu || !sel) return;
      const labelEl = trigger.querySelector('.ufp-label');
      const iconEl = trigger.querySelector('.ufp-icon');
      const _setFromKey = (k) => {
        const row = menu.querySelector(`.ufp-option[data-value="${k}"]`);
        const lbl = row?.querySelector('span')?.textContent || 'Custom…';
        if (labelEl) labelEl.textContent = lbl;
        if (iconEl) iconEl.innerHTML = PROV_LOGO[k] || _customLogo;
      };
      // Menu is reused (hidden, not recreated). _closeMenu hides it and tears
      // down its outside-click listener + Escape-stack entry; bindMenuDismiss is
      // re-registered fresh on each open (see _openMenu).
      let _closeMenu = () => { menu.style.display = 'none'; };
      const _openMenu = () => {
        menu.style.display = 'block';
        // Drop-up when there's not enough room below the trigger.
        const tRect = trigger.getBoundingClientRect();
        const mRect = menu.getBoundingClientRect();
        const below = window.innerHeight - tRect.bottom;
        const above = tRect.top;
        if (mRect.height > below && above > below) {
          menu.style.top = 'auto'; menu.style.bottom = 'calc(100% + 2px)';
        } else {
          menu.style.top = 'calc(100% + 2px)'; menu.style.bottom = 'auto';
        }
        _closeMenu = bindMenuDismiss(menu, () => { menu.style.display = 'none'; }, (ev) => !menu.contains(ev.target) && ev.target !== trigger);
      };
      trigger.addEventListener('click', (e) => { e.stopPropagation(); menu.style.display === 'block' ? _closeMenu() : _openMenu(); });
      menu.querySelectorAll('.ufp-option').forEach(btn => {
        btn.addEventListener('mouseenter', () => { btn.style.background = 'color-mix(in srgb, var(--fg) 8%, transparent)'; });
        btn.addEventListener('mouseleave', () => { btn.style.background = 'transparent'; });
        btn.addEventListener('click', (e) => {
          e.stopPropagation();
          const k = btn.dataset.value || '';
          sel.value = k;
          _setFromKey(k);
          _closeMenu();
          sel.dispatchEvent(new Event('change', { bubbles: true }));
        });
      });
      _setFromKey(sel.value || '');
    })();

    // Provider preset → autofill IMAP + SMTP host/port + STARTTLS, set the
    // helper note, and update the Email/Username placeholders to a
    // provider-specific example so users see the right format at a glance.
    el('uf-email-provider').addEventListener('change', (e) => {
      const key = e.target.value;
      _renderProviderNote(key);
      const p = PROVIDERS[key];
      // P18-01: the OAuth decision reads the host field, so it has to run
      // AFTER the autofill — and on the `Custom…` path too, where the early
      // return below used to skip it entirely.
      if (!p) { _syncOauthUI(); return; }
      el('uf-imap-host').value = p.imap.host;
      el('uf-imap-port').value = p.imap.port;
      el('uf-imap-starttls').checked = !!p.imap.starttls;
      el('uf-smtp-host').value = p.smtp.host;
      el('uf-smtp-port').value = p.smtp.port;
      el('uf-smtp-security').value = p.smtp.security || ((parseInt(p.smtp.port || 465) === 587) ? 'starttls' : 'ssl');
      if (p.emailEx) {
        el('uf-email-from').placeholder = p.emailEx;
        el('uf-imap-user').placeholder = p.emailEx;
        el('uf-smtp-user').placeholder = p.emailEx;
      }
      _syncOauthUI();
    });

    // "Connect with Google" — save the account first, then redirect to OAuth.
    el('uf-oauth-btn').addEventListener('click', async () => {
      const body = _collectBody();
      // P18-07. The address comes back from the provider, so there is nothing
      // to insist on here; `oauth_pending` tells the server this row is about
      // to be named by a callback rather than left anonymous by accident.
      if (!body.name) body.name = body.from_address;
      body.oauth_pending = 'google';
      if (!body.name) { el('uf-email-msg').textContent = 'Enter a Name or Email first'; el('uf-email-msg').style.color = 'var(--red)'; return; }
      const url = isEdit ? `/api/email/accounts/${editId}` : '/api/email/accounts';
      const method = isEdit ? 'PUT' : 'POST';
      const r = await fetch(url, { method, credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      const d = await r.json();
      if (!(d.ok || d.id)) { el('uf-email-msg').textContent = d.error || 'Save failed'; el('uf-email-msg').style.color = 'var(--red)'; return; }
      const accId = isEdit ? editId : d.id;
      const provider = _oauthFor(el('uf-imap-host').value);
      if (!provider || !provider.configured) {
        el('uf-email-msg').textContent = provider ? provider.setup_hint : 'No sign-in provider for this host';
        el('uf-email-msg').style.color = 'var(--red)';
        return;
      }
      window.location.href = `${provider.authorize}?account_id=${encodeURIComponent(accId)}`;
    });

    // "Same as IMAP" toggle — hide the SMTP creds rows when on.
    const _syncSmtpSame = () => {
      const same = el('uf-smtp-same').checked;
      formEl.querySelectorAll('.uf-smtp-creds').forEach(r => {
        r.style.display = same ? 'none' : '';
      });
    };
    el('uf-smtp-same').addEventListener('change', _syncSmtpSame);
    _syncSmtpSame();
    if (existing) {
      el('uf-email-name').value = existing.name || '';
      el('uf-email-from').value = existing.from_address || '';
      el('uf-display-name').value = existing.display_name || '';
      el('uf-imap-host').value = existing.imap_host || '';
      el('uf-imap-port').value = existing.imap_port || 993;
      el('uf-imap-user').value = existing.imap_user || '';
      el('uf-imap-starttls').checked = existing.imap_starttls !== false;
      el('uf-smtp-host').value = existing.smtp_host || '';
      el('uf-smtp-port').value = existing.smtp_port || 465;
      el('uf-smtp-security').value = _smtpSecurity(existing);
      el('uf-smtp-user').value = existing.smtp_user || '';
      el('uf-email-default').checked = !!existing.is_default;
      // If the saved SMTP user matches the IMAP user, keep the "Same as
      // IMAP" toggle ON (and stay hidden). Otherwise turn it off so the
      // separate SMTP credentials are visible for editing.
      const sameCreds = !!(existing.imap_user && existing.smtp_user && existing.imap_user === existing.smtp_user);
      el('uf-smtp-same').checked = sameCreds || !existing.smtp_user;
      _syncSmtpSame();
    } else {
      el('uf-imap-port').value = 993;
      el('uf-smtp-port').value = 465;
      el('uf-smtp-security').value = 'ssl';
    }
    el('uf-email-cancel').addEventListener('click', () => { formEl.style.display = 'none'; });

    // Reset the Test button to neutral when the user edits any field
    // after a test — stale green/red would imply the new values were
    // tested too.
    const _resetTestBtn = () => {
      const btn = el('uf-email-test');
      if (!btn) return;
      btn.style.background = '';
      btn.style.borderColor = '';
      btn.style.color = '';
      btn.style.boxShadow = '';
      btn.style.animation = '';
      const ico = btn.querySelector('.uf-email-test-ico');
      if (ico && btn.dataset.origIco) ico.innerHTML = btn.dataset.origIco;
    };
    formEl.querySelectorAll('input, select').forEach(inp => {
      if (inp.id === 'uf-email-msg') return;
      inp.addEventListener('input', _resetTestBtn);
      inp.addEventListener('change', _resetTestBtn);
    });

    // Collect the current form values + apply the "Same as IMAP" mirror —
    // shared by both Save and Test so they agree on what's being sent.
    const _collectBody = () => {
      const body = {
        name: el('uf-email-name').value.trim(),
        from_address: el('uf-email-from').value.trim(),
        display_name: el('uf-display-name').value.trim(),
        imap_host: el('uf-imap-host').value.trim(),
        imap_port: parseInt(el('uf-imap-port').value) || 993,
        imap_user: el('uf-imap-user').value.trim(),
        imap_starttls: el('uf-imap-starttls').checked,
        smtp_host: el('uf-smtp-host').value.trim(),
        smtp_port: parseInt(el('uf-smtp-port').value) || 465,
        smtp_security: el('uf-smtp-security').value,
        smtp_user: el('uf-smtp-user').value.trim(),
        is_default: el('uf-email-default').checked,
      };
      if (el('uf-imap-pass').value) body.imap_password = el('uf-imap-pass').value;
      if (el('uf-smtp-pass').value) body.smtp_password = el('uf-smtp-pass').value;
      if (el('uf-smtp-same').checked) {
        body.smtp_user = body.imap_user;
        if (body.imap_password) body.smtp_password = body.imap_password;
      }
      return body;
    };

    // Spinner SVG kept inline so we can swap it back to the original
    // checkmark on completion. ~13px to match the button icon size.
    const _spinner = '<span style="display:inline-block;width:11px;height:11px;border-radius:50%;border:1.5px solid currentColor;border-top-color:transparent;animation:spin 0.7s linear infinite"></span>';
    const _checkIcon = '<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>';

    // `B2096`. A certificate the Test refused (`d.imap.certificate`,
    // `d.smtp.certificate`) can be trusted from the message, on a server no
    // mail provider runs; the Test then runs again, and passes only if the
    // server still shows what was trusted.
    const _offerTrust = (msg, certs) => {
      const trustBtn = document.createElement('button');
      trustBtn.type = 'button';
      trustBtn.className = 'admin-btn-add';
      trustBtn.style.cssText = 'margin-left:8px;background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));';
      trustBtn.textContent = certs.length > 1 ? 'Trust these certificates' : 'Trust this certificate';
      trustBtn.addEventListener('click', async () => {
        const question = 'Trust only a certificate your own mail server shows. If you did not set up '
          + 'this server or replace its certificate, something else may be answering for it.';
        const details = { items: certs.map(c => ({ label: `${c.kind} ${c.host}:${c.port}`, note: c.fingerprint })) };
        const ok = uiModule.styledConfirm
          ? await uiModule.styledConfirm(question, { title: 'Trust this certificate?', confirmText: 'Trust', danger: true, details })
          : window.confirm(question);
        if (!ok) return;
        trustBtn.disabled = true;
        for (const c of certs) {
          const payload = { host: c.host, port: c.port, fingerprint: c.fingerprint };
          if (isEdit) payload.account_id = editId;
          let t = {};
          try {
            const r = await fetch('/api/email/accounts/trust-certificate', {
              method: 'POST', credentials: 'same-origin',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify(payload),
            });
            t = await r.json();
          } catch (e) { t = { error: e.message }; }
          if (!t.ok) {
            msg.textContent = t.error || 'The certificate was not trusted.';
            msg.style.color = 'var(--red)';
            return;
          }
        }
        el('uf-email-test').click();
      });
      msg.appendChild(document.createTextNode(' '));
      msg.appendChild(trustBtn);
    };

    el('uf-email-test').addEventListener('click', async () => {
      const body = _collectBody();
      // Edit-mode + blank password = use the saved row's stored creds
      // via the account_id shortcut. Other overrides in the body still
      // win (server merges).
      if (isEdit && !body.imap_password) body.account_id = editId;
      const msg = el('uf-email-msg');
      const btn = el('uf-email-test');
      const ico = btn.querySelector('.uf-email-test-ico');
      btn.dataset.origIco = btn.dataset.origIco || ico.innerHTML;
      btn.disabled = true;
      // Clear any prior green/red while testing.
      btn.style.background = '';
      btn.style.borderColor = '';
      btn.style.color = '';
      btn.style.boxShadow = '';
      btn.style.animation = '';
      // Use the canonical whirlpool spinner so this matches Probe / Test
      // elsewhere; fall back to the inline CSS ring if the module fails.
      try {
        const sp = window.spinnerModule || (await import('./spinner.js')).default;
        const wp = sp.createWhirlpool(11);
        wp.element.style.cssText = 'display:inline-flex;width:11px;height:11px;position:relative;top:-2px;';
        ico.innerHTML = '';
        ico.appendChild(wp.element);
      } catch (_) { ico.innerHTML = _spinner; }
      msg.textContent = '';
      msg.style.color = '';
      try {
        const r = await fetch('/api/email/accounts/test', {
          method: 'POST', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        });
        const d = await r.json();
        if (d.ok) {
          // Button becomes the indicator — green checkmark with the
          // cookbook-style halo + breathing animation. No status text;
          // the glow is the signal.
          btn.style.background = 'var(--green, #50fa7b)';
          btn.style.borderColor = 'var(--green, #50fa7b)';
          btn.style.color = '#0b0';
          btn.style.boxShadow =
            '0 0 0 2px color-mix(in srgb, var(--green, #50fa7b) 25%, transparent),'
          + ' 0 0 10px 2px color-mix(in srgb, var(--green, #50fa7b) 55%, transparent)';
          btn.style.animation = 'cookbook-srv-glow-ok 2.4s ease-in-out infinite';
          ico.innerHTML = _checkIcon;
        } else {
          // Failure — red glow, original icon, error detail in status
          // text so we can say WHICH half failed (IMAP vs SMTP).
          btn.style.background = 'var(--red)';
          btn.style.borderColor = 'var(--red)';
          btn.style.color = '#fff';
          btn.style.boxShadow =
            '0 0 0 2px color-mix(in srgb, var(--red) 25%, transparent),'
          + ' 0 0 10px 2px color-mix(in srgb, var(--red) 55%, transparent)';
          ico.innerHTML = btn.dataset.origIco;
          const imap = d.imap?.ok ? 'IMAP ok' : `IMAP: ${d.imap?.error || 'fail'}`;
          const smtp = d.smtp ? (d.smtp.ok ? ' · SMTP ok' : ` · SMTP: ${d.smtp.error || 'fail'}`) : '';
          msg.textContent = imap + smtp;
          msg.style.color = 'var(--red)';
          const certs = [['IMAP', d.imap?.certificate], ['SMTP', d.smtp?.certificate]]
            .filter(([, c]) => c && c.trustable)
            .map(([kind, c]) => ({ ...c, kind }));
          if (certs.length) _offerTrust(msg, certs);
        }
      } catch (e) {
        btn.style.background = 'var(--red)';
        btn.style.borderColor = 'var(--red)';
        btn.style.color = '#fff';
        ico.innerHTML = btn.dataset.origIco;
        msg.textContent = 'Test error: ' + e.message;
        msg.style.color = 'var(--red)';
      } finally {
        btn.disabled = false;
      }
    });

    el('uf-email-save').addEventListener('click', async () => {
      const body = _collectBody();
      // Name is optional — fall back to Email so the list still has a label.
      if (!body.name) body.name = body.from_address;
      if (!body.name) { el('uf-email-msg').textContent = 'Need at least a Name or Email'; el('uf-email-msg').style.color = 'var(--red)'; return; }
      const saveBtn = el('uf-email-save');
      saveBtn.disabled = true;
      const saveIcoEl = saveBtn.querySelector('.uf-email-save-ico');
      const saveLblEl = saveBtn.querySelector('.uf-email-save-label');
      const prevIco = saveIcoEl.innerHTML;
      const prevLbl = saveLblEl.textContent;
      saveIcoEl.innerHTML = _spinner;
      saveLblEl.textContent = 'Saving…';
      try {
        const url = isEdit ? `/api/email/accounts/${editId}` : '/api/email/accounts';
        const method = isEdit ? 'PUT' : 'POST';
        const r = await fetch(url, {
          method, credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        });
        const d = await r.json();
        if (!(d.ok || d.id)) {
          el('uf-email-msg').textContent = d.error || 'Failed';
          el('uf-email-msg').style.color = 'var(--red)';
          return;
        }
        el('uf-email-msg').textContent = 'Saved';
        el('uf-email-msg').style.color = 'var(--green,#50fa7b)';
        integrationNotice = 'Email account saved. For more settings, go to Settings > Email.';
        formEl.style.display = 'none';
        await renderList();
        notifyIntegrationsChanged();
      } catch (e) {
        el('uf-email-msg').textContent = 'Error: ' + e.message;
        el('uf-email-msg').style.color = 'var(--red)';
      } finally {
        saveBtn.disabled = false;
        saveIcoEl.innerHTML = prevIco;
        saveLblEl.textContent = prevLbl;
      }
    });
  }

  // ── Vaultwarden form ──
  async function showVaultForm() {
    formEl.innerHTML = `
      <div class="admin-card" style="margin-top:8px">
        <h2 style="font-size:13px">Vaultwarden (Password Vault)</h2>
        <div id="uf-vault-status" style="font-size:11px;opacity:0.7;margin-bottom:8px">Loading...</div>
        <div class="settings-col">
          <div class="settings-row"><label class="settings-label">Server URL</label><input id="uf-vault-url" class="settings-input" placeholder="https://vault.example.com"></div>
          <div class="settings-row"><label class="settings-label">Email</label><input id="uf-vault-email" class="settings-input" placeholder="you@example.com"></div>
          <div class="settings-row"><label class="settings-label">Master Password</label><input id="uf-vault-pass" class="settings-input" type="password" placeholder="Only required for Login / Unlock"></div>
          <div class="settings-row" style="margin-top:10px;align-items:center;justify-content:flex-end;gap:6px;flex-wrap:wrap;">
            <span id="uf-vault-msg" style="font-size:11px;flex:1;margin-right:8px"></span>
            <button class="admin-btn-add" id="uf-vault-save" style="background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));font-weight:600;">Save Config</button>
            <button class="admin-btn-add" id="uf-vault-login" style="background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));">Login</button>
            <button class="admin-btn-add" id="uf-vault-unlock" style="background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));">Unlock</button>
            <button class="admin-btn-add" id="uf-vault-lock" style="background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));">Lock</button>
            <button class="admin-btn-add" id="uf-vault-logout" style="background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));">Logout</button>
            <button class="admin-btn-add" id="uf-vault-cancel" style="background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));">Cancel</button>
          </div>
          <div style="font-size:10px;opacity:0.5;margin-top:6px;line-height:1.4">
            <strong>Login</strong> registers this device with your Vaultwarden account (once per account).<br>
            <strong>Unlock</strong> decrypts the vault — required after restart or Lock. Session is saved so the assistant can read passwords.
          </div>
        </div>
      </div>`;

    const msg = (text, color) => {
      const m = el('uf-vault-msg');
      m.textContent = text || '';
      m.style.color = color || '';
    };

    async function refreshStatus() {
      try {
        const r = await fetch('/api/vault/config', { credentials: 'same-origin' });
        const d = await r.json();
        el('uf-vault-url').value = d.server_url || '';
        el('uf-vault-email').value = d.email || '';
        const installed = d.bw_installed;
        const parts = [];
        parts.push(installed ? 'bw CLI: installed' : 'bw CLI: NOT installed (install nodejs-bitwarden-cli)');
        parts.push(d.unlocked ? 'Status: UNLOCKED' : 'Status: locked');
        if (d.unlocked_at) parts.push(`Last unlock: ${d.unlocked_at.replace('T',' ').slice(0,19)}`);
        const statusEl = el('uf-vault-status');
        statusEl.textContent = parts.join(' — ');
        statusEl.style.color = !installed ? 'var(--red)' : d.unlocked ? 'var(--green,#50fa7b)' : '';
      } catch (_) {
        el('uf-vault-status').textContent = 'Failed to load vault status';
      }
    }
    await refreshStatus();

    el('uf-vault-cancel').addEventListener('click', () => { formEl.style.display = 'none'; });

    el('uf-vault-save').addEventListener('click', async () => {
      msg('Saving...');
      try {
        const r = await fetch('/api/vault/config', {
          method: 'POST', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ server_url: el('uf-vault-url').value, email: el('uf-vault-email').value }),
        });
        const d = await r.json();
        if (d.ok) { msg('Saved', 'var(--green,#50fa7b)'); await refreshStatus(); await renderList(); }
        else msg(d.error || 'Failed', 'var(--red)');
      } catch (e) { msg('Error: ' + e.message, 'var(--red)'); }
    });

    el('uf-vault-login').addEventListener('click', async () => {
      const email = el('uf-vault-email').value.trim();
      const pass = el('uf-vault-pass').value;
      if (!email || !pass) { msg('Email + master password required', 'var(--red)'); return; }
      msg('Logging in...');
      try {
        const r = await fetch('/api/vault/login', {
          method: 'POST', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ email, master_password: pass }),
        });
        const d = await r.json();
        if (d.ok) {
          msg(d.already ? 'Already logged in — use Unlock' : 'Logged in', 'var(--green,#50fa7b)');
          el('uf-vault-pass').value = '';
          await refreshStatus(); await renderList();
        } else msg(d.error || 'Login failed', 'var(--red)');
      } catch (e) { msg('Error: ' + e.message, 'var(--red)'); }
    });

    el('uf-vault-unlock').addEventListener('click', async () => {
      const pass = el('uf-vault-pass').value;
      if (!pass) { msg('Master password required', 'var(--red)'); return; }
      msg('Unlocking...');
      try {
        const r = await fetch('/api/vault/unlock', {
          method: 'POST', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ master_password: pass }),
        });
        const d = await r.json();
        if (d.ok) {
          msg('Vault unlocked', 'var(--green,#50fa7b)');
          el('uf-vault-pass').value = '';
          await refreshStatus(); await renderList();
        } else msg(d.error || 'Unlock failed', 'var(--red)');
      } catch (e) { msg('Error: ' + e.message, 'var(--red)'); }
    });

    el('uf-vault-lock').addEventListener('click', async () => {
      msg('Locking...');
      try {
        await fetch('/api/vault/lock', { method: 'POST', credentials: 'same-origin' });
        msg('Locked', 'var(--green,#50fa7b)');
        await refreshStatus(); await renderList();
      } catch (e) { msg('Error: ' + e.message, 'var(--red)'); }
    });

    el('uf-vault-logout').addEventListener('click', async () => {
      if (!await window.styledConfirm('Log out of Bitwarden CLI? You\'ll need to re-enter your master password to log back in.', { confirmText: 'Log out' })) return;
      msg('Logging out...');
      try {
        await fetch('/api/vault/logout', { method: 'POST', credentials: 'same-origin' });
        msg('Logged out', 'var(--green,#50fa7b)');
        await refreshStatus(); await renderList();
      } catch (e) { msg('Error: ' + e.message, 'var(--red)'); }
    });
  }

  // ── MCP form — full management view ──
  //
  // `P22-22`. `options`: `{ edit: srv }` draws the add form's own editors
  // filled from the server and saves through `PUT` (one function, both modes —
  // `Law 7`); `{ registration }` fills the add form from a server built in a
  // workstation (*Register*). Everything is drawn into `formEl`, the element
  // with id `unified-intg-form`, wherever `P22-21` has put it.
  async function showMcpForm(editId, options) {
    const editing = options && options.edit ? options.edit : null;
    const registration = options && options.registration ? options.registration : null;
    // `integrate-e`. A built server registered AGAIN after its code changed:
    // its own row (Edit, `PUT`), with the registration's command and
    // arguments — the new fingerprint — over the row's.
    const prefill = editing && registration
      ? { ...editing, command: registration.command, args: registration.args }
      : (editing || registration || null);
    // Toggle an in-flight loading state on a button (disabled + dimmed + label).
    function _setBtnLoading(btn, loading, label) {
      if (!btn) return;
      btn.disabled = loading;
      btn.style.opacity = loading ? '0.6' : '';
      btn.style.cursor = loading ? 'progress' : '';
      if (label != null) btn.textContent = label;
    }
    function _showMcpPasteback(id) {
      const msg = el('uf-mcp-msg'); if (!msg) return;
      if (el('uf-mcp-pasteback')) return;  // already shown
      msg.innerHTML =
        'Authorize in the opened tab. If the redirect fails (remote access), paste the resulting URL here: ' +
        '<input id="uf-mcp-pasteback" class="settings-input" placeholder="http://localhost:7000/api/mcp/oauth/callback?code=..." style="margin-top:4px">' +
        '<button class="admin-btn-sm" id="uf-mcp-paste-go" style="margin-top:4px">Submit</button>';
      const pasteGo = el('uf-mcp-paste-go');
      if (pasteGo) pasteGo.addEventListener('click', async () => {
        const cb = el('uf-mcp-pasteback').value.trim();
        if (!cb) return;
        const pf = new FormData(); pf.append('callback_url', cb);
        _setBtnLoading(pasteGo, true, 'Submitting…');
        try {
          await fetch(`/api/mcp/oauth/exchange/${id}`, { method: 'POST', credentials: 'same-origin', body: pf });
        } finally {
          _setBtnLoading(pasteGo, false, 'Submit');
        }
      });
    }

    // Drives the OAuth flow: waits for the auth_url (discovery+DCR may lag),
    // opens it once, then resolves on connected/error.
    async function _handleMcpAuth(id, initialAuthUrl, tries = 90) {
      let opened = false;
      const openAuth = (u) => { if (!opened && u) { opened = true; window.open(u, '_blank', 'noopener'); _showMcpPasteback(id); } };
      openAuth(initialAuthUrl);
      const msg = el('uf-mcp-msg');
      let fails = 0;
      for (let i = 0; i < tries; i++) {
        await new Promise(res => setTimeout(res, 2000));
        try {
          const r = await fetch('/api/mcp/servers', { credentials: 'same-origin' });
          if (!r.ok) throw new Error('HTTP ' + r.status);
          const list = await r.json();
          fails = 0;
          const s = Array.isArray(list) ? list.find(x => x.id === id) : null;
          if (!s) continue;
          if (s.auth_url) openAuth(s.auth_url);
          if (s.status === 'connected') {
            if (msg) msg.textContent = `Connected (${s.tool_count || 0} tools)`;
            await renderList(); return;
          }
          if (s.status === 'error') {
            if (msg) msg.textContent = `Failed: ${s.error || 'unknown'}`; return;
          }
        } catch (e) {
          // Tolerate a single blip, but surface persistent failures instead of
          // silently polling until timeout.
          if (++fails >= 5 && msg) msg.textContent = `Status check failing (${e.message || 'network error'}) — still retrying…`;
        }
      }
      if (msg) msg.textContent = 'Authorization timed out. Reconnect from the server list to retry.';
    }
    if (editId && editId !== 'new') {
      // Show management view for existing server
      formEl.innerHTML = '<div class="admin-card" style="margin-top:8px"><span style="opacity:0.5;font-size:11px">Loading...</span></div>';
      try {
        const res = await fetch('/api/mcp/servers', { credentials: 'same-origin' });
        const servers = await res.json();
        const srv = servers.find(s => (s.id || s.name) === editId);
        if (!srv) { formEl.innerHTML = '<div class="admin-card" style="margin-top:8px">Server not found</div>'; return; }
        // `Law 14`. This line used to shadow the module's `esc` (which
        // forwards to the canonical `uiModule.esc` in `static/js/ui.js`)
        // with a copy that escapes `&` and `<` and **not** `"`, `'` or `>` —
        // inside the one function that put third-party text into an HTML
        // attribute (`title="${esc(t.description)}"`, now gone with the
        // node-built tool rows). Removed rather than fixed: there is one
        // `esc` and it is two scopes up.
        const statusColor = srv.needs_oauth ? '#e5a33a' : srv.status === 'connected' ? 'var(--green,#50fa7b)' : srv.status === 'error' ? 'var(--red)' : 'var(--fg)';
        const toolInfo = srv.status === 'connected' ? `${srv.enabled_tool_count}/${srv.tool_count} tools` : '';
        const statusText = srv.needs_oauth ? 'Needs authorization' : srv.status === 'connected' ? `Connected (${toolInfo})` : srv.status === 'error' ? `Error: ${esc(srv.error || 'unknown')}` : 'Disconnected';
        formEl.innerHTML = `
          <div class="admin-card" style="margin-top:8px">
            <h2 style="font-size:13px">${esc(srv.name)}</h2>
            <div style="display:flex;align-items:center;gap:6px;margin-bottom:8px">
              <span style="display:inline-block;width:8px;height:8px;border-radius:50%;background:${statusColor}"></span>
              <span style="font-size:11px;opacity:0.7">${statusText}</span>
            </div>
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:8px;justify-content:flex-end;">
              <span id="uf-mcp-msg" style="font-size:11px;flex:1;margin-right:8px"></span>
              ${srv.needs_oauth ? `<a href="/api/mcp/oauth/authorize/${esc(encodeURIComponent(srv.id))}" target="_blank" class="admin-btn-add" style="background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));text-decoration:none;font-weight:600;">Authorize</a>` : ''}
              <button class="admin-btn-add" id="uf-mcp-edit" style="background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));">Edit</button>
              <button class="admin-btn-add" id="uf-mcp-reconnect" style="background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));">Reconnect</button>
              <button class="admin-btn-add" id="uf-mcp-toggle" style="background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));">${srv.is_enabled ? 'Disable' : 'Enable'}</button>
              <button class="admin-btn-add" id="uf-mcp-cancel" style="background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));">Close</button>
            </div>
            <div id="uf-mcp-tools-panel"></div>
          </div>`;
        // Reconnect
        el('uf-mcp-reconnect').addEventListener('click', async () => {
          const msg = el('uf-mcp-msg'); msg.textContent = 'Reconnecting...';
          try {
            const r = await fetch(`/api/mcp/servers/${srv.id}/reconnect`, { method: 'POST', credentials: 'same-origin' });
            const d = await r.json();
            msg.textContent = d.connected ? `Connected (${d.tool_count} tools)` : `Failed: ${d.error || 'unknown'}`;
            await renderList();
            showMcpForm(editId); // refresh this view
          } catch (e) { msg.textContent = 'Failed'; }
        });
        // Toggle enable/disable
        el('uf-mcp-toggle').addEventListener('click', async () => {
          const fd = new FormData(); fd.append('is_enabled', String(!srv.is_enabled));
          await fetch(`/api/mcp/servers/${srv.id}`, { method: 'PATCH', body: fd, credentials: 'same-origin' });
          await renderList();
          showMcpForm(editId);
        });
        el('uf-mcp-cancel').addEventListener('click', () => { formEl.style.display = 'none'; });
        // `P22-22`. Edit: the add form's own editors, filled from this row.
        el('uf-mcp-edit').addEventListener('click', () => showMcpForm('new', { edit: srv }));
        // Load tools list
        if (srv.status === 'connected' && srv.tool_count > 0) {
          const panel = el('uf-mcp-tools-panel');
          try {
            const tr = await fetch(`/api/mcp/servers/${srv.id}/tools`, { credentials: 'same-origin' });
            const tools = await tr.json();
            if (tools.length) {
              const disabled = new Set(tools.filter(t => t.is_disabled).map(t => t.name));
              // `P8-48`, read half. The header carries no third-party text and
              // stays a template; every row is built node by node, because the
              // names and descriptions in it are written by the MCP server and
              // because each row now opens onto the tool's `input_schema` —
              // which this endpoint has always returned and no frontend file
              // has ever read (`grep -c input_schema static/` was 0).
              panel.innerHTML = `<div class="mcp-tools-header"><span>Tools</span><span style="display:flex;gap:8px;align-items:center"><span class="mcp-tools-count">${tools.length - disabled.size}/${tools.length} enabled</span><a href="#" id="uf-mcp-all">All</a> <a href="#" id="uf-mcp-none">None</a></span></div><div class="mcp-tools-list"></div>`;
              const toolList = panel.querySelector('.mcp-tools-list');
              // `P8-48`. Save the operator's own read/write answer for one
              // tool, then read the verdict back from the one endpoint that
              // computes it. The read-back is not optional and not a second
              // computation: clearing an override on a tool whose server
              // declares `readOnlyHint` must fall back to *the server's word*,
              // and only `McpManager.readonly_verdict` knows that — a browser
              // that assumed "cleared means guessed" would be wrong on every
              // annotated server (`Law 14`).
              //
              // `P8-48`, re-cut: the same save carries the operator's wording
              // for the model (`onDescription`). One entry now holds both
              // answers, so each button sends only its own key and `null`
              // takes back that key alone — `Server's answer` used to send
              // `null` for the whole entry, which would now take the wording
              // with it.
              const saveToolOverride = async (toolName, patch) => {
                const body = { overrides: { [toolName]: patch } };
                const r = await fetch(`/api/mcp/servers/${srv.id}/tools`, {
                  method: 'PATCH',
                  headers: { 'Content-Type': 'application/json' },
                  credentials: 'same-origin',
                  body: JSON.stringify(body),
                });
                if (!r.ok) {
                  let payload = {};
                  try { payload = await r.json(); } catch (_) { payload = {}; }
                  throw new Error(describeServerRefusal(r.status, payload).text);
                }
                // A failed read-back is not a failed save: the row falls back
                // to what it knows rather than telling the operator their
                // answer was refused when it was stored.
                try {
                  const back = await fetch(`/api/mcp/servers/${srv.id}/tools`, { credentials: 'same-origin' });
                  const fresh = await back.json();
                  return Array.isArray(fresh) ? fresh.find(t => t.name === toolName) : undefined;
                } catch (_) { return undefined; }
              };
              const onOverride = (toolName, value) => saveToolOverride(toolName, { read_only: value });
              const onDescription = (toolName, text) => saveToolOverride(toolName, { description: text });
              // `P22-22`. *Try*: the call the agent makes (`McpManager.call_tool`,
              // `P8-36`), from a form built from the tool's own schema; what came
              // back is drawn as text. A refusal is the route's own sentence.
              const callMcpTool = async (toolName, args) => {
                const r = await fetch(`/api/mcp/servers/${encodeURIComponent(srv.id)}/call`, {
                  method: 'POST',
                  headers: { 'Content-Type': 'application/json' },
                  credentials: 'same-origin',
                  body: JSON.stringify({ tool: toolName, arguments: args }),
                });
                let payload = {};
                try { payload = await r.json(); } catch (_) { payload = {}; }
                if (!r.ok) throw new Error(describeServerRefusal(r.status, payload).text);
                return payload;
              };
              const onTry = (tool, host) => mountToolTry(host, { tool, call: (args) => callMcpTool(tool.name, args) });
              tools.forEach(t => toolList.appendChild(createMcpToolRow(t, { onOverride, onDescription, onTry })));
              const saveFn = async () => {
                const dis = [];
                panel.querySelectorAll('input[type=checkbox]').forEach(cb => { if (!cb.checked) dis.push(cb.dataset.mcpToolName); });
                await fetch(`/api/mcp/servers/${srv.id}/tools`, { method: 'PATCH', headers: { 'Content-Type': 'application/json' }, credentials: 'same-origin', body: JSON.stringify({ disabled: dis }) });
                const cnt = panel.querySelector('.mcp-tools-count');
                if (cnt) cnt.textContent = `${tools.length - dis.length}/${tools.length} enabled`;
              };
              panel.querySelectorAll('input[type=checkbox]').forEach(cb => cb.addEventListener('change', saveFn));
              el('uf-mcp-all')?.addEventListener('click', (e) => { e.preventDefault(); panel.querySelectorAll('input[type=checkbox]').forEach(cb => cb.checked = true); saveFn(); });
              el('uf-mcp-none')?.addEventListener('click', (e) => { e.preventDefault(); panel.querySelectorAll('input[type=checkbox]').forEach(cb => cb.checked = false); saveFn(); });
            }
          } catch (_) { panel.innerHTML = '<span style="opacity:0.5;font-size:11px">Failed to load tools</span>'; }
        }
      } catch (_) { formEl.innerHTML = '<div class="admin-card" style="margin-top:8px">Failed to load server</div>'; }
    } else {
      // Add new MCP server form
      formEl.innerHTML = `
        <div class="admin-card" style="margin-top:8px">
          <h2 style="font-size:13px">${editing ? `Edit ${esc(editing.name)}` : 'Add MCP Server'}</h2>
          <div class="settings-col">
            <!-- B1130. An admin's list of builds people sent for registration
                 (mcpBuild.js mountBuildsSent); empty for everyone else. -->
            <div id="uf-mcp-sent-mount"></div>
            <!-- P22-22. "Build an MCP server" — greyed with the workstation's
                 own sentence when it cannot be used (mcpBuild.js) — and the
                 line a form filled from a workstation build carries. -->
            <div id="uf-mcp-build-mount"></div>
            <div id="uf-mcp-prefill-note" style="font-size:11px;line-height:1.45;opacity:0.85;"></div>
            <!-- P8-45. "Start from" — the preset catalogue that sat unreachable
                 in admin.js, filling the fields below rather than a second form
                 (Law 14). Built by createMcpPresetPicker in
                 static/js/settings/mcpPresets.js. -->
            <div id="uf-mcp-preset-mount"></div>
            <div class="settings-row"><label class="settings-label">Name</label><input id="uf-mcp-name" class="settings-input" placeholder="Server name"></div>
            <div class="settings-row"><label class="settings-label">Transport</label><select id="uf-mcp-transport" class="settings-input"><option value="stdio">stdio</option><option value="sse">SSE</option><option value="http">Streamable HTTP</option></select></div>
            <div id="uf-mcp-stdio-fields" style="display:flex;flex-direction:column;gap:6px;">
              <div class="settings-row"><label class="settings-label">Command</label><input id="uf-mcp-cmd" class="settings-input" placeholder="npx"></div>
              <!-- P8-46. These two were single-line JSON text boxes a person
                   had to fill with ["-y", "@scope/pkg"] by hand. They are now
                   mount points for createMcpFieldEditor, which gives the field
                   one box per argument and a KEY/value pair per variable, and
                   keeps the JSON textarea behind "Paste JSON" as a second mode
                   of the same field rather than a second field (Law 1 keeps
                   the raw route, Law 14 keeps it one field). -->
              <div id="uf-mcp-args-mount"></div>
              <div id="uf-mcp-env-mount"></div>
              <div id="uf-mcp-preview" style="font-size:11px;opacity:0.65;line-height:1.45;margin-top:2px;"></div>
            </div>
            <div id="uf-mcp-sse-fields" style="display:none;flex-direction:column;gap:6px;">
              <div class="settings-row"><label class="settings-label">URL</label><input id="uf-mcp-url" class="settings-input" placeholder="http://localhost:3001/sse"></div>
            </div>
            <div class="settings-row" style="margin-top:10px;align-items:center;justify-content:flex-end;gap:6px;">
              <span id="uf-mcp-msg" style="font-size:11px;flex:1;margin-right:8px"></span>
              <button class="admin-btn-add" id="uf-mcp-save" style="background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));font-weight:600;">Save</button>
              <button class="admin-btn-add" id="uf-mcp-cancel" style="background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));">Cancel</button>
            </div>
          </div>
        </div>`;
      // `P8-46`. One editor per field, and a live line saying exactly what
      // will be run. The preview is the onboarding half (`P8-00`): a person
      // who has never registered an MCP server cannot tell from "Command" and
      // "Arguments" what the two add up to, and the one sentence that answers
      // it is the command itself.
      const argsField = createMcpFieldEditor({
        kind: 'args',
        hint: 'One box per argument — exactly what you would type after the command. '
          + 'Most servers need two: -y and the package name.',
      });
      const envField = createMcpFieldEditor({
        kind: 'env',
        hint: 'Variables the server is started with. Tokens and API keys go here, '
          + 'not in the arguments, where they would show up in the process list.',
      });
      el('uf-mcp-args-mount').replaceChildren(argsField.element);
      el('uf-mcp-env-mount').replaceChildren(envField.element);
      const _renderMcpPreview = () => {
        const box = el('uf-mcp-preview');
        if (!box) return;
        const line = formatCommandLine(el('uf-mcp-cmd').value, argsField.peek() || []);
        box.replaceChildren();
        if (!line) return;
        const lead = document.createElement('span');
        lead.textContent = 'Pantheon will run: ';
        const code = document.createElement('code');
        code.textContent = line;
        code.style.cssText = 'font-family:monospace;color:var(--fg);opacity:0.95;';
        box.appendChild(lead);
        box.appendChild(code);
      };
      argsField.onChange(_renderMcpPreview);
      el('uf-mcp-cmd').addEventListener('input', _renderMcpPreview);
      _renderMcpPreview();
      el('uf-mcp-transport').addEventListener('change', () => {
        const v = el('uf-mcp-transport').value;
        const isUrl = (v === 'sse' || v === 'http');
        el('uf-mcp-stdio-fields').style.display = isUrl ? 'none' : 'flex';
        el('uf-mcp-sse-fields').style.display = isUrl ? 'flex' : 'none';
        const urlInput = el('uf-mcp-url');
        if (urlInput) urlInput.placeholder = (v === 'http') ? 'https://mcp.example.com/mcp' : 'http://localhost:3001/sse';
      });
      // `P22-22`. Filled from the server (Edit) or from a server built in a
      // workstation (Register) — the same editors, so the same preview, the
      // same field-level refusals and the same save rules.
      if (prefill) {
        el('uf-mcp-name').value = String(prefill.name || '');
        el('uf-mcp-transport').value = ['sse', 'http'].includes(prefill.transport) ? prefill.transport : 'stdio';
        el('uf-mcp-cmd').value = String(prefill.command || '');
        el('uf-mcp-url').value = String(prefill.url || '');
        argsField.setValue(Array.isArray(prefill.args) ? prefill.args : []);
        envField.setValue(prefill.env && typeof prefill.env === 'object' && !Array.isArray(prefill.env) ? prefill.env : {});
        el('uf-mcp-transport').dispatchEvent(new Event('change'));
        _renderMcpPreview();
      }
      if (editing && registration) {
        el('uf-mcp-prefill-note').textContent = 'Registered before, with other code. Saving it registers the code '
          + 'as it is now — that is what you are approving; until then its tools do not run.';
      }
      if (!editing && registration) {
        const regArgs = Array.isArray(prefill.args) ? prefill.args : [];
        const at = regArgs.indexOf('--owner');
        const who = at >= 0 ? String(regArgs[at + 1] || '') : '';
        const whose = who && !who.startsWith('__') ? `${who}'s workstation account` : 'the workstation account of the person who built it';
        el('uf-mcp-prefill-note').textContent = 'Built in a workstation. Once you save it, every assistant on this '
          + `Pantheon can call it, and each call runs in ${whose}, with their files — nothing they wrote runs as Pantheon.`;
      }
      // `integrate-e`. *Register* on a server built in a workstation: a server
      // already registered for the same author and folder is registered AGAIN —
      // its own row, through Edit (`PUT`, `require_admin`), with the new
      // fingerprint — rather than a second row beside the first. The relay's flags
      // are read from the registration (`--owner`, `--server`), not restated.
      function _relayOf(args) {
        const a = Array.isArray(args) ? args.map(String) : [];
        if (!a.length || !/(^|\/)workstation_mcp\.py$/.test(a[0])) return null;
        const flag = (f) => { const i = a.indexOf(f); return i > 0 ? a[i + 1] : null; };
        return { owner: flag('--owner'), server: flag('--server') };
      }
      async function registerBuilt(registration) {
        const want = _relayOf(registration && registration.args);
        let existing = null;
        if (want) {
          try {
            const r = await fetch('/api/mcp/servers', { credentials: 'same-origin' });
            const list = r.ok ? await r.json() : [];
            existing = (Array.isArray(list) ? list : []).find((s) => {
              const got = _relayOf(s && s.args);
              return got && got.owner === want.owner && got.server === want.server;
            }) || null;
          } catch (_) { existing = null; }
        }
        if (existing) return showMcpForm('new', { edit: existing, registration });
        return showMcpForm('new', { registration });
      }
      // `P22-22`. *Build an MCP server*, drawn into this same form element.
      const showMcpBuild = () => mountMcpBuild(formEl, {
        isAdmin: !!window._isAdmin,
        onRegister: registerBuilt,
        onClose: () => { formEl.style.display = 'none'; },
      });
      if (!prefill) mountMcpBuildDoor(el('uf-mcp-build-mount'), { onOpen: showMcpBuild });
      // `B1130`. What people sent for registration, for an admin: Register is
      // `registerBuilt`, the same fill as an admin's own build — this form, or
      // the server's Edit when it was registered before — pin included.
      if (!prefill && window._isAdmin) mountBuildsSent(el('uf-mcp-sent-mount'), { onRegister: registerBuilt });
      // `P8-45`. The picker fills THESE controls — the ones above, which the
      // save below reads — and says in place what the person must supply and
      // what this install makes of the command, asked of the server's own rule
      // (`POST /api/mcp/check`) rather than restated here.
      const presetPicker = createMcpPresetPicker({
        fields: {
          name: el('uf-mcp-name'),
          transport: el('uf-mcp-transport'),
          command: el('uf-mcp-cmd'),
          args: argsField,
          env: envField,
        },
        checkLaunch: async (registration) => {
          const r = await fetch('/api/mcp/check', {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(registration),
          });
          const data = await r.json().catch(() => ({}));
          if (!r.ok) throw new Error(describeServerRefusal(r.status, data).text);
          return data;
        },
      });
      // A form filled from a row or a build is not a preset choice to make.
      if (!prefill) el('uf-mcp-preset-mount').replaceChildren(presetPicker.element);
      el('uf-mcp-cancel').addEventListener('click', () => {
        if (editing) showMcpForm(editing.id);
        else formEl.style.display = 'none';
      });
      // `P22-22`. Edit saves through `PUT /api/mcp/servers/{id}` (`P8-35`: the
      // id is kept, and so are `disabled_tools` and `tool_overrides`); the
      // route's `_parsed_json_field` rule is unchanged. A refusal lands on the
      // field it names, as the add path's does; the two lists the route keeps
      // for a person are said in words (`describeMcpEdit`).
      const saveMcpEdit = async (fd) => {
        const r = await fetch(`/api/mcp/servers/${encodeURIComponent(editing.id)}`, { method: 'PUT', credentials: 'same-origin', body: fd });
        const data = await r.json().catch(() => ({}));
        if (!r.ok) {
          const refusal = describeServerRefusal(r.status, data);
          const onField = refusal.field === 'args' ? argsField
            : refusal.field === 'env' ? envField : null;
          if (onField) {
            onField.showProblem({ title: 'The server refused this', detail: refusal.text });
            el('uf-mcp-msg').textContent = 'Not saved — see above.';
          } else {
            el('uf-mcp-msg').textContent = refusal.text;
          }
          return data;
        }
        await renderList();
        await showMcpForm(editing.id);
        const said = el('uf-mcp-msg');
        if (said) said.textContent = describeMcpEdit(data);
        return data;
      };
      el('uf-mcp-save').addEventListener('click', async () => {
        const transport = el('uf-mcp-transport').value;
        // routes/mcp_routes.py uses FastAPI Form(...) — send multipart, not JSON.
        const fd = new FormData();
        fd.append('name', el('uf-mcp-name').value);
        fd.append('transport', transport);
        if (transport === 'stdio') {
          fd.append('command', el('uf-mcp-cmd').value);
          // Neither is silently defaulted. A swallowed parse error here sends
          // the server a value it will discard, and the operator is told the
          // server was added — an empty argv reads as a broken package and an
          // empty env reads as a bad token, so the typo is the one explanation
          // nobody reaches for. The server refuses these too (`Law 13` cuts
          // both ways: a rule in two places is one that can disagree), so this
          // is here to say *which field* before a round trip, not instead of it.
          //
          // `P8-46` finishes the sentence the message started. It said which
          // field and stopped there — the shared span at the bottom of the
          // form, eleven pixels, a hundred and forty pixels from the box it
          // was about, repeating the format name back at someone who had just
          // failed to produce it. `read()` now returns the field's own reading
          // of what is wrong, `showProblem` draws it **against that field**
          // with a caret under the character, and nothing typed is cleared.
          argsField.clearProblem(); envField.clearProblem();
          el('uf-mcp-msg').textContent = '';
          const collected = collectMcpStdioFields(argsField, envField);
          if (!collected.ok) {
            const field = collected.field === 'env' ? envField : argsField;
            field.showProblem(collected.problem);
            el('uf-mcp-msg').textContent = collected.field === 'env'
              ? 'Nothing was sent — see Environment above.'
              : 'Nothing was sent — see Arguments above.';
            return;
          }
          fd.append('args', collected.args);
          fd.append('env', collected.env);
          // `P8-45`. A preset that signs in with Google (Gmail) also sends
          // what `add_server` writes the credentials file and the Authorize
          // flow from — ported from the unreachable admin form, whose save
          // was the only one that ever sent them.
          const extras = editing ? {} : presetPicker.saveExtras(JSON.parse(collected.env));
          for (const [key, value] of Object.entries(extras)) fd.append(key, value);
        } else {
          fd.append('url', el('uf-mcp-url').value);
        }
        const saveBtn = el('uf-mcp-save'), cancelBtn = el('uf-mcp-cancel');
        const _origLabel = saveBtn.textContent;
        _setBtnLoading(saveBtn, true, 'Saving…'); if (cancelBtn) cancelBtn.disabled = true;
        try {
          if (editing) { await saveMcpEdit(fd); return; }
          const r = await fetch('/api/mcp/servers', { method: 'POST', credentials: 'same-origin', body: fd });
          const data = await r.json().catch(() => ({}));
          if (r.ok && data.needs_auth) {
            el('uf-mcp-msg').textContent = 'Preparing authorization…';
            _handleMcpAuth(data.id, data.auth_url);
          } else if (r.ok && (data.connected || data.status === 'connected')) {
            el('uf-mcp-msg').textContent = `Connected (${data.tool_count || 0} tools)`;
            formEl.style.display = 'none'; await renderList();
          } else if (r.ok) {
            // `P8-45`. This said "Saved" and closed the form whatever state
            // the server was left in, so a token the server rejected, an `npx`
            // that is not installed, or a Gmail server waiting for Google's
            // sign-in all read as done. The server's own page says which —
            // "Error: …" with Reconnect, or "Needs authorization" with
            // Authorize — so that is where the person lands.
            await renderList();
            await showMcpForm(data.id);
            const note = el('uf-mcp-msg');
            if (note) {
              note.textContent = data.needs_oauth
                ? 'Added. Press Authorize to sign in and connect it.'
                : 'Added, but it is not connected yet — its state is above.';
            }
          } else {
            // `P8-46`. This branch read `r.status` and discarded `data`, so
            // `add_server`'s own `detail` — *"args must be a JSON array, e.g.
            // [\"-y\", \"pkg\"]"*, written to be read by a person — was
            // rendered as **"Failed (400)"**. The server was explaining itself
            // into a socket nobody was listening on. When the detail names a
            // field, the sentence goes on that field rather than in the
            // footer, so the fix and the thing to fix are in one place.
            const refusal = describeServerRefusal(r.status, data);
            const onField = refusal.field === 'args' ? argsField
              : refusal.field === 'env' ? envField : null;
            if (onField) {
              onField.showProblem({ title: 'The server refused this', detail: refusal.text });
              el('uf-mcp-msg').textContent = 'Not added — see above.';
            } else {
              el('uf-mcp-msg').textContent = refusal.text;
            }
          }
        } catch (_) { el('uf-mcp-msg').textContent = 'Failed'; }
        finally { _setBtnLoading(saveBtn, false, _origLabel); if (cancelBtn) cancelBtn.disabled = false; }
      });
    }
  }

  async function showAgentForm(kind, editId) {
    const cfg = AGENT_CONFIGS[kind] || AGENT_CONFIGS.codex;
    let tokens = [];
    try {
      const tokRes = await fetch('/api/tokens', { credentials: 'same-origin' });
      if (tokRes.ok) tokens = await tokRes.json();
    } catch (_) {}

    const toolScopes = [
      { key: 'todos:read', label: 'Todos', detail: 'Read notes and checklists' },
      { key: 'todos:write', label: 'Todos write', detail: 'Create, update, delete, and toggle todo items' },
      { key: 'documents:read', label: 'Documents', detail: 'Read documents when a document API is enabled' },
      { key: 'documents:write', label: 'Documents write', detail: 'Create and update draft documents' },
      { key: 'email:read', label: 'Email', detail: 'Read email when an email API is enabled' },
      { key: 'email:draft', label: 'Email drafts', detail: 'Create email reply drafts without sending' },
      { key: 'email:send', label: 'Email send', detail: 'Send email directly' },
      { key: 'calendar:read', label: 'Calendar', detail: 'Read calendar events when enabled' },
      { key: 'calendar:write', label: 'Calendar write', detail: 'Create and update calendar events' },
      { key: 'memory:read', label: 'Memory', detail: 'Read memory when enabled' },
      { key: 'memory:write', label: 'Memory write', detail: 'Write memory when enabled' },
      { key: 'cookbook:read', label: 'Forge', detail: 'List cookbook tasks + tail their tmux output (debug a model serve from outside the UI)' },
      { key: 'cookbook:launch', label: 'Forge launch', detail: 'Launch and stop cookbook serve tasks. Powerful: runs SSH commands on your configured servers, bounded by the same allowlist the UI uses (vllm/python3/sglang/llama-server/...)' },
      // `code-ide` P20 (`B2434`): the Code page's MCP server (`/api/mcp/code`).
      { key: 'code:read', label: 'Code', detail: 'Your projects in the Code page: list and open them, read and search files, problems, tests and changes waiting for review' },
      { key: 'code:write', label: 'Code write', detail: 'Edit files (each change waits for your review), run commands and tests in a project, and accept or deny changes' },
    ];
    // Strict name-prefix match keeps Codex and Claude tokens in their own forms.
    const agentTokens = (Array.isArray(tokens) ? tokens : []).filter(tok =>
      (tok.name || '').toLowerCase().startsWith(cfg.namePrefix)
    );
    const current = agentTokens.find(t => String(t.id) === String(editId));
    const days = current ? await tokenDays() : NO_CHOICES;   // `B2741`
    const _scopeIcons = {
      todos: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="4" width="16" height="16" rx="2"/><line x1="8" y1="9" x2="16" y2="9"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="13" y2="17"/></svg>',
      documents: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>',
      email: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="4" width="20" height="16" rx="2"/><polyline points="2 6 12 13 22 6"/></svg>',
      calendar: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="18" rx="2" ry="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/></svg>',
      memory: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9.5 2a2.5 2.5 0 0 0-2.5 2.5 2.5 2.5 0 0 0-2.5 2.5A2.5 2.5 0 0 0 2 9.5v3A2.5 2.5 0 0 0 4.5 15a2.5 2.5 0 0 0 2.5 2.5A2.5 2.5 0 0 0 9.5 20H10V2z"/><path d="M14.5 2a2.5 2.5 0 0 1 2.5 2.5 2.5 2.5 0 0 1 2.5 2.5A2.5 2.5 0 0 1 22 9.5v3A2.5 2.5 0 0 1 19.5 15a2.5 2.5 0 0 1-2.5 2.5A2.5 2.5 0 0 1 14.5 20H14V2z"/></svg>',
      code: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>',
      cookbook: '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></svg>',
    };
    const _scopeNiceLabel = (label) => label.replace(/\s+(write|drafts?|send)$/i, '');
    const _scopeAction = (key) => (key.split(':')[1] || '').toLowerCase();
    const _pillStyle = (action) => {
      if (action === 'read') return 'background:rgba(150,150,150,0.18);color:var(--fg-muted,#888);';
      return 'background:color-mix(in srgb, var(--accent, var(--red)) 18%, transparent);color:var(--accent, var(--red));';
    };
    const scopeToggles = (t) => {
      const scopes = new Set(t.scopes || []);
      return toolScopes.map(scope => {
        const tool = scope.key.split(':')[0];
        const action = _scopeAction(scope.key);
        const icon = _scopeIcons[tool] || '';
        const niceLabel = _scopeNiceLabel(scope.label);
        return `
        <label class="settings-row" style="align-items:center;gap:8px;display:flex;min-height:30px;padding:2px 0;">
          <span style="opacity:0.7;display:inline-flex;align-items:center;justify-content:center;width:16px;flex-shrink:0;">${icon}</span>
          <span class="settings-label" style="width:75px;flex-shrink:0;padding:0;">${esc(niceLabel)}</span>
          <span style="font-size:9px;font-weight:600;text-transform:uppercase;letter-spacing:0.5px;padding:1px 7px;border-radius:999px;flex-shrink:0;min-width:44px;text-align:center;margin-left:-3px;box-sizing:border-box;${_pillStyle(action)}">${esc(action)}</span>
          <span style="font-size:11px;line-height:1.35;opacity:0.62;flex:1;min-width:0;">${esc(scope.detail)}</span>
          <label class="admin-switch" style="margin-left:auto;flex-shrink:0;"><input type="checkbox" class="uf-codex-scope" data-token-id="${esc(t.id)}" data-scope="${esc(scope.key)}" ${scopes.has(scope.key) ? 'checked' : ''}><span class="admin-slider"></span></label>
        </label>`;
      }).join('');
    };
    const origin = window.location.origin || '';
    const setupForToken = (token) => cfg.buildSetup(origin, token);

    // Inline editor for the existing token the user clicked into (current).
    // Shows the rename input, the prefix/last-used, and scope toggles that
    // PATCH /api/tokens/{id} on change. The integration row's trash button
    // handles revoke, so no Revoke button in here.
    const editExistingHtml = current ? `
      <div style="border:1px solid var(--border);border-radius:6px;padding:9px 10px;margin-bottom:8px;">
        <div style="display:flex;align-items:center;gap:8px;margin-bottom:8px;">
          <input type="text" id="uf-codex-existing-rename" data-token-id="${esc(current.id)}" value="${esc(current.name || cfg.defaultName)}" style="font-size:12px;font-weight:600;padding:3px 6px;flex:1;background:transparent;border:1px solid transparent;border-radius:4px;" title="Click to rename">
          <span style="font-size:10px;opacity:0.55;">${esc(current.token_prefix || 'token')}...${current.last_used_at ? ` · Last used ${new Date(current.last_used_at).toLocaleDateString()}` : ' · Never used'}</span>
        </div>
        ${endsRow(current, days)}
        <div style="font-size:11px;font-weight:600;opacity:0.62;margin-bottom:4px;">Permissions</div>
        ${scopeToggles(current)}
        <div id="uf-codex-existing-msg" style="font-size:11px;min-height:14px;margin-top:4px;"></div>
      </div>` : '';

    formEl.innerHTML = `
      <div class="admin-card" style="margin-top:8px">
        <div class="settings-col">
          ${editExistingHtml}
          <div id="uf-codex-prompt" style="display:${current ? 'none' : 'block'};padding:6px 0;">
            <div style="font-size:11px;opacity:0.7;margin-bottom:6px;">Name this ${esc(cfg.word)} agent so you can tell it apart from other ones (e.g. "${esc(cfg.defaultName)} — laptop").</div>
            <input type="text" id="uf-codex-name-input" class="settings-select" placeholder="${esc(cfg.defaultName)}" style="width:100%;font-size:12px;padding:6px 8px;">
          </div>
          <div id="uf-codex-pending" style="display:none;align-items:center;gap:8px;padding:6px 0;font-size:11px;opacity:0.7;"></div>
          <div id="uf-codex-reveal" style="display:none;width:100%;box-sizing:border-box;">
            <div style="font-weight:600;font-size:12px;margin-bottom:6px;">Token</div>

            <div style="font-size:11px;opacity:0.62;margin-bottom:4px;">Copy this token, it won't be shown again.</div>
            <div style="position:relative;">
              <code id="uf-codex-token" style="display:block;word-break:break-all;font-size:11px;padding:6px 30px 6px 8px;background:rgba(0,0,0,0.08);border-radius:4px;"></code>
              <button type="button" class="admin-btn-sm" id="uf-codex-copy-token" title="Copy token" aria-label="Copy token" style="position:absolute;right:4px;top:50%;transform:translateY(-50%);padding:3px 5px;background:none;border:none;color:inherit;opacity:0.7;cursor:pointer;display:inline-flex;align-items:center;">
                <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>
              </button>
            </div>

            <div style="margin-top:14px;font-weight:600;font-size:11px;margin-bottom:4px;">Quickstart &mdash; simply paste directly in your terminal.</div>
            <div style="font-size:11px;opacity:0.62;margin-bottom:6px;">${cfg.setupDescription}</div>
            <pre style="margin:0;white-space:pre;overflow-x:auto;max-height:220px;overflow-y:auto;font-size:10px;line-height:1.45;padding:8px 10px;background:rgba(0,0,0,0.08);border-radius:4px;width:100%;box-sizing:border-box;"><code id="uf-codex-setup-code"></code></pre>

            <div style="margin-top:14px;display:flex;align-items:center;gap:8px;">
              <span style="font-weight:600;font-size:11px;">Configure access</span>
              <span style="flex:1"></span>
              <button type="button" class="admin-btn-sm" id="uf-codex-copy-setup" title="Copy setup" aria-label="Copy setup" style="font-size:11px;font-weight:normal;display:inline-flex;align-items:center;gap:5px;opacity:0.85;">
                <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>
                <span>Copy</span>
              </button>
              <button type="button" class="admin-btn-sm" id="uf-codex-toggle-config" aria-expanded="false" style="font-size:11px;font-weight:normal;display:inline-flex;align-items:center;gap:5px;opacity:0.85;">
                ${chevronIcon({ id: 'uf-codex-toggle-config-caret', style: 'transition:transform 0.15s' })}
                <span>Configure</span>
              </button>
            </div>
            <div id="uf-codex-config-body" style="display:none;">
              <div style="font-size:11px;opacity:0.62;margin:4px 0 6px;">Toggle which Pantheon tools this agent can use. New agents start with chat only.</div>
              <div id="uf-codex-inline-scopes"></div>
            </div>
          </div>
          <div class="settings-row" style="margin-top:10px;align-items:center;gap:6px;">
            <button class="admin-btn-add" id="uf-codex-cancel" style="display:inline-flex;align-items:center;gap:5px;background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));">
              <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
              Cancel
            </button>
            <span id="uf-codex-msg" style="font-size:11px;flex:1;text-align:center;"></span>
            <button class="admin-btn-add" id="uf-codex-revoke" style="display:none;align-items:center;gap:5px;background:color-mix(in srgb, var(--color-error) 10%, transparent);color:var(--color-error);border:1px solid var(--color-error);font-weight:600;">
              <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>
              Revoke
            </button>
            <button class="admin-btn-add" id="uf-codex-create-btn" style="display:${current ? 'none' : 'inline-flex'};align-items:center;gap:5px;background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));">
              <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 2l-9.6 9.6"/><circle cx="7.5" cy="15.5" r="5.5"/><path d="M15.5 7.5l3 3"/></svg>
              Create token
            </button>
            <button class="admin-btn-add" id="uf-codex-save" style="display:none;align-items:center;gap:5px;background:transparent;color:var(--accent, var(--red));border-color:color-mix(in srgb, var(--accent, var(--red)) 45%, var(--border));font-weight:600;">
              <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="20 6 9 17 4 12"/></svg>
              Save
            </button>
          </div>
        </div>
      </div>`;

    // Editing an existing token: surface Revoke alongside Cancel, and stash
    // the id so the Revoke handler knows what to DELETE.
    if (current) {
      formEl.dataset.createdTokenId = String(current.id);
      const revokeBtn = el('uf-codex-revoke');
      if (revokeBtn) revokeBtn.style.display = 'inline-flex';
      wireEnds(formEl, current, (text, bad) => {
        const line = el('uf-codex-existing-msg');
        line.textContent = text;
        line.style.color = bad ? 'var(--red)' : '';
      }, renderList);
      // Inline rename + per-scope PATCH on change.
      const renameInput = el('uf-codex-existing-rename');
      if (renameInput) {
        const original = renameInput.value;
        const commit = async () => {
          const name = (renameInput.value || '').trim();
          if (!name || name === original) return;
          try {
            const r = await fetch(`/api/tokens/${renameInput.dataset.tokenId}`, {
              method: 'PATCH', credentials: 'same-origin',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ name }),
            });
            if (!r.ok) throw new Error('Save failed');
            notifyIntegrationsChanged();
          } catch (_) { renameInput.value = original; }
        };
        renameInput.addEventListener('blur', commit);
        renameInput.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); renameInput.blur(); } });
      }
      formEl.querySelectorAll('.uf-codex-scope').forEach(cb => {
        cb.addEventListener('change', async () => {
          const msg = el('uf-codex-existing-msg');
          const scopes = ['chat'].concat(
            Array.from(formEl.querySelectorAll('.uf-codex-scope:checked')).map(input => input.dataset.scope)
          );
          try {
            const r = await fetch(`/api/tokens/${cb.dataset.tokenId}`, {
              method: 'PATCH', credentials: 'same-origin',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ scopes }),
            });
            const d = await r.json().catch(() => ({}));
            if (!r.ok) throw new Error(d.detail || 'Failed');
            if (msg) { msg.textContent = 'Saved'; msg.style.color = 'var(--green, #50fa7b)'; setTimeout(() => { msg.textContent = ''; }, 1200); }
            notifyIntegrationsChanged();
          } catch (err) {
            cb.checked = !cb.checked;
            if (msg) { msg.textContent = (err && err.message) || 'Failed'; msg.style.color = 'var(--red)'; }
          }
        });
      });
    }

    el('uf-codex-cancel')?.addEventListener('click', () => { formEl.style.display = 'none'; });

    // Configure access — collapsed by default so the reveal panel doesn't
    // dump 13 toggles at once. Click reveals + rotates the caret.
    el('uf-codex-toggle-config')?.addEventListener('click', () => {
      const body = el('uf-codex-config-body');
      const btn = el('uf-codex-toggle-config');
      const caret = el('uf-codex-toggle-config-caret');
      if (!body || !btn) return;
      const open = body.style.display === 'none';
      body.style.display = open ? '' : 'none';
      btn.setAttribute('aria-expanded', open ? 'true' : 'false');
      if (caret) caret.style.transform = open ? 'rotate(180deg)' : '';
    });

    el('uf-codex-save')?.addEventListener('click', async () => {
      const msg = el('uf-codex-msg');
      const tokenId = formEl.dataset.createdTokenId;
      if (!tokenId) { formEl.style.display = 'none'; return; }
      const scopes = ['chat'].concat(
        Array.from(formEl.querySelectorAll('#uf-codex-inline-scopes .uf-codex-scope:checked'))
          .map(input => input.dataset.scope)
      );
      try {
        const r = await fetch(`/api/tokens/${tokenId}`, {
          method: 'PATCH', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ scopes }),
        });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(d.detail || 'Failed');
        if (msg) { msg.textContent = 'Saved'; msg.style.color = 'var(--green, #50fa7b)'; }
        await renderList();
        setTimeout(() => { formEl.style.display = 'none'; }, 350);
      } catch (err) {
        if (msg) { msg.textContent = err?.message || 'Save failed'; msg.style.color = 'var(--red)'; }
      }
    });

    // Revoke = delete this agent token entirely. Confirmation prompt keeps
    // it from being a one-click footgun. Closes the form on success.
    el('uf-codex-revoke')?.addEventListener('click', async () => {
      const tokenId = formEl.dataset.createdTokenId;
      if (!tokenId) return;
      const ok = window.styledConfirm
        ? await window.styledConfirm(`Revoke this ${cfg.word} agent token? Integrations using it will lose access.`, { confirmText: 'Revoke', danger: true })
        : confirm(`Revoke this ${cfg.word} agent token? Integrations using it will lose access.`);
      if (!ok) return;
      const msg = el('uf-codex-msg');
      try {
        const r = await fetch(`/api/tokens/${tokenId}`, { method: 'DELETE', credentials: 'same-origin' });
        if (!r.ok) throw new Error('Revoke failed');
        if (msg) { msg.textContent = 'Revoked'; msg.style.color = 'var(--color-error)'; }
        await renderList();
        setTimeout(() => { formEl.style.display = 'none'; }, 350);
      } catch (err) {
        if (msg) { msg.textContent = err?.message || 'Revoke failed'; msg.style.color = 'var(--red)'; }
      }
    });

    const _autoCreateCodex = async () => {
      const msg = el('uf-codex-msg');
      const prompt = el('uf-codex-prompt');
      const pending = el('uf-codex-pending');
      const createBtn = el('uf-codex-create-btn');
      if (prompt) prompt.style.display = 'none';
      if (createBtn) createBtn.style.display = 'none';
      // Whirlpool spinner while the POST is in flight.
      let _wp = null;
      if (pending) {
        pending.innerHTML = '';
        pending.style.display = 'flex';
        try {
          const sp = window.spinnerModule || (await import('./spinner.js')).default;
          _wp = sp.createWhirlpool(14);
          _wp.element.style.cssText = 'display:inline-flex;width:14px;height:14px;margin:0 4px 0 0;';
          pending.appendChild(_wp.element);
          pending.appendChild(document.createTextNode('Creating token…'));
        } catch (_) {
          pending.textContent = 'Creating token…';
        }
      }
      const existingNames = new Set(agentTokens.map(t => (t.name || '').trim()));
      const nameInput = el('uf-codex-name-input');
      // User-typed name wins. Empty / whitespace falls back to the default,
      // auto-suffixed with " 2", " 3"… so two tokens never collide.
      let name = (nameInput && nameInput.value || '').trim() || cfg.defaultName;
      if (existingNames.has(name)) {
        let n = 2;
        const base = name;
        while (existingNames.has(name)) { name = `${base} ${n++}`; }
      }
      // Minimum scope on creation so the token isn't effectively saved
      // with everything granted before the user has clicked Save. The
      // UI toggles below are pre-checked as a preview of what *will*
      // be granted; nothing else is persisted server-side until Save.
      const fd = new FormData();
      fd.append('name', name);
      fd.append('scopes', 'chat');
      try {
        const r = await fetch('/api/tokens', { method: 'POST', credentials: 'same-origin', body: fd });
        const d = await r.json();
        if (!r.ok) throw new Error(d.detail || 'Failed');
        if (_wp) { try { _wp.destroy(); } catch (_) {} }
        if (pending) pending.style.display = 'none';
        el('uf-codex-token').textContent = d.token || '';
        el('uf-codex-reveal').style.display = '';
        const setupBtn = el('uf-codex-copy-setup');
        if (setupBtn) setupBtn.dataset.token = d.token || '';
        const setupCode = el('uf-codex-setup-code');
        if (setupCode) setupCode.textContent = setupForToken(d.token || '');
        // Populate inline scope toggles for the just-created token with
        // ALL scopes pre-checked as a UI preview — the underlying token
        // still only has 'chat' until the user clicks Save below.
        const uiToken = { id: d.id, scopes: ['chat'].concat(toolScopes.map(s => s.key)) };
        const inlineEl = el('uf-codex-inline-scopes');
        if (inlineEl) {
          inlineEl.innerHTML = `
            <div class="uf-codex-token" data-token-id="${esc(uiToken.id)}">
              ${scopeToggles(uiToken)}
              <div class="uf-codex-scope-msg" data-token-id="${esc(uiToken.id)}" style="font-size:11px;min-height:14px;"></div>
            </div>`;
          // No auto-PATCH: scope toggles only persist on Save click below.
        }
        // Now that the token exists, surface the Save button.
        const saveBtn = el('uf-codex-save');
        if (saveBtn) saveBtn.style.display = 'inline-flex';
        // Remember the created token id so Save can PATCH its scopes.
        formEl.dataset.createdTokenId = String(uiToken.id);
        if (msg) {
          msg.textContent = `Created "${name}".`;
          msg.style.color = 'var(--green, #50fa7b)';
        }
        await renderList();
      } catch (err) {
        if (_wp) { try { _wp.destroy(); } catch (_) {} }
        if (pending) pending.style.display = 'none';
        if (msg) {
          msg.textContent = err?.message || 'Failed';
          msg.style.color = 'var(--red)';
        }
      }
    };
    // Bind the explicit Create button; no auto-creation.
    el('uf-codex-create-btn')?.addEventListener('click', () => { _autoCreateCodex(); });
    const _copyCodexToken = async (text) => {
      const value = String(text || '');
      if (!value) return false;
      if (navigator.clipboard && window.isSecureContext) {
        try {
          await navigator.clipboard.writeText(value);
          return true;
        } catch (_) {}
      }
      const ta = document.createElement('textarea');
      ta.value = value;
      ta.setAttribute('readonly', 'readonly');
      ta.style.cssText = 'position:fixed;left:0;top:0;width:1px;height:1px;opacity:0;z-index:-1;';
      document.body.appendChild(ta);
      ta.focus();
      ta.select();
      ta.setSelectionRange(0, value.length);
      let ok = false;
      try { ok = document.execCommand('copy'); } catch (_) { ok = false; }
      ta.remove();
      return ok;
    };
    const _selectTextFallback = (text, containerId) => {
      const code = document.createElement('pre');
      code.textContent = text;
      code.style.cssText = 'white-space:pre-wrap;word-break:break-word;font-size:10px;margin:6px 0 0;';
      el(containerId)?.appendChild(code);
      const range = document.createRange();
      range.selectNodeContents(code);
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
    };
    const COPY_ICON = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>';
    const CHECK_ICON = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>';
    el('uf-codex-copy-setup')?.addEventListener('click', async () => {
      const token = el('uf-codex-copy-setup')?.dataset.token || '';
      const btn = el('uf-codex-copy-setup');
      if (!token) return;
      const setup = setupForToken(token);
      const ok = await _copyCodexToken(setup);
      if (!btn) return;
      if (ok) {
        btn.innerHTML = CHECK_ICON;
        btn.style.color = 'var(--accent, var(--red))';
        btn.style.opacity = '1';
      } else {
        _selectTextFallback(setup, 'uf-codex-reveal');
      }
      setTimeout(() => {
        const latest = el('uf-codex-copy-setup');
        if (latest) { latest.innerHTML = COPY_ICON; latest.style.color = ''; latest.style.opacity = '0.7'; }
      }, 1600);
    });
    el('uf-codex-copy-token')?.addEventListener('click', async () => {
      const token = el('uf-codex-token')?.textContent || '';
      const ok = await _copyCodexToken(token);
      const btn = el('uf-codex-copy-token');
      if (!btn) return;
      if (ok) {
        btn.innerHTML = CHECK_ICON;
        btn.style.color = 'var(--accent, var(--red))';
        btn.style.opacity = '1';
      } else {
        _selectTextFallback(token, 'uf-codex-reveal');
      }
      setTimeout(() => {
        const latest = el('uf-codex-copy-token');
        if (latest) { latest.innerHTML = COPY_ICON; latest.style.color = ''; latest.style.opacity = '0.7'; }
      }, 1600);
    });
    function _wireScopeChange(scope) {
      scope.querySelectorAll('.uf-codex-scope').forEach(cb => {
        if (cb.dataset.wired === '1') return;
        cb.dataset.wired = '1';
        cb.addEventListener('change', async () => {
          const tokenId = cb.dataset.tokenId;
          const panel = formEl.querySelector(`.uf-codex-token[data-token-id="${CSS.escape(tokenId)}"]`);
          const msg = formEl.querySelector(`.uf-codex-scope-msg[data-token-id="${CSS.escape(tokenId)}"]`);
          const scopes = Array.from(panel.querySelectorAll('.uf-codex-scope:checked')).map(input => input.dataset.scope);
          try {
            const r = await fetch(`/api/tokens/${tokenId}`, {
              method: 'PATCH',
              credentials: 'same-origin',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ scopes }),
            });
            const d = await r.json().catch(() => ({}));
            if (!r.ok) throw new Error(d.detail || 'Failed');
            if (msg) { msg.textContent = 'Saved'; msg.style.color = 'var(--green, #50fa7b)'; }
            await renderList();
          } catch (err) {
            cb.checked = !cb.checked;
            if (msg) { msg.textContent = err?.message || 'Failed'; msg.style.color = 'var(--red)'; }
          }
        });
      });
    }
    // Note: don't call _wireScopeChange(formEl) here. The existing-token
    // editor (current) already wires its own change handler that PATCHes
    // immediately. The inline scopes for a *just-created* token should
    // remain unwired so they only persist on Save click below.
  }

  // ── Add button now drops a type-picker menu directly anchored to itself ──
  if (addBtn) {
    const _typeOptions = [
      ['api', 'API Service'],
      ['caldav', 'CalDAV Calendar'],
      ['claude', 'Claude Agent'],
      ['codex', 'Codex Agent'],
      ['carddav', 'Contacts (CardDAV)'],
      ['contacts', 'Contacts Import'],
      ['email', 'Email (IMAP/SMTP)'],
      ['githost', 'Git host token'],
      ['login', 'Login, for agents to sign in'],
      ['mcp', 'MCP Tool Server'],
      ['token', 'API token'],   // `B1193`
      ['phone', 'Phone, paired with a QR code'],   // `B1713`
    ];
    const _iconFor = (k) => (INTG_TYPES[k]?.icon || '').replace(/width="14"/, 'width="16"').replace(/height="14"/, 'height="16"');
    const _rowsHtml = _typeOptions.map(([k, label]) => `<button type="button" class="uf-type-option" data-value="${k}" style="display:flex;align-items:center;gap:10px;width:100%;padding:8px 10px;background:transparent;border:0;color:var(--fg);font:inherit;cursor:pointer;text-align:left;"><span style="display:inline-flex;color:var(--accent, var(--red));flex-shrink:0;">${_iconFor(k)}</span><span>${esc(label)}</span></button>`).join('');

    // Anchor wrapper so the absolutely-positioned menu lands directly under
    // the add button. The button is the wrapper's only sibling.
    if (!addBtn.parentElement.classList.contains('uf-add-anchor')) {
      addBtn.parentElement.style.position = 'relative';
      addBtn.parentElement.classList.add('uf-add-anchor');
    }
    // Menu is created per open and removed on close. _closeMenu routes through
    // the bindMenuDismiss close() bound when the menu opens, so the outside-click
    // listener + Escape-stack entry are torn down alongside the node removal.
    let _menuEl = null;
    let _closeMenu = () => {};
    addBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      if (_menuEl) { _closeMenu(); return; }
      const menu = document.createElement('div');
      menu.className = 'uf-add-menu';
      menu.innerHTML = _rowsHtml;
      menu.style.cssText = 'position:absolute;right:0;z-index:1000;background:var(--panel);border:1px solid var(--border);border-radius:6px;max-height:340px;overflow-y:auto;box-shadow:0 6px 18px rgba(0,0,0,0.25);min-width:220px;';
      addBtn.parentElement.appendChild(menu);
      _menuEl = menu;
      // Drop-up when there isn't enough room below the button (modal near
      // the viewport bottom, mobile keyboard up, etc.).
      const tRect = addBtn.getBoundingClientRect();
      const mRect = menu.getBoundingClientRect();
      const below = window.innerHeight - tRect.bottom;
      const above = tRect.top;
      if (mRect.height > below && above > below) {
        menu.style.top = 'auto'; menu.style.bottom = 'calc(100% + 2px)';
      } else {
        menu.style.top = 'calc(100% + 2px)'; menu.style.bottom = 'auto';
      }
      menu.querySelectorAll('.uf-type-option').forEach(btn => {
        btn.addEventListener('mouseenter', () => { btn.style.background = 'color-mix(in srgb, var(--fg) 8%, transparent)'; });
        btn.addEventListener('mouseleave', () => { btn.style.background = 'transparent'; });
        btn.addEventListener('click', (ev) => {
          ev.stopPropagation();
          const k = btn.dataset.value;
          _closeMenu();
          formEl.style.display = '';
          showForm(k, 'new');
        });
      });
      _closeMenu = bindMenuDismiss(menu, () => { menu.remove(); _menuEl = null; }, (ev) => !menu.contains(ev.target) && ev.target !== addBtn);
    });
  }

  await renderList();
}

/* ── Admin visibility sync ── */
function syncAdminVisibility() {
  if (!modalEl) return;
  // `P23-03`. The table's answer (`viewerIsAdmin`): the status's `is_admin`;
  // `B1523`/`B1271`, a page the status called a non-admin is not shown admin panels.
  const isAdmin = viewerIsAdmin();
  modalEl.querySelectorAll('.admin-only').forEach(el => {
    el.style.display = isAdmin ? '' : 'none';
  });
  // `B1563`. What an operator — a person an admin let run the instance —
  // may use: their panels (`operator: true` in the registry) and, inside
  // them, every card not marked `admin-only` above.
  const runsInstance = viewerRunsInstance();
  modalEl.querySelectorAll('.operator-only').forEach(el => {
    el.style.display = runsInstance ? '' : 'none';
  });
}

/* ═══════════════════════════════════════════
   PUBLIC API
   ═══════════════════════════════════════════ */
// `B2722`. The inbox row that says what Apollo put on the map opens it.
const INFRA_ROUTE = '#/infrastructure';
function _openInfraRoute() {
  if (window.location.hash !== INFRA_ROUTE) return;
  history.replaceState(null, '', window.location.pathname + window.location.search);
  open('my-networks');
}
if (typeof window !== 'undefined') window.addEventListener?.('hashchange', _openInfraRoute);

export function open(tab) {
  // `P22-21`. Integrations is a Workbench room now. Opened from outside
  // Settings, only the room opens.
  //
  // `P23-01` (SET-M-23, SET-U-3, SET-U-10, WB-U-6, NAV-U-6). From Settings'
  // own nav it opened the room on top AND switched Settings to a stub card
  // whose one button opened the same room again — two windows for one press,
  // and Escape landed on the stub. The nav entry is a door now: the room opens
  // over Settings with `← Settings`, and Settings stays on the panel it was on.
  if (tab === 'integrations') {
    const shown = modalEl && !modalEl.classList.contains('hidden') && modalEl.style.display !== 'none';
    _openIntegrationsRoom(shown ? 'settings-modal' : null);
    return;
  }
  if (!initialized) initAll();

  // `SET-U-2` (P23-03). A non-admin opened onto *Add Models* — two forms that
  // answered "Admin only" — and every admin-only panel is out of their nav
  // now; one they are sent to (a stale active tab, `/settings ai`) lands on
  // Account instead.
  //
  // `B1563`: by the registry's one answer (`settingsPanelShownTo`), so an
  // operator lands on the panels their nav shows them.
  {
    const asked = tab || getActiveSettingsTab(modalEl);
    const viewer = { isAdmin: viewerIsAdmin(), runsInstance: viewerRunsInstance() };
    if (isAdminOnlySettingsTab(asked) && !settingsPanelShownTo(asked, viewer)) tab = NON_ADMIN_SETTINGS_PANEL_ID;
  }

  syncAppearanceCheckboxes();
  showSettingsModal(modalEl);
  syncAdminVisibility();

  if (tab) {
    activateSettingsPanel(modalEl, tab);
  }

  // Preserve existing panel-specific side effects when Settings is opened
  // directly to a tab as well as when the user navigates there.
  const activeTab = tab || getActiveSettingsTab(modalEl);
  onSettingsPanelActivated(activeTab);

  // Auto-init admin data if showing an admin tab.
  if (isAdminManagedSettingsTab(activeTab) && window.adminModule && !window.adminModule._initialized) {
    window.adminModule._initData();
  }
}

export function close() {
  if (!modalEl) return;

  // Always clear the Appearance state so the rest of the app does not remain
  // dimmed if Settings is closed while that panel is active.
  document.body.classList.remove('settings-appearance-open');
  syncAppearanceOpacity(false);

  hideSettingsModal(modalEl);
}

// Handle redirect back from Google OAuth2 — open settings to integrations and show status.
(function _handleOauthRedirect() {
  const sp = new URLSearchParams(window.location.search);
  if (!sp.has('email_oauth_success') && !sp.has('email_oauth_error')) return;
  // Strip params from URL without a page reload.
  const clean = window.location.pathname + window.location.hash;
  window.history.replaceState(null, '', clean);
  const success = sp.has('email_oauth_success');
  const errMsg = sp.get('email_oauth_error') || '';
  // Open settings → integrations once the document is ready. This module owns
  // the open() API, so it does not need to wait for a window-level alias.
  function _showResult() {
    open('integrations');
    // Brief toast-style banner.
    const banner = document.createElement('div');
    banner.textContent = success
      ? 'Google account connected — email is ready'
      : `Google OAuth failed: ${errMsg || 'unknown error'}`;
    Object.assign(banner.style, {
      position: 'fixed', bottom: '24px', left: '50%', transform: 'translateX(-50%)',
      background: success ? 'var(--accent, #50fa7b)' : 'var(--red, #ff5555)',
      color: '#000', padding: '8px 18px', borderRadius: '6px', fontSize: '12px',
      fontWeight: '600', zIndex: '99999', pointerEvents: 'none',
      boxShadow: '0 2px 12px rgba(0,0,0,0.3)',
    });
    document.body.appendChild(banner);
    setTimeout(() => banner.remove(), 4000);
  }
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', _showResult, { once: true });
  } else {
    _showResult();
  }
})();

const settingsModule = { open, close, initIntegrations, initUnifiedIntegrations, syncAdminVisibility, refreshAiModelEndpoints };


export default settingsModule;
