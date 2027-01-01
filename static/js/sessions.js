// SPDX-License-Identifier: AGPL-3.0-or-later
// `B780`. Reached bare at every site, on purpose. An edit to this file reaches
// browsers without a new URL (`no-cache` revalidation and the worker's
// network-first), and a `?v=` on one site would load a second instance of it
// with its own state. `.pantheon/AGENTS.md` § Operational facts.
// Session Management Functions
// This module handles all session-related operations

import Storage from './storage.js';
import uiModule, { autoResize, styledConfirm, styledPrompt } from './ui.js';
import chatRenderer from './chatRenderer.js?v=20261009census';
import { STEP_LIMIT_CONTINUE_PROMPT, withdrawContinueOffers } from './agentStops.js';   // `B941`
import { providerLogo } from './providers.js';
import { initModelPicker, updateModelPicker } from './modelPicker.js?v=20260722ctxheader1';
import { topPortalZ } from './toolWindowZOrder.js';
import { chevronIcon, forkIcon } from './icons.js';
import backStack from './backStack.js';   // `P23-01`
import { byHand } from './pages.js';   // `B3000`
import { onToolVisibilityApplied, toolShown } from './ui_visibility.js';   // `B1194`
import approvalModeModule from './approvalMode.js';   // `D-2026-10-09-01` §2
import { getDefaultChat } from './appConfig.js';   // `B1228`
import { addTag, describeTagEvent, fetchTagHistory, filterByTags, groupByTag, pinTag, removeTag, renameTag, tagChips, tagFilterBar, tagVocabulary, tagsOf } from './chatTags.js';   // `B2405`, `B2407`
import { shareChatCopy } from './chatSnapshots.js';   // `B2561`
import { shareChat, openSharedChat } from './sharedChats.js';   // `B2562`
import { checkRoute, confirmLowering, editChatLabels, fetchLabelPolicy, fetchLabels, labelBadges, labelInfo, labelPrefix, notifyChatRestriction, openLabelMenu, openLabelPicker, paintBrowserTitle, pendingInfo, renderCloudNotice, renderLabelBanner, sendToProvider } from './chatLabels.js';   // `B2415` / `B2419` / `B2421`

const API_BASE = window.location.origin;

let sessions = [];
let currentSessionId = null;
let _sessionNavToken = 0;
let _initialRestore = false;
let _skipAutoSelect = false;
let _suppressNextSessionLoading = false;
let _rootFreshChatApplied = false;
const HISTORY_DISPLAY_CHAR_LIMIT = 160000;
const HISTORY_DISPLAY_TAIL_CHARS = 20000;
const HISTORY_PAGE_LIMIT_MOBILE = 8;
const HISTORY_PAGE_LIMIT_DESKTOP = 24;

const SIDEBAR_MAX_VISIBLE = 10;
const FOLDER_MAX_VISIBLE = 5;
let _showAllSessions = false;
// `P23-07` (PERF-M-5). The server sends a person's newest chats a page at a
// time (every pinned chat and every chat in a folder come with the first) and
// says `X-More-Chats: 1` when there are older ones. "Show older chats" raises
// how many this page asks for, so every later reload keeps what was shown.
const SESSIONS_PAGE = 100;
let _sessionsWanted = 0;       // 0 = the server's first page
let _moreChats = false;
function _showOlderChatsRow() {
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'session-show-more-btn session-show-older-btn';
  btn.textContent = 'Show older chats';
  btn.addEventListener('click', async (e) => {
    e.stopPropagation();
    btn.disabled = true;
    const shown = sessions.filter(s => !s.archived).length;
    _sessionsWanted = Math.max(_sessionsWanted || SESSIONS_PAGE, shown) + SESSIONS_PAGE;
    _showAllSessions = true;
    await loadSessions();
  });
  return btn;
}
let _expandedFolders = {};  // folderName -> true if "show more" clicked
let _sortMode = Storage.get('pantheon-session-sort') || 'active'; // default to last active
// `B2405`. The tags the list is narrowed to (every one must be on a chat),
// kept across reloads; a tag no chat carries any more drops out of it.
const TAG_FILTER_KEY = 'pantheon-session-tag-filter';
const TAG_GROUP_STATE_KEY = 'pantheon-session-tag-groups';
let _tagFilter = Storage.getJSON(TAG_FILTER_KEY, []);
const DATE_SECTION_COLLAPSE_KEY = 'pan-session-date-section-collapsed';
let _autoCreateInProgress = false; // guard against recursive auto-create
const _INCOGNITO_SESSIONS_KEY = 'pan-incognito-sessions'; // sessionStorage key for incognito session IDs
const _isMac = /Mac|iPhone|iPad/.test(navigator.platform);
const _mod = _isMac ? '⌘' : 'Ctrl';
let _historyPager = null;

function _shouldPreserveStartupComposer(msgInput) {
  if (!msgInput || !msgInput.value) return false;
  if (window.__pantheonComposerUserEdited) return true;
  return !!document.getElementById('app-loader') && document.activeElement === msgInput;
}

function _clearComposerUnlessStartupTyped(msgInput) {
  if (!msgInput) return;
  if (_shouldPreserveStartupComposer(msgInput)) {
    msgInput.disabled = false;
    autoResize(msgInput);
    return;
  }
  msgInput.value = '';
}

function _paintSessionLoading(chatHistory, label = 'Loading chat') {
  if (!chatHistory) return;
  if (chatRenderer.hideWelcomeScreen) chatRenderer.hideWelcomeScreen();
  chatHistory.style.transition = '';
  chatHistory.style.opacity = '1';
  chatHistory.classList.add('no-animate');
  chatHistory.innerHTML = '';

  const wrap = document.createElement('div');
  wrap.className = 'session-loading-state session-loading-skeleton';
  wrap.setAttribute('role', 'status');
  wrap.setAttribute('aria-live', 'polite');
  wrap.setAttribute('aria-label', label);

  const viewportHeight = chatHistory.clientHeight || window.innerHeight || 720;
  const bubbleCount = Math.max(8, Math.min(16, Math.ceil(viewportHeight / 86)));
  for (let i = 0; i < bubbleCount; i += 1) {
    const bubble = document.createElement('div');
    bubble.className = `session-skeleton-bubble ${i % 2 ? 'is-user' : 'is-ai'}`;
    const lines = i % 4 === 1 ? 2 : (i % 4 === 3 ? 3 : 4);
    for (let j = 0; j < lines; j += 1) {
      const line = document.createElement('div');
      line.className = 'session-skeleton-line';
      line.style.width = `${[72, 92, 58, 82][(i + j) % 4]}%`;
      bubble.appendChild(line);
    }
    wrap.appendChild(bubble);
  }
  chatHistory.appendChild(wrap);
}

function _updateSessionLoading(chatHistory, label) {
  const el = chatHistory?.querySelector('.session-loading-state');
  if (el) el.setAttribute('aria-label', label);
}

function _nextPaint() {
  return new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
}

function _displayHistoryContent(content) {
  const text = String(content || '');
  if (text.length <= HISTORY_DISPLAY_CHAR_LIMIT) return text;
  const head = text.slice(0, HISTORY_DISPLAY_CHAR_LIMIT - HISTORY_DISPLAY_TAIL_CHARS);
  const tail = text.slice(-HISTORY_DISPLAY_TAIL_CHARS);
  const omitted = text.length - head.length - tail.length;
  return [
    `> Large message display clipped (${omitted.toLocaleString()} characters omitted). Full content remains stored in chat history/export.`,
    '',
    head,
    '',
    '```text',
    `[... ${omitted.toLocaleString()} characters omitted from on-screen history render ...]`,
    '```',
    '',
    tail,
  ].join('\n');
}

function _stripUserVisionBlocks(text) {
  return String(text || '').replace(
    /\n*\[Image: ([^\]]+)\]\n[\s\S]*?(?=\n*\[Image: |\n*\[Image attached: |\n*=== File: |\n*\[PDF content\]:|$)/g,
    ''
  ).trim();
}

function _historyPageLimit() {
  return window.innerWidth <= 768 ? HISTORY_PAGE_LIMIT_MOBILE : HISTORY_PAGE_LIMIT_DESKTOP;
}

// `P23-07` (PERF-M-9). index.html starts `/api/sessions`, and the history of a
// chat the address names, before the modules have loaded; a fetch here takes
// that answer when its URL is exactly the one asked for, once.
function _earlyFetch(url) {
  const early = window.__pantheonEarly;
  if (!early) return null;
  let key;
  try { key = new URL(url, location.href).href; } catch (_) { return null; }
  const answer = early[key];
  if (!answer) return null;
  delete early[key];
  return answer;
}

function _historyUrl(id, { limit = null, offset = null } = {}) {
  const url = new URL(`${API_BASE}/api/history/${id}`);
  if (limit != null) url.searchParams.set('limit', String(limit));
  if (offset != null) url.searchParams.set('offset', String(offset));
  return url.toString();
}

function _addHistoryMessageWithFullRenderer(role, content, modelName, meta) {
  const box = document.getElementById('chat-history');
  if (!box) return [];
  const marker = document.createComment('history-message');
  box.appendChild(marker);
  let rendered = null;
  try {
    rendered = chatRenderer.addMessage(role, content, modelName, meta);
  } catch (e) {
    marker.remove();
    throw e;
  }
  const nodes = [];
  let node = marker.nextSibling;
  while (node) {
    const next = node.nextSibling;
    nodes.push(node);
    node = next;
  }
  marker.remove();
  return nodes.length ? nodes : (rendered ? [rendered] : []);
}

function _renderHistoryMessage(msg, modelName) {
  const meta = msg.metadata ? { ...msg.metadata, _fromHistory: true } : null;
  let displayContent;
  if (typeof msg.content === 'string') {
    displayContent = _displayHistoryContent(msg.content);
  } else if (Array.isArray(msg.content)) {
    displayContent = _displayHistoryContent(msg.content.filter(p => p.type === 'text').map(p => p.text).join('\n').trim());
  } else {
    displayContent = '';
  }
  if (msg.role === 'user') {
    displayContent = _stripUserVisionBlocks(displayContent);
    const trimmed = displayContent.trim();
    if (
      trimmed === 'Continue where you left off' ||
      trimmed.startsWith('Your message was cut off.') ||
      trimmed.startsWith('Your previous response was interrupted.') ||
      displayContent.includes('[Instruction: Rewrite') ||
      displayContent.includes('[Instruction: Explain')
    ) {
      return null;
    }
    // `B941`. The step limit's Continue ▸ sends this prompt hidden, and its
    // merge takes it out once the continuation finishes. One that was stopped
    // or failed was never merged, and the prompt was drawn as a user bubble.
    // It is hidden like the interrupted reply's; and as a later message it
    // still withdraws the offer above it, which it answered.
    if (trimmed === STEP_LIMIT_CONTINUE_PROMPT) {
      withdrawContinueOffers(document.getElementById('chat-history'));
      return null;
    }
    const docEditMatch = displayContent.match(/^In the document, edit this specific text \((lines? [\d-]+)\):\n```\n([\s\S]*?)\n```\n\nInstruction: ([\s\S]*)$/);
    if (docEditMatch) {
      displayContent = `[Doc edit: ${docEditMatch[1]}] ${docEditMatch[3]}`;
    }
  }
  const els = _addHistoryMessageWithFullRenderer(msg.role, displayContent, modelName, meta);
  // A line Apollo posted about a goal says which: its deck draws the goal's
  // row under it and keeps it live (`apolloDeck.js: _drawLineRows`).
  const goal = meta && (meta.apollo_task_id || meta.apollo_task);
  if (goal) for (const el of els || []) if (el && el.dataset) el.dataset.apolloTask = String(goal);
  return els;
}

/** True for a line Apollo posted into its chat about a goal, outside any reply
 *  (`src/apollo/chat.py: post_line`): on it, done, needs you, a check-in. */
function _isPostedLine(msg) {
  const m = msg && msg.metadata;
  return !!m && msg.role === 'assistant'
    && (m.source === 'apollo' || !!m.apollo_task_id || !!m.apollo_task || !!m.apollo);
}

/** Draw the lines Apollo posted into the open chat since the thread was drawn,
 *  without loading the thread again. A goal that finished used to say so only
 *  after a reload: its line is saved by the run, not streamed by a reply. Reads
 *  the newest messages and draws each posted line no bubble has yet, from the
 *  oldest row the page already shows onward, in order, under what is there.
 *  Nothing while a reply is being written into this chat. Answers how many
 *  lines it drew. */
export async function showPostedLines({ limit = 12 } = {}) {
  const id = currentSessionId;
  const box = document.getElementById('chat-history');
  const writing = () => _streamingSessions.has(id) || _researchingSessions.has(id)
    || !!(window.chatModule && window.chatModule.hasActiveStream && window.chatModule.hasActiveStream(id));
  if (!id || !box || writing()) return 0;
  const read = async (n) => {
    try {
      const res = await fetch(_historyUrl(id, { limit: n }));
      return res.ok ? await res.json() : null;
    } catch (_) {
      return null;
    }
  };
  const have = new Set();
  const after = (rows) => {
    // The rows from the oldest one the page already shows. The thread draws
    // fewer rows than this reads on a phone (8 against 12), so "no bubble
    // has it yet" also named older lines the pager had not reached: they
    // were drawn at the bottom as if just said, and again in their place
    // when the person scrolled up. Older than the page reaches is the
    // pager's; anything after that is the page's own. (Not "after the newest
    // row": a reply is saved when it ends, so it sorts after a line that
    // landed while it was being written, and that line was then never
    // drawn.) -1 when the page shows rows and none of them is among these:
    // where these belong is then not known.
    for (let i = 0; i < rows.length; i += 1) {
      const dbId = rows[i] && rows[i].metadata && rows[i].metadata._db_id;
      if (dbId && have.has(String(dbId))) return i + 1;
    }
    return have.size ? -1 : 0;
  };
  let data = await read(limit);
  if (!data || id !== currentSessionId || writing()) return 0;
  box.querySelectorAll('[data-db-id]').forEach((el) => have.add(String(el.dataset.dbId)));
  let rows = (data && data.history) || [];
  let from = after(rows);
  if (from < 0 && rows.length >= limit) {
    // More was said than one read holds (a tab left in the background): look
    // once further back for the row the page ends on.
    data = await read(limit * 5);
    if (!data || id !== currentSessionId || writing()) return 0;
    rows = data.history || [];
    from = after(rows);
  }
  if (from < 0) return 0;
  const fresh = rows.slice(from).filter((msg) => _isPostedLine(msg)
    && msg.metadata._db_id && !have.has(String(msg.metadata._db_id)));
  if (!fresh.length) return 0;
  // Follow the thread down only for someone already reading its end.
  const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 160;
  let drawn = 0;
  for (const msg of fresh) {
    try {
      _renderHistoryMessage(msg, (data && data.model) || null);
      drawn += 1;
    } catch (e) {
      console.warn('Failed to draw a posted line:', e, msg);
    }
  }
  if (drawn && atEnd) uiModule.scrollHistoryInstant();
  return drawn;
}

function _clearHistoryPager() {
  const box = document.getElementById('chat-history');
  if (_historyPager?.handler && box) {
    box.removeEventListener('scroll', _historyPager.handler);
  }
  _historyPager = null;
}

function _installHistoryPager(id, pageInfo, modelName) {
  const box = document.getElementById('chat-history');
  _clearHistoryPager();
  if (!box || !pageInfo || !pageInfo.has_more_before) return;

  _historyPager = {
    sessionId: id,
    offset: Number(pageInfo.offset || 0),
    limit: Number(pageInfo.limit || _historyPageLimit()),
    loading: false,
    done: false,
    modelName,
    handler: null,
  };

  const loadOlder = async () => {
    if (!_historyPager || _historyPager.loading || _historyPager.done) return;
    if (_historyPager.sessionId !== currentSessionId) return;
    if (box.scrollTop > 90) return;

    const nextOffset = Math.max(0, _historyPager.offset - _historyPager.limit);
    const nextLimit = _historyPager.offset - nextOffset;
    if (nextLimit <= 0) {
      _historyPager.done = true;
      return;
    }

    _historyPager.loading = true;
    const anchor = box.querySelector('.msg, .agent-thread, .gallery-bubble');
    const beforeHeight = box.scrollHeight;
    try {
      const res = await fetch(_historyUrl(_historyPager.sessionId, { limit: nextLimit, offset: nextOffset }));
      const data = await res.json();
      if (!_historyPager || _historyPager.sessionId !== currentSessionId) return;
      const newEls = [];
      for (const msg of data.history || []) {
        if (msg.role !== 'user' && msg.role !== 'assistant') continue;
        const els = _renderHistoryMessage(msg, _historyPager.modelName);
        if (Array.isArray(els)) newEls.push(...els);
      }
      for (const el of newEls) {
        box.insertBefore(el, anchor || box.firstChild);
      }
      _historyPager.offset = Number(data.offset || nextOffset);
      _historyPager.done = !data.has_more_before;
      if (window.hljs) {
        newEls.forEach(el => el.querySelectorAll('pre code:not(.hljs)').forEach(block => window.hljs.highlightElement(block)));
      }
      const heightDelta = box.scrollHeight - beforeHeight;
      box.scrollTop += heightDelta;
    } catch (e) {
      console.warn('Failed to load older chat history:', e);
    } finally {
      if (_historyPager) _historyPager.loading = false;
    }
  };

  _historyPager.handler = () => {
    if (box.scrollTop <= 90) loadOlder();
  };
  box.addEventListener('scroll', _historyPager.handler, { passive: true });
}

function _getIncognitoIds() {
  try { return JSON.parse(sessionStorage.getItem(_INCOGNITO_SESSIONS_KEY) || '[]'); } catch { return []; }
}
function _markIncognito(sid) {
  const ids = _getIncognitoIds();
  if (!ids.includes(sid)) { ids.push(sid); sessionStorage.setItem(_INCOGNITO_SESSIONS_KEY, JSON.stringify(ids)); }
}
function _isIncognitoSession(sid) { return _getIncognitoIds().includes(sid); }
/** Whether a chat is a Nobody chat (Apollo's control pane leaves those out, as the sidebar does). */
export function isIncognitoSession(sid) { return _isIncognitoSession(sid); }
async function _cleanupIncognitoSessions() {
  const ids = _getIncognitoIds();
  if (ids.length === 0) return;
  // Keep the current active incognito session alive, delete the rest
  const toDelete = ids.filter(sid => sid !== currentSessionId);
  if (toDelete.length === 0) return;
  const keep = ids.filter(sid => sid === currentSessionId);
  sessionStorage.setItem(_INCOGNITO_SESSIONS_KEY, JSON.stringify(keep));
  await Promise.all(toDelete.map(sid =>
    fetch(`${API_BASE}/api/session/${sid}`, { method: 'DELETE' }).catch(() => {})
  ));
}

// Research indicator tracking
const _researchingSessions = new Set();
const _streamingSessions = new Set();   // Background chat streams (not polled against research API)
const _completedSessions = new Set();   // Sessions with completed background streams
let _researchPollTimer = null;

// Session list keyboard navigation state
let _sessionListFocused = false;

// `B893`. The file handler reads the current session id for itself, so nothing
// here can send an attachment into the wrong chat whether or not this runs.
// What this buys is the REDRAW: without it the strip and the context meter keep
// the previous chat's contents on screen until the next thing that happens to
// draw them. Called from the switch paths rather than from all six assignment
// sites, deliberately — a site nobody wired is a late redraw, not a wrong send.
function _syncAttachmentsToSession() {
  try {
    const fh = window.fileHandlerModule;
    if (fh && typeof fh.syncSession === 'function') fh.syncSession();
  } catch (_) {}
}

/** No chat in the address any more. A page that is up keeps its own (`B3000`). */
function _writeNoChatUrl() {
  if (!backStack.isPageHash(window.location.hash)) history.replaceState(null, '', window.location.pathname);
}

/** The open chat as an address beneath a page: '' for none, and for the ones
 *  that never have one (Apollo's, a task's). */
function _chatHash() {
  const meta = sessions.find((s) => s.id === currentSessionId);
  return currentSessionId && !(meta && (meta.folder === 'Assistant' || meta.folder === 'Tasks')) ? '#' + currentSessionId : '';
}
backStack.configure({ chatHash: _chatHash });

/** Clear current session from UI (after delete/archive). */
function _deselectCurrentSession(sid) {
  if (currentSessionId !== sid) return;
  currentSessionId = null;
  // `B1703`: no chat is open, so the chip and badge say so (`setCurrentSessionId`).
  try { approvalModeModule.load(null); } catch (_) {}
  uiModule.el('chat-history').innerHTML = '';
  uiModule.el('current-meta').textContent = 'Pantheon Chat';
  paintLabelChrome(null);   // `B2415`
  Storage.remove('lastSessionId');
  _writeNoChatUrl();
  if (window.chatModule && window.chatModule.showWelcomeScreen) {
    window.chatModule.showWelcomeScreen();
  }
  // Reset send button to idle state
  const submitBtn = document.querySelector('.send-btn');
  if (submitBtn) {
    submitBtn.dataset.mode = '';
    delete submitBtn.dataset.phase;
    submitBtn.classList.remove('recording');
  }
  if (window._updateSendBtnIcon) window._updateSendBtnIcon();
  // No chat is open any more. `pantheon:session-changed` is for a change to
  // another chat and does not fire here, so a page drawn for the old chat
  // (Apollo's, `assistant.js`) is told this way instead (owner's test, 2026-11-24).
  try { document.dispatchEvent(new CustomEvent('pantheon:session-cleared')); } catch (_) { /* a listener's throw is its own */ }
}

function _removeSessionFromLocalState(sid) {
  if (!sid) return;
  const id = String(sid);
  sessions = sessions.filter(s => String(s.id) !== id);
  _selectedIds.delete(id);
  try {
    const savedOrder = Storage.get('session-order');
    if (savedOrder) {
      const orderIds = JSON.parse(savedOrder);
      if (Array.isArray(orderIds) && orderIds.some(x => String(x) === id)) {
        Storage.set('session-order', JSON.stringify(orderIds.filter(x => String(x) !== id)));
      }
    }
  } catch (e) {
    console.warn('Failed to prune deleted session order:', e);
  }
  document.querySelectorAll('.list-item[data-session-id]').forEach(el => {
    if (String(el.dataset.sessionId) === id) el.remove();
  });
  // `B1468`. A deleted chat's running cost stayed in localStorage forever:
  // `resetSessionCost` existed for exactly this and nothing called it.
  try { chatRenderer.resetSessionCost && chatRenderer.resetSessionCost(id); } catch (_) {}
  _deselectCurrentSession(id);
}

/**
 * `B1225` (fx-ops). Every chat of this person's the server lists, every page of
 * it (`GET /api/sessions` pages `list_page`), or `null` when a page could not
 * be read. The first page also carries the pinned and foldered chats past its
 * cut, so the pages are joined by id.
 */
const _EVERY_CHAT_PAGE = 1000;
async function _everyChatOnServer() {
  const out = [];
  for (let offset = 0; offset < 100000; offset += _EVERY_CHAT_PAGE) {
    let res;
    try {
      res = await fetch(`${API_BASE}/api/sessions?limit=${_EVERY_CHAT_PAGE}&offset=${offset}`);
    } catch (_) { return null; }
    if (!res || !res.ok) return null;
    let page;
    try { page = await res.json(); } catch (_) { return null; }
    if (!Array.isArray(page)) return null;
    out.push(...page);
    const more = !!(res.headers && typeof res.headers.get === 'function' && res.headers.get('X-More-Chats') === '1');
    if (!more || !page.length) break;
  }
  return _normalizeSessionsList(out);
}

/**
 * `B1225` (fx-ops). The Unsorted group's ×. It asked "Delete all N unsorted
 * chats?" about the chats this page holds and deleted those, one request each
 * — and the page is one page of a person's chats (`list_page`, 100), so with
 * more on the server it said N, deleted N, and every older unsorted chat
 * stayed. Now, when the server has more, the whole list is asked for first, so
 * the number in the question is the number deleted; a starred chat stays (the
 * one-chat delete refuses it too) and the question says so; the delete is one
 * request (`/api/sessions/bulk-delete`, which checks each chat is the
 * person's), and a count short of the ask is said, not swallowed.
 * `shown` is the group as drawn. Returns whether anything was asked to go.
 */
export async function deleteAllUnsorted(shown) {
  let unfiled = Array.isArray(shown) ? shown : [];
  if (_moreChats) {
    const every = await _everyChatOnServer();
    if (!every) {
      uiModule.showError('Could not list all your unsorted chats, so nothing was deleted. Try again.');
      return false;
    }
    unfiled = every.filter((c) => !c.folder && !c.archived);
  }
  const doomed = unfiled.filter((c) => !c.is_important);
  const starred = unfiled.length - doomed.length;
  if (!doomed.length) {
    if (starred) uiModule.showToast('Starred chats are not deleted. Unstar a chat to delete it.');
    return false;
  }
  const n = doomed.length;
  const question = `Delete all ${n} unsorted chat${n === 1 ? '' : 's'}?`
    + (starred ? ` ${starred} starred chat${starred === 1 ? '' : 's'} will stay.` : '');
  if (!await uiModule.styledConfirm(question, { confirmText: 'Delete', danger: true })) return false;
  const ids = doomed.map((c) => String(c.id));
  let deleted = null;
  try {
    const res = await fetch(`${API_BASE}/api/sessions/bulk-delete`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ids }),
    });
    if (res && res.ok) deleted = Number((await res.json()).deleted) || 0;
  } catch (_) { deleted = null; }
  if (deleted === null) {
    uiModule.showError('Could not reach Pantheon to delete those chats. Nothing was deleted; try again.');
    return true;
  }
  const wasOpen = currentSessionId && ids.includes(String(currentSessionId)) ? currentSessionId : null;
  if (wasOpen && deleted >= n) _deselectCurrentSession(wasOpen);
  await loadSessions();
  if (wasOpen && !sessions.some((c) => String(c.id) === String(wasOpen))) _deselectCurrentSession(wasOpen);
  if (deleted < n) {
    uiModule.showError(`Deleted ${deleted} of ${n} unsorted chats. The rest are still in the list; try again.`);
  } else {
    uiModule.showToast(`Deleted ${n} unsorted chat${n === 1 ? '' : 's'}`);
  }
  return true;
}

