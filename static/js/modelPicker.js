// SPDX-License-Identifier: AGPL-3.0-or-later
// Model Picker — chatbox model selector dropdown
// Extracted from sessions.js

import { registerMenuDismiss } from './escMenuStack.js';
import { viewerRunsInstance, onToolVisibilityApplied } from './ui_visibility.js';
import { providerLogo } from './providers.js';
import uiModule from './ui.js';
import settingsModule from './settings.js?v=20261009census';
import { sortModelObjects } from './modelSort.js';
import spinnerModule from './spinner.js';
import { chevronIcon } from './icons.js';
import { getDefaultChat } from './appConfig.js';   // `B1228`
import { whenShut } from './motion.js';   // `B1638`
import { handlePickerKeydown } from './pickerKeys.js';   // `B1706`

const API_BASE = window.location.origin;

// ── Recent + Favorites persistence ──
// Recent is auto-tracked (last 5 picks, most-recent-first) and lives in its
// own key. Favorites is the SAME key the sidebar Models section uses, so a
// favorite toggled here shows up there and vice-versa.
const RECENT_KEY = 'pantheon-model-recent';
const FAVORITES_KEY = 'pantheon-model-favorites';
const RECENT_MAX = 5;
// Catalogs at or below this size are small enough that hiding everything
// behind search would be a regression — keep listing them in browse mode.
const BROWSE_ALL_LIMIT = 12;

function _loadList(key) {
  try {
    const a = JSON.parse(localStorage.getItem(key) || '[]');
    return Array.isArray(a) ? a : [];
  } catch { return []; }
}
function _saveList(key, list) {
  try { localStorage.setItem(key, JSON.stringify(list)); } catch { /* quota / private mode */ }
}
function _loadRecent() { return _loadList(RECENT_KEY); }
function _pushRecent(mid) {
  if (!mid) return;
  const next = _loadRecent().filter(x => x !== mid);
  next.unshift(mid);
  _saveList(RECENT_KEY, next.slice(0, RECENT_MAX));
}
function _loadFavorites() { return _loadList(FAVORITES_KEY); }
function _toggleFavorite(mid) {
  const favs = _loadFavorites();
  const i = favs.indexOf(mid);
  if (i >= 0) favs.splice(i, 1);
  else favs.push(mid);
  _saveList(FAVORITES_KEY, favs);
  // Keep the sidebar Models section (same key) in sync if it's mounted.
  try {
    if (window.modelsModule && typeof window.modelsModule.refreshModels === 'function') {
      window.modelsModule.refreshModels();
    }
  } catch { /* sidebar not present */ }
  return i < 0; // true when now favorited
}

function _pickerModelKey(m) {
  if (!m) return '';
  return `${m.endpointId || m.url || m.epName || 'model'}::${m.mid || ''}`;
}

// ── Shared keyboard nav for the composer's pickers ──
// `B1706`: `_handlePickerKeydown` lived here; it is `pickerKeys.js` now, shared
// with the approval-mode menu, and called below exactly as it was.

// Dependencies injected via initModelPicker()
let _deps = null;
let _autoSelectingDefault = false;
let _defaultChatPickInFlight = false;
let _defaultPendingSeq = 0;

function _modelExists(modelId, url) {
  if (!modelId || !window.modelsModule || !window.modelsModule.getCachedItems) return false;
  const items = window.modelsModule.getCachedItems() || [];
  if (!items.length) return true;
  const targetUrl = (url || '').replace(/\/+$/, '');
  return items.some(item => {
    if (item.offline) return false;
    const itemUrl = (item.url || '').replace(/\/+$/, '');
    const models = (item.models || []).concat(item.models_extra || []);
    return models.includes(modelId) && (!targetUrl || itemUrl === targetUrl);
  });
}

function _firstAvailableModel() {
  if (!window.modelsModule || !window.modelsModule.getCachedItems) return null;
  const items = window.modelsModule.getCachedItems() || [];
  for (const item of items) {
    if (item.offline) continue;
    const models = (item.models || []).concat(item.models_extra || []);
    if (!models.length) continue;
    return {
      url: item.url,
      modelId: models[0],
      endpointId: item.endpoint_id || '',
    };
  }
  return null;
}

async function _ensureModelCacheForFallback() {
  if (!window.modelsModule || !window.modelsModule.getCachedItems) return;
  const items = window.modelsModule.getCachedItems() || [];
  if (items.length) return;
  if (typeof window.modelsModule.refreshModels === 'function') {
    try { await window.modelsModule.refreshModels(false); } catch (_) {}
  }
}

async function _ensureDefaultPendingChat() {
  if (!_deps || _defaultChatPickInFlight) return;
  if (_deps.getCurrentSessionId && _deps.getCurrentSessionId()) return;
  const pending = _deps.getPendingChat && _deps.getPendingChat();
  // `B2022`: a fallback is the page's stand-in for the configured default, so
  // it does not stop the default being looked up; a pick or a default does.
  if (pending && pending.modelId && pending.source !== 'fallback') return;
  _defaultChatPickInFlight = true;
  const seq = ++_defaultPendingSeq;
  try {
    let dc = null;
    try {
      dc = window.__pantheonDefaultChat || null;
    } catch (_) {}
    if (!dc || !dc.endpoint_url || !dc.model) {
      try {
        // `B1228`: shared with the page's other default-chat readers.
        const got = await getDefaultChat();
        if (got && !got.detail) dc = got;
      } catch (_) {}
    }
    // `D-2026-10-07-02` §1. The saved default is not listed now (its endpoint
    // is not answering, or no longer lists it): say so on the picker and use
    // nothing — not the default, and not another model in its place.
    if (dc && dc.reason && !dc.model) {
      _forgetDefaultChat(dc.reason);
      updateModelPicker();
      return;
    }
    if (dc && dc.endpoint_url && dc.model) {
      try { window.__pantheonDefaultChatReason = ''; } catch (_) {}
      if (seq !== _defaultPendingSeq) return;
      const latest = _deps.getPendingChat && _deps.getPendingChat();
      if (latest && latest.modelId && latest.source !== 'default' && latest.source !== 'fallback') return;
      try {
        window.__pantheonDefaultChat = dc;
        localStorage.setItem('pantheon-default-chat-cache', JSON.stringify(dc));
      } catch (_) {}
      const pendingUrl = String((latest && latest.url) || '').replace(/\/+$/, '');
      const defaultUrl = String(dc.endpoint_url || '').replace(/\/+$/, '');
      _deps.setPendingChat({
        url: dc.endpoint_url,
        modelId: dc.model,
        endpointId: dc.endpoint_id || '',
        source: 'default',
      });
      if (!latest || latest.modelId !== dc.model || pendingUrl !== defaultUrl || latest.source !== 'default') {
        updateModelPicker();
      }
      return;
    }
    if (pending && pending.modelId) return;
    await _ensureModelCacheForFallback();
    // No configured default, or the configured default is gone/offline:
    // preserve the convenience fallback and keep the picker usable.
    const fallback = _firstAvailableModel();
    if (fallback) {
      if (seq !== _defaultPendingSeq) return;
      const latest = _deps.getPendingChat && _deps.getPendingChat();
      if (latest && latest.modelId && latest.source !== 'default' && latest.source !== 'fallback') return;
      _deps.setPendingChat({ ...fallback, source: 'fallback' });
      updateModelPicker();
    }
  } finally {
    _defaultChatPickInFlight = false;
  }
}