function _normalizeSessionsList(fetched) {
  if (!Array.isArray(fetched)) return [];
  const seen = new Set();
  const unique = [];
  for (const session of fetched) {
    if (!session || session.id == null) continue;
    const id = String(session.id);
    if (seen.has(id)) continue;
    seen.add(id);
    unique.push(session);
  }
  return unique;
}

// Initialize dependencies from app.js (no-op: dependencies now imported directly)
export function initDependencies() {}

// ── Folder state persistence ──
const FOLDER_STATE_KEY = 'pantheon-folder-state';
const FOLDER_ORDER_KEY = 'pantheon-folder-order';

function loadFolderState() {
  return Storage.getJSON(FOLDER_STATE_KEY, {});
}
function saveFolderState(state) {
  Storage.setJSON(FOLDER_STATE_KEY, state);
}
function loadFolderOrder() {
  return Storage.getJSON(FOLDER_ORDER_KEY, []);
}
function saveFolderOrder(order) {
  Storage.setJSON(FOLDER_ORDER_KEY, order);
}

/** Get all unique folder names from current sessions. */
function getFolderNames() {
  const names = new Set();
  sessions.forEach(s => { if (s.folder) names.add(s.folder); });
  return Array.from(names).sort();
}

/** Move a session to a folder via the API. */
async function moveToFolder(sessionId, folderName) {
  const fd = new FormData();
  fd.append('folder', folderName || '');
  await fetch(`${API_BASE}/api/session/${sessionId}`, { method: 'PATCH', body: fd });
  // Update local data
  const s = sessions.find(x => x.id === sessionId);
  if (s) s.folder = folderName || null;
  renderSessionList();
}

/** Build the "Move to folder" submenu for a session dropdown. */
function buildFolderSubmenu(sessionId, currentFolder, dropdown) {
  const folders = getFolderNames();

  // `B1576`. Every item in these menus is a `<button type="button">`, as the
  // email library's are (`B661`): a `<div>` with a click handler was reached by
  // a mouse alone, so a keyboard could open the chat's menu and press nothing.
  const moveItem = document.createElement('button');
  moveItem.type = 'button';
  moveItem.className = 'dropdown-item-compact';
  moveItem.style.position = 'relative';
  const _folderIcon = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg>';
  moveItem.innerHTML = '<span class="dropdown-icon">' + _folderIcon + '</span><span>Move to folder</span>';

  const sub = document.createElement('div');
  sub.className = 'dropdown session-folder-submenu';

  // "No folder" option
  const noneOpt = document.createElement('button');
  noneOpt.type = 'button';
  noneOpt.className = 'dropdown-item-compact';
  if (!currentFolder) noneOpt.style.opacity = '0.5';
  noneOpt.textContent = '(No folder)';
  noneOpt.addEventListener('click', async (e) => {
    e.stopPropagation();
    await moveToFolder(sessionId, '');
    dropdown.style.display = 'none';
    sub.style.display = 'none';
  });
  sub.appendChild(noneOpt);

  // Existing folders
  folders.forEach(f => {
    const opt = document.createElement('button');
    opt.type = 'button';
    opt.className = 'dropdown-item-compact';
    if (f === currentFolder) opt.style.opacity = '0.5';
    opt.textContent = f;
    opt.addEventListener('click', async (e) => {
      e.stopPropagation();
      await moveToFolder(sessionId, f);
      // Auto-flip to By Folder view so the user can see where the
      // chat went, same as when creating a new folder.
      setSortMode('group');
      dropdown.style.display = 'none';
      sub.style.display = 'none';
    });
    sub.appendChild(opt);
  });

  // "New folder" option
  const newOpt = document.createElement('button');
  newOpt.type = 'button';
  newOpt.className = 'dropdown-item-compact';
  // `--accent-primary` has zero declarations anywhere, and with no fallback
  // this resolved to `inherit` — so "+ New Folder" rendered identically to the
  // plain folder rows above it, which is the one thing it must not do. Found
  // measuring `P1-02`: it is the *second* dead site, and the row said there was
  // one. `P1-01` fixes the other by defining `--accent`; nothing could reach
  // this one, because there is no `--accent` in its chain to define.
  newOpt.style.color = 'var(--accent, var(--red))';
  newOpt.textContent = '+ New Folder';
  newOpt.addEventListener('click', async (e) => {
    e.stopPropagation();
    const name = await styledPrompt('Name this folder:', {
      title: 'New folder',
      placeholder: 'e.g. Work, Research, Drafts',
      confirmText: 'Create',
    });
    if (!name || !name.trim()) return;
    await moveToFolder(sessionId, name.trim());
    // Auto-flip to By Folder view so the user immediately sees the
    // folder they just created — otherwise the new folder disappears
    // into the flat list and looks like the action did nothing.
    setSortMode('group');
    dropdown.style.display = 'none';
    sub.style.display = 'none';
  });
  sub.appendChild(newOpt);

  moveItem.addEventListener('click', (e) => {
    e.stopPropagation();
    _toggleFlyOut(moveItem, sub, dropdown);
  });

  sub.addEventListener('click', (e) => e.stopPropagation());
  document.addEventListener('click', () => { sub.style.display = 'none'; });
  document.body.appendChild(sub);

  return moveItem;
}

/**
 * Open (or close) `sub` beside the menu item `item` of `dropdown`: to the
 * right on a desktop, under the menu on a phone, kept inside the window. The
 * folder and tag submenus share it (`B2405`).
 */
function _toggleFlyOut(item, sub, dropdown) {
  if (sub.style.display === 'block') {
    sub.style.display = 'none';
  } else {
    const rect = item.getBoundingClientRect();
    const isMobile = window.innerWidth <= 768;
    sub.style.top = '-9999px';
    // `P3-24`: one above the dropdown this flies out of, which took the
    // same reading — `topPortalZ()` does not count either of them, so a
    // bare call would tie and DOM order would put the submenu behind.
    sub.style.zIndex = String(topPortalZ() + 1);
    sub.style.display = 'block';
    const subRect = sub.getBoundingClientRect();

    if (isMobile) {
      // On mobile: position below the dropdown, centered
      const ddRect = dropdown.getBoundingClientRect();
      sub.style.left = Math.max(8, ddRect.left) + 'px';
      sub.style.width = Math.min(ddRect.width, window.innerWidth - 16) + 'px';
      const topBelow = ddRect.bottom + 4;
      if (topBelow + subRect.height > window.innerHeight) {
        sub.style.top = Math.max(8, ddRect.top - subRect.height - 4) + 'px';
      } else {
        sub.style.top = topBelow + 'px';
      }
    } else {
      // Desktop: to the right
      sub.style.left = rect.right + 2 + 'px';
      sub.style.width = '';
      if (rect.top + subRect.height > window.innerHeight) {
        sub.style.top = Math.max(2, window.innerHeight - subRect.height - 4) + 'px';
      } else {
        sub.style.top = rect.top + 'px';
      }
      // Clamp right edge
      if (rect.right + 2 + subRect.width > window.innerWidth - 8) {
        sub.style.left = Math.max(8, rect.left - subRect.width - 2) + 'px';
      }
    }
  }
}

/** `B2405`. Keep what the server says a chat's tags now are, and redraw. */
function _setTags(sessionId, tags) {
  const s = sessions.find(x => x.id === sessionId);
  if (s) s.tags = tags;
  renderSessionList();
}

async function _tagChange(sessionId, change, done) {
  try {
    _setTags(sessionId, await change());
    if (done) uiModule.showToast(done);
  } catch (err) {
    uiModule.showError(err && err.message ? err.message : 'The tag could not be saved.');
  }
}

/**
 * `B2407`. A chat's tag history, newest first, in a dialog that only shows:
 * who changed which tag, when, and the model's reason where it gave one.
 */
async function showTagHistory(s) {
  let rows;
  try {
    rows = await fetchTagHistory(s.id);
  } catch (err) {
    uiModule.showError(err && err.message ? err.message : 'The tag history could not be read.');
    return;
  }
  const display = {};
  for (const t of tagVocabulary(sessions)) display[t.slug] = t.display;
  const items = rows.map((ev) => describeTagEvent(ev, display));
  await styledConfirm(items.length ? `${items.length} change${items.length === 1 ? '' : 's'}, newest first.`
    : 'No tag on this chat has changed yet.', {
    title: `Tag history: ${s.name || 'this chat'}`,
    confirmText: 'Done',
    cancelText: '',
    details: items.length ? { items } : null,
  });
}

/**
 * `B2405`. The chat menu's "Tags" submenu: the chat's tags, each with Pin or
 * Unpin and Remove, a click on the name to rename it; the person's other tags
 * to add in one press; and "+ New tag". A tag the person adds is pinned, so
 * the model's tag pass leaves it alone.
 */
function buildTagSubmenu(s, dropdown) {
  const item = document.createElement('button');
  item.type = 'button';
  item.className = 'dropdown-item-compact';
  item.style.position = 'relative';
  const _tagIcon = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20.59 13.41 13.42 20.58a2 2 0 0 1-2.83 0L2 12V2h10l8.59 8.59a2 2 0 0 1 0 2.82z"/><line x1="7" y1="7" x2="7.01" y2="7"/></svg>';
  item.innerHTML = '<span class="dropdown-icon">' + _tagIcon + '</span><span>Tags</span>';

  const sub = document.createElement('div');
  sub.className = 'dropdown session-folder-submenu session-tag-submenu';
  const close = () => { dropdown.style.display = 'none'; sub.style.display = 'none'; };

  const mine = tagsOf(s);
  for (const t of mine) {
    const row = document.createElement('div');
    row.className = 'session-tag-row';
    const name = document.createElement('button');
    name.type = 'button';
    name.className = 'dropdown-item-compact session-tag-name';
    name.textContent = t.display;
    name.title = 'Rename this tag';
    name.addEventListener('click', async (e) => {
      e.stopPropagation();
      close();
      const next = await styledPrompt('Rename this tag:', {
        title: 'Rename tag', defaultValue: t.display, confirmText: 'Rename', maxLength: 40,
      });
      if (!next || !next.trim() || next.trim() === t.display) return;
      await _tagChange(s.id, () => renameTag(s.id, t.slug, next.trim()), 'Tag renamed');
    });
    const pin = document.createElement('button');
    pin.type = 'button';
    pin.className = 'session-tag-action';
    pin.setAttribute('aria-pressed', t.pinned ? 'true' : 'false');
    pin.textContent = t.pinned ? 'Unpin' : 'Pin';
    pin.title = t.pinned ? 'Let the model change this tag' : 'Keep this tag as yours';
    pin.addEventListener('click', async (e) => {
      e.stopPropagation();
      close();
      await _tagChange(s.id, () => pinTag(s.id, t.slug, !t.pinned));
    });
    const drop = document.createElement('button');
    drop.type = 'button';
    drop.className = 'session-tag-action session-tag-remove';
    drop.textContent = '\u00d7';
    drop.title = `Remove "${t.display}"`;
    drop.setAttribute('aria-label', `Remove tag ${t.display}`);
    drop.addEventListener('click', async (e) => {
      e.stopPropagation();
      close();
      await _tagChange(s.id, () => removeTag(s.id, t.slug), 'Tag removed');
    });
    row.append(name, pin, drop);
    sub.appendChild(row);
  }

  const have = new Set(mine.map(t => t.slug));
  const offered = tagVocabulary(sessions).filter(t => !have.has(t.slug)).slice(0, 6);
  if (mine.length && offered.length) {
    const sep = document.createElement('div');
    sep.className = 'dropdown-divider';
    sub.appendChild(sep);
  }
  for (const t of offered) {
    const opt = document.createElement('button');
    opt.type = 'button';
    opt.className = 'dropdown-item-compact session-tag-offer';
    opt.textContent = t.display;
    opt.title = `Add "${t.display}" to this chat`;
    opt.addEventListener('click', async (e) => {
      e.stopPropagation();
      close();
      await _tagChange(s.id, () => addTag(s.id, t.display), 'Tagged');
    });
    sub.appendChild(opt);
  }

  const newOpt = document.createElement('button');
  newOpt.type = 'button';
  newOpt.className = 'dropdown-item-compact session-tag-new';
  newOpt.style.color = 'var(--accent, var(--red))';
  newOpt.textContent = '+ New tag';
  newOpt.addEventListener('click', async (e) => {
    e.stopPropagation();
    close();
    const text = await styledPrompt('Tag this chat:', {
      title: 'New tag', placeholder: 'e.g. Taxes, House move, Pantheon', confirmText: 'Add', maxLength: 40,
    });
    if (!text || !text.trim()) return;
    await _tagChange(s.id, () => addTag(s.id, text.trim()), 'Tagged');
  });
  sub.appendChild(newOpt);

  // `B2407`. Every change to this chat's tags, the person's and the model's,
  // and every change the model was stopped from making.
  const histOpt = document.createElement('button');
  histOpt.type = 'button';
  histOpt.className = 'dropdown-item-compact session-tag-history';
  histOpt.textContent = 'Tag history\u2026';
  histOpt.addEventListener('click', async (e) => {
    e.stopPropagation();
    close();
    await showTagHistory(s);
  });
  sub.appendChild(histOpt);

  item.addEventListener('click', (e) => {
    e.stopPropagation();
    _toggleFlyOut(item, sub, dropdown);
  });
  sub.addEventListener('click', (e) => e.stopPropagation());
  document.addEventListener('click', () => { sub.style.display = 'none'; });
  document.body.appendChild(sub);
  return item;
}

/** Create a single session list-item element. */
function createSessionItem(s) {
  const div = document.createElement('div');
  div.className = 'list-item session-item';
  div.setAttribute('role', 'option');
  div.setAttribute('tabindex', '-1');
  div.setAttribute('data-session-id', s.id);
  // Special-session sentinel — true for the legacy OpenClaw row, which
  // skips the normal provider dot / name / action chrome. Was
  // previously detected here but the declaration got removed while
  // leaving the references in place, causing ReferenceError on every
  // session list re-render.
  const isOpenClaw = s.is_openclaw || s.id === 'openclaw';

  // Drag handle
  const handle = document.createElement('span');
  handle.className = 'item-drag-handle';
  handle.textContent = '\u22EE\u22EE';
  handle.title = 'Drag to reorder';
  div.appendChild(handle);

  // Provider dot indicator. `P23-04` (CHAT-U-7): a model with no logo drew a
  // hollow "○" that said nothing. The dot stays (it is also where a running
  // or finished reply pulses — `_updateResearchDots`), unseen until it has
  // that to say.
  if (!isOpenClaw) {
    const star = document.createElement('span');
    const _logo = providerLogo(s.model);
    if (_logo) {
      star.className = 'session-star provider-logo';
      star.innerHTML = _logo;
      star.style.opacity = '0.4';
    } else {
      star.className = 'session-star';
      star.dataset.noLogo = '1';
      star.style.opacity = '0';
    }
    div.appendChild(star);
  }

  // Session type icon
  const icon = document.createElement('span');
  const { fork: _isFork, title: _forkTitle } = forkTitle(s.name);
  const _isGroup = s.name && s.name.startsWith('[GRP]');
  icon.className = 'session-icon' + (s.has_documents ? ' has-docs' : '');
  if (_isGroup) {
    icon.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>';
  } else if (_isFork) {
    // `B1530`: drawn, not the font's U+2ADD; named, because the glyph is not.
    icon.innerHTML = forkIcon({ size: 12 });
    icon.setAttribute('role', 'img');
    icon.setAttribute('aria-label', 'Fork');
  } else if (s.has_documents) {
    icon.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>';
  } else if (s.has_images) {
    icon.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="M21 15l-5-5L5 21"/></svg>';
  } else if (s.mode === 'agent') {
    icon.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg>';
  } else if (s.mode === 'research') {
    icon.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="8"/><path d="M21 21l-4.35-4.35"/><line x1="11" y1="8" x2="11" y2="14"/><line x1="8" y1="11" x2="14" y2="11"/></svg>';
  } else {
    icon.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>';
  }
  // Favorite bookmark replaces session-icon when important
  if (s.is_important && !isOpenClaw) {
    icon.className = 'session-icon session-fav';
    icon.title = 'Unfavorite';
    icon.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M19 21l-7-5-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z"/></svg>';
    icon.addEventListener('click', async (e) => {
      e.stopPropagation();
      const fd = new FormData();
      fd.append('important', false);
      await fetch(`${API_BASE}/api/session/${s.id}/important`, { method: 'POST', body: fd });
      s.is_important = false;
      uiModule.showToast('Unfavorited');
      renderSessionList();
    });
  }
  div.appendChild(icon);

  const span = document.createElement('span');
  span.className = 'grow';
  let chatTitle = _isFork ? _forkTitle : (s.name || '');
  if (_isGroup) chatTitle = chatTitle.replace(/^\[GRP\]\s*/, '');
  // `P23-04` (CHAT-U-7): the row is the chat's title; its model (the same on
  // every row, cut to "scr…") is in the tooltip below.
  let label = chatTitle;
  if (s.archived) label += ' [archived]';
  span.textContent = label;
  // `B2415`: a labeled chat's tooltip names its labels before its title.
  span.title = (s.model ? s.model.split('/').pop() + ' · ' : '') + labelPrefix(labelInfo(s)) + chatTitle;
  span.classList.add('text-ellipsis');

  // Double-click to rename (only when session is already selected)
  if (!isOpenClaw) {
    span.addEventListener('dblclick', (e) => {
      if (currentSessionId !== s.id) return; // must be selected first
      e.stopPropagation();
      const input = document.createElement('input');
      input.type = 'text';
      input.value = s.name || '';
      input.className = 'session-rename-input';
      span.replaceWith(input);
      input.focus();
      input.select();
      const _stopGuard = _guardSidebarDuringRename();
      const commit = async () => {
        const newName = input.value.trim();
        if (newName && newName !== s.name) {
          const fd = new FormData();
          fd.append('name', newName);
          await fetch(`${API_BASE}/api/session/${s.id}`, { method: 'PATCH', body: fd });
          s.name = newName;
          uiModule.showToast('Renamed');
        }
        _forceSidebarOpen();
        renderSessionList();
        _stopGuard();
      };
      input.addEventListener('blur', commit);
      input.addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter') { ev.preventDefault(); input.blur(); }
        if (ev.key === 'Escape') { input.removeEventListener('blur', commit); _forceSidebarOpen(); renderSessionList(); _stopGuard(); }
      });
    });
  }

  // Clicking anywhere on the row selects the session (except drag handle and menu)
  // On mobile, suppress click if user was scrolling (touchmove detected)
  // Long press on mobile shows context menu
  let _touchMoved = false;
  let _longPressTimer = null;
  let _longPressed = false;
  div.addEventListener('touchstart', (e) => {
    _touchMoved = false;
    _longPressed = false;
    if (window.innerWidth > 768) return;
    _longPressTimer = setTimeout(() => {
      _longPressed = true;
      // Haptic feedback if available
      if (navigator.vibrate) navigator.vibrate(30);
      // Show the session dropdown directly (menu button is hidden on mobile)
      const dd = div._sessionDropdown;
      if (dd) {
        // Close any other open dropdowns
        document.querySelectorAll('.dropdown').forEach(d => { if (d !== dd) d.style.display = 'none'; });
        const rect = div.getBoundingClientRect();
        dd.style.position = 'fixed';
        dd.style.left = rect.left + 'px';
        dd.style.top = (rect.bottom + 4) + 'px';
        dd.style.right = 'auto';
        dd.style.display = 'block';
        // `P3-18`: portaled to body and fixed, so it competes with the tool
        // windows directly; 1000 lost to any of them raised past it.
        dd.style.zIndex = String(topPortalZ());
        // Clamp to viewport
        requestAnimationFrame(() => {
          const mr = dd.getBoundingClientRect();
          if (mr.bottom > window.innerHeight - 8) dd.style.top = (rect.top - mr.height - 4) + 'px';
          if (mr.right > window.innerWidth - 8) { dd.style.left = 'auto'; dd.style.right = '8px'; }
        });
        // Close on tap outside
        const close = (ev) => { if (!dd.contains(ev.target)) { dd.style.display = 'none'; document.removeEventListener('click', close, true); } };
        setTimeout(() => document.addEventListener('click', close, true), 100);
      }
    }, 500);
  }, { passive: true });
  div.addEventListener('touchmove', () => {
    _touchMoved = true;
    if (_longPressTimer) { clearTimeout(_longPressTimer); _longPressTimer = null; }
  }, { passive: true });
  div.addEventListener('touchend', () => {
    if (_longPressTimer) { clearTimeout(_longPressTimer); _longPressTimer = null; }
  }, { passive: true });
  div.addEventListener('click', (e) => {
    if (e.target.closest('.item-drag-handle') || e.target.closest('.session-fav') || e.target.closest('.hamburger') || e.target.closest('.session-dropdown') || e.target.closest('.session-rename-input') || e.target.closest('.session-select-cb')) return;
    if (_touchMoved || _longPressed) { _touchMoved = false; _longPressed = false; return; }
    // In select mode, toggle dot instead of navigating
    if (_selectMode) {
      const dot = div.querySelector('.session-select-cb');
      if (dot) dot.click();
      return;
    }
    selectSession(s.id);
  });

  // Create a dropdown menu button
  const menuBtn = document.createElement('button');
  menuBtn.innerHTML = chevronIcon({ size: 18, strokeWidth: 2 });
  menuBtn.title = 'Chat actions';
  menuBtn.className = 'hamburger session-menu-btn';

  // Create dropdown menu
  const dropdown = document.createElement('div');
  dropdown.className = 'dropdown session-dropdown session-dropdown-menu';

  // Create menu items
  const _icon = (svg) => `<span class="dropdown-icon">${svg}</span>`;
  const _renameIcon = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17 3a2.83 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z"/></svg>';
  const _archiveIcon = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="5" rx="1"/><path d="M4 8v11a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8"/><path d="M10 12h4"/></svg>';
  const _deleteIcon = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/></svg>';
  const _copyIcon = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>';
  const _memoryIcon = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 4a3 3 0 0 0-3 3v1a3 3 0 0 0-1 5.8V16a3 3 0 0 0 4 2.8"/><path d="M12 4a3 3 0 0 1 3 3v1a3 3 0 0 1 1 5.8V16a3 3 0 0 1-4 2.8"/><path d="M12 4v16"/></svg>';

  const renameItem = document.createElement('button');
  renameItem.type = 'button';
  renameItem.className = 'dropdown-item-compact';
  renameItem.innerHTML = _icon(_renameIcon) + '<span>Rename</span>';

  const archiveItem = document.createElement('button');
  archiveItem.type = 'button';
  archiveItem.className = 'dropdown-item-compact';
  archiveItem.innerHTML = _icon(_archiveIcon) + '<span>Archive</span>';

  const deleteItem = document.createElement('button');
  deleteItem.type = 'button';
  deleteItem.className = 'dropdown-item-compact dropdown-item-danger';
  deleteItem.innerHTML = _icon(_deleteIcon) + '<span>Delete</span><span class="dropdown-shortcut">' + _mod + '+Alt+D</span>';



  dropdown.appendChild(renameItem);

  // Star/Unstar item
  if (!isOpenClaw) {
    const _favIcon = s.is_important
      ? '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M19 21l-7-5-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z"/></svg>'
      : '<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M19 21l-7-5-7 5V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2z"/></svg>';
    const starItem = document.createElement('button');
    starItem.type = 'button';
    starItem.className = 'dropdown-item-compact';
    starItem.innerHTML = _icon(_favIcon) + '<span>' + (s.is_important ? 'Unfavorite' : 'Favorite') + '</span><span class="dropdown-shortcut">' + _mod + '+Alt+F</span>';
    starItem.addEventListener('click', async (e) => {
      e.stopPropagation();
      const newVal = !s.is_important;
      const fd = new FormData();
      fd.append('important', newVal);
      await fetch(`${API_BASE}/api/session/${s.id}/important`, { method: 'POST', body: fd });
      s.is_important = newVal;
      dropdown.style.display = 'none';
      renderSessionList();
    });
    dropdown.appendChild(starItem);
  }

  const copyItem = document.createElement('button');
  copyItem.type = 'button';
  copyItem.className = 'dropdown-item-compact';
  copyItem.innerHTML = _icon(_copyIcon) + '<span>Copy chat</span>';
  copyItem.addEventListener('click', async (e) => {
    e.stopPropagation();
    dropdown.style.display = 'none';
    try {
      const res = await fetch(`${API_BASE}/api/history/${s.id}`);
      const data = await res.json();
      const msgs = data.history || [];
      if (!msgs.length) { uiModule.showToast('No messages to copy'); return; }
      const lines = msgs
        .filter(m => m.role === 'user' || m.role === 'assistant')
        .map(m => {
          const label = m.role === 'user' ? 'You' : 'AI';
          const text = typeof m.content === 'string' ? m.content.trim() : JSON.stringify(m.content);
          return `${label}: ${text}`;
        });
      const text = lines.join('\n\n');
      try {
        await navigator.clipboard.writeText(text);
      } catch (_clipErr) {
        // Fallback for non-secure contexts
        const ta = document.createElement('textarea');
        ta.value = text;
        ta.style.cssText = 'position:fixed;left:-9999px';
        document.body.appendChild(ta);
        ta.select();
        document.execCommand('copy');
        ta.remove();
      }
      uiModule.showToast('Chat copied to clipboard');
    } catch (e) {
      console.error('Copy chat failed:', e);
      uiModule.showError('Failed to copy chat');
    }
  });

  // Rename is already appended above

  // "Select" — enter bulk select mode with this session pre-selected
  if (!isOpenClaw) {
    const selectMoreItem = document.createElement('button');
    selectMoreItem.type = 'button';
    selectMoreItem.className = 'dropdown-item-compact';
    selectMoreItem.innerHTML = _icon('<span style="font-size:16px;line-height:1;">●</span>') + '<span>Select</span>';
    selectMoreItem.addEventListener('click', (e) => {
      e.stopPropagation();
      dropdown.style.display = 'none';
      _enterSelectMode();
      const dot = div.querySelector('.session-select-cb');
      if (dot) { dot._checked = true; dot.setAttribute('aria-pressed', 'true'); dot.innerHTML = '●'; dot.style.opacity = '1'; dot.style.color = 'var(--accent, var(--red))'; _selectedIds.add(s.id); _updateBulkCount(); }
    });
    // On mobile, "Select" is the primary multi-pick action — put it at the top
    // of the menu. On desktop keep its original position.
    if (window.innerWidth <= 768) {
      dropdown.insertBefore(selectMoreItem, dropdown.firstChild);
    } else {
      dropdown.appendChild(selectMoreItem);
    }
  }

  // B51 — "Memory", restored. `memoryModule.extractMemory(sessionId)` is a
  // complete implementation behind a live route (`POST /api/memory/extract`,
  // with a list-item fallback when the model fails) that renders its suggestions into the
  // memory modal for the person to approve. Nothing called it. The only markup
  // that ever pointed at it is `#memory-session-option` — "Memory / Extract
  // memories from this session" — inside a `.dropdown.hidden` in `index.html`
  // that nothing opened (deleted by `B1208`), superseded by this runtime-built
  // menu, which carried Rename, Archive, Delete and Favorite across and left
  // Memory behind.
  // Found by `P3-12`'s orphan-id itemisation.
  //
  // `window.memoryModule` rather than an import: `memory.js` imports this
  // file, and `createSessionItem` already reaches it this way for the same reason.
  const memoryItem = document.createElement('button');
  memoryItem.type = 'button';
  memoryItem.className = 'dropdown-item-compact';
  memoryItem.innerHTML = _icon(_memoryIcon) + '<span>Extract memories</span>';
  memoryItem.addEventListener('click', (e) => {
    e.stopPropagation();
    dropdown.style.display = 'none';
    if (window.memoryModule && window.memoryModule.extractMemory) {
      window.memoryModule.extractMemory(s.id);
    } else {
      uiModule.showError('The Brain is still loading — try again in a moment');
    }
  });

  // Copy & Move to folder
  const folderItem = buildFolderSubmenu(s.id, s.folder, dropdown);
  dropdown.appendChild(copyItem);
  dropdown.appendChild(memoryItem);
  dropdown.appendChild(folderItem);
  if (!isOpenClaw) dropdown.appendChild(buildTagSubmenu(s, dropdown));   // `B2405`
  if (!isOpenClaw) {
    // `B2421`. Labels, on any chat: add one, or take one off with its name typed.
    const labelsItem = document.createElement('button');
    labelsItem.type = 'button';
    labelsItem.className = 'dropdown-item-compact';
    labelsItem.innerHTML = _icon('<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></svg>') + '<span>Labels…</span>';
    labelsItem.addEventListener('click', (e) => {
      e.stopPropagation();
      dropdown.style.display = 'none';
      openChatLabels(s.id);
    });
    dropdown.appendChild(labelsItem);
    // `B2561`. Share a read-only copy of the chat as it is now.
    const shareItem = document.createElement('button');
    shareItem.type = 'button';
    shareItem.className = 'dropdown-item-compact';
    shareItem.innerHTML = _icon('<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><path d="m8.6 13.5 6.8 4"/><path d="m15.4 6.5-6.8 4"/></svg>') + '<span>Share a copy…</span>';
    shareItem.addEventListener('click', async (e) => {
      e.stopPropagation();
      dropdown.style.display = 'none';
      try { await shareChatCopy({ id: s.id, name: s.name }); } catch (err) { uiModule.showError(err.message); }
    });
    dropdown.appendChild(shareItem);
    // `B2562`. Bring people into the chat itself, and open it with them.
    const peopleItem = document.createElement('button');
    peopleItem.type = 'button';
    peopleItem.className = 'dropdown-item-compact';
    peopleItem.innerHTML = _icon('<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>') + '<span>Share with people…</span>';
    peopleItem.addEventListener('click', async (e) => {
      e.stopPropagation();
      dropdown.style.display = 'none';
      try { await shareChat({ id: s.id, name: s.name, labeled: !!labelInfo(s) }); } catch (err) { uiModule.showError(err.message); }
    });
    dropdown.appendChild(peopleItem);
    const liveItem = document.createElement('button');
    liveItem.type = 'button';
    liveItem.className = 'dropdown-item-compact';
    liveItem.innerHTML = _icon('<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>') + '<span>Open with people</span>';
    liveItem.addEventListener('click', (e) => {
      e.stopPropagation();
      dropdown.style.display = 'none';
      openSharedChat(s.id);
    });
    dropdown.appendChild(liveItem);
  }

  // Separator before destructive actions
  const _sep = document.createElement('div');
  _sep.style.cssText = 'height:1px;margin:3px 0;background:color-mix(in srgb,var(--border) 40%,transparent)';
  dropdown.appendChild(_sep);

  dropdown.appendChild(archiveItem);
  dropdown.appendChild(deleteItem);

  // Mobile-only Cancel — explicit close for touch users. CSS hides it on
  // desktop (outside-click already dismisses cleanly there).
  const _cancelIcon = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';
  const cancelItem = document.createElement('button');
  cancelItem.type = 'button';
  cancelItem.className = 'dropdown-item-compact dropdown-cancel-mobile';
  cancelItem.innerHTML = _icon(_cancelIcon) + '<span>Cancel</span>';
  cancelItem.addEventListener('click', (e) => {
    e.stopPropagation();
    dropdown.style.display = 'none';
  });
  dropdown.appendChild(cancelItem);

  // Add event listeners
  menuBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    // Close any other open dropdowns
    document.querySelectorAll('.dropdown').forEach(d => {
      if (d !== dropdown) d.style.display = 'none';
    });
    // Toggle this dropdown
    if (dropdown.style.display === 'block') {
      dropdown.style.display = 'none';
    } else {
      // Position the dropdown using viewport coords
      const rect = menuBtn.getBoundingClientRect();
      dropdown.style.left = '';
      dropdown.style.right = (window.innerWidth - rect.right) + 'px';
      // Show off-screen first to measure height
      dropdown.style.top = '-9999px';
      dropdown.style.zIndex = String(topPortalZ());   // `P3-24`
      dropdown.style.display = 'block';
      const ddRect = dropdown.getBoundingClientRect();
      // Flip above if not enough room below
      if (rect.bottom + 2 + ddRect.height > window.innerHeight) {
        dropdown.style.top = Math.max(2, rect.top - ddRect.height - 2) + 'px';
      } else {
        dropdown.style.top = rect.bottom + 2 + 'px';
      }
    }
  });

  renameItem.addEventListener('click', () => {
    dropdown.style.display = 'none';
    _forceSidebarOpen();
    // Find the session row's name span and start inline editing
    const sessionEl = document.querySelector(`.list-item[data-session-id="${s.id}"]`);
    if (!sessionEl) return;
    const span = sessionEl.querySelector('.grow');
    if (!span || sessionEl.querySelector('.session-rename-input')) return;
    const input = document.createElement('input');
    input.type = 'text';
    input.value = s.name || '';
    input.className = 'session-rename-input';
    span.replaceWith(input);
    input.focus();
    input.select();
    const _stopGuard = _guardSidebarDuringRename();
    const commit = async () => {
      const newName = input.value.trim();
      if (newName && newName !== s.name) {
        const fd = new FormData();
        fd.append('name', newName);
        await fetch(`${API_BASE}/api/session/${s.id}`, { method: 'PATCH', body: fd });
        s.name = newName;
        uiModule.showToast('Renamed');
      }
      _forceSidebarOpen();
      renderSessionList();
      _stopGuard();
    };
    input.addEventListener('blur', commit);
    input.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter') { ev.preventDefault(); input.blur(); }
      if (ev.key === 'Escape') { input.removeEventListener('blur', commit); _forceSidebarOpen(); renderSessionList(); _stopGuard(); }
    });
  });

  deleteItem.addEventListener('click', async () => {
    if (s.is_important) {
      uiModule.showToast('Unstar before deleting');
      dropdown.style.display = 'none';
      return;
    }
    dropdown.style.display = 'none';
    // `P23-04` (CHAT-U-22): the product's word is *chat*, and the title is
    // the action, not "Confirm".
    if (!await uiModule.styledConfirm('Delete this chat?', { title: 'Delete', confirmText: 'Delete', danger: true })) {
      _forceSidebarOpen();
      return;
    }
    const wasCurrentSession = currentSessionId === s.id;
    // If streaming, abort it before deleting
    if (wasCurrentSession && window.chatModule && window.chatModule.abortCurrentRequest) {
      window.chatModule.abortCurrentRequest();
    }
    _deselectCurrentSession(s.id);
    _removeSessionFromLocalState(s.id);
    _skipAutoSelect = true;
    // Clean up persistent chat mapping
    try {
      const pm = await import('./presets.js');
      if (pm.removePersistentChat) pm.removePersistentChat(s.id);
    } catch (e) {}
    // On mobile, close sidebar if we deleted the active session so user sees welcome screen
    if (wasCurrentSession && window.innerWidth <= 768) {
      const sidebar = document.getElementById('sidebar');
      if (sidebar) sidebar.classList.add('hidden');
      const backdrop = document.getElementById('sidebar-backdrop');
      if (backdrop) backdrop.classList.remove('visible');
    } else {
      _forceSidebarOpen();
    }
    // Await API deletion, then reload the authoritative list from the server
    try {
      await fetch(`${API_BASE}/api/session/${s.id}`, { method: 'DELETE' });
    } catch (e) { /* network error — session may still exist server-side */ }
    await loadSessions();
  });

  archiveItem.addEventListener('click', async () => {
    dropdown.style.display = 'none';
    _forceSidebarOpen();
    try {
      const response = await fetch(`${API_BASE}/api/session/${s.id}/archive`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' }
      });
      if (response.ok) {
        // `P23-04` (CHAT-M-6). Archiving the open chat leaves it: it stayed on
        // screen, live, out of the list, and the next list refresh blanked
        // its model label because it was no longer among the chats. A run
        // still going keeps going (detached, as on any switch); the screen
        // shows a new chat.
        if (currentSessionId === s.id) {
          try {
            if (window.chatModule && window.chatModule.detachCurrentStream) window.chatModule.detachCurrentStream(s.id);
          } catch (_) {}
          _deselectCurrentSession(s.id);
        }
        _forceSidebarOpen();
        await loadSessions();
        dropdown.style.display = 'none';
        uiModule.showToast('Chat archived');
      } else {
        throw new Error('Failed to archive chat');
      }
    } catch (error) {
      console.error('Error archiving session:', error);
      uiModule.showError('Could not archive that chat. Try again.');
    }
  });

  // Dropdowns are closed by the shared global listener (_initDropdownDismiss)

  // Prevent dropdown from closing when clicking inside it
  dropdown.addEventListener('click', (e) => {
    e.stopPropagation();
  });

  // `B2415`: a labeled chat's labels, with a lock, read before its title.
  const _labels = isOpenClaw ? null : labelBadges(s);
  if (_labels) div.appendChild(_labels);
  div.appendChild(span);
  // `B2405`: two of its tags, then "+n".
  const _chips = isOpenClaw ? null : tagChips(s);
  if (_chips) div.appendChild(_chips);

  // Apply processing/completed state to the star dot
  var _isProcessing = _researchingSessions.has(s.id) || _streamingSessions.has(s.id);
  var _isDone = _completedSessions.has(s.id) && !_isProcessing;
  if (!isOpenClaw) {
    var _starEl = div.querySelector('.session-star');
    if (_starEl) {
      _starEl.dataset.sessionId = s.id;
      if (_isProcessing) {
        _starEl.classList.add('processing');
        _starEl.style.opacity = '1';
      } else if (_isDone) {
        _starEl.classList.add('notify');
        _starEl.style.opacity = '1';
        div.classList.add('stream-complete');
      }
    }
  }

  div.appendChild(menuBtn);
  dropdown.addEventListener('click', (e) => e.stopPropagation());
  document.body.appendChild(dropdown);
  div._sessionDropdown = dropdown;

  return div;
}

function _dateBucketLabel(value) {
  if (!value) return 'Older';
  const d = new Date(value);
  if (Number.isNaN(d.getTime())) return 'Older';
  const dayStart = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const today = dayStart(new Date());
  const day = dayStart(d);
  const diff = Math.round((today - day) / 86400000);
  if (diff === 0) return 'Today';
  if (diff === 1) return 'Yesterday';
  if (diff > 1 && diff < 7) return d.toLocaleDateString([], { weekday: 'long' });
  if (diff >= 365) {
    const years = Math.floor(diff / 365);
    return `${years} ${years === 1 ? 'year' : 'years'} ago`;
  }
  if (diff >= 180) return '6 months ago';
  if (diff >= 30) return `${Math.floor(diff / 30) * 30} days ago`;
  const sameYear = d.getFullYear() === new Date().getFullYear();
  return d.toLocaleDateString([], sameYear ? { month: 'long', day: 'numeric' } : { month: 'long', day: 'numeric', year: 'numeric' });
}

function _sessionBucketDate(s) {
  return s.last_message_at || s.updated_at || s.created_at || '';
}

function _loadDateSectionCollapseState() {
  const raw = Storage.getJSON(DATE_SECTION_COLLAPSE_KEY, {});
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {};
  return raw;
}

function _saveDateSectionCollapseState(state) {
  Storage.setJSON(DATE_SECTION_COLLAPSE_KEY, state && typeof state === 'object' ? state : {});
}