/** `D-2026-10-07-02` §1: why the saved default is not offered, in the words
 *  the server uses (`routes/model_routes.unusable_model_sentence`): its
 *  endpoint's line when that endpoint offers nothing ("Demo model isn't
 *  answering."), else the model is not listed by it. Driven (fx4-models,
 *  8751): the tooltip said "scripted-demo isn't answering" while the send
 *  said "Demo model (scripted) isn't answering" — a model does not answer. */
export function _notListedReason(model, endpointId = '', url = '') {
  const pick = 'Pick another from the model menu.';
  const short = String(model || '').split('/').pop() || 'That model';
  const items = (window.modelsModule && window.modelsModule.getCachedItems) ? window.modelsModule.getCachedItems() : [];
  const bare = (u) => String(u || '').replace(/\/+$/, '');
  const item = items.find((it) => (endpointId && it.endpoint_id === endpointId))
    || items.find((it) => url && bare(it.url) && bare(it.url) === bare(url));
  if (!item) return `${short} isn't listed now. ${pick}`;
  const name = item.endpoint_name || 'its endpoint';
  const listed = (item.models || []).concat(item.models_extra || []);
  if (item.offline || !listed.length) return `${item.down_line || `${name} isn't answering.`} ${pick}`;
  return `${short} isn't listed by ${name} now. ${pick}`;
}

/** `D-2026-10-07-02` §1: drop a cached default that is not listed now, and
 *  keep the sentence that says why (the picker's label tooltip, the send). */
export function _forgetDefaultChat(reason = '') {
  try {
    window.__pantheonDefaultChat = null;
    window.__pantheonDefaultChatReason = String(reason || '');
    localStorage.removeItem('pantheon-default-chat-cache');
  } catch (_) {}
  try {
    const pending = _deps && _deps.getPendingChat && _deps.getPendingChat();
    if (pending && pending.source === 'default' && _deps.setPendingChat) _deps.setPendingChat(null);
  } catch (_) {}
}

/**
 * Initialize the model picker dropdown.
 * @param {Object} deps
 * @param {function} deps.getCurrentSessionId - returns current session ID
 * @param {function} deps.getSessions - returns sessions array
 * @param {function} deps.getPendingChat - returns _pendingChat object
 * @param {function} deps.setPendingChat - sets _pendingChat object
 * @param {function} deps.createDirectChat - creates a new direct chat session
 */
export function initModelPicker(deps) {
  _deps = deps;
  _initModelPickerDropdown();
  // `D-2026-10-07-02` §1: the boot check (`app.js` `_refreshDefaultChat`)
  // found the saved default is not listed now.
  try {
    document.addEventListener('pantheon:default-chat-unusable', (ev) => {
      _forgetDefaultChat((ev && ev.detail && ev.detail.reason) || '');
      updateModelPicker();
    });
  } catch (_) {}
}