function _dateSectionKey(kind, label) {
  return `${kind || 'session'}:${label || 'Older'}`;
}

function _isDateSectionCollapsed(kind, label) {
  return _loadDateSectionCollapseState()[_dateSectionKey(kind, label)] === true;
}

function _toggleDateSection(kind, label) {
  const state = _loadDateSectionCollapseState();
  const key = _dateSectionKey(kind, label);
  state[key] = state[key] !== true;
  _saveDateSectionCollapseState(state);
  renderSessionList();
}

function _createDateSectionHeader(label, kind = 'session') {
  const el = document.createElement('div');
  el.className = `date-section-header ${kind}-date-section-header`;
  el.textContent = label;
  const collapsed = _isDateSectionCollapsed(kind, label);
  if (collapsed) el.classList.add('collapsed');
  el.dataset.dateSectionKind = kind;
  el.dataset.dateSectionLabel = label;
  el.tabIndex = 0;
  el.setAttribute('role', 'button');
  el.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
  el.title = collapsed ? `Show ${label}` : `Hide ${label}`;
  el.addEventListener('click', (e) => {
    e.stopPropagation();
    _toggleDateSection(kind, label);
  });
  el.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter' && e.key !== ' ') return;
    e.preventDefault();
    e.stopPropagation();
    _toggleDateSection(kind, label);
  });
  return el;
}

function _appendSessionItemsWithDateHeaders(frag, items) {
  let lastLabel = null;
  let collapsed = false;
  for (const s of items) {
    const label = _dateBucketLabel(_sessionBucketDate(s));
    if (label !== lastLabel) {
      frag.appendChild(_createDateSectionHeader(label, 'session'));
      collapsed = _isDateSectionCollapsed('session', label);
      lastLabel = label;
    }
    if (collapsed) continue;
    frag.appendChild(createSessionItem(s));
  }
}

function _appendFavoriteSessionItems(frag, items) {
  if (!items.length) return;
  frag.appendChild(_createDateSectionHeader('Favorites', 'session'));
  if (_isDateSectionCollapsed('session', 'Favorites')) return;
  for (const s of items) {
    frag.appendChild(createSessionItem(s));
  }
}

let _renderRAF = null;
export function renderSessionList() {
  // Debounce rapid re-renders within the same frame
  if (_renderRAF) cancelAnimationFrame(_renderRAF);
  _renderRAF = requestAnimationFrame(_renderSessionListImpl);
}

function _renderSessionListImpl() {
  _renderRAF = null;
  const list = uiModule.el('session-list');
  if (!list) return;

  // Get saved order from localStorage
  const savedOrder = Storage.get('session-order');
  let orderedSessions = sessions.filter(s => !s.archived && s.folder !== 'Assistant' && !_isIncognitoSession(s.id) && (s.name || '').trim() !== 'Nobody' && (s.name || '').trim() !== 'Incognito');

  if (savedOrder) {
    try {
      const orderIds = JSON.parse(savedOrder);
      const sessionMap = new Map(orderedSessions.map(s => [s.id, s]));
      const ordered = [];
      orderIds.forEach(id => {
        if (sessionMap.has(id)) {
          ordered.push(sessionMap.get(id));
          sessionMap.delete(id);
        }
      });
      // Append any new sessions not in saved order
      sessionMap.forEach(s => ordered.push(s));
      orderedSessions = ordered;
    } catch (e) {
      console.warn('Failed to restore session order:', e);
    }
  }

  // `B2405`: the list narrowed to the picked tags. A tag no chat carries any
  // more is not picked; the bar offers every tag the person has.
  const _vocab = tagVocabulary(orderedSessions);
  const _known = new Set(_vocab.map(t => t.slug));
  const _picked = (_tagFilter || []).filter(slug => _known.has(slug));
  orderedSessions = filterByTags(orderedSessions, _picked);

  // Clean up any previous session dropdowns and folder submenus from body
  document.querySelectorAll('.session-dropdown, .folder-submenu, .session-tag-submenu').forEach(d => d.remove());

  const _frag = document.createDocumentFragment();
  const _tagBar = tagFilterBar(_vocab, _picked, _setTagFilter);
  if (_tagBar) _frag.appendChild(_tagBar);

  // ── "By tag" (`B2405`): a group per tag, a chat under each of its tags. ──
  if (_sortMode === 'tag') {
    _appendTagGroups(_frag, orderedSessions);
    if (_moreChats) _frag.appendChild(_showOlderChatsRow());
    list.innerHTML = '';
    list.appendChild(_frag);
    _postRenderSessionList(list);
    return;
  }

  // ── Flat sort modes: ignore folders, show one ordered list. ──
  // Folders are only shown when _sortMode === 'group' (or null/empty
  // for manual mode). This keeps the picker simple: a folder-grouped
  // view is one of the sort choices, alongside Last Active / Newest.
  if (_sortMode && _sortMode !== 'group') {
    orderedSessions.sort((a, b) => {
      if (_sortMode === 'newest') return (b.created_at || '').localeCompare(a.created_at || '');
      // "Last active" sorts by the last actual MESSAGE, not updated_at —
      // updated_at is bumped by renames / model swaps / folder moves, which
      // made the order feel random. Fall back to updated_at/created_at for
      // older rows that predate the last_message_at backfill.
      if (_sortMode === 'active') {
        const av = a.last_message_at || a.updated_at || a.created_at || '';
        const bv = b.last_message_at || b.updated_at || b.created_at || '';
        return bv.localeCompare(av);
      }
      return 0;
    });
    // Favorites are a global pinned block above date buckets, not just
    // promoted within the day they belong to.
    const allFlat = [
      ...orderedSessions.filter(s => s.is_important),
      ...orderedSessions.filter(s => !s.is_important),
    ];

    const limit = _showAllSessions ? allFlat.length : SIDEBAR_MAX_VISIBLE;
    const visible = allFlat.slice(0, limit);
    const activeIdx = allFlat.findIndex(s => s.id === currentSessionId);
    if (!_showAllSessions && activeIdx >= limit) visible.push(allFlat[activeIdx]);

    const visibleFavorites = visible.filter(s => s.is_important);
    const visibleRegular = visible.filter(s => !s.is_important);
    _appendFavoriteSessionItems(_frag, visibleFavorites);
    _appendSessionItemsWithDateHeaders(_frag, visibleRegular);

    if (allFlat.length > SIDEBAR_MAX_VISIBLE) {
      const remaining = allFlat.length - SIDEBAR_MAX_VISIBLE;
      const toggleBtn = document.createElement('button');
      toggleBtn.className = 'session-show-more-btn';
      toggleBtn.textContent = _showAllSessions ? 'Show less' : `Show ${remaining} more`;
      toggleBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        _showAllSessions = !_showAllSessions;
        renderSessionList();
      });
      _frag.appendChild(toggleBtn);
    }
    if (_moreChats && (_showAllSessions || allFlat.length <= SIDEBAR_MAX_VISIBLE)) {
      _frag.appendChild(_showOlderChatsRow());
    }

    list.innerHTML = '';
    list.appendChild(_frag);
    _postRenderSessionList(list);
    return;
  }

  // ── Group / manual mode: render folders, then unfiled sessions. ──
  const folderState = loadFolderState();
  const folders = {}; // folderName -> [sessions]
  const unfiled = [];

  orderedSessions.forEach(s => {
    if (s.folder) {
      if (!folders[s.folder]) folders[s.folder] = [];
      folders[s.folder].push(s);
    } else {
      unfiled.push(s);
    }
  });

  // Move starred sessions to top of each group, preserving relative order
  const starPartition = (arr) => {
    const starred = arr.filter(s => s.is_important);
    const rest = arr.filter(s => !s.is_important);
    arr.length = 0;
    arr.push(...starred, ...rest);
  };
  starPartition(unfiled);
  Object.values(folders).forEach(arr => starPartition(arr));

  // Render folders first (above unfiled sessions)
  const savedFolderOrder = loadFolderOrder();
  const allFolderNames = Object.keys(folders);
  const orderedFolderNames = [];
  savedFolderOrder.forEach(name => {
    if (allFolderNames.includes(name)) orderedFolderNames.push(name);
  });
  allFolderNames.forEach(name => {
    if (!orderedFolderNames.includes(name)) orderedFolderNames.push(name);
  });

  orderedFolderNames.forEach(folderName => {
    const folderDiv = document.createElement('div');
    folderDiv.className = 'session-folder';
    folderDiv.dataset.folderName = folderName;

    const header = document.createElement('div');
    header.className = 'session-folder-header';
    header.dataset.folderName = folderName;
    const collapsed = folderState[folderName] === false;
    // `B1576`. The header opens and closes its folder, and holds buttons of
    // its own (delete), so it cannot be a `<button>`: it is focusable and
    // marked, and `a11y.js`'s delegated activation presses it on Enter/Space.
    header.tabIndex = 0;
    header.dataset.a11yActivatable = '1';
    header.setAttribute('aria-expanded', collapsed ? 'false' : 'true');

    // Drag handle for folder reordering
    const dragHandle = document.createElement('span');
    dragHandle.className = 'folder-drag-handle';
    dragHandle.textContent = '\u2630';
    dragHandle.title = 'Drag to reorder folder';
    header.appendChild(dragHandle);

    const toggle = document.createElement('span');
    toggle.className = 'folder-toggle';
    toggle.textContent = collapsed ? '\u25B6' : '\u25BC';
    header.appendChild(toggle);

    const nameSpan = document.createElement('span');
    nameSpan.className = 'folder-name';
    nameSpan.textContent = folderName;
    header.appendChild(nameSpan);

    const countSpan = document.createElement('span');
    countSpan.className = 'folder-count';
    countSpan.textContent = `(${folders[folderName].length})`;
    header.appendChild(countSpan);

    // Delete folder button
    const deleteBtn = document.createElement('button');
    deleteBtn.className = 'folder-delete-btn';
    deleteBtn.textContent = '\u00d7';
    deleteBtn.title = 'Delete folder and its chats';
    deleteBtn.addEventListener('click', async (e) => {
      e.stopPropagation();
      const count = folders[folderName].length;
      if (!await uiModule.styledConfirm(`Delete folder "${folderName}" and the ${count} chat${count === 1 ? '' : 's'} in it?`, { confirmText: 'Delete', danger: true })) return;
      for (const s of folders[folderName]) {
        try {
          await fetch(`${API_BASE}/api/session/${s.id}`, { method: 'DELETE' });
          _deselectCurrentSession(s.id);
        } catch (err) {
          console.error('Failed to delete session:', s.id, err);
        }
      }
      await loadSessions();
    });
    header.appendChild(deleteBtn);

    let _folderTouchMoved = false;
    header.addEventListener('touchstart', () => { _folderTouchMoved = false; }, { passive: true });
    header.addEventListener('touchmove', () => { _folderTouchMoved = true; }, { passive: true });
    header.addEventListener('click', (e) => {
      e.stopPropagation();
      if (e.target.closest('.folder-drag-handle') || e.target.closest('.folder-delete-btn')) return;
      if (_folderTouchMoved) { _folderTouchMoved = false; return; }
      const state = loadFolderState();
      const isCollapsed = state[folderName] === false;
      state[folderName] = isCollapsed ? true : false;
      saveFolderState(state);
      renderSessionList();
    });

    // Allow renaming folder via double-click
    header.addEventListener('dblclick', async (e) => {
      e.stopPropagation();
      if (e.target.closest('.folder-delete-btn')) return;
      const newName = await styledPrompt('Rename folder:', {
        title: 'Rename folder',
        defaultValue: folderName,
        confirmText: 'Rename',
      });
      if (!newName || !newName.trim() || newName.trim() === folderName) return;
      const promises = folders[folderName].map(s => moveToFolder(s.id, newName.trim()));
      Promise.all(promises).then(() => loadSessions());
    });

    folderDiv.appendChild(header);

    if (!collapsed) {
      const content = document.createElement('div');
      content.className = 'session-folder-content';
      const folderSessions = folders[folderName];
      const folderExpanded = _expandedFolders[folderName];
      const folderLimit = folderExpanded ? folderSessions.length : FOLDER_MAX_VISIBLE;
      const visibleFolder = folderSessions.slice(0, folderLimit);

      // Always include active session even if beyond limit
      const activeInFolder = folderSessions.findIndex(s => s.id === currentSessionId);
      if (!folderExpanded && activeInFolder >= folderLimit) {
        visibleFolder.push(folderSessions[activeInFolder]);
      }

      _appendSessionItemsWithDateHeaders(content, visibleFolder);

      if (folderSessions.length > FOLDER_MAX_VISIBLE) {
        const rem = folderSessions.length - FOLDER_MAX_VISIBLE;
        const moreBtn = document.createElement('button');
        moreBtn.className = 'session-show-more-btn';
        moreBtn.textContent = folderExpanded ? 'Show less' : `Show ${rem} more`;
        moreBtn.addEventListener('click', (e) => {
          e.stopPropagation();
          _expandedFolders[folderName] = !folderExpanded;
          renderSessionList();
        });
        content.appendChild(moreBtn);
      }

      folderDiv.appendChild(content);
    }

    _frag.appendChild(folderDiv);
  });

  // Render unfiled sessions below folders (capped unless expanded)
  const hasFolders = orderedFolderNames.length > 0;
  const activeInUnfiled = unfiled.findIndex(s => s.id === currentSessionId);
  const limit = _showAllSessions ? unfiled.length : SIDEBAR_MAX_VISIBLE;
  const visibleUnfiled = unfiled.slice(0, limit);

  // If active session is beyond the limit, include it
  if (!_showAllSessions && activeInUnfiled >= limit) {
    visibleUnfiled.push(unfiled[activeInUnfiled]);
  }

  // Wrap in "Unsorted" folder if real folders exist
  let unfiledTarget = _frag;
  if (hasFolders && unfiled.length > 0) {
    const unsortedDiv = document.createElement('div');
    unsortedDiv.className = 'session-folder unsorted-folder';
    const unsortedHeader = document.createElement('div');
    unsortedHeader.className = 'session-folder-header';
    const unsortedCollapsed = loadFolderState()['__unsorted__'] === false;
    unsortedHeader.tabIndex = 0;                      // `B1576`, as the folder headers above
    unsortedHeader.dataset.a11yActivatable = '1';
    unsortedHeader.setAttribute('aria-expanded', unsortedCollapsed ? 'false' : 'true');

    const dragHandle = document.createElement('span');
    dragHandle.className = 'folder-drag-handle';
    dragHandle.textContent = '\u2630';
    dragHandle.title = 'Drag to reorder folder';
    unsortedHeader.appendChild(dragHandle);

    const toggle = document.createElement('span');
    toggle.className = 'folder-toggle';
    toggle.textContent = unsortedCollapsed ? '\u25B6' : '\u25BC';
    unsortedHeader.appendChild(toggle);
    const nameSpan = document.createElement('span');
    nameSpan.className = 'folder-name';
    nameSpan.textContent = 'Unsorted';
    unsortedHeader.appendChild(nameSpan);
    const countSpan = document.createElement('span');
    countSpan.className = 'folder-count';
    // `B1225`: older unsorted chats are on the server past this page.
    countSpan.textContent = _moreChats ? `(${unfiled.length}+)` : `(${unfiled.length})`;
    unsortedHeader.appendChild(countSpan);

    const deleteBtn = document.createElement('button');
    deleteBtn.className = 'folder-delete-btn';
    deleteBtn.textContent = '\u00d7';
    deleteBtn.title = 'Delete all unsorted chats';
    deleteBtn.addEventListener('click', async (e) => {
      e.stopPropagation();
      await deleteAllUnsorted(unfiled);
    });
    unsortedHeader.appendChild(deleteBtn);

    unsortedHeader.addEventListener('click', (e) => {
      e.stopPropagation();
      const state = loadFolderState();
      state['__unsorted__'] = state['__unsorted__'] === false ? true : false;
      saveFolderState(state);
      renderSessionList();
    });
    unsortedDiv.appendChild(unsortedHeader);
    if (!unsortedCollapsed) {
      const content = document.createElement('div');
      content.className = 'session-folder-content';
      unfiledTarget = content;
      unsortedDiv.appendChild(content);
    }
    _frag.appendChild(unsortedDiv);
    if (unsortedCollapsed) {
      unfiledTarget = null;
    }
  }

  if (unfiledTarget) {
    _appendSessionItemsWithDateHeaders(unfiledTarget, visibleUnfiled);
  }

  // "Show more" / "Show less" toggle
  if (unfiledTarget && unfiled.length > SIDEBAR_MAX_VISIBLE) {
    const remaining = unfiled.length - SIDEBAR_MAX_VISIBLE;
    const toggleBtn = document.createElement('button');
    toggleBtn.className = 'session-show-more-btn';
    toggleBtn.textContent = _showAllSessions ? 'Show less' : `Show ${remaining} more`;
    toggleBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      _showAllSessions = !_showAllSessions;
      renderSessionList();
    });
    unfiledTarget.appendChild(toggleBtn);
  }
  // `P23-07` (PERF-M-5): older chats are on the server, past what was sent.
  if (_moreChats && (_showAllSessions || unfiled.length <= SIDEBAR_MAX_VISIBLE)) {
    (unfiledTarget || _frag).appendChild(_showOlderChatsRow());
  }

  // Flush all built elements into the list in one operation
  list.innerHTML = '';
  list.appendChild(_frag);

  _postRenderSessionList(list);
}

/** `B2405`. Narrow the list to chats carrying every tag in `slugs`. */
function _setTagFilter(slugs) {
  _tagFilter = [...(slugs || [])];
  if (_tagFilter.length) Storage.setJSON(TAG_FILTER_KEY, _tagFilter);
  else Storage.remove(TAG_FILTER_KEY);
  renderSessionList();
}

function _byLastActive(a, b) {
  const av = a.last_message_at || a.updated_at || a.created_at || '';
  const bv = b.last_message_at || b.updated_at || b.created_at || '';
  return bv.localeCompare(av);
}

/**
 * `B2405`. "By tag": one group per tag, by name, each a header that opens
 * and closes it and counts its chats, then its chats (favorites first, then
 * by last activity); a chat with two tags is under both. The chats with no
 * tag come last, under "No tag". Every tagged chat is on the server's first
 * page (`list_page`), so a tag's count is whole.
 */
function _appendTagGroups(frag, items) {
  const { groups, untagged } = groupByTag(items);
  const state = Storage.getJSON(TAG_GROUP_STATE_KEY, {});
  const all = [...groups];
  if (untagged.length) all.push({ slug: '', display: 'No tag', sessions: untagged });
  for (const g of all) {
    const key = g.slug || '\u0000untagged';
    const collapsed = state[key] === false;
    const box = document.createElement('div');
    box.className = 'session-folder session-tag-group';
    box.dataset.tag = g.slug;
    const header = document.createElement('div');
    header.className = 'session-folder-header session-tag-group-header';
    header.tabIndex = 0;
    header.dataset.a11yActivatable = '1';
    header.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
    const toggle = document.createElement('span');
    toggle.className = 'folder-toggle';
    toggle.textContent = collapsed ? '\u25B6' : '\u25BC';
    const name = document.createElement('span');
    name.className = 'folder-name';
    name.textContent = g.display;
    const count = document.createElement('span');
    count.className = 'folder-count';
    count.textContent = `(${g.sessions.length})`;
    header.append(toggle, name, count);
    header.addEventListener('click', (e) => {
      e.stopPropagation();
      const next = Storage.getJSON(TAG_GROUP_STATE_KEY, {});
      if (next[key] === false) delete next[key]; else next[key] = false;
      Storage.setJSON(TAG_GROUP_STATE_KEY, next);
      renderSessionList();
    });
    box.appendChild(header);
    if (!collapsed) {
      const content = document.createElement('div');
      content.className = 'session-folder-content';
      const ordered = [...g.sessions].sort(_byLastActive);
      const chats = [...ordered.filter(x => x.is_important), ...ordered.filter(x => !x.is_important)];
      const expanded = _expandedFolders['tag:' + key];
      const shown = expanded ? chats : chats.slice(0, FOLDER_MAX_VISIBLE);
      const active = chats.find(x => x.id === currentSessionId);
      if (active && !shown.includes(active)) shown.push(active);
      for (const x of shown) content.appendChild(createSessionItem(x));
      if (chats.length > FOLDER_MAX_VISIBLE) {
        const more = document.createElement('button');
        more.type = 'button';
        more.className = 'session-show-more-btn';
        more.textContent = expanded ? 'Show less' : `Show ${chats.length - FOLDER_MAX_VISIBLE} more`;
        more.addEventListener('click', (e) => {
          e.stopPropagation();
          _expandedFolders['tag:' + key] = !expanded;
          renderSessionList();
        });
        content.appendChild(more);
      }
      box.appendChild(content);
    }
    frag.appendChild(box);
  }
}

/** Shared post-render: highlight, keyboard nav, swipe hint, drag sort */
function _postRenderSessionList(list) {
  if (currentSessionId) {
    // `B2405`: "By tag" draws a chat once under each of its tags; each is it.
    const activeEls = document.querySelectorAll(`.list-item[data-session-id="${currentSessionId}"]`);
    activeEls.forEach(el => el.classList.add('active-session'));
    if (activeEls[0] && _sessionListFocused) activeEls[0].focus();
  }
  _syncSessionTabStop(list);

  _initKeyboardNav(list);
  _initSwipeToDelete(list);
  initDragSort();
  _showSwipeHint(list);
}

/**
 * `B1576`. The chat list is a listbox whose rows are `role="option"`, moved
 * between with the arrow keys (`_onSessionListKeydown`) — and every row was
 * `tabindex="-1"`, so Tab never reached the list at all: a keyboard could
 * press the arrows only once a mouse had put the focus on a row. One row is
 * the list's tab stop (roving tabindex): the open chat's, else the first.
 */
function _syncSessionTabStop(list, stop = null) {
  const rows = list ? [...list.querySelectorAll('.list-item[data-session-id]')] : [];
  if (!rows.length) return;
  const target = stop
    || rows.find(r => r.classList.contains('active-session'))
    || rows.find(r => r.getAttribute('tabindex') === '0')
    || rows[0];
  for (const r of rows) r.setAttribute('tabindex', r === target ? '0' : '-1');
}

function _initKeyboardNav(list) {
  if (!list._kbInit) {
    list._kbInit = true;
    list.addEventListener('keydown', _onSessionListKeydown);
    list.addEventListener('focusin', () => { _sessionListFocused = true; });
    list.addEventListener('focusout', (e) => {
      if (!list.contains(e.relatedTarget)) _sessionListFocused = false;
    });
  }
}

function _initSwipeToDelete(list) {
  // handled by existing swipe code — placeholder for consistency
}

function _showSwipeHint(list) {
  if ('ontouchstart' in window && !localStorage.getItem('pan-swipe-hint-shown')) {
    const firstItem = list.querySelector('.session-item');
    if (firstItem) {
      localStorage.setItem('pan-swipe-hint-shown', '1');
      const hint = document.createElement('div');
      hint.className = 'swipe-hint';
      hint.innerHTML = '<span class="swipe-hint-arrow">\u2190</span> swipe to delete';
      firstItem.style.position = 'relative';
      firstItem.appendChild(hint);
      setTimeout(() => { hint.style.opacity = '0'; }, 3000);
      setTimeout(() => { hint.remove(); }, 3500);
    }
  }
}

// ── Force sidebar open on mobile (after dropdown actions) ──
function _forceSidebarOpen() {
  if (window.innerWidth > 768) return;
  // Suppress backdrop close
  if (window._suppressSidebarClose !== undefined) {
    window._suppressSidebarClose = true;
    setTimeout(() => { window._suppressSidebarClose = false; }, 2000);
  }
  // Force sidebar visible
  requestAnimationFrame(() => {
    const sb = document.getElementById('sidebar');
    if (sb && sb.classList.contains('hidden')) {
      sb.classList.remove('hidden');
      if (window.syncRailSide) window.syncRailSide();
    }
  });
}

// While an inline rename is in progress on mobile, several paths can hide the
// sidebar (backdrop tap, soft-keyboard viewport resize, dropdown dismiss). Watch
// the sidebar directly and re-open it if anything hides it — bulletproof against
// whichever path fires. Returns a stopper to call once the rename is committed.
function _guardSidebarDuringRename() {
  if (window.innerWidth > 768 || !window.MutationObserver) return () => {};
  const sb = document.getElementById('sidebar');
  if (!sb) return () => {};
  const obs = new MutationObserver(() => {
    if (sb.classList.contains('hidden')) {
      sb.classList.remove('hidden');
      const bd = document.getElementById('sidebar-backdrop');
      if (bd) bd.classList.add('visible');
    }
  });
  obs.observe(sb, { attributes: true, attributeFilter: ['class'] });
  // Keep guarding briefly after the caller stops, to catch the keyboard-dismiss
  // resize that fires just after blur/commit.
  return () => setTimeout(() => obs.disconnect(), 400);
}

// ── Bulk select mode ──
let _selectMode = false;
let _selectedIds = new Set();

function _enterSelectMode() {
  _selectMode = true;
  _selectedIds.clear();
  const bulkBar = document.getElementById('session-bulk-bar');
  if (bulkBar) bulkBar.classList.remove('hidden');
  // Add select dots to all session items
  document.querySelectorAll('.list-item[data-session-id]').forEach(item => {
    if (item.querySelector('.session-select-cb')) return;
    // `B1576`. A `<button>` that says whether it is pressed: as a `<span>` the
    // select-mode dot was a mouse's alone, and select mode is how several
    // chats are archived or deleted at once.
    const dot = document.createElement('button');
    dot.type = 'button';
    dot.className = 'session-select-cb';
    dot.innerHTML = '○';
    dot.setAttribute('aria-pressed', 'false');
    dot.setAttribute('aria-label', 'Select ' + ((item.querySelector('.grow') || {}).textContent || 'this chat'));
    dot.style.cssText = 'cursor:pointer;font-size:16px;flex-shrink:0;opacity:0.4;transition:opacity 0.1s;user-select:none;background:none;border:0;padding:0;color:inherit;font-family:inherit;line-height:inherit;';
    dot._checked = false;
    dot.addEventListener('click', (e) => {
      e.stopPropagation();
      dot._checked = !dot._checked;
      dot.setAttribute('aria-pressed', dot._checked ? 'true' : 'false');
      dot.innerHTML = dot._checked ? '●' : '○';
      dot.style.opacity = dot._checked ? '1' : '0.4';
      dot.style.color = dot._checked ? 'var(--accent, var(--red))' : '';
      const sid = item.dataset.sessionId;
      if (dot._checked) _selectedIds.add(sid);
      else _selectedIds.delete(sid);
      _updateBulkCount();
    });
    item.insertBefore(dot, item.firstChild);
  });
  _updateBulkCount();
}

function _exitSelectMode() {
  _selectMode = false;
  _selectedIds.clear();
  const bulkBar = document.getElementById('session-bulk-bar');
  if (bulkBar) bulkBar.classList.add('hidden');
  const selectAll = document.getElementById('session-select-all');
  if (selectAll) selectAll.checked = false;
  // Remove checkboxes
  document.querySelectorAll('.session-select-cb').forEach(cb => cb.remove());
}

function _updateBulkCount() {
  const count = _selectedIds.size;
  const archiveBtn = document.getElementById('session-bulk-archive');
  const deleteBtn = document.getElementById('session-bulk-delete');
  if (archiveBtn) { archiveBtn.disabled = count === 0; archiveBtn.style.opacity = count === 0 ? '0.2' : ''; }
  if (deleteBtn) { deleteBtn.disabled = count === 0; deleteBtn.style.opacity = count === 0 ? '0.2' : ''; }
}

function _initBulkSelect() {
  // Bulk select is entered from the sort/funnel dropdown (#session-select-from-dropdown)
  // below — the old #session-select-btn header toggle is no longer in the markup.
  const cancelBtn = document.getElementById('session-bulk-cancel');
  if (cancelBtn) cancelBtn.addEventListener('click', () => _exitSelectMode());

  // Select from funnel dropdown
  const selectFromDropdown = document.getElementById('session-select-from-dropdown');
  if (selectFromDropdown) {
    selectFromDropdown.addEventListener('click', () => {
      const dd = document.getElementById('session-sort-dropdown');
      if (dd) dd.style.display = 'none';
      _enterSelectMode();
    });
  }

  // Escape exits select mode
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && _selectMode) {
      _exitSelectMode();
    }
  });

  const selectAll = document.getElementById('session-select-all');
  const selectAllDot = document.getElementById('session-select-all-dot');
  const selectAllLabel = document.getElementById('session-select-all-label');
  if (selectAll && selectAllDot) {
    const _toggleAll = () => {
      selectAll.checked = !selectAll.checked;
      selectAllDot.innerHTML = selectAll.checked ? '●' : '○';
      selectAllDot.style.opacity = selectAll.checked ? '1' : '0.4';
      selectAllDot.style.color = selectAll.checked ? 'var(--accent, var(--red))' : '';
      document.querySelectorAll('.session-select-cb').forEach(dot => {
        dot._checked = selectAll.checked;
        dot.setAttribute('aria-pressed', selectAll.checked ? 'true' : 'false');
        dot.innerHTML = selectAll.checked ? '●' : '○';
        dot.style.opacity = selectAll.checked ? '1' : '0.4';
        dot.style.color = selectAll.checked ? 'var(--accent, var(--red))' : '';
        const sid = dot.closest('[data-session-id]')?.dataset.sessionId;
        if (sid) {
          if (selectAll.checked) _selectedIds.add(sid);
          else _selectedIds.delete(sid);
        }
      });
      _updateBulkCount();
    };
    selectAllDot.addEventListener('click', _toggleAll);
    if (selectAllLabel) selectAllLabel.addEventListener('click', _toggleAll);
  }

  const archiveBtn = document.getElementById('session-bulk-archive');
  if (archiveBtn) {
    archiveBtn.addEventListener('click', async () => {
      if (_selectedIds.size === 0) return;
      const count = _selectedIds.size;
      if (!await uiModule.styledConfirm(`Archive ${count} chat${count === 1 ? '' : 's'}?`, { confirmText: 'Archive' })) return;
      for (const sid of _selectedIds) {
        try {
          await fetch(`${API_BASE}/api/session/${sid}/archive`, { method: 'POST', headers: { 'Content-Type': 'application/json' } });
        } catch (_) {}
      }
      _exitSelectMode();
      if (window._suppressSidebarClose !== undefined) { window._suppressSidebarClose = true; setTimeout(() => { window._suppressSidebarClose = false; }, 1500); }
      await loadSessions();
      uiModule.showToast(`${count} chat${count === 1 ? '' : 's'} archived`);
    });
  }

  const deleteBtn = document.getElementById('session-bulk-delete');
  if (deleteBtn) {
    deleteBtn.addEventListener('click', async () => {
      if (_selectedIds.size === 0) return;
      const count = _selectedIds.size;
      if (!await uiModule.styledConfirm(`Delete ${count} chat${count === 1 ? '' : 's'}? This cannot be undone.`, { confirmText: 'Delete', danger: true })) return;
      const deletedIds = [];
      for (const sid of _selectedIds) {
        try {
          const res = await fetch(`${API_BASE}/api/session/${sid}`, { method: 'DELETE' });
          if (res.ok) deletedIds.push(sid);
        } catch (_) {}
      }
      await _animateSessionRowsRemoving(deletedIds, '#session-list .list-item[data-session-id]');
      _exitSelectMode();
      if (window._suppressSidebarClose !== undefined) { window._suppressSidebarClose = true; setTimeout(() => { window._suppressSidebarClose = false; }, 1500); }
      await loadSessions();
      uiModule.showToast(`${deletedIds.length} chat${deletedIds.length === 1 ? '' : 's'} deleted`);
    });
  }
}

function _animateSessionRowsRemoving(ids, selector) {
  const idSet = new Set((ids || []).map(id => String(id)));
  if (!idSet.size) return Promise.resolve();
  const rows = Array.from(document.querySelectorAll(selector || '.list-item[data-session-id]'))
    .filter(row => idSet.has(String(row.dataset.sessionId || row.dataset.sid)));
  if (!rows.length) return Promise.resolve();
  for (const row of rows) {
    row.style.maxHeight = `${Math.max(row.getBoundingClientRect().height, row.scrollHeight)}px`;
    row.classList.add('memory-tidy-removing');
  }
  return new Promise(resolve => setTimeout(resolve, 520));
}

export async function loadSessions() {
  try {
    // Delete incognito sessions left over from a previous page load
    await _cleanupIncognitoSessions();

    // Use prefetched data from login page if available (first load only)
    const prefetched = _sessionsWanted ? null : sessionStorage.getItem('pan-prefetch-sessions');
    let fetched;
    if (prefetched) {
      sessionStorage.removeItem('pan-prefetch-sessions');
      fetched = JSON.parse(prefetched);
      _moreChats = sessionStorage.getItem('pan-prefetch-sessions-more') === '1';
      sessionStorage.removeItem('pan-prefetch-sessions-more');
    } else {
      const params = new URLSearchParams();
      if (currentSessionId && _isIncognitoSession(currentSessionId)) {
        params.set('active_incognito_id', currentSessionId);
      }
      if (_sessionsWanted) params.set('limit', String(_sessionsWanted));
      const query = params.toString();
      const url = `${API_BASE}/api/sessions${query ? `?${query}` : ''}`;
      // `B1245` (fx2-doors): a request that never reached the server is
      // marked, so the catch below leaves it to the chat area's one line.
      const res = await Promise.resolve(_earlyFetch(url) || fetch(url))
        .catch((e) => { if (e && typeof e === 'object') e.unreached = true; throw e; });
      if (!res.ok) {
        let detail = '';
        try {
          const payload = await res.json();
          detail = payload?.detail || payload?.error || '';
        } catch (_) {}
        const error = new Error(detail || `Chat request failed (HTTP ${res.status})`);
        error.status = res.status;
        throw error;
      }
      fetched = await res.json();
      _moreChats = !!(res.headers && typeof res.headers.get === 'function' && res.headers.get('X-More-Chats') === '1');
    }
    if (!Array.isArray(fetched)) {
      throw new Error('The chat list came back unreadable');
    }
    const protectedChats = new Set(sessions.filter(labelInfo).map(s => s.id));
    sessions = _normalizeSessionsList(fetched);
    for (const s of sessions) {
      if (labelInfo(s) && !protectedChats.has(s.id)) notifyChatRestriction(s.id);
    }
    renderSessionList();

    _chatsListKnown = true;
    _syncChatsSection();

    const activeSessions = sessions.filter(s => !s.archived);
    // "Transient" sessions = the singleton Assistant chat + any task-output
    // session. Treat them as not-restorable so coming back to the app lands
    // on the user's last actual conversation, not whichever check-in task
    // most recently appended a message.
    const _isTransient = (s) => !!s && (s.folder === 'Assistant' || s.folder === 'Tasks');
    const _realSessions = activeSessions.filter(s => !_isTransient(s));
    let hashId = window.location.hash.replace('#', '');
    // `code-ide` P12: on a full page (`#/code…`, `#/boards…`, `#/network…`) the
    // last chat is restored behind it, as on a reload of any other window.
    const _onAPage = backStack.isPageHash('#' + hashId);
    if (/^(document|note|image|email|event|task|skill|research)-/.test(hashId) || /^open=notes&note=/.test(hashId) || _onAPage
        || hashId === '/workstation'   // the VM's window, over the chat as it is
        || /^\/(documents|research|workflows)\//.test(hashId)) {   // `B2557`: an inbox link to something shared
      hashId = '';
    }
    const _isFirstLoad = !sessionStorage.getItem('pan-session-active');
    const _freshRootLoad = !_rootFreshChatApplied && !hashId && !_onAPage && !currentSessionId && !_pendingChat;
    if (_freshRootLoad) {
      _rootFreshChatApplied = true;
      Storage.remove('lastSessionId');
    }
    let savedId = _freshRootLoad ? null : Storage.get('lastSessionId');
    // If the persisted lastSessionId points to a transient session (legacy
    // state from before the persistence-guard was added), drop it.
    if (savedId) {
      const _saved = activeSessions.find(s => s.id === savedId);
      if (_saved && _isTransient(_saved)) {
        Storage.remove('lastSessionId');
        savedId = null;
      }
    }
    const hasPendingChat = !!_pendingChat;
    let targetId = null;
    if (hasPendingChat) {
      // A model was picked and the UI is showing a fresh New Chat, but the
      // session is not created until the first message. Background stream
      // completions call loadSessions() later; without this guard that reload
      // sees no current session and auto-selects the previous chat.
      targetId = null;
    } else if (hashId && activeSessions.some(s => s.id === hashId)) {
      targetId = hashId;
    } else if (currentSessionId && activeSessions.some(s => s.id === currentSessionId)) {
      targetId = currentSessionId;
    } else if (currentSessionId) {
      // Session was just created but may not be in the list yet — keep it
      targetId = currentSessionId;
    } else if (!_freshRootLoad && savedId && activeSessions.some(s => s.id === savedId)) {
      targetId = savedId;
    } else if (!_freshRootLoad && !_skipAutoSelect && _realSessions.length > 0) {
      // Most-recent NON-transient session — skip Assistant / Tasks so the
      // auto-firing assistant doesn't become the apparent default chat.
      targetId = _realSessions[0].id;
    } else if (!_freshRootLoad && !_skipAutoSelect && activeSessions.length > 0) {
      // Only transient sessions exist (brand-new account) — fall through to
      // the original behaviour so we don't leave the user with nothing.
      targetId = activeSessions[0].id;
    }
    _skipAutoSelect = false;

    // Fresh login: prefer a default-model session so a brand-new user lands
    // ready to chat. CRITICAL: only do this when there's NO session to return
    // to (no hash / lastSessionId / existing chat resolved into targetId).
    // Otherwise a fresh page load — which a server restart triggers — would
    // spin up a new empty default-model chat and shadow the user's last
    // conversation, making it look like the chat "lost its context" (and the
    // picker would still show the old model's name from cached state). See
    // the targetId resolution above (hash → currentSession → lastSessionId →
    // most-recent).
    if (_isFirstLoad) sessionStorage.setItem('pan-session-active', '1');
    if ((_isFirstLoad || _freshRootLoad) && !targetId) {
      // Land on a visually fresh chat without creating hidden pending session
      // state. The send path can create the default-backed session when the
      // user actually submits. Pre-creating here races with opening an existing
      // chat and was causing sends to jump into brand-new chats.
      if (window.innerWidth < 768) {
        const sb = document.getElementById('sidebar');
        if (sb) sb.classList.add('hidden');
      }
    }

    const suppressSessionLoading = _suppressNextSessionLoading;
    _suppressNextSessionLoading = false;

    if (targetId && targetId !== currentSessionId) {
      const showLoading = !suppressSessionLoading && !(_isFirstLoad && !hashId);
      // `B1240`: the list's own pick (the hash, the last chat, the newest)
      // is not the person's — it rewrites the entry, never adds one.
      if (!_sessionNavToken && !currentSessionId) _initialRestore = true;
      await selectSession(targetId, { keepSidebar: true, showLoading, replace: true });
    } else if (targetId && targetId === currentSessionId) {
      // Same session — just refresh the header name in case it was auto-generated
      const s = sessions.find(x => x.id === targetId);
      const metaEl = document.getElementById('current-meta');
      if (metaEl && s) paintChatName(metaEl, s.name);
    }

    // `P23-04` (PERF-U-2). The page hid the welcome screen before first paint
    // because the address named a chat (`index.html`, the welcome block); a
    // chat that turned out not to be there gets the welcome screen back.
    if (window.__pantheonDeepLinkHidWelcome && targetId !== hashId) {
      window.__pantheonDeepLinkHidWelcome = false;
      if (!targetId && chatRenderer.showWelcomeScreen) chatRenderer.showWelcomeScreen();
    }

    // No session selected — still enable input so slash commands (e.g. /setup) work
    if (!targetId && !hasPendingChat) {
      const msgInput = document.getElementById('message');
      if (msgInput) {
        msgInput.disabled = false;
        if (window.innerWidth > 768) msgInput.focus();
      }
      if (window.chatModule && window.chatModule.showWelcomeScreen) {
        window.chatModule.showWelcomeScreen();
      }
      updateModelPicker();
      // Only auto-create if there are truly zero sessions (not just unselected)
      if (activeSessions.length === 0 && !_autoCreateInProgress) {
        _autoCreateInProgress = true;
        try {
          const dc = await _getPreferredDefaultChat();
          if (dc && dc.endpoint_url && dc.model) {
              await createDirectChat(dc.endpoint_url, dc.model, dc.endpoint_id, { source: 'default' });
          }
        } catch (_) { /* no default model — that's fine, user can /setup */ }
        _autoCreateInProgress = false;
      }
    }
    return true;
  } catch (error) {
    // `B1245` (fx2-doors). Offline (or with Pantheon not answering) this
    // toasted "Could not load chats: Failed to fetch" — hidden on `a936b5c`
    // only because the presets' toast replaced it a moment later. The chat
    // area says it once (`presets.js` `sayUnreachable`); this stays quiet.
    if (error && error.unreached) {
      console.warn('Chats not loaded: Pantheon could not be reached.');
      return false;
    }
    console.error('Error in loadSessions:', error);
    // app.js's global fetch wrapper owns expired-auth navigation. Avoid
    // flashing a redundant session error while that 401 redirect is pending.
    if (error?.status !== 401) {
      uiModule.showError('Could not load chats: ' + error.message);
    }
    return false;
  }
}

/**
 * `P23-01` (CHAT-U-1), `B1240`, `B1242`. Is this chat switch a new history
 * entry? A person's switch is: from one chat to another (the URL named the
 * chat on screen), or from the welcome screen (no chat on screen, none in the
 * URL) — measured on `a936b5c` at 1440×900, the first chat opened from the
 * welcome screen replaced the welcome's entry, so Back from it left the app.
 * A switch Back itself made (`fromHistory`) and one Pantheon makes for itself
 * (`replace`: the boot's restore, a helper chat for a mail draft and the way
 * back from it) rewrite the entry they are on.
 */
export function chatSwitchIsAnEntry(prevSessionId, id, { fromHistory = false, replace = false,
  hash = window.location.hash } = {}) {
  if (!id || fromHistory || replace) return false;
  if (backStack.isPageHash(hash)) return true;   // `B3000`: picked from a page, so Back is the page
  if (prevSessionId) return prevSessionId !== id && hash === '#' + prevSessionId;
  return !hash;
}

/** `P23-01` (CHAT-U-1, CHAT-M-7). The chat into the URL. This was always
 *  `replaceState`, so three chats visited left `history.length` at 2 and Back
 *  left the app; a person's switch is a new entry now (`chatSwitchIsAnEntry`),
 *  written by the back stack (`backStack.chatSwitched`). */
function _writeChatUrl(id, prevSessionId, { fromHistory = false, replace = false } = {}) {
  if (window.location.hash === '#' + id || backStack.besideCode()) return;
  // `code-ide` P12: a chat Pantheon restores behind a page leaves the page's
  // address alone; a chat the person picks is a new entry, and the page steps
  // aside for it (`pantheon:address`, `backStack.js`).
  if (backStack.isPageHash(window.location.hash) && (replace || fromHistory || !byHand())) return;
  backStack.chatSwitched(id, { push: chatSwitchIsAnEntry(prevSessionId, id, { fromHistory, replace }) });
}