function _initModelPickerDropdown() {
  const wrap = document.getElementById('model-picker-wrap');
  const btn = document.getElementById('model-picker-btn');
  const menu = document.getElementById('model-picker-menu');
  const search = document.getElementById('model-picker-search');
  const listEl = document.getElementById('model-picker-list');
  const searchRow = menu ? menu.querySelector('.model-picker-search-row') : null;
  const refreshBtn = document.getElementById('model-picker-refresh-btn');
  if (!wrap || !btn || !menu || !search || !listEl) return;
  if (wrap.dataset.modelPickerBound === '1') return;
  wrap.dataset.modelPickerBound = '1';

  let releaseDismiss;
  function _close() {
    releaseDismiss?.();
    releaseDismiss = null;
    if (menu.classList.contains('hidden') || menu.classList.contains('closing')) return;
    // Restore scroll button
    const _scrollBtn = document.getElementById('scroll-bottom-btn');
    if (_scrollBtn) _scrollBtn.style.display = '';
    btn.setAttribute('aria-expanded', 'false');
    menu.classList.add('closing');
    // `B1638`. One answer, run once (`motion.whenShut`, `B1567`'s fix): this
    // was an `animationend` listener and a 200 ms fallback, each hiding the
    // menu. When the fallback won — a starved frame — `display:none` cut the
    // closing animation and the listener stayed armed, so the menu's next
    // OPENING animation fired it and the picker shut itself as it appeared:
    // the picture drive's second pick in one page timed out on a row that was
    // "not visible". And a menu opened again before the fallback ran was shut
    // by it; reopening takes `closing` away, so the finish below leaves it be.
    whenShut(menu, () => {
      if (!menu.classList.contains('closing')) return;
      menu.classList.remove('closing');
      menu.classList.add('hidden');
      search.value = '';
    }, 200);
  }

  function _openPickerShortcut(kind) {
    if (kind === 'models' && !viewerRunsInstance()) return;
    _close();
    try {
      if (kind === 'cookbook') {
        if (window.cookbookModule && typeof window.cookbookModule.open === 'function') {
          window.cookbookModule.open();
        } else {
          // `P23-04` (fx-back's hand-off row 1): no `#cookbook` fallback — nothing
          // reads that hash, so it stuck in the address and opened nothing.
          const btn = document.getElementById('tool-cookbook-btn') || document.getElementById('rail-cookbook');
          if (btn) btn.click();
        }
      } else if (kind === 'settings') {
        if (settingsModule && typeof settingsModule.open === 'function') settingsModule.open();
      } else if (window.adminModule && typeof window.adminModule.open === 'function') {
        window.adminModule.open('services');
      } else if (settingsModule && typeof settingsModule.open === 'function') {
        settingsModule.open('services');
      }
    } catch (_) {}
  }

  // Local endpoint health — only probed for LOCAL endpoints, since
  // cloud APIs are essentially always up. Cached briefly on the
  // server side too (8s TTL). Picker opens do not probe; the refresh button
  // is the explicit network/probe action.
  let _localProbe = {};            // {endpoint_id: {alive, latency_ms, error}}
  let _localProbeFetchedAt = 0;
  const _LOCAL_PROBE_TTL_MS = 5000;
  let _pickerLoading = false;
  let _pickerLoadSeq = 0;

  async function _refreshLocalProbe() {
    try {
      if (window.__pantheonChatBusy || Date.now() < (window.__pantheonChatBusyUntil || 0)) return;
    } catch (_) {}
    const now = Date.now();
    if (now - _localProbeFetchedAt < _LOCAL_PROBE_TTL_MS) return;
    _localProbeFetchedAt = now;
    try {
      const r = await fetch('/api/model-endpoints/probe-local', { credentials: 'same-origin' });
      if (r.ok) { _localProbe = (await r.json()) || {}; _unansweredBases.clear(); }
    } catch (_) { /* leave stale data; picker still works */ }
  }

  // `P23-04` (CHAT-M-23). A send that could not reach its endpoint is fresher
  // evidence than the last probe: the picker marks that endpoint's models
  // offline at once (the dimmed row and its tooltip, as a failed probe does),
  // and the refresh button asks again. It offered a dead endpoint as if up,
  // and picking it failed in 0.2 s.
  // Kept by address, not by the picker's list: the reply can fail before the
  // picker has ever loaded its models (driven: the list was empty then, so
  // nothing was marked). The refresh button's probe is the answer that
  // replaces it.
  const _unansweredBases = new Set();
  function _unansweredFor(url) {
    const u = String(url || '').replace(/\/+$/, '');
    if (!u) return false;
    for (const base of _unansweredBases) {
      if (u === base || u.startsWith(base + '/') || base.startsWith(u + '/')) return true;
    }
    return false;
  }
  try {
    window.addEventListener('pantheon:endpoint-unanswered', (ev) => {
      const base = String((ev && ev.detail && ev.detail.url) || '').replace(/\/+$/, '');
      if (!base) return;
      _unansweredBases.add(base);
      _localProbeFetchedAt = 0;
    });
  } catch (_) {}

  // `D-2026-10-07-02` §1 (`B1259`). The owner: *"Pantheon will only ever show
  // models successfully enumerated."* An endpoint that is not answering — its
  // latest listing failed (`item.offline`, `down_line` from the server), its
  // local probe failed, or a send to it just went unanswered (`P23-04`'s
  // CHAT-M-23 mark) — is ONE line saying so, with Retry, and none of the names
  // it listed before. It used to keep them, dimmed and clickable ("Click to
  // try anyway"), and picking one failed in 0.2 s.
  function _readPicker() {
    const items = (window.modelsModule && window.modelsModule.getCachedItems) ? window.modelsModule.getCachedItems() : [];
    const result = [];
    const down = [];
    const seen = new Set();
    items.forEach(item => {
      const allModels = (item.models || []).concat(item.models_extra || []);
      const allDisplay = (item.models_display || []).concat(item.models_extra_display || []);
      const probeResult = item.endpoint_id ? _localProbe[item.endpoint_id] : null;
      const unanswered = _unansweredFor(item.url);   // `P23-04` (CHAT-M-23)
      const probeDead = !!(probeResult && probeResult.alive === false);
      if (item.offline || !allModels.length || probeDead || unanswered) {
        const name = item.endpoint_name || 'This endpoint';
        down.push({
          endpointId: item.endpoint_id || '',
          url: item.url || '',
          name,
          line: (item.offline && item.down_line) ? item.down_line : `${name} isn't answering.`,
        });
        return;
      }
      const isApiEndpoint = item.category && item.category !== 'local';
      allModels.forEach((mid, i) => {
        // Local/self-hosted servers often expose the same model through several
        // stale endpoints, so keep deduping those by model id. Cloud/API
        // endpoints are user-selected provider routes; the same model id can be
        // intentionally enabled on OpenRouter and OpenAI, so key those by
        // endpoint too or the chat picker silently drops one.
        const seenKey = isApiEndpoint
          ? `${item.endpoint_id || item.url || item.endpoint_name || 'api'}::${mid}`
          : mid;
        if (seen.has(seenKey)) return;
        seen.add(seenKey);
        result.push({
          key: seenKey,
          mid,
          display: (allDisplay[i] || mid).split('/').pop(),
          url: item.url,
          endpointId: item.endpoint_id,
          epName: item.endpoint_name || '',
          category: item.category || '',
          providerText: [
            item.endpoint_name || '',
            item.category || '',
            item.host || '',
            item.url || '',
          ].filter(Boolean).join(' '),
        });
      });
    });
    return { models: sortModelObjects(result), down };
  }

  function _getAllModels() { return _readPicker().models; }

  /** Retry: ask that endpoint for its models now, then redraw. */
  async function _retryEndpoint(d, btn) {
    if (btn) { btn.disabled = true; btn.textContent = 'Asking…'; }
    _unansweredBases.forEach((base) => {
      const u = String(d.url || '').replace(/\/+$/, '');
      if (u === base || u.startsWith(base + '/') || base.startsWith(u + '/')) _unansweredBases.delete(base);
    });
    if (d.endpointId) delete _localProbe[d.endpointId];
    // A default that was not listed is asked about again once this answers.
    try { window.__pantheonDefaultChatReason = ''; } catch (_) {}
    try {
      if (window.modelsModule && window.modelsModule.refreshModels) {
        await window.modelsModule.refreshModels(true, { retry: d.endpointId });
      }
    } catch (_) {}
    if (!menu.classList.contains('hidden')) _populate(search.value || '');
    updateModelPicker();
  }

  function _hasModelCache() {
    try {
      return !!(window.modelsModule && window.modelsModule.getCachedItems && (window.modelsModule.getCachedItems() || []).length);
    } catch (_) {
      return false;
    }
  }

  function _renderLoading(text = 'Loading models…') {
    listEl.innerHTML = '';
    listEl.classList.remove('is-empty');
    listEl.classList.add('is-loading');
    menu.classList.remove('no-models');
    if (search) search.placeholder = text;
    let row = null;
    try {
      row = spinnerModule.createLoadingRow(text, 15);
    } catch (_) {
      row = document.createElement('div');
      row.className = 'model-switch-empty';
      row.textContent = text;
    }
    row.classList.add('model-picker-loading-row');
    listEl.appendChild(row);
  }

  async function _refreshPickerModels({ force = false, showLoading = false } = {}) {
    if (!window.modelsModule || typeof window.modelsModule.refreshModels !== 'function') return;
    const seq = ++_pickerLoadSeq;
    _pickerLoading = true;
    if (showLoading) _renderLoading(force ? 'Refreshing models…' : 'Loading models…');
    try {
      await window.modelsModule.refreshModels(force);
      await _refreshLocalProbe();
    } finally {
      if (seq === _pickerLoadSeq) {
        _pickerLoading = false;
        listEl.classList.remove('is-loading');
      }
    }
  }

  // ── Provider display names and grouping ──
  const _PROVIDER_NAMES = {
    '01-ai': 'Yi', 'abacusai': 'Abacus AI', 'adept': 'Adept',
    'ai21': 'AI21 Labs', 'ai21labs': 'AI21 Labs', 'aion-labs': 'Aion Labs',
    'aisingapore': 'AI Singapore', 'allenai': 'Allen AI', 'amazon': 'Amazon',
    'anthracite-org': 'Anthracite', 'anthropic': 'Anthropic', 'arcee-ai': 'Arcee AI',
    'baai': 'BAAI', 'baidu': 'Baidu', 'bigcode': 'BigCode',
    'black-forest-labs': 'Black Forest Labs', 'bytedance': 'ByteDance',
    'bytedance-seed': 'ByteDance', 'cognitivecomputations': 'Cognitive Computations',
    'cohere': 'Cohere', 'databricks': 'Databricks', 'deepcogito': 'DeepCogito',
    'deepseek': 'DeepSeek', 'deepseek-ai': 'DeepSeek', 'essentialai': 'Essential AI',
    'google': 'Google', 'gryphe': 'Gryphe', 'ibm': 'IBM',
    'ibm-granite': 'IBM Granite', 'inception': 'Inception',
    'inclusionai': 'Inclusion AI', 'inflection': 'Inflection',
    'kwaipilot': 'KwaiPilot', 'liquid': 'Liquid AI', 'mancer': 'Mancer',
    'meta': 'Llama', 'meta-llama': 'Llama', 'microsoft': 'Microsoft',
    'minimax': 'MiniMax', 'minimaxai': 'MiniMax', 'mistralai': 'Mistral',
    'moonshotai': 'Moonshot', 'morph': 'Morph', 'nex-agi': 'Nex AGI',
    'nousresearch': 'Nous Research', 'nv-mistralai': 'NVIDIA x Mistral',
    'nvidia': 'NVIDIA', 'openai': 'OpenAI', 'openrouter': 'OpenRouter',
    'perceptron': 'Perceptron', 'perplexity': 'Perplexity', 'poolside': 'Poolside',
    'prime-intellect': 'Prime Intellect', 'qwen': 'Qwen', 'rekaai': 'Reka',
    'relace': 'Relace', 'sao10k': 'Sao10k', 'sarvamai': 'Sarvam AI',
    'snowflake': 'Snowflake', 'stepfun': 'StepFun', 'stepfun-ai': 'StepFun',
    'stockmark': 'Stockmark', 'switchpoint': 'SwitchPoint', 'tencent': 'Tencent',
    'thedrummer': 'TheDrummer', 'undi95': 'Undi95', 'upstage': 'Upstage',
    'writer': 'Writer', 'x-ai': 'xAI', 'xiaomi': 'Xiaomi',
    'z-ai': 'Zhipu', 'zyphra': 'Zyphra',
    '~anthropic': 'Anthropic', '~google': 'Google',
    '~moonshotai': 'Moonshot', '~openai': 'OpenAI',
  };
  const _PROVIDER_ALIAS = {
    'meta-llama': 'meta', 'deepseek': 'deepseek-ai', 'minimaxai': 'minimax',
    'stepfun-ai': 'stepfun', 'ai21labs': 'ai21', 'ibm-granite': 'ibm',
    'bytedance-seed': 'bytedance', '~anthropic': 'anthropic',
    '~google': 'google', '~moonshotai': 'moonshotai', '~openai': 'openai',
  };
  function _providerDisplayName(slug) {
    return _PROVIDER_NAMES[slug] || slug.charAt(0).toUpperCase() + slug.slice(1).replace(/-/g, ' ');
  }
  function _providerGroupKey(m) {
    if (m && m.category && m.category !== 'local' && m.epName) {
      return `~endpoint:${m.epName}`;
    }
    return _providerSlug((m && m.mid) || '');
  }
  function _providerGroupName(key) {
    if (String(key || '').startsWith('~endpoint:')) return String(key).slice('~endpoint:'.length);
    return _providerDisplayName(key);
  }
  function _providerSlug(mid) {
    const slash = mid.indexOf('/');
    let slug = slash > 0 ? mid.substring(0, slash) : 'other';
    return _PROVIDER_ALIAS[slug] || slug;
  }
  const _collapsedProviders = new Set(_loadList('pantheon-model-collapsed'));
  let _justExpandedProvider = null;

  function _populate(filter, refocusFavorite = null) {
    listEl.innerHTML = '';
    listEl.classList.remove('is-loading');
    const picked = _readPicker();
    const all = picked.models;
    const down = picked.down;
    const q = (filter || '').trim().toLowerCase();
    const hasAnyModel = all.length > 0;
    listEl.classList.toggle('is-empty', !hasAnyModel);
    menu.classList.toggle('no-models', !hasAnyModel);
    if (search) {
      // `P23-04` (CHAT-M-14, COPY): the empty picker says it once and offers
      // the one door, as a button a person can find — not a 12-px "+" alone.
      search.placeholder = hasAnyModel ? 'Search models…' : (down.length ? 'No model answering' : 'No models yet');
    }
    if (searchRow) {
      searchRow.classList.toggle('searching', !!q);
    }

    // `D-2026-10-07-02` §1: one line per endpoint that is not answering, with
    // Retry — never its old names. Not in search results: those are names.
    if (!q) {
      down.forEach((d) => {
        const row = document.createElement('div');
        row.className = 'model-switch-down';
        row.setAttribute('role', 'status');
        const text = document.createElement('span');
        text.className = 'model-switch-down-text';
        text.textContent = d.line;
        const retry = document.createElement('button');
        retry.type = 'button';
        retry.className = 'model-switch-down-retry';
        retry.textContent = 'Retry';
        retry.addEventListener('click', (e) => { e.stopPropagation(); _retryEndpoint(d, retry); });
        row.appendChild(text);
        row.appendChild(retry);
        listEl.appendChild(row);
      });
    }

    if (!hasAnyModel) {
      if (down.length) return;
      if (!viewerRunsInstance()) {
        // A member cannot add one; the door would open a panel they lack.
        const note = document.createElement('div');
        note.className = 'model-switch-empty';
        note.textContent = 'An admin adds models in Settings → Added Models.';
        listEl.appendChild(note);
        return;
      }
      const add = document.createElement('button');
      add.type = 'button';
      add.className = 'model-picker-empty-add';
      add.textContent = 'Add a model';
      add.addEventListener('click', (e) => { e.stopPropagation(); _openPickerShortcut('models'); });
      listEl.appendChild(add);
      return;
    }

    // Unique lookup so Recent/Favorites (stored as bare model IDs) can be
    // resolved back to full model objects; drops anything no longer offered.
    const byId = new Map();
    const byKey = new Map();
    all.forEach(m => {
      const key = _pickerModelKey(m);
      if (key && !byKey.has(key)) byKey.set(key, m);
      if (!byId.has(m.mid)) byId.set(m.mid, m);
    });

    const favs = _loadFavorites();

    function _addSection(label) {
      const el = document.createElement('div');
      el.className = 'mp-section-label';
      el.textContent = label;
      listEl.appendChild(el);
    }
    function _addEmpty(text) {
      const empty = document.createElement('div');
      empty.className = 'model-switch-empty';
      empty.textContent = text;
      listEl.appendChild(empty);
    }
    function _addRow(m) {
      const row = document.createElement('div');
      row.className = 'model-switch-item';
      const _mlogo = providerLogo(m.mid);
      if (_mlogo) {
        const logoSpan = document.createElement('span');
        logoSpan.className = 'provider-logo';
        logoSpan.style.opacity = '0.6';
        logoSpan.innerHTML = _mlogo;
        row.appendChild(logoSpan);
      }
      const nameSpan = document.createElement('span');
      nameSpan.className = 'mp-model-name';
      nameSpan.textContent = m.display;
      // Long model names are clipped with ellipsis — expose the full name on
      // hover so the suffix/variant tag is still discoverable (#1982).
      nameSpan.title = m.display;
      row.appendChild(nameSpan);
      // No offline state on a model row: an endpoint that is not answering
      // is one line of its own, without its names (`D-2026-10-07-02` §1).
      const epSpan = document.createElement('span');
      epSpan.className = 'model-switch-ep';
      // Don't show endpoint name if it matches the model name (local self-hosted)
      const _epDisplay = m.epName && !m.display.toLowerCase().includes(m.epName.toLowerCase().split('/').pop()) ? m.epName : '';
      epSpan.textContent = _epDisplay;
      row.appendChild(epSpan);

      // Inline favorite dot — toggles favorite, never picks the model.
      const favDot = document.createElement('button');
      favDot.type = 'button';
      favDot.className = 'mp-fav-dot' + (favs.includes(m.mid) ? ' active' : '');
      favDot.setAttribute('aria-label', 'Favorite ' + [m.display, _epDisplay].filter(Boolean).join(' · '));
      const _setFavState = (on) => {
        favDot.classList.toggle('active', on);
        favDot.title = on ? 'Remove from favorites' : 'Add to favorites';
        favDot.textContent = on ? '●' : '○';
        favDot.setAttribute('aria-pressed', on ? 'true' : 'false');
      };
      _setFavState(favs.includes(m.mid));
      favDot.addEventListener('click', (e) => {
        e.stopPropagation();
        const nowFav = _toggleFavorite(m.mid);
        _setFavState(nowFav);
        favDot.classList.remove('pulse');
        void favDot.offsetWidth;
        favDot.classList.add('pulse');
        // Keep our in-memory copy aligned so a follow-up re-render is correct.
        const idx = favs.indexOf(m.mid);
        if (nowFav && idx < 0) favs.push(m.mid);
        else if (!nowFav && idx >= 0) favs.splice(idx, 1);
        if (uiModule && uiModule.showToast) uiModule.showToast(nowFav ? 'Favorited' : 'Unfavorited');
        // In browse mode the Favorites section membership changed — rebuild
        // (cheap: Recent + Favorites). In search mode the row stays put, so
        // the in-place favorite update above is enough.
        if (!q) {
          const st = listEl.scrollTop;
          const restore = document.activeElement === favDot;
          _populate('', restore ? _pickerModelKey(m) : null);
          listEl.scrollTop = st;
          // A provider group may now be folded. Never strand focus on body.
          if (restore && document.activeElement === document.body) search?.focus();
        }
      });
      row.appendChild(favDot);

      row.addEventListener('click', () => _pick(m));
      listEl.appendChild(row);
      if (refocusFavorite && refocusFavorite === _pickerModelKey(m)) {
        favDot.focus({ preventScroll: true });
        queueMicrotask(() => {
          if (document.activeElement === favDot) favDot.scrollIntoView({ block: 'nearest' });
        });
      }
    }

    // ── Search mode: flat, filtered results across the whole catalog ──
    if (q) {
      const matches = all.filter(m => {
        const provName = _providerDisplayName(_providerSlug(m.mid)).toLowerCase();
        return [m.mid, m.display, m.epName, m.providerText, provName]
          .filter(Boolean).join(' ').toLowerCase().includes(q);
      });
      if (matches.length === 0) _addEmpty('No matching models');
      else matches.forEach(_addRow);
      return;
    }

    // ── Browse mode: Favorites (manual) + Recent (auto), with dedupe. ──
    // Rules:
    //   1. Never list the same model twice in the dropdown. Favorites
    //      win over Recent (if you favorited it, that's where it
    //      belongs — Recent shouldn't show it again as duplicate).
    //   2. Small catalogs (≤ BROWSE_ALL_LIMIT total) skip the Recent
    //      section entirely — when there's only ~10 models, the whole
    //      list fits below as "All models" and a separate Recent
    //      section just duplicates rows.
    const shown = new Set();
    const favModels = favs.map(id => byKey.get(id) || byId.get(id)).filter(Boolean);
    if (favModels.length) {
      _addSection('Favorites');
      favModels.forEach(m => { shown.add(_pickerModelKey(m)); _addRow(m); });
    }
    // Recent: only render when the catalog is big enough that surfacing
    // a recency shortlist is actually useful, AND only models that
    // aren't already in Favorites (dedupe).
    if (all.length > BROWSE_ALL_LIMIT) {
      const recentModels = _loadRecent()
        .map(id => byKey.get(id) || byId.get(id))
        .filter(Boolean)
        .filter(m => !shown.has(_pickerModelKey(m)))
        .slice(0, RECENT_MAX);
      if (recentModels.length) {
        _addSection('Recent');
        recentModels.forEach(m => { shown.add(_pickerModelKey(m)); _addRow(m); });
      }
    }

    // Small catalogs: still list everything so users aren't forced to search.
    if (all.length <= BROWSE_ALL_LIMIT) {
      const rest = all.filter(m => !shown.has(_pickerModelKey(m)));
      if (rest.length) {
        if (shown.size) _addSection('All models');
        rest.forEach(_addRow);
      }
    } else {
      // Large catalog: show provider groups with collapsible sections.
      const rest = all.filter(m => !shown.has(_pickerModelKey(m)));
      const groups = new Map();
      rest.forEach(m => {
        const slug = _providerGroupKey(m);
        if (!groups.has(slug)) groups.set(slug, []);
        groups.get(slug).push(m);
      });
      const sorted = [...groups.keys()].sort((a, b) =>
        _providerGroupName(a).localeCompare(_providerGroupName(b)));

      sorted.forEach(provider => {
        const models = groups.get(provider);
        const isCollapsed = _collapsedProviders.has(provider);
        const header = document.createElement('div');
        header.className = 'mp-provider-header';
        // `B1576`. Folds its provider's models from the keyboard too (`a11y.js`).
        header.tabIndex = 0;
        header.setAttribute('role', 'button');
        header.setAttribute('aria-expanded', isCollapsed ? 'false' : 'true');
        header.dataset.a11yActivatable = '1';
        header.innerHTML =
          chevronIcon({ strokeWidth: 3, className: `mp-provider-chevron${isCollapsed ? ' collapsed' : ''}` })
          + `<span class="mp-provider-name">${uiModule.esc(_providerGroupName(provider))}</span>`
          + `<span class="mp-provider-count">${models.length}</span>`;
        header.addEventListener('click', (e) => {
          e.stopPropagation();
          if (_collapsedProviders.has(provider)) {
            _collapsedProviders.delete(provider);
            _justExpandedProvider = provider;
          } else {
            _collapsedProviders.add(provider);
            _justExpandedProvider = null;
          }
          _saveList('pantheon-model-collapsed', [..._collapsedProviders]);
          const st = listEl.scrollTop;
          _populate('');
          listEl.scrollTop = st;
        });
        listEl.appendChild(header);
        if (!isCollapsed) {
          const group = document.createElement('div');
          group.className = 'mp-provider-group' + (_justExpandedProvider === provider ? ' mp-just-expanded' : '');
          models.forEach(m => {
            _addRow(m);
            // Move the just-appended row into the group container
            group.appendChild(listEl.lastElementChild);
          });
          listEl.appendChild(group);
          if (_justExpandedProvider === provider) _justExpandedProvider = null;
        }
      });
    }
  }

async function _pick(m) {
    _defaultPendingSeq++;
    try {
      window.__pantheonLastPickedRoute = {
        model: m.mid || '',
        endpoint_url: m.url || '',
        endpoint_id: m.endpointId || '',
        display: m.display || m.mid || '',
        picked_at: Date.now(),
        // The chat it was picked in: Apollo's deck starts a goal on it, and
        // the label shows it, when that chat is open (`apolloDeckModel.goalPick`).
        session_id: (_deps && _deps.getCurrentSessionId()) || '',
      };
    } catch (_) {}
    let switchDone = null;
    const switchPromise = new Promise(resolve => { switchDone = resolve; });
    try { window.__pantheonModelSwitchPromise = switchPromise; } catch (_) {}
    const finishSwitch = () => {
      try {
        if (switchDone) switchDone();
        if (window.__pantheonModelSwitchPromise === switchPromise) delete window.__pantheonModelSwitchPromise;
      } catch (_) {}
    };
    const currentSessionId = _deps.getCurrentSessionId();
    const _pendingChat = _deps.getPendingChat();

    // Remember this pick so it surfaces under "Recent" next time the picker
    // opens — the whole point of quick-switch.
    if (m && m.mid) _pushRecent(_pickerModelKey(m) || m.mid);

    // Broadcast immediately so listeners (e.g. the tour) can advance without
    // waiting for the async session-create/PATCH that follows.
    try { document.dispatchEvent(new CustomEvent('pantheon:model-picked', { detail: m })); } catch {}

    // Blur search input before closing to dismiss keyboard on mobile
    if (document.activeElement) document.activeElement.blur();
    _close();
    // Refocus main textarea — skip on mobile to avoid keyboard bounce
    if (window.innerWidth >= 768) {
      const _ta = document.getElementById('message');
      if (_ta) setTimeout(() => _ta.focus(), 50);
    }
    if (!currentSessionId && _pendingChat) {
      // Already have a deferred session — just update the model
      _deps.setPendingChat({ url: m.url, modelId: m.mid, endpointId: m.endpointId, source: 'manual' });
      // Header stays as session name — model switch only updates picker
      updateModelPicker();
      uiModule.showToast(`Using ${m.display}`);
      finishSwitch();
      return;
    } else if (!currentSessionId) {
      // No session yet — create one with this model. What is in the message
      // box is the person's and stays (`D-2026-10-07-02` §1): a send refused
      // for want of a model keeps its message, and picking one is the next
      // step — driven (fx4-models, 8751), the pick emptied the box, because
      // the note had hidden the welcome and showing it again clears a draft.
      const _ta = document.getElementById('message');
      const _draft = (_ta && _ta.value && window.__pantheonComposerUserEdited) ? _ta.value : '';
      try {
        await _deps.createDirectChat(m.url, m.mid, m.endpointId);
        if (_draft && _ta && !_ta.value) {
          _ta.value = _draft;
          _ta.dispatchEvent(new Event('input', { bubbles: true }));
        }
      } catch (e) {
        uiModule.showError('Failed to start chat: ' + e);
        finishSwitch();
        return;
      }
    } else {
      // Existing session with no model — PATCH it
      const sessions = _deps.getSessions();
      const s = sessions.find(x => x.id === currentSessionId);
      if (s) { s.model = m.mid; s.endpoint_url = m.url; s.endpoint_id = m.endpointId || s.endpoint_id || ''; }
      updateModelPicker();
      const fd = new FormData();
      fd.append('model', m.mid);
      fd.append('endpoint_url', m.url);
      if (m.endpointId) fd.append('endpoint_id', m.endpointId);
      try {
        const res = await fetch(`${API_BASE}/api/session/${currentSessionId}`, { method: 'PATCH', body: fd });
        if (!res.ok) {
          uiModule.showError('Failed to set model');
          finishSwitch();
          return;
        }
        // Header stays as session name — model info shown in picker only
      } catch (e) {
        uiModule.showError('Failed to set model: ' + e);
        finishSwitch();
        return;
      }
    }
    // Update picker visibility — model is now set
    updateModelPicker();
    if (window.refreshChatContextHeader) window.refreshChatContextHeader('model-pick');
    uiModule.showToast(`Using ${m.display}`);
    finishSwitch();
  }

  document.addEventListener('pantheon:auto-select-model', async (e) => {
    const detail = (e && e.detail) || {};
    const currentSessionId = _deps.getCurrentSessionId();
    const sessions = _deps.getSessions();
    const current = sessions.find(x => x.id === currentSessionId);
    const pending = _deps.getPendingChat();
    if ((current && current.model) || (pending && pending.modelId)) return;

    if (window.modelsModule && window.modelsModule.refreshModels) {
      try { await window.modelsModule.refreshModels(false); } catch (_) {}
    }
    const items = window.modelsModule && window.modelsModule.getCachedItems ? window.modelsModule.getCachedItems() : [];
    const targetEndpointId = detail.endpointId ? String(detail.endpointId) : '';
    const targetModel = detail.modelId || '';
    let match = null;
    for (const item of items) {
      if (item.offline) continue;
      if (targetEndpointId && String(item.endpoint_id || '') !== targetEndpointId) continue;
      const models = (item.models || []).concat(item.models_extra || []);
      const displays = (item.models_display || []).concat(item.models_extra_display || []);
      const idx = targetModel ? models.indexOf(targetModel) : (models.length ? 0 : -1);
      if (idx >= 0) {
        match = {
          mid: models[idx],
          display: (displays[idx] || models[idx]).split('/').pop(),
          url: item.url || detail.url || '',
          endpointId: item.endpoint_id || detail.endpointId || '',
          epName: item.endpoint_name || detail.endpointName || '',
          providerText: [item.endpoint_name || detail.endpointName || '', item.url || detail.url || ''].filter(Boolean).join(' '),
        };
        break;
      }
    }
    if (!match && detail.modelId && detail.url) {
      match = {
        mid: detail.modelId,
        display: String(detail.modelId).split('/').pop(),
        url: detail.url,
        endpointId: detail.endpointId || '',
        epName: detail.endpointName || '',
        providerText: [detail.endpointName || '', detail.url || ''].filter(Boolean).join(' '),
      };
    }
    if (match) await _pick(match);
  });

  btn.addEventListener('pointerdown', (e) => {
    e.stopPropagation();
  });
  btn.addEventListener('click', (e) => {
    e.stopPropagation();
    if (menu.classList.contains('hidden') || menu.classList.contains('closing')) {
      // Force-clear any in-progress close animation
      menu.classList.remove('closing', 'hidden');
      btn.setAttribute('aria-expanded', 'true');
      const opener = document.activeElement?.closest('.ck-pf[data-cell="model"]') || btn;
      releaseDismiss = registerMenuDismiss(() => {
        const restore = wrap.contains(document.activeElement) || document.activeElement === opener;
        _close();
        if (restore) opener.focus({ preventScroll: true });
      });
      const hasCache = _hasModelCache();
      if (hasCache) {
        _populate('');
      } else {
        _renderLoading('Loading models…');
      }
      if (window.modelsModule && window.modelsModule.refreshModels) {
        // Force the cheap /api/models cache refresh when the picker opens.
        // This does not wait on provider probes; the backend returns cached
        // inventory and starts refresh work separately. Without this, models
        // enabled in Added Models can be absent from the chatbox picker until
        // the tab's frontend cache ages out.
        _refreshPickerModels({ force: hasCache, showLoading: !hasCache }).then(() => {
          if (!menu.classList.contains('hidden')) _populate(search.value || '');
          updateModelPicker();
        }).catch(() => {});
      }
      if (window.innerWidth >= 768) search.focus();
      // Hide scroll button so it doesn't overlap
      const _scrollBtn = document.getElementById('scroll-bottom-btn');
      if (_scrollBtn) _scrollBtn.style.display = 'none';
    } else {
      _close();
    }
  });

  search.addEventListener('input', () => {
    if (_pickerLoading) return;
    _populate(search.value);
  });
  search.addEventListener('click', (e) => e.stopPropagation());
  if (refreshBtn) {
    refreshBtn.addEventListener('click', async (e) => {
      e.stopPropagation();
      refreshBtn.disabled = true;
      refreshBtn.classList.add('spinning');
      try { window.__pantheonDefaultChatReason = ''; } catch (_) {}
      try {
        await _refreshPickerModels({ force: true, showLoading: true });
        if (!menu.classList.contains('hidden')) _populate(search.value || '');
        updateModelPicker();
      } catch (_) {
        uiModule.showToast('Model refresh failed');
      } finally {
        refreshBtn.disabled = false;
        refreshBtn.classList.remove('spinning');
      }
    });
  }
  search.addEventListener('keydown', (e) => {
    handlePickerKeydown(e, listEl, '.model-switch-item', _close);
  });
  btn.setAttribute('aria-controls', menu.id);
  btn.setAttribute('aria-expanded', 'false');
  const addModelsBtn = document.getElementById('model-picker-add-models-btn');
  if (addModelsBtn) {
    // Match the operator's Settings page even when status arrives after boot.
    const syncSetup = () => {
      const hidden = !viewerRunsInstance();
      if (hidden === addModelsBtn.hidden) return;
      addModelsBtn.hidden = hidden;
      if (!menu.classList.contains('hidden') && !_pickerLoading) _populate(search.value);
    };
    syncSetup();
    onToolVisibilityApplied(syncSetup);
    addModelsBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      _openPickerShortcut('models');
    });
  }
  document.addEventListener('click', (e) => {
    // The ready screen is another opener. Its own click still bubbles
    // after it presses the model button, including clicks on the icon.
    if (e.target.closest?.('.ck-pf[data-cell="model"]')) return;
    if (!menu.classList.contains('hidden') && !wrap.contains(e.target)) {
      _close();
    }
  });
}