export async function selectSession(id, { keepSidebar = false, showLoading = true, immediateLoading = false,
  fromHistory = false, replace = false, pinnedAssistant = false } = {}) {
  // Exit compare mode cleanly if active. `P23-01`: Compare is taken down in
  // place now (no reload), and lands on the chat that was picked.
  if (window.compareModule && window.compareModule.isActive()) {
    window.compareModule.deactivate(true, { returnTo: id });
    return;
  }
  try {
    const navToken = ++_sessionNavToken;
    const pickAtStart = window.__pantheonLastPickedRoute;
    const prevSessionId = currentSessionId;
    // Selecting a real persisted chat cancels any deferred "New Chat" model
    // pick. Otherwise the next send can materialize that pending chat instead
    // of posting into the session the user just opened.
    if (_pendingChat) {
      _pendingChat = null;
      _pendingMaterializePromise = null;
    }
    _clearHistoryPager();
    // Clear any leftover document text selection so it doesn't bleed into the new chat
    if (prevSessionId !== id && window.documentModule?.clearSelection) {
      try { window.documentModule.clearSelection(); } catch {}
    }
    currentSessionId = id;
    _syncAttachmentsToSession();
    // `B1703`: this chat's approval mode, as `setCurrentSessionId` reads it.
    try { approvalModeModule.load(id); } catch (_) {}
    try { window.__pantheonLastSelectedSessionId = id; } catch (_) {}
    // Identify Assistant / task-output sessions so we don't "trap" the user
    // there on return. Skipped from both `lastSessionId` persistence and the
    // URL hash — the user complained that coming back to Pantheon kept
    // landing them on the auto-firing task-log chat instead of their last
    // real conversation.
    const _meta = sessions.find(s => s.id === id);
    const _isTransientChat = pinnedAssistant || (!!_meta && (_meta.folder === 'Assistant' || _meta.folder === 'Tasks'));
    if (!_isTransientChat) {
      Storage.set('lastSessionId', id);
      // Update URL hash without triggering hashchange handler.
      //
      _writeChatUrl(id, prevSessionId, { fromHistory, replace });
    } else if (backStack.isPageHash(window.location.hash) && !backStack.besideCode() && !fromHistory && !replace && byHand()) {
      backStack.leavePage();   // `B3000`: it has no address of its own, and a page is not over it
    }
    // Restore character preset for persistent chats
    try {
      const presetsModule = window.presetsModule || (await import('./presets.js')).default;
      if (presetsModule && presetsModule.onSessionSwitch) presetsModule.onSessionSwitch(id);
    } catch (e) {}
    const meta = sessions.find(s => s.id === id);
    // `P23-04` (CHAT-M-19, CHAT-U-3). A chat opens in the mode it last ran in:
    // an agent chat opened with Chat selected, because the toggle was one
    // global preference. Only on a switch, so re-reading the open chat (after
    // a reply) never undoes a toggle the person just made.
    if (prevSessionId !== id && meta && (meta.mode === 'agent' || meta.mode === 'chat')
        && typeof window.__pantheonSetChatMode === 'function') {
      try { window.__pantheonSetChatMode(meta.mode); } catch (_) {}
    }

    // Detach any in-flight stream to background instead of aborting
    try {
      if (window.chatModule) {
        if (window.chatModule.detachCurrentStream) {
          window.chatModule.detachCurrentStream(prevSessionId);
        } else if (window.chatModule.abortCurrentRequest) {
          window.chatModule.abortCurrentRequest();
        }
      }
    } catch (e) {
      console.warn('detachCurrentStream error:', e);
      if (window.chatModule && window.chatModule.abortCurrentRequest) {
        window.chatModule.abortCurrentRequest();
      }
    }
    // Reset send button to idle state
    if (window._updateSendBtnIcon) window._updateSendBtnIcon();
    const sendBtn = document.querySelector('.send-btn');
    if (sendBtn && sendBtn.dataset.mode === 'streaming') {
      sendBtn.dataset.mode = '';
      sendBtn.innerHTML = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M12 19V5M5 12l7-7 7 7"/></svg>';
      sendBtn.title = 'Send message';
    }
    // Deactivate compare mode on session switch
    if (window.compareModule) {
      if (window.compareModule.isActive()) window.compareModule.deactivate(true);
      else if (window.compareModule.hasVisibleResults()) window.compareModule.cleanupResults();
    }
    const msgInput = document.getElementById('message');
    if (msgInput) {
      msgInput.disabled = false;
      _clearComposerUnlessStartupTyped(msgInput);
      msgInput.style.height = '';
      msgInput.style.overflow = '';
      autoResize(msgInput);
    }
    const sendBtn2 = document.querySelector('.send-btn');
    if (sendBtn2) {
      sendBtn2.style.color = '';
      if (window._updateSendBtnIcon) window._updateSendBtnIcon();
    }

    // On mobile manual chat switches, move the drawer away before showing the
    // loader so the status sits over the chat pane instead of being hidden by
    // the sidebar. Startup auto-restore passes keepSidebar + showLoading=false.
    if (showLoading && !keepSidebar && window.innerWidth <= 768) {
      const sidebar = document.getElementById('sidebar');
      const backdrop = document.getElementById('sidebar-backdrop');
      if (sidebar) sidebar.classList.add('hidden');
      if (backdrop) backdrop.classList.remove('visible');
    }

    // Highlight active session in sidebar
    document.querySelectorAll('.list-item.active-session').forEach(el => el.classList.remove('active-session'));
    document.querySelectorAll(`.list-item[data-session-id="${id}"]`)   // `B2405`: once per tag in "By tag"
      .forEach(el => el.classList.add('active-session'));

    const currentMetaEl = uiModule.el('current-meta');
    if (currentMetaEl) {
      paintChatName(currentMetaEl, meta ? meta.name : 'Pantheon Chat');
    }
    // Update model picker visibility
    updateModelPicker();
    if (window.refreshChatContextHeader) window.refreshChatContextHeader('select-session');

    // Refresh session cost badge for the newly selected session
    if (chatRenderer.updateSessionCostUI) chatRenderer.updateSessionCostUI();

    const chatHistory = uiModule.el('chat-history');
    // Prefetch history before fading so we can swap instantly. `isOC`
    // is the OpenClaw special-session sentinel — used by the wouldWipe
    // guard below and the welcome-screen branch further down. (Its
    // declaration had been removed while leaving the references in
    // place, producing a ReferenceError every selectSession.)
    const isOC = meta && (meta.is_openclaw || id === 'openclaw');
    let msgHistory = [], modelName = null, pageInfo = null;
    let paintedLoading = false;
    let loadingTimer = null;
    let loadingPaintReady = Promise.resolve();
    if (!isOC) {
      if (showLoading && chatHistory && prevSessionId !== id) {
        const loadingDelayMs = immediateLoading ? 0 : (window.innerWidth <= 768 ? 900 : 500);
        loadingTimer = setTimeout(() => {
          if (navToken !== _sessionNavToken || currentSessionId !== id) return;
          _paintSessionLoading(chatHistory, 'Loading chat');
          paintedLoading = true;
          loadingPaintReady = _nextPaint();
        }, loadingDelayMs);
      }
      const historyUrl = _historyUrl(id, { limit: _historyPageLimit() });
      const res = await (_earlyFetch(historyUrl) || fetch(historyUrl));
      const data = await res.json();
      if (loadingTimer) {
        clearTimeout(loadingTimer);
        loadingTimer = null;
      }
      if (paintedLoading) {
        await loadingPaintReady;
      }
      if (navToken !== _sessionNavToken || currentSessionId !== id) return;
      msgHistory = data.history || [];
      modelName = data.model || null;
      pageInfo = {
        offset: data.offset,
        limit: data.limit,
        total: data.total,
        has_more_before: !!data.has_more_before,
      };
      // The model returned by /api/history is the authoritative one the
      // backend will use for this session. Write it back into the cached
      // session meta and refresh the picker so the displayed model can
      // never diverge from what's actually sent (the "picker says Minimax
      // but it used the default" bug after a restart / stale cache).
      const pickedHere = window.__pantheonLastPickedRoute?.session_id === id
        && (window.__pantheonLastPickedRoute !== pickAtStart || window.__pantheonModelSwitchPromise);
      const pinnedHistory = pinnedAssistant && res.ok && Array.isArray(data.history);
      if ((modelName || pinnedHistory) && !(pinnedAssistant && pickedHere)) {
        const sMeta = sessions.find(s => s.id === id);
        if (!sMeta && pinnedHistory) {
          // A just-created, empty Assistant chat can be absent from the
          // sidebar. Even an unassigned chat needs a row for the picker
          // to update when the person chooses its first model.
          sessions.push({ id, folder: 'Assistant', name: data.name, model: modelName || '', endpoint_url: data.endpoint_url });
          updateModelPicker();
        } else if (sMeta && modelName && sMeta.model !== modelName) {
          sMeta.model = modelName;
          updateModelPicker();
        }
      }
    }

    // Guard: if the fetched history is empty but the DOM already has message
    // bubbles for the same session (incognito doesn't persist, so /api/history
    // returns []), preserve the DOM instead of wiping it. This fixes the
    // "reply flashes for 0.1s then empty" bug when selectSession is called
    // after a streaming completion in an incognito chat.
    const isSameSession = (prevSessionId === id);
    const hasExistingBubbles = chatHistory && chatHistory.querySelectorAll('.msg').length > 0;
    const wouldWipe = !isOC && !msgHistory.length && isSameSession && hasExistingBubbles;
    if (wouldWipe) {
      // Skip the fade/reload; we're already showing the right content.
      if (chatHistory) chatHistory.classList.remove('no-animate');
      return;
    }

    if (paintedLoading && chatHistory) {
      _updateSessionLoading(chatHistory, msgHistory.length ? 'Rendering chat' : 'Opening chat');
      await _nextPaint();
      if (navToken !== _sessionNavToken || currentSessionId !== id) return;
      chatHistory.innerHTML = '';
    }

    // Fade out old content, swap, fade in. When we already painted a loading
    // state, keep it visible until render starts instead of fading to a blank
    // pane during slow history fetches.
    if (chatHistory && !paintedLoading) {
      chatHistory.style.transition = 'opacity 0.12s ease-out';
      chatHistory.style.opacity = '0';
      await new Promise(r => setTimeout(r, 120));
      if (navToken !== _sessionNavToken || currentSessionId !== id) return;
      chatHistory.innerHTML = '';
    }

    // Suppress per-message entrance animations during bulk history render
    if (chatHistory) chatHistory.classList.add('no-animate');

    // Populate new content while invisible
    if (isOC) {
      if (window.chatModule && window.chatModule.showWelcomeScreen) window.chatModule.showWelcomeScreen();
      window.chatModule.addMessage('assistant',
        `<p>\uD83E\uDD9E <strong>OpenClaw Agent Connected</strong></p>
         <p>Messages will be routed through your OpenClaw agent. The agent has access to tools, memory, and skills configured in your OpenClaw workspace.</p>`,
        'OpenClaw');
    } else if (msgHistory.length) {
      for (const msg of msgHistory) {
        try {
          _renderHistoryMessage(msg, modelName);
        } catch (e) {
          console.warn('Failed to render history message:', e, msg);
        }
      }
    } else {
      if (window.chatModule && window.chatModule.showWelcomeScreen) window.chatModule.showWelcomeScreen();
      // Don't highlight ordinary empty sessions — feels like nothing is
      // selected. Keep document/email-scoped sessions highlighted though: a
      // new email/reply chat starts empty but immediately owns an email doc.
      const isDocScopedEmptySession = !!(meta && (meta.has_documents || /^Email:|^New Email$/i.test(meta.name || '')));
      if (!isDocScopedEmptySession) {
        document.querySelectorAll('.list-item.active-session').forEach(el => el.classList.remove('active-session'));
      }
    }
    uiModule.scrollHistoryInstant();
    if (!isOC && msgHistory.length) {
      _installHistoryPager(id, pageInfo, modelName);
    }

    // Fade in and re-enable message animations
    if (chatHistory) {
      chatHistory.style.transition = 'opacity 0.15s ease-in';
      chatHistory.style.opacity = '1';
      chatHistory.classList.remove('no-animate');
    }
    if (window.hljs) {
      document.querySelectorAll('pre code:not(.hljs)').forEach(block => {
        window.hljs.highlightElement(block);
      });
    }
    // Hide research button on session switch — it's only for the session that started it
    var _rBtn = document.getElementById('research-toggle-btn');
    var _rChk = document.getElementById('research-toggle');
    if (_rBtn) _rBtn.style.display = 'none';
    if (_rChk) _rChk.checked = false;

    // Check for pending/completed research that survived a page refresh
    if (window.chatModule && window.chatModule.checkPendingResearch) {
      window.chatModule.checkPendingResearch(id);
    }
    // Restore group chat state if this is a group session
    if (window.groupModule && window.groupModule.restoreState && window.groupModule.restoreState(id)) {
      if (window._syncGroupIndicator) window._syncGroupIndicator(true);
      // Hide model picker for group sessions
      const _mpw = document.getElementById('model-picker-wrap');
      if (_mpw) _mpw.style.display = 'none';
    } else if (window.groupModule && window.groupModule.isActive()) {
      // Switching away from group session — deactivate
      window.groupModule.stopGroup();
      if (window._syncGroupIndicator) window._syncGroupIndicator(false);
    }

    // Stop pulsing notification — user is now viewing this session
    clearStreamComplete(id);

    // Re-attach any background stream
    try {
      if (window.chatModule && window.chatModule.checkBackgroundStream) {
        window.chatModule.checkBackgroundStream(id);
      }
    } catch (e) {
      console.warn('checkBackgroundStream error:', e);
    }
    // Check server for active stream (survives page refresh)
    _checkServerStream(id);
    // Document panel: keep open if next session also wants it, otherwise close
    if (window.documentModule) {
      const docBtn = document.getElementById('overflow-doc-btn');
      const meta = sessions.find(s => s.id === id);
      const shouldOpen = localStorage.getItem('pantheon-doc-open-' + id) === '1';
      const hasDocs = !!(meta && meta.has_documents);
      if (docBtn) {
        docBtn.classList.remove('active');
        docBtn.classList.toggle('has-docs', hasDocs);
      }
      const docInd = document.getElementById('doc-indicator-btn');
      if (docInd) docInd.classList.toggle('visible', hasDocs);
      if (hasDocs) {
        // Wait for session UI to settle, then slide in documents
        setTimeout(() => window.documentModule.loadSessionDocs(id, { restoreMode: true }), 300);
      } else if (!shouldOpen) {
        window.documentModule.closePanel();
      }
    }

  } catch (error) {
    console.error('Error in selectSession:', error);
    const chatHistory = uiModule.el('chat-history');
    if (chatHistory?.querySelector('.session-loading-state')) {
      chatHistory.innerHTML = '';
      chatHistory.style.opacity = '1';
      chatHistory.classList.remove('no-animate');
      const msg = document.createElement('div');
      msg.className = 'msg msg-ai';
      msg.innerHTML = `<div class="body">Failed to load this chat. ${uiModule.esc ? uiModule.esc(error.message || '') : ''}</div>`;
      chatHistory.appendChild(msg);
    }
    uiModule.showError('Could not load the chat: ' + error.message);
  } finally {
    // Memory warmup must not block chat switching. `PERF-M-7`/`PERF-M-3`
    // (P23-02): the Brain re-reads its list only when it is open — a closed
    // one is marked stale and asks when it next opens. Every switch used to
    // re-read and redraw it 2.5 s later, open or not (1 + 7 requests a switch,
    // measured on `32df791`), which is what fed the per-memory listener leak.
    const _mem = window.memoryModule;
    if (_mem && _mem.markMemoriesStale) _mem.markMemoriesStale();
    const _brain = document.getElementById('memory-modal');
    if (_mem && _mem.loadMemories && _brain && !_brain.classList.contains('hidden')) {
      setTimeout(() => {
        const busy = !!window.__pantheonChatBusy
          || Date.now() < (window.__pantheonChatBusyUntil || 0)
          || !!document.querySelector('.send-btn[data-mode="streaming"], .send-btn.send-pending');
        if (!busy) window.memoryModule.loadMemories().catch(() => {});
      }, 2500);
    }
    // Auto-focus message input (unless session list has keyboard focus).
    // Skip on mobile — focusing the textarea pops up the on-screen keyboard,
    // which is intrusive when the user is just navigating between chats
    // (e.g. picking a chat from the Library). They can tap the input to
    // bring up the keyboard when they actually want to type.
    if (!_sessionListFocused && window.innerWidth > 768) {
      const msgInput = document.getElementById('message');
      if (msgInput) msgInput.focus();
    }
  }

  // `H02`. One event when the open session changes, so a module that needs to
  // react does not have to poll for it.
  //
  // `assistant.js` was polling `window.sessionModule?.getActiveSession?.()`
  // every second for two minutes on every page load — a method that does not
  // exist anywhere in this repository — with `document.body.dataset.activeSessionId`
  // as its fallback, which nothing sets. So the gear it was waiting to build
  // was never built, and the cost of never building it was 120 wasted ticks per
  // load. An event is the fix for both halves.
  try {
    document.dispatchEvent(new CustomEvent('pantheon:session-changed', {
      detail: { sessionId: id },
    }));
  } catch (_) { /* a listener that throws is not this function's problem */ }
}

// Pending session — stored locally until the first message is sent
let _pendingChat = null; // { url, modelId, endpointId }
let _pendingMaterializePromise = null;

async function _getPreferredDefaultChat() {
  // `D-2026-10-07-02` §1: the server says whether the saved default is listed
  // now; the page's cached copy is used only when it cannot be asked.
  let dc = null;
  try {
    // `B1228`: shared with the page's other default-chat readers.
    dc = await getDefaultChat();
    if (dc && dc.endpoint_url && dc.model) {
      try {
        window.__pantheonDefaultChat = dc;
        localStorage.setItem('pantheon-default-chat-cache', JSON.stringify(dc));
      } catch (_) {}
      return dc;
    }
    try {
      window.__pantheonDefaultChat = null;
      window.__pantheonDefaultChatReason = String((dc && dc.reason) || '');
      localStorage.removeItem('pantheon-default-chat-cache');
    } catch (_) {}
    return null;
  } catch (_) {}
  try {
    dc = window.__pantheonDefaultChat || JSON.parse(localStorage.getItem('pantheon-default-chat-cache') || 'null');
  } catch (_) {}
  return (dc && dc.endpoint_url && dc.model) ? dc : null;
}

export function createDirectChat(url, modelId, endpointId, opts = {}) {
  const incomingSource = opts.source || 'manual';
  if (
    _pendingChat &&
    _pendingChat.modelId &&
    _pendingChat.source === 'manual' &&
    incomingSource !== 'manual'
  ) {
    updateModelPicker();
    return;
  }
  _sessionNavToken++;
  // Detach any active stream so it doesn't interfere with the new chat
  if (window.chatModule && window.chatModule.detachCurrentStream) {
    window.chatModule.detachCurrentStream(currentSessionId);
  }
  // Stop an active GROUP chat too — otherwise its in-flight parallel/round-robin
  // streams keep rendering into the brand-new chat (abort the group's fetches).
  if (window.groupModule && window.groupModule.isActive && window.groupModule.isActive()) {
    try { window.groupModule.stopGroup(); } catch {}
    if (window._syncGroupIndicator) window._syncGroupIndicator(false);
  }

  // Don't hit the API — just store the model info and prepare the UI
  _pendingChat = { url, modelId, endpointId, source: incomingSource };
  _pendingMaterializePromise = null;
  _skipAutoSelect = true;
  _suppressNextSessionLoading = true;
  currentSessionId = null;
  // `B1703`: no chat yet, so not the last chat's Auto (`setCurrentSessionId`).
  try { approvalModeModule.load(null); } catch (_) {}
  // A new chat isn't the old one: a page drawn for it is told (see `_deselectCurrentSession`).
  try { document.dispatchEvent(new CustomEvent('pantheon:session-cleared')); } catch (_) { /* a listener's throw is its own */ }
  try { window.__pantheonLastSelectedSessionId = ''; } catch (_) {}
  Storage.remove('lastSessionId');
  if (backStack.isPageHash(window.location.hash) && !backStack.besideCode() && byHand()) backStack.leavePage();
  _writeNoChatUrl();
  document.querySelectorAll('.list-item.active-session, .session-item.active').forEach(el => {
    el.classList.remove('active-session', 'active');
  });

  // Close document panel — new chat has no docs
  if (window.documentModule && window.documentModule.isPanelOpen()) {
    window.documentModule.closePanel();
  }
  const docBtn = document.getElementById('overflow-doc-btn');
  if (docBtn) {
    docBtn.classList.remove('active', 'has-docs');
    docBtn.style.display = ''; // show in overflow menu again
  }
  const docInd = document.getElementById('doc-indicator-btn');
  if (docInd) docInd.classList.remove('visible', 'active');

  // Clear chat area and show welcome
  const box = document.getElementById('chat-history');
  if (box) box.innerHTML = '';
  if (window.chatModule && window.chatModule.showWelcomeScreen) {
    window.chatModule.showWelcomeScreen();
  }

  // Update model picker to show the pending model
  updateModelPicker();
  if (window.refreshChatContextHeader) window.refreshChatContextHeader('new-chat');

  // Update current-meta header
  const metaEl = document.getElementById('current-meta');
  if (metaEl) {
    metaEl.textContent = 'New Chat';
  }
  // `B2415`: a new chat carries no labels until "New labeled chat" puts them on.
  paintLabelChrome('New Chat');

  // Enable input
  const msgInput = document.getElementById('message');
  if (msgInput) {
    msgInput.disabled = false;
    _clearComposerUnlessStartupTyped(msgInput);
    msgInput.focus();
  }
}