/**
 * Update the model picker label to show the current model.
 * Always visible — shows current model name or "Select model" if none.
 * Called after selectSession, createDirectChat, and model switch.
 */
export function updateModelPicker() {
  if (!_deps) return;
  const label = document.getElementById('model-picker-label');
  if (!label) return;
  // Hide model picker when group chat is active
  const wrap = document.getElementById('model-picker-wrap');
  if (window.groupModule && window.groupModule.isActive()) {
    if (wrap) { wrap.style.display = 'none'; }
    return;
  }
  // Reset inline visibility (may have been hidden by typing in previous session)
  if (wrap) {
    wrap.style.display = '';
    wrap.style.opacity = '';
    wrap.style.pointerEvents = '';
  }
  const currentSessionId = _deps.getCurrentSessionId();
  const sessions = _deps.getSessions();
  const _pendingChat = _deps.getPendingChat();
  const s = sessions.find(x => x.id === currentSessionId);
  let modelId = null;
  let _lastPick = null;
  try { _lastPick = window.__pantheonLastPickedRoute || null; } catch (_) { _lastPick = null; }
  if (s && s.model) {
    modelId = s.model;
  } else if (currentSessionId && _lastPick && _lastPick.model && _lastPick.session_id === currentSessionId) {
    // A chat the sidebar doesn't list (Apollo's own): the model picked in it,
    // not "Select model" over a pick that was made (2026-12-04).
    modelId = _lastPick.model;
  } else if (_pendingChat && _pendingChat.modelId) {
    modelId = _pendingChat.modelId;
    if (_pendingChat.source === 'fallback' && !_modelExists(modelId, _pendingChat.url || '')) {
      _deps.setPendingChat(null);
      modelId = null;
    }
  }
  if (!modelId && !currentSessionId && !_pendingChat && _deps.setPendingChat) {
    let cachedDefault = null;
    try {
      cachedDefault = window.__pantheonDefaultChat || null;
    } catch (_) {}
    if (!cachedDefault || !cachedDefault.endpoint_url || !cachedDefault.model) {
      try {
        cachedDefault = JSON.parse(localStorage.getItem('pantheon-default-chat-cache') || 'null');
      } catch (_) {}
    }
    // `D-2026-10-07-02` §1: a cached default is used only while the loaded
    // list offers it (`_modelExists` answers yes while nothing is loaded; the
    // server's `/api/default-chat` check follows).
    if (cachedDefault && cachedDefault.endpoint_url && cachedDefault.model
        && !_modelExists(cachedDefault.model, cachedDefault.endpoint_url)) {
      _forgetDefaultChat(_notListedReason(cachedDefault.model, cachedDefault.endpoint_id, cachedDefault.endpoint_url));
      cachedDefault = null;
    }
    if (cachedDefault && cachedDefault.endpoint_url && cachedDefault.model) {
      modelId = cachedDefault.model;
      _deps.setPendingChat({
        url: cachedDefault.endpoint_url,
        modelId,
        endpointId: cachedDefault.endpoint_id || '',
        source: 'default',
      });
    }
  }
  // SECURITY: deliberately NOT auto-injecting `pantheon-model-favorites[0]`
  // here. localStorage favorites are per-browser, not per-user, so on a
  // shared browser the previous account's first favorited model would
  // silently pre-populate the chatbox of the next user that signed in. If
  // we have no session model and no pending-chat pick, fall through to
  // the "Select model" placeholder below.
  //
  // Check if selected model is still available — fall back ONLY for pending chats with no user selection
  // Never override an existing session's model — the user explicitly chose it
  if (
    modelId &&
    !currentSessionId &&
    _pendingChat &&
    _pendingChat.source !== 'manual' &&
    window.modelsModule &&
    window.modelsModule.getCachedItems
  ) {
    const items = window.modelsModule.getCachedItems();
    const allAvailable = [];
    items.forEach(item => {
      if (item.offline) return;
      (item.models || []).concat(item.models_extra || []).forEach(m => allAvailable.push(m));
    });
    if (_pendingChat.source === 'default' && items.length && !allAvailable.includes(modelId)) {
      // `D-2026-10-07-02` §1: the saved default is not listed now. Say so
      // (the label's tooltip, and a send) instead of quietly using another.
      _forgetDefaultChat(_notListedReason(modelId, _pendingChat.endpointId, _pendingChat.url));
      modelId = null;
    } else if (allAvailable.length > 0 && !allAvailable.includes(modelId)) {
      // A fallback pick no longer available — switch to first available
      const fallback = items.find(item => !item.offline && (item.models || []).length > 0);
      if (fallback) {
        modelId = fallback.models[0];
        _deps.setPendingChat({ url: fallback.url, modelId, endpointId: fallback.endpoint_id, source: 'fallback' });
      }
    }
  }
  const latestPending = _deps.getPendingChat && _deps.getPendingChat();
  let _defaultReason = '';
  try { _defaultReason = String(window.__pantheonDefaultChatReason || ''); } catch (_) {}

  const displayName = modelId ? modelId.split('/').pop() : 'Select model';
  // The header indicator clips long names with ellipsis; show the full model
  // identifier on hover (#1982). With no model because the saved default is
  // not listed now, the tooltip says why (`D-2026-10-07-02` §1).
  label.title = modelId || (!currentSessionId ? _defaultReason : '') || '';
  const logo = modelId ? providerLogo(modelId) : null;
  if (logo) {
    label.innerHTML = '<span class="model-picker-logo">' + logo + '</span> ' + uiModule.esc(displayName);
  } else {
    label.textContent = displayName;
  }
  // `B2022`: after the paint. A default the page already holds is put in at
  // once and repaints the picker; asked before the paint, this repaint then
  // drew its own older model over it.
  if (
    !currentSessionId &&
    !_autoSelectingDefault &&
    !(_defaultReason && !modelId) &&
    window.modelsModule &&
    window.modelsModule.getCachedItems &&
    (!modelId || (latestPending && latestPending.source === 'fallback'))
  ) {
    _ensureDefaultPendingChat();
  }
}