/** Actually create the session in the DB. Called on first message send. */
export async function materializePendingSession() {
  if (_pendingMaterializePromise) return _pendingMaterializePromise;
  const pending = _pendingChat;
  if (!pending) return false;

  const materializePromise = (async () => {

    const incognitoChk = document.getElementById('incognito-toggle');
    const isIncognito = incognitoChk && incognitoChk.checked;
    // `P23-04` (CHAT-U-24). "New chat" until it is named (the server names it
    // after its first reply, or its first stopped one — `needs_auto_name`).
    // It was "scripted-demo 3:29:34 AM": a model and a clock, for ever on a
    // turn that never finished. The model is in the row's tooltip.
    const name = isIncognito ? 'Nobody' : 'New chat';

    const fd = new FormData();
    fd.append('name', name);
    fd.append('endpoint_url', pending.url || '');
    fd.append('model', pending.modelId || '');
    if (pending.url && pending.modelId) {
      fd.append('skip_validation', 'true');
    }
    if (pending.endpointId) {
      fd.append('endpoint_id', pending.endpointId);
    }
    // `B2415`: "New labeled chat". The server seals the chat from its first row.
    if (Array.isArray(pending.labels) && pending.labels.length) {
      fd.append('labels', pending.labels.join(','));
    }

    let res;
    try {
      res = await fetch(`${API_BASE}/api/session`, { method: 'POST', body: fd });
    } catch (e) {
      uiModule.showError('Failed to reach backend: ' + e);
      return false;
    }

    let payload;
    try {
      payload = await res.json();
    } catch {
      payload = { detail: await res.text() };
    }

    if (!res.ok) {
      uiModule.showError(`Could not start a chat (${res.status}) ${payload.detail || JSON.stringify(payload)}`);
      return false;
    }

    // The user may have opened an existing chat while this deferred default
    // session was being created. Do not let a stale response steal
    // currentSessionId and make the next send land in a brand-new chat.
    if (_pendingChat !== pending) {
      if (payload.id) {
        fetch(`${API_BASE}/api/session/${encodeURIComponent(payload.id)}`, { method: 'DELETE' }).catch(() => {});
      }
      return false;
    }

    if (isIncognito && payload.id) {
      _markIncognito(payload.id);
    }
    // `B2415`: the banner stays up across the gap before the list reloads
    // with the new chat's labels in it.
    if (pending.labelInfo && payload.id) _labelInfoById.set(payload.id, pending.labelInfo);

    // Clear any leftover document text selection from the previous session
    if (window.documentModule?.clearSelection) {
      try { window.documentModule.clearSelection(); } catch {}
    }
    _pendingChat = null;
    currentSessionId = payload.id;
    // `B1703`: the new chat's approval mode, as `setCurrentSessionId` reads it.
    try { approvalModeModule.load(payload.id); } catch (_) {}
    // fx5-vision (`B1278`). The pending chat IS this chat now, so what its
    // composer holds is this chat's. Without this the first message of every
    // new chat lost its pictures: they stayed under the no-chat key, the send
    // read the new id's empty set, and the model was sent no picture.
    try {
      const fh = window.fileHandlerModule;
      if (fh && typeof fh.carryPending === 'function') fh.carryPending('', payload.id);
    } catch (_) {}
    if (!isIncognito) {
      Storage.set('lastSessionId', payload.id);
      if (!backStack.isPageHash(window.location.hash)) history.replaceState(null, '', '#' + payload.id);
    }

    // Reload the sidebar in the background. Awaiting this used to block the first
    // prompt in a new/pending chat behind startup fetches and slow /api/sessions
    // calls, so the user's message could sit for 20s+ before streaming began.
    _suppressNextSessionLoading = true;
    if (window.refreshChatContextHeader) window.refreshChatContextHeader('materialize-session');
    loadSessions().catch(() => {});
    return true;
  })();
  _pendingMaterializePromise = materializePromise;

  try {
    return await materializePromise;
  } finally {
    if (_pendingMaterializePromise === materializePromise) {
      _pendingMaterializePromise = null;
    }
  }
}

export function hasPendingChat() { return !!_pendingChat; }
export function getPendingChat() { return _pendingChat; }
// Getters for external access
// A selection starts before its history finishes. The first automatic
// restore belongs to boot, even if the person has already pressed Apollo.
// Keep the history loader's own generation independent of this distinction.
export function getSessionNavigationToken() {
  return _initialRestore && _sessionNavToken === 1 ? 0 : _sessionNavToken;
}
export function getCurrentSessionId() {
  return currentSessionId;
}

/**
 * `B2430`. Whether a chat still carries the name it had until it was named:
 * the page's copy of the server's `needs_auto_name` (`routes/chat_helpers.py`).
 */
export function needsAutoName(name) {
  const text = String(name == null ? '' : name);
  if (!text || text === 'Chat' || text.startsWith('Chat:') || text === 'New chat') return true;
  return /^.+ \d{1,2}:\d{2}:\d{2}(\s*(AM|PM))?$/i.test(text);
}

/**
 * `B2430`. The server names a new chat with a second model call after its
 * first reply, and a local model that is slow or busy answers that call after
 * the page's one look at the list three seconds on, so the chat stayed "New
 * chat" until the page was reloaded. The page looks again, further apart
 * each time, until the chat has its name or the server's own wait for the
 * title (60 s) is over. A chat that already has a name is looked at once.
 *
 * `B2516`. A title can take longer than that: the server waits its turn at a
 * busy local model, and asks the chat's own model when the first one cannot
 * name it. While the list says the server is still naming the chat
 * (`naming`), the page keeps looking every 15 s, for five minutes at most.
 */
export const CHAT_NAME_LOOKS_MS = [3000, 8000, 15000, 30000, 65000];
export const CHAT_NAME_NAMING_EVERY_MS = 15000;
export const CHAT_NAME_LONGEST_MS = 300000;
export function watchForChatName(sessionId, { load = () => loadSessions(), list = () => sessions, wait = setTimeout } = {}) {
  let look = 0;
  let at = 0;
  const next = (delay) => {
    wait(async () => {
      at += delay;
      look += 1;
      try { await load(); } catch (_) { return; }
      const s = sessionId ? list().find((x) => x.id === sessionId) : null;
      if (!s || !needsAutoName(s.name)) return;
      if (look < CHAT_NAME_LOOKS_MS.length) next(CHAT_NAME_LOOKS_MS[look] - CHAT_NAME_LOOKS_MS[look - 1]);
      else if (s.naming && at + CHAT_NAME_NAMING_EVERY_MS <= CHAT_NAME_LONGEST_MS) next(CHAT_NAME_NAMING_EVERY_MS);
    }, delay);
  };
  next(CHAT_NAME_LOOKS_MS[0]);
}

export function getSessions() {
  return sessions;
}

export function getCurrentModel() {
  const sess = sessions.find(x => x.id === currentSessionId);
  if (sess && sess.model) return sess.model;
  if (_pendingChat && _pendingChat.modelId) return _pendingChat.modelId;
  return null;
}

/** Endpoint URL serving the current (or pending) session's model. Used to
 *  decide whether a model is local (free) vs a billable cloud provider. */
export function getCurrentEndpointUrl() {
  const sess = sessions.find(x => x.id === currentSessionId);
  if (sess && sess.endpoint_url) return sess.endpoint_url;
  if (_pendingChat && _pendingChat.url) return _pendingChat.url;
  return null;
}

export function setCurrentSessionId(id) {
  _sessionNavToken++;
  currentSessionId = id;
  _syncAttachmentsToSession();
  // `D-2026-10-09-01` §2. The approval mode is per chat, so it is read here —
  // the one place that knows which chat is open (`Law 7`). Reading it on every
  // switch, including to no chat at all, is what stops the composer chip and
  // the header badge carrying the previous chat's state onto this one, which
  // would be the cross-chat leak the ruling forbids showing up in the UI even
  // though the server never had it.
  //
  // `B1703`: and so is every other place this module sets `currentSessionId`
  // — opening a chat from the list (`selectSession`), a new chat's first
  // message, *New chat*, a deleted chat — each with this same line. Only
  // this one read it, so on every chat opened from the list the chip stayed
  // hidden (it is drawn once the server says this person may set it), and
  // *New chat* kept the last chat's Auto badge.
  try { approvalModeModule.load(id); } catch (_) {}
  try { window.__pantheonLastSelectedSessionId = id || ''; } catch (_) {}
  if (!id) {
    _suppressNextSessionLoading = true;
    paintLabelChrome(null);   // `B2415`: no chat, no banner
    Storage.remove('lastSessionId');
    _writeNoChatUrl();
    document.querySelectorAll('.list-item.active-session, .session-item.active').forEach(el => {
      el.classList.remove('active-session', 'active');
    });
  }
}

export async function deleteCurrentSessionFromTopMenu() {
  const sid = currentSessionId;
  if (!sid) {
    uiModule.showToast('No chat to delete');
    return false;
  }
  const session = sessions.find(s => String(s.id) === String(sid));
  if (session?.is_important) {
    uiModule.showToast('Unstar before deleting');
    return false;
  }
  if (!await uiModule.styledConfirm('Delete this chat?', { confirmText: 'Delete', danger: true })) {
    return false;
  }
  if (window.chatModule && window.chatModule.abortCurrentRequest) {
    window.chatModule.abortCurrentRequest();
  }
  _deselectCurrentSession(sid);
  _removeSessionFromLocalState(sid);
  _skipAutoSelect = true;
  try {
    const pm = await import('./presets.js');
    if (pm.removePersistentChat) pm.removePersistentChat(sid);
  } catch (e) {}
  try {
    const res = await fetch(`${API_BASE}/api/session/${sid}`, { method: 'DELETE' });
    if (!res.ok) throw new Error('Failed');
    uiModule.showToast('Chat deleted');
  } catch (e) {
    uiModule.showError('Could not delete the chat');
  }
  await loadSessions();
  return true;
}

// Session list keyboard navigation: arrows to move, Delete to delete (Enter
// is the row's click, pressed by `a11y.js` — `B1592`)
async function _onSessionListKeydown(e) {
  const item = e.target.closest('.list-item[data-session-id]');
  if (!item) return;
  // `B1576`. The row's keys are the row's: a press on a control inside it — the
  // ⋮ button, an item of its menu, the select dot — is that control's. Enter
  // on the ⋮ button opened this chat instead of its menu, and Backspace on a
  // menu item would have asked to delete the chat.
  if (e.target !== item) return;

  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    e.preventDefault();
    // Get all visible session items across all containers
    const allItems = Array.from(document.querySelectorAll('#session-list .list-item[data-session-id]'));
    const idx = allItems.indexOf(item);
    if (idx < 0) return;
    const next = e.key === 'ArrowDown' ? allItems[idx + 1] : allItems[idx - 1];
    if (next) {
      _syncSessionTabStop(uiModule.el('session-list'), next);   // `B1576`: the tab stop moves with the focus
      next.focus();
      const sid = next.dataset.sessionId;
      if (sid) selectSession(sid);
    }
    return;
  }

  if (e.key === 'Delete' || e.key === 'Backspace') {
    if (item.querySelector('.session-rename-input')) return;
    e.preventDefault();
    const sid = item.dataset.sessionId;
    const s = sessions.find(x => x.id === sid);
    if (!s) return;
    if (s.is_important) {
      uiModule.showToast('Unstar before deleting');
      return;
    }
    const ok = await uiModule.styledConfirm('Delete this chat?', { confirmText: 'Delete', danger: true });
    if (!ok) return;
    _sessionListFocused = true;
    (async () => {
      await fetch(`${API_BASE}/api/session/${s.id}`, { method: 'DELETE' });
      _deselectCurrentSession(s.id);
      await loadSessions();
    })();
    return;
  }

  // `B1592`. Enter is not answered here. The row is one of `a11y.js`'s
  // activatable rows, and its delegated Enter presses the row — the row's own
  // click handler, which is what opening a chat means (and, in select mode,
  // what ticking it means). Answering Enter here as well selected the chat
  // twice per press: two history fetches, two renders.
}

// Initialize drag sorting for sessions — uses the same dragSortModule as models
export function initDragSort() {
  if (!window.dragSortModule) return;
  const list = uiModule.el('session-list');
  if (!list) return;

  // Unfiled sessions (exclude items nested inside folders)
  window.dragSortModule.enable('session-list', '.list-item', {
    instanceKey: 'session-items',
    handleSelector: '.item-drag-handle',
    excludeSelector: '.session-folder-content .list-item',
    storageKey: 'session-order',
  });

  // Folder reordering
  window.dragSortModule.enable('session-list', '.session-folder', {
    instanceKey: 'session-folders',
    handleSelector: '.folder-drag-handle',
    onReorder: (items) => {
      const order = items.map(f => f.dataset.folderName).filter(Boolean);
      saveFolderOrder(order);
    },
  });

  // Sessions within each folder
  list.querySelectorAll('.session-folder-content').forEach((content, i) => {
    const id = 'session-folder-content-' + i;
    content.id = id;
    window.dragSortModule.enable(id, '.list-item', {
      handleSelector: '.item-drag-handle',
    });
  });
}

// Hash-based routing: navigate between sessions with browser back/forward.
// Skip entity-prefixed hashes (document-, note-, etc.) — those are handled
// by their own click handlers in chatRenderer.js and must not trigger
// session navigation (which would reset the active chat).
function _onHashChange() {
  const hashId = window.location.hash.replace('#', '');
  if (/^(document|note|image|email|event|task|skill|research)-/.test(hashId) || /^open=notes&note=/.test(hashId)) return;
  if (backStack.isPageHash('#' + hashId)) return;   // the full pages route themselves (`pages.js`)
  // `B2557`: the inbox's links to a shared document, research report or the
  // workflows published to your groups open where they live (`document.js`,
  // `documentLibrary.js`, `workflows.js`), and are no chat id.
  if (/^\/(documents|research|workflows)\//.test(hashId)) return;
  if (/^\/chats\/shared\//.test(hashId)) return;   // `B2561`: a shared chat's copy (`chatSnapshots.js`)
  if (/^\/chats\/live\//.test(hashId)) return;   // `B2562`: a chat with people in it (`sharedChats.js`)
  if (!hashId) {
    // `B1240`. Back (or Forward) onto an entry the back stack wrote with no
    // chat in it: the welcome screen the first chat was opened from. Only
    // such an entry — a click on an `<a href="#">` lands on a new one with no
    // state, and the chat stays.
    if (currentSessionId && backStack.ownsEntry()) _welcomeFromHistory();
    return;
  }
  if (hashId !== currentSessionId) {
    const target = sessions.find(s => s.id === hashId && !s.archived);
    // `P23-01`: Back and Forward land here — the entry is already the one.
    if (target) selectSession(hashId, { fromHistory: true });
  }
}
window.addEventListener('hashchange', _onHashChange);

/** `B1240`. The welcome screen again, as Back finds it: no chat selected, the
 *  list unlit, the composer empty. A reply still streaming in the chat left
 *  goes on in the background, as it does on any switch. */
function _welcomeFromHistory() {
  const prev = currentSessionId;
  if (!prev) return;
  _sessionNavToken++;   // a switch still loading does not draw over the welcome screen
  try {
    if (window.chatModule && window.chatModule.detachCurrentStream) window.chatModule.detachCurrentStream(prev);
  } catch (_) {}
  _deselectCurrentSession(prev);
  try { window.__pantheonLastSelectedSessionId = ''; } catch (_) {}
  _syncAttachmentsToSession();
  document.querySelectorAll('.list-item.active-session').forEach(el => el.classList.remove('active-session'));
  if (window.documentModule && window.documentModule.isPanelOpen && window.documentModule.isPanelOpen()) {
    try { window.documentModule.closePanel(); } catch (_) {}
  }
  updateModelPicker();
  if (window.refreshChatContextHeader) window.refreshChatContextHeader('welcome');
}

// ── Research indicator management ──
function _updateResearchDots() {
  document.querySelectorAll('.session-star[data-session-id]').forEach(function(star) {
    var sid = star.dataset.sessionId;
    var isRunning = _researchingSessions.has(sid) || _streamingSessions.has(sid);
    var isCompleted = _completedSessions.has(sid) && !isRunning;
    var listItem = star.closest('.list-item');
    star.classList.toggle('processing', isRunning);
    star.classList.toggle('notify', isCompleted);
    if (listItem) listItem.classList.toggle('stream-complete', isCompleted);

    if (isRunning || isCompleted) {
      star.style.opacity = '1';
    } else {
      star.style.opacity = star.dataset.noLogo ? '0' : '';   // `P23-04` (CHAT-U-7)
    }
  });
}

function _startResearchPolling() {
  if (_researchPollTimer) return;
  _researchPollTimer = setInterval(async function() {
    if (_researchingSessions.size === 0) {
      clearInterval(_researchPollTimer);
      _researchPollTimer = null;
      return;
    }
    for (var sid of _researchingSessions) {
      try {
        var res = await fetch(`${API_BASE}/api/research/status/${sid}`);
        if (!res.ok) { _researchingSessions.delete(sid); continue; }
        var data = await res.json();
        if (data.status !== 'running') {
          _researchingSessions.delete(sid);
        }
      } catch (e) {
        _researchingSessions.delete(sid);
      }
    }
    _updateResearchDots();
    if (_researchingSessions.size === 0 && _researchPollTimer) {
      clearInterval(_researchPollTimer);
      _researchPollTimer = null;
    }
  }, 5000);
}

export function markResearching(sessionId) {
  _researchingSessions.add(sessionId);
  _updateResearchDots();
  _updateRailNotifs();
  _startResearchPolling();
}

export function clearResearching(sessionId) {
  _researchingSessions.delete(sessionId);
  _updateResearchDots();
  _updateRailNotifs();
}

export function markStreaming(sessionId) {
  _streamingSessions.add(sessionId);
  _updateResearchDots();
  _updateRailNotifs();
}

export function clearStreaming(sessionId) {
  _streamingSessions.delete(sessionId);
  _updateResearchDots();
  _updateRailNotifs();
}

function _clearRunningState(sessionId) {
  if (!sessionId) return;
  var changed = false;
  if (_researchingSessions.delete(sessionId)) changed = true;
  if (_streamingSessions.delete(sessionId)) changed = true;
  if (changed) {
    _updateResearchDots();
    _updateRailNotifs();
  }
}

export function markStreamComplete(sessionId) {
  _researchingSessions.delete(sessionId);
  _streamingSessions.delete(sessionId);
  // Don't pulse if user is already viewing this session — they can see the response
  if (currentSessionId === sessionId) {
    _updateResearchDots();
    _updateRailNotifs();
    return;
  }
  _completedSessions.add(sessionId);
  _updateResearchDots();
  _updateRailNotifs();
  // Show notification dot on Chats section if collapsed
  const sessSection = document.getElementById('sessions-section');
  if (sessSection && sessSection.classList.contains('collapsed')) {
    const dot = document.getElementById('chats-notif-dot');
    if (dot) dot.style.display = 'inline-block';
  }
  // Safety net: re-apply after a tick in case a concurrent renderSessionList overwrites the DOM
  setTimeout(function() {
    if (_completedSessions.has(sessionId)) {
      _updateResearchDots();
    }
  }, 300);
}

// ── Rail notification dots ──
// Keep rail buttons lit when background work is happening / finished

// `B813`. The research rail has one painter: the research panel's
// `_syncResearchRail`, registered here by the panel's `init`. It draws the
// panel's running jobs from the background-work store (`modalManager`) and the
// chats researching in place from `researchingInChat()` below — in-chat
// research gets no dock chip, because it has no window to own one. This used to
// toggle the rail's class itself and OR in `window._researchJobsActive`, a flag
// the panel set so one re-render did not erase the other's dot.
let _researchDoor = null;
function setResearchDoor(fn) {
  _researchDoor = typeof fn === 'function' ? fn : null;
  if (_researchDoor) _researchDoor();
}
/** How many chats are researching in place right now. */
function researchingInChat() { return _researchingSessions.size; }

function _updateRailNotifs() {
  // Research rail — pulsing while any session is researching (`B813`: drawn
  // by the research door, which reads `researchingInChat()`).
  if (_researchDoor) _researchDoor();
  // Chats rail — show when a background stream completed
  const railChats = document.getElementById('rail-chats');
  if (railChats) {
    const sidebar = document.getElementById('sidebar');
    const sidebarHidden = sidebar && sidebar.classList.contains('hidden');
    const hasCompleted = _completedSessions.size > 0;
    railChats.classList.toggle('rail-notify', hasCompleted && sidebarHidden);
    railChats.classList.toggle('rail-notify-success', hasCompleted && sidebarHidden);
    // Store first completed session for click-to-open
    if (hasCompleted) {
      railChats.dataset.targetSession = [..._completedSessions][0];
    } else {
      delete railChats.dataset.targetSession;
    }
  }
  // Trigger rail sync so buttons become visible
  if (window._syncRailDynamic) window._syncRailDynamic();
}

/**
 * Check server for an active stream (survives page refresh).
 * If the server is still streaming for this session, show a spinner
 * and poll until done, then reload the session.
 */
async function _checkServerStream(sessionId) {
  try {
    // Skip if research is running — it has its own progress UI
    if (_researchingSessions.has(sessionId)) return;

    // Skip if the SSE reader is still actively connected — it handles rendering
    if (window.chatModule && window.chatModule.hasActiveStream && window.chatModule.hasActiveStream(sessionId)) return;

    const res = await fetch(`${API_BASE}/api/chat/stream_status/${sessionId}`);
    if (!res.ok) {
      _clearRunningState(sessionId);
      return; // 404 = no active stream
    }
    const info = await res.json();
    if (info.status !== 'streaming') {
      _clearRunningState(sessionId);
      return;
    }

    // Skip if this is a research stream — research has its own progress UI
    if (info.mode === 'research' || info.is_research) return;

    // Live-resume the detached run: replay its buffer then stream live tokens
    // (#2539). Falls back to the spinner+poll path below if unavailable.
    if (window.chatModule && window.chatModule.resumeStream) {
      const attached = await window.chatModule.resumeStream(sessionId);
      if (attached) return;
    }

    // Fallback: server is still streaming, show spinner and poll.
    const box = document.getElementById('chat-history');
    if (!box) return;

    const holder = document.createElement('div');
    holder.className = 'msg msg-ai';
    holder.innerHTML = '<div class="body"></div>';
    const bodyDiv = holder.querySelector('.body');

    const spinnerMod = await import('./spinner.js');
    const spinner = spinnerMod.default.create('Generating response...', 'right');
    bodyDiv.appendChild(spinner.createElement());
    spinner.start();
    box.appendChild(holder);
    uiModule.scrollHistory();

    // sessions.js executes before chat.js in module order, so window.chatModule
    // may not be set yet when _checkServerStream first runs. Retry resumeStream
    // on the first poll tick where it becomes available.
    let _resumeRetried = false;
    const pollId = setInterval(async () => {
      if (getCurrentSessionId() !== sessionId) {
        clearInterval(pollId);
        spinner.destroy();
        if (holder.parentNode) holder.remove();
        return;
      }
      if (!_resumeRetried && window.chatModule && window.chatModule.resumeStream) {
        _resumeRetried = true;
        const attached = await window.chatModule.resumeStream(sessionId);
        if (attached) {
          clearInterval(pollId);
          spinner.destroy();
          if (holder.parentNode) holder.remove();
          return;
        }
      }
      try {
        const r = await fetch(`${API_BASE}/api/chat/stream_status/${sessionId}`);
        if (!r.ok || (await r.json()).status !== 'streaming') {
          clearInterval(pollId);
          spinner.destroy();
          if (holder.parentNode) holder.remove();
          // Reload session to show the completed response + docs
          selectSession(sessionId);
        }
      } catch (_) {
        clearInterval(pollId);
        spinner.destroy();
        if (holder.parentNode) holder.remove();
        selectSession(sessionId);
      }
    }, 1500);
  } catch (_) {
    // No stream active — nothing to do
  }
}

export function clearStreamComplete(sessionId) {
  _completedSessions.delete(sessionId);
  // Direct DOM cleanup in case _updateResearchDots misses it
  var item = document.querySelector(`.list-item[data-session-id="${sessionId}"]`);
  if (item) item.classList.remove('stream-complete');
  var star = document.querySelector(`.session-star[data-session-id="${sessionId}"]`);
  if (star) { star.classList.remove('notify', 'processing'); star.style.opacity = ''; }
  _updateResearchDots();
  _updateRailNotifs();
}

// Initialize dropdowns once DOM is ready
function _initAllDropdowns() {
  initModelPicker({
    getCurrentSessionId: () => currentSessionId,
    getSessions: () => sessions,
    getPendingChat: () => _pendingChat,
    setPendingChat: (v) => { _pendingChat = v; },
    createDirectChat,
  });
  _initDropdownDismiss();
  _initBulkSelect();
}
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', _initAllDropdowns);
} else {
  _initAllDropdowns();
}

// Shared global listener to close all session dropdowns on click-away or Escape
function _initDropdownDismiss() {
  document.addEventListener('click', (e) => {
    if (e.target.closest('.session-dropdown-menu, .session-folder-submenu')) return;
    document.querySelectorAll('.session-dropdown-menu, .session-folder-submenu').forEach(d => d.style.display = 'none');
  });
  // Watch the sidebar — when it's hidden (any path: hamburger, swipe, mobile
  // collapse), close any open session dropdowns so they don't orphan over
  // the page.
  const _sb = document.getElementById('sidebar');
  if (_sb) {
    new MutationObserver(() => {
      if (_sb.classList.contains('hidden')) {
        document.querySelectorAll('.session-dropdown-menu, .session-folder-submenu').forEach(d => d.style.display = 'none');
      }
    }).observe(_sb, { attributes: true, attributeFilter: ['class'] });
  }
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    // Esc must dismiss both the parent dropdown AND the Move-to-folder
    // submenu in one keypress — previously only the dropdown closed and
    // the submenu was left orphaned on screen.
    //
    // `B1243`. Only a menu that is open: one opens with an inline
    // `display: block` over the stylesheet's `none`. Writing `none` onto every
    // menu — two per chat row, each list render making fresh ones with no
    // inline style — changed `<body>`'s children on the first Escape after a
    // render, and `keyboard-shortcuts.js` reads such a change as "this Escape
    // closed something" (`escapeClaim` → `'closed'`), so the first Escape
    // during a streaming reply stopped nothing. Measured on `cdf040f` in
    // Chromium once the thinking fold no longer took the key: 20 menus
    // `'' → 'none'` on Escape #1, the reply went on, Escape #2 stopped it.
    document.querySelectorAll('.session-dropdown-menu, .session-folder-submenu').forEach((d) => {
      if (d.style.display && d.style.display !== 'none') d.style.display = 'none';
    });
  });
}

// ──────────────────────────────────────────────
// Shared: positioned dropdown menu
// ──────────────────────────────────────────────

/**
 * Show a dropdown menu anchored to a button, using the existing
 * .dropdown / .dropdown-item-compact / .session-dropdown-menu CSS.
 * Items: [{ label, action, danger? }]
 * Returns a close() function.
 */
function _showDropdown(anchorEl, items) {
  // Close any open archive dropdown
  document.querySelectorAll('.session-dropdown-menu.archive-dd').forEach(d => d.remove());

  const dd = document.createElement('div');
  dd.className = 'dropdown session-dropdown-menu archive-dd';
  for (const item of items) {
    const row = document.createElement('button');
    row.type = 'button';
    row.className = 'dropdown-item-compact' + (item.danger ? ' dropdown-item-danger' : '');
    row.innerHTML = '<span>' + item.label + '</span>';
    row.addEventListener('click', (e) => {
      e.stopPropagation();
      close();
      item.action();
    });
    dd.appendChild(row);
  }
  document.body.appendChild(dd);

  // Position using viewport coords (same pattern as session menus)
  const rect = anchorEl.getBoundingClientRect();
  dd.style.right = (window.innerWidth - rect.right) + 'px';
  dd.style.top = '-9999px';
  dd.style.display = 'block';
  const ddRect = dd.getBoundingClientRect();
  if (rect.bottom + 2 + ddRect.height > window.innerHeight) {
    dd.style.top = Math.max(2, rect.top - ddRect.height - 2) + 'px';
  } else {
    dd.style.top = (rect.bottom + 2) + 'px';
  }

  function close() { dd.remove(); }
  // Existing _initDropdownDismiss handles click-away + Escape for .session-dropdown-menu
  return close;
}


// `B1194` (`D-2026-10-07-02` §3). The Chats section goes when there are no
// chats, and *manage* under its header is the chat archive's own door. With
// the Library switched off that door is the sidebar's only way to archived
// chats — driven at :8753, a person whose chats were all archived had no
// Chats section and so no door — so the header stays, empty, while the Library
// is off; asked again when the switches change (they can arrive after the list).
let _chatsListKnown = false;
function _syncChatsSection() {
  if (!_chatsListKnown) return;
  const section = uiModule.el('sessions-section');
  if (section) section.classList.toggle('hidden', sessions.length === 0 && toolShown('library'));
}
onToolVisibilityApplied(() => _syncChatsSection());

// ── The Library window ──
// `P9-14`, `B734`, `B1276`. Every door to the Library — the Library row, Chats
// → *manage*, `/open archive`, a deep link — goes to the one window
// `documentLibrary.js` draws (Chats, Documents, Archive, Research). This module
// used to draw a second Library window of its own whenever
// `window.documentModule` was missing — which never happens: `app.js` imports
// `document.js` statically, and that module sets `window.documentModule` as it
// evaluates. So that window's one-at-a-time bulk loops (`P9-14`'s premise),
// its nine "Failed to load …" states with no reason and no retry (`B734`), and
// a second archive browser beside it that nothing opened (`B1276`) never
// reached a screen. They are deleted under `Law 1`'s DELETE rule, as those
// rows proposed; the Library window's own tabs are the one archive.
export function openLibrary(defaultTab) {
  // `P23-03`: the Library's door. `B1194`: asked for the tab it opens — the
  // chat archive's tabs (*manage*'s Chats, the guide's Archive) open with the
  // Library switched off; its documents do not.
  if (window.pantheonToolDoor && !window.pantheonToolDoor('library', { tab: defaultTab || 'documents' })) return;
  if (!window.documentModule || typeof window.documentModule.openLibrary !== 'function') {
    uiModule.showError('The Library did not load. Reload the page to open it.');
    return;
  }
  window.documentModule.openLibrary({ tab: defaultTab || 'documents' });
}

/** Update has_documents flag for a session and re-render the sidebar icon */
export function getSortMode() { return _sortMode; }
export function setSortMode(mode) {
  _sortMode = mode || null;
  if (mode) Storage.set('pantheon-session-sort', mode);
  else Storage.remove('pantheon-session-sort');
  renderSessionList();
}

export function setSessionHasDocs(sessionId, hasDocs) {
  const s = sessions.find(s => s.id === sessionId);
  if (s && s.has_documents !== hasDocs) {
    s.has_documents = hasDocs;
    renderSessionList();
  }
}

// ── `P9-10` — what chat Tidy does, said once ────────────────────────────────
//
// **`POST /api/sessions/auto-sort`'s callers in `static/` reported three
// different operations.** The sidebar sort dropdown
// (`app.js:_runTidy`) printed `unfiled_remaining`; the Library's Chats tab
// printed `updated` and the folder count; `/session sort` in `slashCommands.js`
// printed `deleted_empty` and not `deleted_throwaway`. Between them the one
// number nobody was shown on the path that produces it is **how many chats were
// permanently deleted** — the endpoint returns `deleted_empty` and
// `deleted_throwaway` on every response, and on the AI path every caller
// dropped both. A person pressed a button labelled Tidy, nine chats were
// deleted with no confirmation, and the toast said *"Sorted 5 into 2 folders"*.
//
// So this file — which owns chat sessions — owns both halves of the sentence,
// and its callers say the same thing because there is only one thing to
// say (`Law 7`).
//
// A dry run is the half that is NOT here, and it cannot be: Phase 1's rules run
// in `routes/session_routes.py` against message counts this browser does not
// have, and Phase 2's folders come out of a model. Re-deriving either here
// would be a second implementation of a rule that can change on the server
// without this file hearing about it (`Law 14`), and it would be wrong the
// first time the two drifted. What a person can be told without the server's
// help is what the operation DOES and what it will not touch, which is what the
// dialog below says — the same answer shape `P8-33` settled on for the task dry
// run, for the same reason.

/**
 * The chat-tidy pre-flight. Resolves true when the person said go ahead.
 *
 * @param {object} opts
 * @param {boolean} opts.skipLlm true for the "no AI" entry point, which runs
 *        Phase 1 only. It still deletes, so it still asks — what changes is
 *        that no model is called and nothing is filed.
 */
export function confirmChatTidy({ skipLlm = false } = {}) {
  const items = [
    { label: 'Deletes chats with no messages in them', note: 'permanent' },
    { label: 'Deletes throwaways the model never answered — a test name, or one message',
      note: 'permanent' },
  ];
  if (!skipLlm) {
    items.push({ label: 'Sends the titles of up to 15 unfiled chats to your model', note: 'one call' });
    items.push({ label: 'Files those chats into folders the model names', note: 'reversible' });
  }
  return uiModule.styledConfirm(
    skipLlm
      ? 'Tidy will delete empty and throwaway chats. No model is called and nothing is filed.'
      : 'Tidy deletes chats before it files anything, and the deletions are permanent.',
    {
      title: 'Tidy chats',
      confirmText: 'Tidy chats',
      danger: true,
      details: {
        heading: 'What Tidy does',
        items,
        footnote: 'Chats you marked Important, chats the model has answered, chats '
                + 'you have opened recently, and archived chats are never deleted. '
                + 'There is no undo for the ones that are.',
      },
    },
  );
}

/**
 * One sentence for an `/api/sessions/auto-sort` response, deletions first.
 *
 * Deletions lead because they are the irreversible half: a report that opens
 * with the filing and mentions the deleting afterwards — or not at all — is the
 * defect this replaces. `unfiled_remaining` is on every response and says
 * whether pressing the button again would do anything, which is the question a
 * person has immediately after reading the rest.
 *
 * Returns `''` for a response that is not a completed run, so callers keep
 * their own handling of `status: 'skipped'`.
 */
export function describeChatTidy(data) {
  if (!data || data.status !== 'ok') return '';
  const deleted = (Number(data.deleted_empty) || 0) + (Number(data.deleted_throwaway) || 0);
  const updated = Number(data.updated) || 0;
  const folders = Array.isArray(data.folders) ? data.folders.length : 0;
  const remaining = Number(data.unfiled_remaining) || 0;
  // `P9-09`. The folders are a model's guess, so the sentence names the model
  // the route says chose them. Deletions are the route's own rules, not the
  // model's, so the name rides on the filing clause only.
  const model = typeof data.model === 'string' ? data.model.trim() : '';
  const parts = [];
  if (deleted) parts.push(`Deleted ${deleted} chat${deleted === 1 ? '' : 's'}`);
  if (updated) {
    parts.push(`filed ${updated} into ${folders} folder${folders === 1 ? '' : 's'}`
      + (model ? ` chosen by ${model}` : ''));
  }
  if (!parts.length) return remaining ? `Nothing to delete — ${remaining} still unfiled` : 'Already tidy';
  let msg = parts.join(', ');
  msg = msg.charAt(0).toUpperCase() + msg.slice(1);
  if (remaining) msg += ` — ${remaining} still unfiled, press Tidy again`;
  return msg;
}

// ── A forked chat's name (`B1530`) ─────────────────────────────────────────
//
// A fork is named for the chat it came from, with a prefix: `Fork: ` — from
// `POST /api/session/{id}/fork` since `B1530`, and from the agent's
// `manage_session` fork all along — or `⫝ ` (U+2ADD), which the route wrote
// before and which stored chats still carry. Stacked when a fork is forked.
// One reader for it, so the row, the header and the fork's toast agree on
// what the chat is called and on whether it is a fork.
const _FORK_PREFIX = /^(?:(?:Fork:|\u2ADD)\s*)+/;

/** `{ fork, title }`: whether `name` is a fork's, and the name without the
 *  prefix. A name that is nothing but a prefix keeps its words. */
export function forkTitle(name) {
  const text = String(name == null ? '' : name);
  const m = text.match(_FORK_PREFIX);
  if (!m || m[0].length === text.length) return { fork: false, title: text };
  return { fork: true, title: text.slice(m[0].length) };
}

/** Write a chat's name into a header element: the name, and for a fork the
 *  drawn fork in front of it — the same mark the sidebar row draws, said in
 *  words to a screen reader ("Fork: <name>"). */
export function paintChatName(el, name) {
  if (!el) return;
  const { fork, title } = forkTitle(name);
  el.textContent = title;
  if (fork) {
    el.insertAdjacentHTML('afterbegin',
      `<span class="chat-name-fork" role="img" aria-label="Fork:">${forkIcon({ size: 12 })}</span>`);
  }
  // `B2415`: the chat's own header carries its labels, and with it the banner
  // and the browser tab.
  if (el.id === 'current-meta') paintLabelChrome(title);
}

/**
 * `B2415`. The labels of the chat on screen, everywhere they show outside the
 * sidebar: before the header's title, the banner stuck to the top of the
 * page, and the browser tab (`[Health] Title`). The chat on screen is the open
 * one, or a "New labeled chat" not yet sent. No labels clears all three.
 */
const _labelInfoById = new Map();
export function currentLabelInfo() {
  if (currentSessionId) {
    const s = sessions.find((x) => x.id === currentSessionId);
    return labelInfo(s) || (s ? null : _labelInfoById.get(currentSessionId) || null);
  }
  return (_pendingChat && _pendingChat.labelInfo) || null;
}

/**
 * `B2421`. A chat's labels changed: keep the row, the banner and the title
 * in step with what the server now says.
 */
function _labelsChanged(sessionId, info) {
  const s = sessions.find((x) => x.id === sessionId);
  if (s) {
    s.labels = info || null;
    delete s.labels_by_model;
  }
  if (sessionId === currentSessionId) paintLabelChrome(null);
  loadSessions().catch(() => {});
}

/** The label menu for one chat (labeled or not): add, or confirmed take-off. */
export function openChatLabels(sessionId, info = undefined) {
  const s = sessions.find((x) => x.id === sessionId);
  const current = info === undefined ? labelInfo(s) : info;
  return openLabelMenu(current, {
    sessionId,
    onChanged: (next) => _labelsChanged(sessionId, next),
  });
}

/** `B2422`. The banner's Undo on a label the model added: the same confirmed removal. */
async function undoModelLabels(sessionId, labels) {
  const typed = await confirmLowering(labels.map((l) => String(l.name || l.key)));
  if (typed == null) return;
  try {
    const data = await editChatLabels(sessionId, { remove: labels.map((l) => l.key), confirm: typed });
    _labelsChanged(sessionId, data && data.info);
  } catch (e) {
    uiModule.showError(e.message);
  }
}

export function paintLabelChrome(title) {
  const info = currentLabelInfo();
  const metaEl = document.getElementById('current-meta');
  if (metaEl) {
    metaEl.querySelectorAll(':scope > .chat-label-badges').forEach((n) => n.remove());
    if (info) {
      const badge = labelBadges({ labels: info });
      if (badge) metaEl.insertBefore(badge, metaEl.firstChild);
    }
  }
  const s = currentSessionId ? sessions.find((x) => x.id === currentSessionId) : null;
  renderLabelBanner(document.getElementById('chat-label-banner'), info, {
    onOpen: (i) => openChatLabels(currentSessionId, i),
    raisedByModel: (s && s.labels_by_model) || [],
    onUndo: currentSessionId ? (labels) => undoModelLabels(currentSessionId, labels) : null,
  });
  const shown = title != null ? title
    : (metaEl ? Array.from(metaEl.childNodes).filter((n) => n.nodeType === 3).map((n) => n.textContent).join('').trim() : '');
  paintBrowserTitle(shown, info);
}

/**
 * `B2419`. Before a labeled chat's message leaves the box: ask the server
 * whether its model may take it. Resolves true when the send must wait (the
 * cloud notice is up, or the labels keep this model out and the box says
 * why); the message stays where it is. `resend` runs the send again once the
 * owner chose "Send to <provider>". An unlabeled chat, or a check that cannot
 * be made, never holds a send: the server asks the same guard on every call.
 */
export async function labeledRouteHold(sessionId, resend) {
  const host = document.getElementById('cloud-notice');
  const info = currentLabelInfo();
  if (!sessionId || !info) {
    renderCloudNotice(host, null);
    return false;
  }
  let answer = null;
  try { answer = await checkRoute(sessionId); } catch (_) { return false; }
  if (!answer || answer.ok) {
    renderCloudNotice(host, null);
    return false;
  }
  if (answer.notice) {
    renderCloudNotice(host, answer.notice, {
      info,
      onSend: async (notice) => {
        try {
          await sendToProvider(sessionId, notice.url);
        } catch (e) {
          if (uiModule && uiModule.showError) uiModule.showError(e.message);
          return;
        }
        renderCloudNotice(host, null);
        if (typeof resend === 'function') resend();
      },
      onSwitch: () => {
        renderCloudNotice(host, null);
        const picker = document.getElementById('model-picker-btn');
        if (picker) picker.click();
      },
    });
    return true;
  }
  renderCloudNotice(host, null);
  if (answer.sentence && uiModule && uiModule.showError) uiModule.showError(answer.sentence);
  return Boolean(answer.sentence);
}

/** `B2420`. The badge beside a labeled chat's reply: local or cloud. */
export function paintReplyBadge(roleEl, locality, where = '') {
  if (!currentLabelInfo()) return null;
  return chatRenderer.paintReplyLocality(roleEl, locality, where);
}

/**
 * `B2415`. "New labeled chat": pick the labels, then start a chat the way
 * *New chat* does (`startNewChat`, the app's own handler) and put them on it.
 * The labels go to the server with the chat's first message
 * (`materializePendingSession`), which makes the chat sealed from its first
 * row. Resolves true when a labeled chat is waiting for its first message.
 */
export async function startLabeledChat(startNewChat, { keys = null } = {}) {
  let picked = keys;
  let shown = [];
  if (!picked) {
    picked = await openLabelPicker({
      fetchList: async () => { shown = await fetchLabels(); return shown; },
    });
  }
  if (!picked || !picked.length) return false;
  if (!shown.length) {
    try { shown = await fetchLabels(); } catch (_) { shown = []; }
  }
  if (typeof startNewChat === 'function') await startNewChat();
  if (!_pendingChat) {
    uiModule.showError('A labeled chat needs a model to start it. Add a model, then try again.');
    return false;
  }
  let pol = null;
  try { pol = await fetchLabelPolicy(picked); } catch (_) { pol = null; }
  _pendingChat.labels = [...picked];
  _pendingChat.labelInfo = pendingInfo(picked, shown, pol);
  paintLabelChrome('New chat');
  return true;
}

// Export all functions to window for use in main app
const sessionModule = {
  forkTitle,
  paintChatName,
  paintLabelChrome,
  currentLabelInfo,
  labeledRouteHold,    // `B2419`
  paintReplyBadge,     // `B2420`
  startLabeledChat,
  confirmChatTidy,
  describeChatTidy,
  initDependencies,
  renderSessionList,
  loadSessions,
  selectSession,
  createDirectChat,
  materializePendingSession,
  hasPendingChat,
  getPendingChat,
  getCurrentSessionId,
  getSessions,
  getCurrentModel,
  getCurrentEndpointUrl,
  setCurrentSessionId,
  initDragSort,
  updateModelPicker,
  markResearching,
  clearResearching,
  markStreaming,
  clearStreaming,
  markStreamComplete,
  clearStreamComplete,
  researchingInChat,   // `B813`
  setResearchDoor,     // `B813`
  openLibrary,
  setSessionHasDocs,
  getSortMode,
  setSortMode,
  deleteCurrentSessionFromTopMenu
};

export { updateModelPicker };

export default sessionModule;
