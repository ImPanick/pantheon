// SPDX-License-Identifier: AGPL-3.0-or-later
// ============================================
// Pantheon UI — Main Application Orchestrator
// ES6 module — entry point, no exports (wires all modules together)
// ============================================
import Storage from './js/storage.js';
import uiModule from './js/ui.js';
import { prefersReducedMotion, whenShut } from './js/motion.js';
import workspaceModule from './js/workspace.js';
import summonModule from './js/summon.js';
import composerMenuModule from './js/composerMenu.js';
import fileHandlerModule from './js/fileHandler.js?v=20261009census';
import modelsModule from './js/models.js?v=20260715startupcalm2';
import ragModule from './js/rag.js';
import presetsModule from './js/presets.js';
import searchModule from './js/search.js';
import chatModule from './js/chat.js?v=20261009census';
import compareModule from './js/compare/index.js?v=20261009census';
import documentModule from './js/document.js?v=20261009approvalcensus';
import searchChatModule from './js/search-chat.js';
import { makeWindowDraggable } from './js/windowDrag.js';
import {
  revealApplicationShellAfterPaint,
  runDeferredRouteOpener,
  deferRouteOpener,
  settleSessionHydration
} from './js/startupShell.js';
import markdownModule from './js/markdown.js';
import { noteStatus as noteProfileStatus } from './js/profileCard.js';   // `B2515`
import chatRenderer from './js/chatRenderer.js?v=20261009census';
import sessionModule from './js/sessions.js';
import approvalModeModule from './js/approvalMode.js';   // `D-2026-10-09-01` §2
import memoryModule from './js/memory.js?v=20261009census';
import voiceRecorderModule from './js/voiceRecorder.js';
// `B1718`. The voice chat, and the steer it sends a correction through while a
// reply runs (the same specifier chat.js uses: one module, not two).
import { initVoiceCall, isVoiceCallActive } from './js/voiceCall.js';
import { canSteerNow, submitSteer } from './js/chatStream.js?v=20261009census';
import censorModule from './js/censor.js';
import galleryModule from './js/gallery.js?v=20260708match1';
import { UI_VIS_DEFAULT_OFF, resolveVisibility, applyToolVisibility, guardRouteOpener, installToolDoorGuard, noteStatusAsked, noteStatusFailed, onToolVisibilityApplied, statusVisibility, toolShown, viewerMayRunInstance, whenToolVisibilityReady } from './js/ui_visibility.js';
import tasksModule from './js/tasks.js?v=20261009census';
import calendarModule from './js/calendar.js';
import notesModule from './js/notes.js';
import adminModule from './js/admin.js?v=20261009census';
import settingsModule from './js/settings.js?v=20261009census';
// Eagerly bind unified minimize/restore behavior across all tool modals.
import * as WindowManager from './js/modalManager.js?v=20261009census';
// `P23-01`. One back stack: Back = Escape = `←`, the URL names the top window.
import backStack from './js/backStack.js';
import { initPages } from './js/pages.js';   // `B3000`
import { dismissOrRemove } from './js/escMenuStack.js';   // `B1295`
import { printHtmlInFrame } from './js/printFrame.js';   // `B1320`, `B1333`
// `D-2026-10-09-01` §4. The phone's turn controls: the chip that replaces the
// dropped Agent/Chat toggle on a narrow bar, and the sheet behind it.
import { initTurnSheet } from './js/turnSheet.js';
// `P20-05`. The workstation screen window: loaded here for its one delegated
// listener, which answers every `[data-open-workstation-screen]` door — a
// workstation tool card's *View screen*, Settings → Workstation's *Open the
// screen*. It builds nothing until one is pressed.
import './js/workstationScreen.js';
import './js/browserWindow.js';   // `P25-06`: the agent browser's doors
import './js/phoneWindow.js';     // `B1751`: the phone's doors
import { bindFloat } from './js/floatPlace.js';   // menus, popovers and tooltips kept on screen and above the panes
// `P25-07`. The agent browser's emergency stop also stops the reply on screen —
// the Stop button's own path, asked for by event so the window needs no copy
// of the chat module.
document.addEventListener('pantheon-stop-reply', () => {
  try { chatModule.stopCurrentReply(); } catch (_) {}
});
// Desktop window tiling — drag a modal near an edge/corner to snap.
import './js/tileManager.js';
import themeModule from './js/theme.js';
// IMPORTANT: import cookbook.js with NO ?v= query — the same plain specifier
// every other importer (cookbook-hwfit.js / cookbook-diagnosis.js) uses. A query
// mismatch makes the browser load cookbook.js twice as separate modules (two
// _envState objects), which broke server selection. Keep all cookbook imports
// unversioned so this can't recur.
import cookbookModule from './js/cookbook.js';
import groupModule from './js/group.js';
import * as researchPanelModule from './js/research/panel.js?v=20261009census';
import ttsModule from './js/tts-ai.js';
import { initConversation, toggleConversation } from './js/conversation.js';   // `B1730`
import spinnerModule from './js/spinner.js';
import { initKeyboardShortcuts, KEYBIND_DEFAULTS, formatKeybind, ariaKeyshortcuts } from './js/keyboard-shortcuts.js';
import { getSettings, getAuthStatus, getAuthFeatures, getDefaultChat } from './js/appConfig.js';
import { startIdleSignOut } from './js/idleSignOut.js';   // `B2740`
// `syncRailSide` is not named here: initSidebarLayout() publishes it as
// window.syncRailSide, which is how the call sites left in this file reach
// it. The direct binding existed only for the rail-gear handler that P1-05
// removed.
import { initSidebarLayout } from './js/sidebar-layout.js?v=20260715startupclean';
import { initSectionCollapse, initSectionDrag } from './js/section-management.js';

const API_BASE = window.location.origin;
window.themeModule = themeModule;
window.sessionModule = sessionModule;
window.uiModule = uiModule;
// `B893`. `sessions.js` reaches the file handler through this to redraw the
// attachment strip and the context meter when the chat changes; importing it
// there would make a cycle, and the correctness half does not depend on it.
window.fileHandlerModule = fileHandlerModule;
window.adminModule = adminModule;
window.cookbookModule = cookbookModule;

function _isMobileChatInput() {
  return window.innerWidth <= 768;
}

function _submitChatFormDirect(form) {
  if (!form) return;
  if (form.requestSubmit) form.requestSubmit();
  else form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
}

// `B1558`. "A reply is running in this chat" — so Enter queues, the phone
// keyboard says *send*, and a line break submits. It read
// `__pantheonChatBusyUntil`, which is two facts in one global: the run's own
// window (`chat.js` `_setForegroundChatBusy`) and the chat-priority window
// `startPantheonApp` opens to hold background work back — ten seconds at
// boot, and fifteen again on every focus, press or keystroke in `#message`.
// So at ≤768 px the composer was never idle while someone typed in it: Enter
// submitted instead of breaking the line, with nothing running. The run's
// window is `__pantheonChatRunUntil` now (its ~1.2 s tail after a reply ends
// kept, which `_steerChatBusy` relies on); `__pantheonChatBusyUntil` keeps
// both, for the readers that hold background work.
function _isForegroundChatBusy() {
  const sendBtn = document.querySelector('.send-btn');
  return !!window.__pantheonChatBusy
    || Date.now() < (window.__pantheonChatRunUntil || 0)
    || !!document.querySelector('.send-btn[data-mode="streaming"], .send-btn.send-pending')
    || (sendBtn && (sendBtn.title || '').toLowerCase().includes('stop'));
}

function _shouldQueueFromMobileEnter(e, input) {
  return e.key === 'Enter'
    && !e.shiftKey
    && !e.ctrlKey
    && !e.metaKey
    && !e.altKey
    && !e.isComposing
    && _isMobileChatInput()
    && _isForegroundChatBusy()
    && !!(input && input.value && input.value.trim());
}

function _shouldQueueFromMobileLineBreak(input) {
  return _isMobileChatInput()
    && _isForegroundChatBusy()
    && !!(input && input.value && input.value.trim());
}

function _isLineBreakInputEvent(e) {
  return e
    && (e.inputType === 'insertLineBreak'
      || e.inputType === 'insertParagraph'
      || e.data === '\n');
}

function _submitMobileQueuedInput(input) {
  if (!input || !_shouldQueueFromMobileLineBreak(input)) return false;
  const now = Date.now();
  const last = Number(input.dataset.mobileQueueSubmitAt || 0);
  if (now - last < 300) return true;
  input.dataset.mobileQueueSubmitAt = String(now);
  if (chatModule && chatModule.queueStreamingComposerRequest && chatModule.queueStreamingComposerRequest()) {
    return true;
  }
  window.__pantheonQueueStreamingSubmit = now;
  const form = document.getElementById('chat-form');
  _submitChatFormDirect(form);
  return true;
}

function _syncMobileEnterKeyHint(input) {
  if (!input) return;
  const next = (_isMobileChatInput() && _isForegroundChatBusy()) ? 'send' : 'enter';
  if (input.getAttribute('enterkeyhint') !== next) input.setAttribute('enterkeyhint', next);
}

function _countLineBreaks(s) {
  return ((s || '').match(/\n/g) || []).length;
}

// `P23-07` (PERF-M-11, C-IDLE). A beat from a key, a pointer, a scroll, the
// window's focus or the tab coming forward says a person is here; the 15 s
// interval beat says only that the tab is open, `{"idle": true}`, and the
// server's gate ignores it. Until this row the interval beat was `{}` too, so a
// tab left visible held the inbox check and every scheduled run back all day.
// The two keep separate clocks: an idle beat must not use up the 12 s gap and
// swallow the key a person presses when they come back.
function initForegroundActivityHeartbeat() {
  let lastActive = 0;
  const minGapMs = 12000;
  const intervalMs = 15000;
  const post = (idle) => {
    const body = idle ? '{"idle":true}' : '{}';
    try {
      if (navigator.sendBeacon) {
        const blob = new Blob([body], { type: 'application/json' });
        if (navigator.sendBeacon('/api/activity/heartbeat', blob)) return;
      }
    } catch (_) {}
    fetch('/api/activity/heartbeat', {
      method: 'POST',
      credentials: 'same-origin',
      keepalive: true,
      headers: { 'Content-Type': 'application/json' },
      body,
    }).catch(() => {});
  };
  const send = (force = false) => {
    if (document.visibilityState === 'hidden') return;
    const now = Date.now();
    if (!force && now - lastActive < minGapMs) return;
    lastActive = now;
    post(false);
  };
  const idleBeat = () => {
    if (document.visibilityState === 'hidden') return;
    if (Date.now() - lastActive < intervalMs) return;   // a person's beat just went
    post(true);
  };
  send(true);
  window.addEventListener('focus', () => send(true));
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState !== 'hidden') send(true);
  });
  ['pointerdown', 'keydown', 'touchstart', 'scroll'].forEach(type => {
    window.addEventListener(type, () => send(false), { passive: true, capture: true });
  });
  setInterval(idleBeat, intervalMs);
}
initForegroundActivityHeartbeat();

function initRailHoverLabels() {
  const labels = {
    'rail-search-btn': 'Search',
    'rail-new-session': 'New',
    'rail-delete-session': 'Delete',
    'rail-chats': 'Chat',
    'rail-documents': 'Docs',
    'rail-assistant': 'Apollo',   // H02; the Assistant is Apollo now
    'rail-calendar': 'Calendar',
    'rail-compare': 'Compare',
    'rail-cookbook': 'Forge',
    'rail-research': 'Research',
    'rail-email': 'Email',
    'rail-gallery': 'Gallery',
    'rail-archive': 'Library',
    'rail-memory': 'Brain',
    'rail-notes': 'Notes',
    'rail-tasks': 'Tasks',
    'rail-theme': 'Theme',
    'rail-workbench': 'Workbench',   // P22-02
    'rail-agents': 'Agents',         // P24-12
    'rail-code': 'Code',             // code-ide P12
    'rail-network': 'Network',       // B2724
    'rail-boards': 'Boards',         // B2465
    'rail-settings': 'Settings',
  };
  document.querySelectorAll('#icon-rail .icon-rail-btn').forEach(btn => {
    if (btn.querySelector('.rail-hover-label')) return;
    const label = labels[btn.id] || btn.getAttribute('aria-label') || btn.getAttribute('title') || '';
    if (!label) return;
    const span = document.createElement('span');
    span.className = 'rail-hover-label';
    span.textContent = String(label).replace(/\s*\([^)]*\)\s*/g, '').trim();
    btn.appendChild(span);
  });
}

// Redirect to login on 401 from any fetch
const _origFetch = window.fetch;
window.fetch = async function(...args) {
  const res = await _origFetch.apply(this, args);
  if (res.status === 401 && !String(args[0]).includes('/api/auth/')) {
    window.location.href = '/login';
  }
  return res;
};

// Search settings


const el = uiModule.el;

// Default chat config — refreshed on every new-chat action so settings
// changes take effect immediately (previously cached once at page load and
// went stale when the user changed their default model).
let _defaultChat = null;
try {
  const cachedDefaultChat = JSON.parse(localStorage.getItem('pantheon-default-chat-cache') || 'null');
  if (cachedDefaultChat && cachedDefaultChat.endpoint_url && cachedDefaultChat.model) {
    _defaultChat = cachedDefaultChat;
    window.__pantheonDefaultChat = cachedDefaultChat;
  }
} catch (_) {}
async function _refreshDefaultChat() {
  try {
    const d = await getDefaultChat();   // `B1228`: shared with the other boot readers
    if (d && d.endpoint_url && d.model) {
      _defaultChat = d;
      try {
        window.__pantheonDefaultChat = d;
        window.__pantheonDefaultChatReason = '';
        localStorage.setItem('pantheon-default-chat-cache', JSON.stringify(d));
      } catch (_) {}
      return d;
    }
    // `D-2026-10-07-02` §1. No usable default now (none saved, or its endpoint
    // does not list it): the copy this page painted from at load must not be
    // used — it is the one place a model nothing lists could still come from.
    _defaultChat = null;
    try {
      window.__pantheonDefaultChat = null;
      window.__pantheonDefaultChatReason = String((d && d.reason) || '');
      localStorage.removeItem('pantheon-default-chat-cache');
    } catch (_) {}
    // The picker drops a pending chat it opened on that copy (`modelPicker.js`).
    try {
      document.dispatchEvent(new CustomEvent('pantheon:default-chat-unusable', {
        detail: { reason: String((d && d.reason) || '') },
      }));
    } catch (_) {}
  } catch (_) {}
  return null;
}
// Prime the cache once at load for initial paint paths that read _defaultChat
// synchronously; later reads should call _refreshDefaultChat() first.
_refreshDefaultChat();

async function _createDirectChatFromPreferredModel() {
  if (!sessionModule) return false;

  const pending = sessionModule.getPendingChat && sessionModule.getPendingChat();
  if (pending && pending.url && pending.modelId && pending.endpointId) {
    sessionModule.createDirectChat(pending.url, pending.modelId, pending.endpointId, { source: pending.source || 'manual' });
    return true;
  }

  const sessions = sessionModule.getSessions();
  const currentId = sessionModule.getCurrentSessionId();
  const current = sessions.find(s => s.id === currentId);
  if (current && current.endpoint_url && current.model && current.endpoint_id) {
    sessionModule.createDirectChat(current.endpoint_url, current.model, current.endpoint_id);
    return true;
  }

  const dc = await _refreshDefaultChat();
  if (dc) {
    sessionModule.createDirectChat(dc.endpoint_url, dc.model, dc.endpoint_id, { source: 'default' });
    return true;
  }

  const withModel = sessions.filter(s => s.endpoint_url && s.model);
  if (withModel.length > 0) {
    const last = withModel[0]; // sessions are sorted by recent
    sessionModule.createDirectChat(last.endpoint_url, last.model, last.endpoint_id);
    return true;
  }

  return false;
}

// ============================================
// EVENT LISTENERS INITIALIZATION
// ============================================
// (`B966`'s Shell rule — `shell` before `can_use_bash` — is the `shell` row of
// `TOOL_VISIBILITY` in `js/ui_visibility.js` now, `P23-03`.)

function initializeEventListeners() {
  // Chat form submission
//  document.getElementById('chat-form').addEventListener('submit', chatModule.handleChatSubmit);

  // File attachments (inside overflow menu)
  const _overflowAttach = el('overflow-attach-btn');
  if (_overflowAttach) _overflowAttach.addEventListener('click', fileHandlerModule.openPicker);
  el('file-input').addEventListener('change', async (e)=>{
    await fileHandlerModule.addFiles(Array.from(e.target.files || []));
    e.target.value = '';
    // Refocus textarea after file picker closes (mobile keyboard)
    const ta = el('message');
    if (ta) setTimeout(() => ta.focus(), 100);
  });

  // Paste handler
  window.addEventListener('paste', async (e)=>{
    if (!e.clipboardData) return;
    let changed = false;
    for (const item of e.clipboardData.items){
      if (item.kind === 'file'){
        const f = item.getAsFile();
        if (f) {
          await fileHandlerModule.addFiles([f]);
          changed = true;
        }
      }
    }
    if (changed) fileHandlerModule.renderAttachStrip();
  });

  // Message count in the header — recount on any DOM change in
  // #chat-history and write "· N msgs" next to the title. Counts top-
  // level .msg elements (one per user/assistant turn); excludes the
  // welcome screen since it isn't inside chat-history.
  const _metaCountEl = el('current-meta-count');
  const _chatHistEl = el('chat-history');
  if (_metaCountEl && _chatHistEl) {
    let _countScheduled = false;
    const _updateMsgCount = () => {
      _countScheduled = false;
      // `P23-04` (CHAT-M-22): what was said, once each — not the "Response
      // ready in …" note (`msg-system`), and not each step of one reply drawn
      // as its own bubble (`msg-continuation`). The header said "2 msgs"
      // beside a Library saying "3 msgs" for the same chat.
      const n = _chatHistEl.querySelectorAll(':scope > .msg:not(.msg-system):not(.msg-continuation)').length;
      _metaCountEl.textContent = n ? `· ${n} msg${n === 1 ? '' : 's'}` : '';
    };
    const _scheduleCount = () => {
      if (_countScheduled) return;
      _countScheduled = true;
      requestAnimationFrame(_updateMsgCount);
    };
    new MutationObserver(_scheduleCount).observe(_chatHistEl, { childList: true });
    _updateMsgCount();
  }

  // Scrolling
  el('chat-history').addEventListener('scroll', uiModule.debounce(() => {
    const box = el('chat-history');
    const atBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
    uiModule.setAutoScroll(atBottom);
  }, 100));
  // Close all footer popups immediately on any scroll. `B1295`: each through
  // its own dismiss (`dismissOrRemove`), never a bare `.remove()` — the ···
  // menu is on the Escape stack (`bindMenuDismiss`), and removed without it
  // its entry stayed until the next click, so the next Escape "closed" a menu
  // already gone and went no further: a window open behind stayed open.
  //
  // Performance (2026-12-23). While a reply streams the history scrolls itself
  // every frame, and this asked the whole page (two searches of ~30,000
  // nodes) on each of those scrolls: 250 ms of a 10 s reply in the shell's
  // browser probe. Every one of these popups is a child of `<body>`
  // (`chatRenderer.js` appends each there), so the body's own children are
  // where to look, and the pills are only reset when a popup was there to
  // close.
  function _sweepChatScrollPopups() {
    const open = [];
    for (const child of document.body.children) {
      const c = child.classList;
      if (c.contains('ctx-popup') || c.contains('memory-used-detail') || c.contains('msg-overflow-menu')) open.push(child);
    }
    if (!open.length) return;
    open.forEach(p => dismissOrRemove(p));
    document.querySelectorAll('.memory-used-pill').forEach(p => { p._openDetail = null; });
  }
  el('chat-history').addEventListener('scroll', _sweepChatScrollPopups, { passive: true });

  el('chat-history').addEventListener('wheel', (e) => {
    // Only disable auto-scroll when user scrolls UP (deltaY < 0)
    if (e.deltaY < 0) uiModule.setAutoScroll(false);
  });
  let _touchThrottled = false;
  el('chat-history').addEventListener('touchmove', () => {
    if (_touchThrottled) return;
    _touchThrottled = true;
    uiModule.setAutoScroll(false);
    requestAnimationFrame(() => { _touchThrottled = false; });
  }, { passive: true });

  // Internal #session-id links from AI search results
  el('chat-history').addEventListener('click', (e) => {
    const link = e.target.closest('a.chat-link');
    if (!link) return;
    const href = link.getAttribute('href');
    if (href && href.startsWith('#') && sessionModule) {
      e.preventDefault();
      sessionModule.selectSession(href.slice(1));
    }
  });

  // Export dropdown button
  const exportDlBtn = el('export-dl-btn');
  // ── Unified popup dismissal ──
  // Lightweight popups (header dropdowns, kebab menus, pickers) should vanish
  // on any "other action" — opening the sidebar, opening a tool window, etc.
  // Each popup used to wire its own outside-click/Escape close but missed
  // non-click actions. closeAllPopups() centralizes it: toggled menus drop
  // their `.open`; ephemeral body-appended menus are removed. Full modals/
  // windows are deliberately NOT touched here — those close via their own
  // controls.
  window.closeAllPopups = function closeAllPopups(except) {
    document.querySelectorAll(
      '.export-dropdown-menu.open, .overflow-menu.open, .model-picker-menu.open, .doc-overflow-menu.open'
    ).forEach(m => { if (m !== except) m.classList.remove('open'); });
    // `B1295`: through each menu's own dismiss, which takes it off the Escape
    // stack too (a bare `.remove()` stranded the ··· menu's entry there).
    document.querySelectorAll(
      '.skill-kebab-menu, .note-reminder-menu, .task-dropdown, .doclib-card-dropdown, .email-card-dropdown, .msg-overflow-menu'
    ).forEach(m => { if (m !== except) dismissOrRemove(m); });
  };
  // Window-opening / nav controls (rail buttons, sidebar tool rows + session
  // rows, section headers) count as "other actions" — dismiss popups when one
  // is clicked. Bubble phase so it runs after the control's own handler (the
  // window is already opening; we just clear stray popups). Popup triggers
  // themselves aren't these selectors, so toggles aren't broken.
  document.addEventListener('click', (e) => {
    if (e.target.closest('.icon-rail-btn, #sidebar .list-item, .section-header-flex')) {
      window.closeAllPopups();
    }
  });

  const exportMenu = el('export-dropdown-menu');
  if (exportDlBtn && exportMenu) {
    // Lifted above the tool windows while open (it used to open under them),
    // right-aligned under the ⋯ as before and kept inside the page
    // (`floatPlace.js`).
    bindFloat(exportDlBtn, exportMenu, { gap: 4, align: 'end' });
    exportDlBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      if (exportMenu.classList.contains('open')) {
        exportMenu.classList.remove('open');
      } else {
        // Move menu to body so it's not affected by ancestor transforms
        if (exportMenu.parentElement !== document.body) document.body.appendChild(exportMenu);
        const rect = exportDlBtn.getBoundingClientRect();
        exportMenu.style.top = (rect.bottom + 4) + 'px';
        exportMenu.style.left = 'auto';
        exportMenu.style.right = (window.innerWidth - rect.right) + 'px';
        exportMenu.classList.add('open');
        // Kept on screen: on a phone the ⋯ sits clear of the edge, and the
        // 343px menu right-aligned to it ran off the left side below 405px.
        const fit = Math.min(window.innerWidth - rect.right, window.innerWidth - exportMenu.offsetWidth - 8);
        exportMenu.style.right = Math.max(8, fit) + 'px';
      }
    });
    document.addEventListener('click', () => exportMenu.classList.remove('open'));
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && exportMenu.classList.contains('open')) {
        exportMenu.classList.remove('open');
      }
    });
    // Opening the sidebar should dismiss any open popup. Many code paths open
    // the sidebar (toggle button, swipe, keyboard, rail), so watch its class
    // for a hidden→visible transition rather than hooking each one.
    const _sidebarEl = el('sidebar');
    if (_sidebarEl) {
      let _wasHidden = _sidebarEl.classList.contains('hidden');
      new MutationObserver(() => {
        const nowHidden = _sidebarEl.classList.contains('hidden');
        if (_wasHidden && !nowHidden) window.closeAllPopups();
        _wasHidden = nowHidden;
      }).observe(_sidebarEl, { attributes: true, attributeFilter: ['class'] });
    }
    // Clicking session name also opens dropdown
    const currentMeta = el('current-meta');
    if (currentMeta) {
      currentMeta.style.cursor = 'pointer';
      currentMeta.addEventListener('click', (e) => {
        e.stopPropagation();
        exportDlBtn.click();
      });
    }
  }

  /**
   * `B1320`. The whole chat, from the server, in one of the formats
   * `GET /api/session/{sid}/export` writes (`md`, `txt`, `json`, `html`).
   *
   * The Export menu built its own transcript out of `#chat-history`, and the
   * chat renders a page at a time (`sessions.js`: 24 messages on a desktop, 8
   * on a phone), so every item exported that page — the owner's *"it only
   * exports 1 page … never the FULL chat"*. The server has the whole of
   * `session.history`; this is how the menu asks for it. Returns the text, or
   * `null` when there is nothing to ask about or the server refused — the
   * caller then falls back to the rendered page rather than exporting nothing.
   */
  async function _fetchWholeChat(fmt) {
    const sessionId = sessionModule.getCurrentSessionId();
    if (!sessionId) return null;
    try {
      const res = await fetch(`${API_BASE}/api/session/${sessionId}/export?fmt=${encodeURIComponent(fmt)}`);
      if (!res.ok) return null;
      const text = await res.text();
      return text.trim() ? text : null;
    } catch (err) {
      console.warn('Whole-chat export failed; falling back to the page:', err);
      return null;
    }
  }

  // Serialize the current chat history into a plain-text transcript.
  // Includes user messages, assistant rounds, and agent tool calls in DOM order.
  //
  // `B1320`: this reads the rendered page, which is one page of the chat, so
  // it is the fallback for when the server cannot be reached — never the
  // export itself. `_fetchWholeChat` is the export.
  function _serializeChatTranscript() {
    const box = document.getElementById('chat-history');
    if (!box) return '';
    const parts = [];
    // `B1321`. One turn, one entry. A multi-round agent turn draws more than
    // one bubble, and `chat.js` writes the turn's whole text onto the bubble
    // the footer ends up under as well as onto the first one, so Copy and TTS
    // work there (`chat.js` ~`:5443`). A walk that reads `dataset.raw` off
    // every bubble therefore wrote one reply out twice, byte for byte, under
    // two model headings — measured in the owner's own export
    // (`/work/notes/owner-shots/2026-10-09-osrs-chat-export.md`, lines 52-76
    // and 78-102). The copy says it is a copy (`data-raw-echo`), and a copy of
    // something already written out adds nothing. It is still written when
    // nothing else carried it, so a turn can never be lost to this.
    const written = new Set();
    // `B1334` (fx6-export). The reasoning a reply's folds hold — one part per
    // step when the turn's fold holds its steps (`.thinking-round`, `B1247`),
    // else the fold's whole text — read off the page as the person sees it.
    // This fallback read no fold at all, so *Copy Chat* with the server out of
    // reach lost every turn's thinking; it is what somebody reads, so it says
    // what the server's export says (`[THINKING step i]`, `session_routes`).
    const reasoningOf = (bubble) => {
      const out = [];
      for (const fold of bubble.querySelectorAll('.thinking-section')) {
        const inner = fold.querySelector('.thinking-content-inner');
        if (!inner) continue;
        const rounds = inner.querySelectorAll('.thinking-round');
        for (const part of (rounds.length ? rounds : [inner])) {
          const said = String(part.innerText || part.textContent || '').trim();
          if (said) out.push(said);
        }
      }
      return out;
    };
    for (const child of box.children) {
      if (child.classList?.contains('msg')) {
        const isUser = child.classList.contains('msg-user');
        let label;
        if (isUser) {
          label = 'User';
        } else {
          const roleEl = child.querySelector('.role');
          const ts = roleEl?.querySelector('.role-timestamp');
          let raw = roleEl ? roleEl.textContent : '';
          if (ts) raw = raw.replace(ts.textContent, '');
          label = (raw || '').trim() || 'Assistant';
        }
        const body = child.querySelector('.body');
        // Prefer dataset.raw (original markdown) over innerText (rendered HTML as text)
        // to avoid extra newlines and formatting artifacts. Raw text lives on
        // the outer .msg in the main renderer; keep body.dataset.raw as a legacy
        // fallback for older/reused render paths.
        const text = (child.dataset?.raw || body?.dataset?.raw || body?.innerText || body?.textContent || '').trim();
        if (!text) continue;
        if (child.dataset?.rawEcho === '1' && written.has(text)) continue;
        written.add(text);
        const thoughts = isUser ? [] : reasoningOf(child);
        if (!thoughts.length) { parts.push(`${label}: ${text}`); continue; }
        // The folds are the reasoning: the raw text's own `<think>` copy of it
        // is not written a second time.
        const reply = text.replace(/<(think|thinking)(?:\s[^>]*)?>[\s\S]*?<\/\1>\s*/gi, '').trim();
        const blocks = thoughts.map((t, i) => `[THINKING${thoughts.length > 1 ? ` step ${i + 1}` : ''}]\n${t}`);
        if (reply) blocks.push(reply);
        parts.push(`${label}: ${blocks.join('\n\n')}`);
      } else if (child.classList?.contains('agent-thread')) {
        const lines = ['[Tool calls]'];
        for (const n of child.querySelectorAll('.agent-thread-node')) {
          const tool = n.querySelector('.agent-thread-tool')?.textContent?.trim() || 'tool';
          const cmd = n.querySelector('.agent-thread-cmd')?.textContent?.trim() || '';
          const output = n.querySelector('.agent-tool-output pre')?.textContent?.trim() || '';
          const status = n.classList.contains('error') ? 'failed' : 'done';
          let line = `- ${tool} [${status}]`;
          if (cmd) line += `\n  cmd: ${cmd}`;
          // `B1334`: all of it. The cap (2,000 characters and `…`) was a
          // context window's; the clipboard is not one.
          if (output) line += `\n  out: ${output}`;
          lines.push(line);
        }
        parts.push(lines.join('\n'));
      }
    }
    return parts.join('\n\n');
  }

  // Export: Copy all messages
  const exportCopyBtn = el('export-copy-btn');
  if (exportCopyBtn) {
    exportCopyBtn.addEventListener('click', async (e) => {
      e.stopPropagation();
      exportMenu.classList.remove('open');
      // `B1320`: the whole chat with its reasoning and tool calls, not the
      // page on screen. The rendered page is the fallback.
      const transcript = (await _fetchWholeChat('txt')) || _serializeChatTranscript();
      // A new/empty chat has nothing to copy — don't write an empty string and
      // falsely report "Copied".
      if (!transcript.trim()) { uiModule.showToast('Nothing to copy yet'); return; }
      await uiModule.copyToClipboard(transcript);
    });
  }

  // Export: download the whole chat as a file (`B1320`).
  // The server's four formats existed and only `/export` in the composer could
  // reach them; this is the same route, from the menu the owner was using.
  // `P7-11a`: and all four of them — the row is Markdown, as it was, and its
  // `.md` `.txt` `.json` `.html` buttons are each format by name. One listener
  // on the row reads which was pressed.
  const exportFileBtn = el('export-file-btn');
  if (exportFileBtn) {
    exportFileBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      exportMenu.classList.remove('open');
      const sessionId = sessionModule.getCurrentSessionId();
      if (!sessionId) { uiModule.showToast('Nothing to export yet'); return; }
      const picked = e.target && e.target.closest ? e.target.closest('[data-fmt]') : null;
      const fmt = (picked && exportFileBtn.contains(picked) && picked.dataset.fmt) || 'md';
      // An attachment response: the browser saves it, nothing navigates.
      const a = document.createElement('a');
      a.href = `${API_BASE}/api/session/${sessionId}/export?fmt=${encodeURIComponent(fmt)}`;
      a.rel = 'noopener';
      document.body.appendChild(a);
      a.click();
      a.remove();
    });
  }

  // Export menu: Compact current chat context
  const exportCompactBtn = el('export-compact-btn');
  if (exportCompactBtn) {
    exportCompactBtn.addEventListener('click', async (e) => {
      e.stopPropagation();
      exportMenu.classList.remove('open');
      if (window.compactCurrentChatContext) {
        await window.compactCurrentChatContext();
      } else {
        uiModule.showError('Compact action is not ready yet');
      }
    });
  }

  /**
   * `B1320`. Print the whole chat.
   *
   * `window.print()` prints the page, and the page holds one page of the chat,
   * so the PDF held that. The server's `fmt=html` export is the whole
   * conversation — reasoning and tool calls included — as a self-contained
   * document with its own print styles, so it goes into a frame of its own and
   * that frame is what prints. Returns false when the server could not be
   * asked, so the caller can fall back to printing the page.
   */
  async function _printWholeChat(sessionName) {
    const html = await _fetchWholeChat('html');
    if (!html) return false;
    // `B1333`: the frame is `printFrame.js`' — a document's *Print as PDF*
    // prints through the same one.
    return printHtmlInFrame(html, { id: 'export-print-frame', title: sessionName });
  }

  // Export: PDF
  const exportPdfBtn = el('export-pdf-btn');
  if (exportPdfBtn) {
    exportPdfBtn.addEventListener('click', async (e) => {
      e.stopPropagation();
      exportMenu.classList.remove('open');
      const meta = sessionModule.getSessions().find(s => s.id === sessionModule.getCurrentSessionId());
      const sessionName = meta ? meta.name : 'Pantheon Chat';
      // `B1320`: the whole chat first; the page only if the server refused.
      if (await _printWholeChat(sessionName)) return;
      const originalTitle = document.title;
      document.title = sessionName;
      const chatHistory = document.getElementById('chat-history');
      if (chatHistory) chatHistory.dataset.printTitle = sessionName;
      document.querySelectorAll('#chat-history details:not([open])').forEach(d => {
        d.setAttribute('open', '');
        d.dataset.printOpened = '1';
      });
      window.print();
      document.title = originalTitle;
      document.querySelectorAll('#chat-history details[data-print-opened]').forEach(d => {
        d.removeAttribute('open');
        d.removeAttribute('data-print-opened');
      });
    });
  }

  // Export: Save to Docs
  const exportDocBtn = el('export-doc-btn');
  if (exportDocBtn) {
    exportDocBtn.addEventListener('click', async (e) => {
      e.stopPropagation();
      exportMenu.classList.remove('open');
      try {
        const sessionId = sessionModule.getCurrentSessionId();
        // `B1320`: the whole chat as markdown, reasoning and tool calls
        // included — this is the door the owner went through ("i had to 'save
        // to documents'"), and it saved the page it could see.
        const texts = (await _fetchWholeChat('md')) || _serializeChatTranscript();
        const meta = sessionModule.getSessions().find(s => s.id === sessionId);
        const title = meta?.name || 'Untitled';
        const res = await fetch(`${API_BASE}/api/document`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ session_id: sessionId, title, content: texts }),
        });
        if (!res.ok) throw new Error('Failed');
        const doc = await res.json();
        if (documentModule) documentModule.loadDocument(doc.id);
        uiModule.showToast('Saved to documents');
      } catch (err) {
        console.error('Save to docs failed:', err);
        uiModule.showError('Failed to save to documents');
      }
    });
  }

  // Export menu: Delete current chat
  const exportDeleteBtn = el('export-delete-btn');
  if (exportDeleteBtn) {
    exportDeleteBtn.addEventListener('click', async (e) => {
      e.stopPropagation();
      exportMenu.classList.remove('open');
      if (sessionModule?.deleteCurrentSessionFromTopMenu) {
        await sessionModule.deleteCurrentSessionFromTopMenu();
      }
    });
  }

  // Rename session from top bar
  const exportRenameBtn = el('export-rename-btn');
  if (exportRenameBtn) {
    exportRenameBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      exportMenu.classList.remove('open');
      let sid = sessionModule.getCurrentSessionId();
      // A brand-new chat has no session id yet — still allow renaming if there's
      // a pending chat (we materialize it on commit so the name sticks).
      const hasPending = sessionModule.hasPendingChat && sessionModule.hasPendingChat();
      if (!sid && !hasPending) return;
      const meta = sid ? sessionModule.getSessions().find(s => s.id === sid) : null;
      const currentName = meta?.name || '';
      const metaEl = el('current-meta');
      if (!metaEl) return;

      // Replace title with an input
      const input = document.createElement('input');
      input.type = 'text';
      input.value = currentName;
      input.className = 'session-rename-input';
      input.style.cssText = 'font-size:inherit;background:transparent;border:none;border-bottom:1px solid var(--accent, var(--red));color:var(--fg);outline:none;width:100%;padding:0;';
      // `B1530`: what the header held is put back as nodes, not as its text. A
      // fork's header is the drawn fork beside the name (`paintChatName`), and
      // an SVG has no text, so restoring `textContent` dropped the mark on
      // Escape or an unchanged name — until the next chat switch repainted it.
      const origNodes = [...metaEl.childNodes];
      const restore = () => metaEl.replaceChildren(...origNodes);
      metaEl.textContent = '';
      metaEl.appendChild(input);
      input.focus();
      input.select();

      const commit = async () => {
        const newName = input.value.trim();
        if (newName && newName !== currentName) {
          // Materialize a pending (new) chat first so it has an id to rename.
          if (!sid && sessionModule.materializePendingSession) {
            try { await sessionModule.materializePendingSession(); sid = sessionModule.getCurrentSessionId(); } catch (_) {}
          }
          if (!sid) { sessionModule.paintChatName(metaEl, newName); return; }
          const fd = new FormData();
          fd.append('name', newName);
          await fetch(`${API_BASE}/api/session/${sid}`, { method: 'PATCH', body: fd });
          const _m = sessionModule.getSessions().find(s => s.id === sid);
          if (_m) _m.name = newName;
          sessionModule.paintChatName(metaEl, newName);   // `B1530`: a fork keeps its drawn mark
          uiModule.showToast('Renamed');
          sessionModule.loadSessions();
        } else {
          restore();
        }
      };
      input.addEventListener('blur', commit);
      input.addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter') { ev.preventDefault(); input.blur(); }
        if (ev.key === 'Escape') { input.removeEventListener('blur', commit); restore(); }
      });
    });
  }

  // Custom preset modal handlers
  const closeCustomPreset = el('close-custom-preset');
  const cancelCustomPreset = el('cancel-custom-preset');
  const saveCustomPreset = el('save-custom-preset');

  if (closeCustomPreset) {
    closeCustomPreset.addEventListener('click', () => {
      el('custom-preset-modal').classList.add('hidden');
    });
  }

  if (cancelCustomPreset) {
    cancelCustomPreset.addEventListener('click', () => {
      el('custom-preset-modal').classList.add('hidden');
    });
  }

  if (saveCustomPreset) {
    saveCustomPreset.addEventListener('click', async () => {
      // Skip character save when Group tab is active — group.js handles it
      const activeTab = document.querySelector('.preset-tab.active');
      if (activeTab && activeTab.dataset.chartab === 'group') return;
      await presetsModule.saveCustomPreset(uiModule.showToast, uiModule.showError);
    });
  }

  // Settings dropdown removed — items are now inline in sidebar section

  


  // `P23-01`. A second Escape arbiter lived here: a bubble-phase listener that
  // closed a fixed list of windows in a fixed order — Tasks before the Brain on
  // top of it — with no text-field guard, so Escape typed in a Tasks field
  // removed the window and the draft with it (NAV-M-2, NAV-M-3, NAV-M-6). Its
  // rules moved, once each, into the one arbiter in `ui.js`: the memory inline
  // edit and the Compare scoreboard (`peelInnerLayer`), the palette and the
  // confirm dialog (they answer their own Escape), the model picker, the
  // Gallery editor, and the document pane to its chip. Calendar's own layers
  // are on the Escape stack. Escape on the Compare picker closes it through its
  // own ×, which now returns to the chat (NAV-M-5).

  // ── Shared modal dismiss helper ──
  const _modalSidebarMap = {
    'memory-modal': null,
    'theme-modal': null,
  };
  // `B1276`, `P9-14`: two ids that named windows nothing drew are gone from here.
  const _dynamicModalIds = ['doclib-modal', 'gallery-modal', 'tasks-modal'];
  function dismissModal(modal) {
    if (!modal || modal.classList.contains('hidden')) return;
    if (modal.id === 'gallery-modal') {
      const editor = document.getElementById('gallery-editor-container');
      const editing = !!window.__galleryEditLive || !!(
        editor &&
        getComputedStyle(editor).display !== 'none' &&
        editor.querySelector('.gallery-editor')
      );
      if (editing) return;
    }
    const content = modal.querySelector('.modal-content') || modal.querySelector('#theme-popup');
    if (content && !content.classList.contains('modal-closing')) {
      content.classList.remove('sheet-ready');
      content.style.transform = '';
      content.style.transition = '';
      content.classList.add('modal-closing');
      // `B1567`. The animation's end or a 250 ms fallback, whichever is
      // first, and once: a fallback that won used to leave the `animationend`
      // listener behind, and the window's next OPENING animation fired it and
      // shut the window again (`whenShut`).
      whenShut(content, () => {
        if (_dynamicModalIds.includes(modal.id)) {
          if (modal.parentElement) modal.remove();
        } else {
          modal.classList.add('hidden');
          content.classList.remove('modal-closing');
        }
      });
    } else {
      if (content) content.classList.remove('sheet-ready');
      if (_dynamicModalIds.includes(modal.id)) modal.remove();
      else modal.classList.add('hidden');
    }
  }

  // Click outside modal content → close modal
  document.addEventListener('click', (e) => {
    if (uiModule.isTouchInsideModal()) return; // suppress synthetic events from touch scrolling
    const modal = e.target.closest('.modal');
    if (!modal || modal.classList.contains('hidden')) return;
    if (e.target.closest('.modal-content')) return;
    dismissModal(modal);
  });

  // Mobile bottom-sheet swipe-to-dismiss is handled by ui.js (header-only)

  // ── Helper: start a fresh chat (deselect current, clear history, show welcome) ──
  function _startFreshChat() {
    try {
      const prevId = sessionModule && sessionModule.getCurrentSessionId ? sessionModule.getCurrentSessionId() : null;
      if (chatModule && chatModule.detachCurrentStream) chatModule.detachCurrentStream(prevId);
      else if (chatModule && chatModule.abortCurrentRequest) chatModule.abortCurrentRequest();
    } catch (e) {
      console.warn('fresh chat stream detach failed:', e);
    }
    if (sessionModule) sessionModule.setCurrentSessionId(null);
    const box = el('chat-history');
    if (box) box.innerHTML = '';
    if (chatModule && chatModule.showWelcomeScreen) {
      chatModule.showWelcomeScreen();
    }
    // Close document panel if open
    if (documentModule && documentModule.closePanel) documentModule.closePanel();
    if (researchPanelModule && researchPanelModule.isOpen()) researchPanelModule.closePanel();
    if (typeof updatePlusDot === 'function') updatePlusDot();
    // Clear character/persona
    if (presetsModule && presetsModule.deactivateCharacter) presetsModule.deactivateCharacter();
    // `B481`, the owner's call (`D-2026-10-26-01` §10): Agent or Chat is the
    // person's, and a new chat keeps the one they were in — it is not reset.
  }

  /** Sync Research indicator button + overflow + tool sidebar active state. */
  function _syncResearchIndicator(active) {
    const btn = el('research-toggle-btn');
    const toolBtn = el('tool-research-btn');
    const chk = el('research-toggle');
    if (btn) {
      btn.style.display = active ? '' : 'none';
      btn.classList.toggle('active', active);
    }
    if (toolBtn) toolBtn.classList.toggle('active', active);
    if (chk) chk.checked = active;
    // Research disables shell access
    const bashChk = el('bash-toggle');
    const bashBtn = el('bash-toggle-btn');
    if (active) {
      if (bashChk && bashChk.checked) {
        bashChk.checked = false;
        if (bashBtn) bashBtn.classList.remove('active');
        saveToolPref('bash', (loadToggleState().mode || 'chat'), false);
      }
    }
    const s = loadToggleState(); s.research = active; saveToggleState(s);
    updatePlusDot();
    document.dispatchEvent(new CustomEvent('overflow-state-change'));
  }

  /** Sync Group Chat indicator button + overflow. */
  function _syncGroupIndicator(active) {
    const btn = el('group-toggle-btn');
    const chk = el('group-toggle');
    if (btn) {
      btn.style.display = active ? '' : 'none';
      btn.classList.toggle('active', active);
    }
    if (chk) chk.checked = active;
    // Hide/show model picker
    const _mpw = el('model-picker-wrap');
    if (_mpw) _mpw.style.display = active ? 'none' : '';
    // Mutual exclusion: group disables research + web search
    if (active) {
      _syncResearchIndicator(false);
      const _webChk = el('web-toggle');
      if (_webChk && _webChk.checked) {
        _webChk.checked = false;
        saveToolPref('web', (loadToggleState().mode || 'chat'), false);
      }
    }
    const s = loadToggleState(); s.group = active; saveToggleState(s);
    updatePlusDot();
    document.dispatchEvent(new CustomEvent('overflow-state-change'));

    // Update welcome screen for research mode
    const ws = el('welcome-screen');
    const welcomeName = document.querySelector('.welcome-name');
    const welcomeSub = el('welcome-sub');
    const tipEl = el('welcome-tip');
    const _resIco = '<svg class="welcome-boat" style="position:relative;top:0.5px;" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/><line x1="11" y1="8" x2="11" y2="14"/><line x1="8" y1="11" x2="14" y2="11"/></svg>';
    if (active) {
      if (welcomeName) {
        if (!welcomeName.dataset.researchOrigHtml) welcomeName.dataset.researchOrigHtml = welcomeName.innerHTML;
        welcomeName.innerHTML = _resIco + 'Deep Research';
      }
      if (welcomeSub) {
        if (!welcomeSub.dataset.researchOrigText) welcomeSub.dataset.researchOrigText = welcomeSub.textContent;
        welcomeSub.textContent = 'Deep multi-step research with source gathering and synthesis.';
      }
      if (tipEl) {
        if (!tipEl.dataset.researchOrigTip) tipEl.dataset.researchOrigTip = tipEl.textContent;
        tipEl.textContent = '';
        tipEl.style.display = 'none';
      }
      // Hide Nobody toggle during research mode
      const _incBtn = el('incognito-btn');
      if (_incBtn) { _incBtn.dataset.researchOrigDisplay = _incBtn.style.display; _incBtn.style.display = 'none'; }
      // Close document panel if open
      if (window.documentModule && window.documentModule.isPanelOpen()) {
        window.documentModule.closePanel();
      }
    } else {
      if (welcomeName && welcomeName.dataset.researchOrigHtml) {
        welcomeName.innerHTML = welcomeName.dataset.researchOrigHtml;
        delete welcomeName.dataset.researchOrigHtml;
      }
      if (welcomeSub && welcomeSub.dataset.researchOrigText) {
        welcomeSub.textContent = welcomeSub.dataset.researchOrigText;
        delete welcomeSub.dataset.researchOrigText;
      }
      if (tipEl && tipEl.dataset.researchOrigTip) {
        tipEl.textContent = tipEl.dataset.researchOrigTip;
        tipEl.style.opacity = '';
        tipEl.style.display = '';
        delete tipEl.dataset.researchOrigTip;
      }
      // Restore Nobody toggle
      const _incBtn2 = el('incognito-btn');
      if (_incBtn2 && _incBtn2.dataset.researchOrigDisplay !== undefined) {
        _incBtn2.style.display = _incBtn2.dataset.researchOrigDisplay;
        delete _incBtn2.dataset.researchOrigDisplay;
      }
    }
    if (ws) { ws.style.animation = 'none'; ws.offsetHeight; ws.style.animation = 'welcome-enter 0.3s ease-out both'; }
  }

  // ── Close compare if active (used by all tool/sidebar activations) ──
  // Returns true if compare was active, and the caller returns early: Compare
  // goes back to the chat it was opened from (`P23-01`; it reloaded the page).
  function _closeCompareIfActive() {
    if (compareModule && compareModule.isActive()) {
      compareModule.deactivate(true);
      return true;
    }
    return false;
  }

  // ── Tools section click handlers ──
  // `P23-01` (NAV-M-5, NAV-U-9, CHAT-U-2, CHAT-M-12). Compare emptied the chat
  // you were in BEFORE its picker opened — `_startFreshChat()` ran first — so
  // cancelling the picker left an empty new chat, and leaving Compare reloaded
  // the page onto `/`. The picker now opens over the chat; the fresh chat is
  // made only when a comparison starts (`beforeBuild`), and leaving it returns
  // to the chat you came from (`compare/index.js`, `returnTo`).
  const toolCompareBtn = el('tool-compare-btn');
  if (toolCompareBtn) {
    toolCompareBtn.addEventListener('click', () => {
      if (compareModule) {
        if (compareModule.isActive()) {
          // A door raises, never closes (NAV-M-7): Compare is left from its
          // own header's ×, which returns to the chat.
          return;
        }
        if (WindowManager.windowState('compare-model-overlay') !== 'closed') {
          WindowManager.showWindow('compare-model-overlay');
          return;
        }
        const returnTo = sessionModule && sessionModule.getCurrentSessionId
          ? sessionModule.getCurrentSessionId() : null;
        compareModule.toggleMode({
          returnTo,
          beforeBuild: () => {
            // Close other exclusive tools before the comparison takes the chat.
            const resChk = el('research-toggle');
            if (resChk && resChk.checked) _syncResearchIndicator(false);
            _startFreshChat();
          },
        });
      }
    });
  }

  // `P23-01` (NAV-M-7). A door's second press closed Calendar, Gallery, Notes,
  // Tasks, the Workbench and Research and did nothing to the rest. Every door
  // now raises: closed → opens, minimized → restores (the capture-phase click in
  // `modalManager.js`), open → comes to the top. × closes; `_` minimizes.
  const _raiseIfOpen = (id) => {
    if (WindowManager.windowState(id) === 'closed') return false;
    WindowManager.showWindow(id);
    return true;
  };

  const toolResearchBtn = el('tool-research-btn');
  if (toolResearchBtn) {
    toolResearchBtn.addEventListener('click', () => {
      if (researchPanelModule.isOpen() && _raiseIfOpen('research-overlay')) return;
      researchPanelModule.openPanel();
    });
  }

  // ── Forge modal toggle ──
  const toolCookbookBtn = el('tool-cookbook-btn');
  if (toolCookbookBtn) {
    toolCookbookBtn.addEventListener('click', async () => {
      if (!cookbookModule) return;
      // Try minimized→restore or open→minimize via the manager first
      const Modals = await import('./js/modalManager.js?v=20261009census');
      if (Modals.toggle('cookbook-modal')) return;
      if (_raiseIfOpen('cookbook-modal')) return;
      // Not registered yet → fresh open
      cookbookModule.open();
    });
  }

  // Gallery tool button
  const toolGalleryBtn = el('tool-gallery-btn');
  if (toolGalleryBtn) {
    toolGalleryBtn.addEventListener('click', async () => {
      if (!galleryModule) return;
      const Modals = await import('./js/modalManager.js?v=20261009census');
      if (Modals.toggle('gallery-modal')) return;
      if (galleryModule.isGalleryOpen() && _raiseIfOpen('gallery-modal')) return;
      galleryModule.openGallery();
    });
  }

  // Tasks tool button
  const toolTasksBtn = el('tool-tasks-btn');
  if (toolTasksBtn) {
    toolTasksBtn.addEventListener('click', () => {
      if (tasksModule) {
        if (tasksModule.isTasksOpen() && _raiseIfOpen('tasks-modal')) return;
        tasksModule.openTasks();
      }
    });
  }

  // `P22-02`. The Workbench's own door: the last row of the sidebar's Tools,
  // which `#rail-workbench` presses (`_railToolMap`) — the rail is hidden
  // whenever the sidebar is open, so a rail-only door is one a person with the
  // default layout never sees (measured in Chromium at 1400px). ⋮ → Workflow
  // on a task card is the other way in. A toggle like Calendar's: a minimized
  // window comes back, an open one closes, a closed one opens. The module is
  // fetched on first press, and the schedule words it puts on a step are the
  // Tasks window's own (`tasks.js:_scheduleLabel`).
  const toolWorkbenchBtn = el('tool-workbench-btn');
  if (toolWorkbenchBtn) {
    toolWorkbenchBtn.addEventListener('click', async () => {
      const Modals = await import('./js/modalManager.js?v=20261009census');
      if (Modals.toggle('workbench-modal')) return;
      try {
        const wb = await import('./js/workbench/workbench.js');
        if (wb.isWorkbenchOpen() && _raiseIfOpen('workbench-modal')) return;
        wb.openWorkbench({ describeTrigger: tasksModule && tasksModule.scheduleLabel });
      } catch (err) {
        console.error('The Workbench did not load:', err);
        uiModule.showError('The Workbench did not load. Reload the page and try again.');
      }
    });
  }

  // `B3000`. What takes a full page down: another tile, its Close, Escape, and any
  // other address (`pantheon:address`, which each page below follows, also when
  // it is left before it was up).
  initPages();

  // `code-ide` P12 (`B2332`). Code as its own page, at `#/code` (and
  // `#/code/<project>/<file>`). The sidebar's Code and `#rail-code` open it as a
  // new entry, so Back returns to the chat; the page seats the one Code window
  // (`codePage.js`). The module is fetched only when the address asks for it.
  const _codePage = () => import('./js/codePage.js').then((m) => m.codePage());
  const _onCodeRoute = () => /^#\/code(\/|$)/.test(window.location.hash);
  const _codePaged = () => document.documentElement.classList.contains('code-paged');
  const _routeCode = () => _codePage().then((p) => p.route()).catch((err) => {
    console.error('The Code page did not load:', err);
    uiModule.showError('The Code page did not load. Reload the page and try again.');
  });
  document.addEventListener('pantheon:address', (e) => { if (_onCodeRoute() || _codePaged() || e.detail.was.startsWith('#/code')) _routeCode(); });
  if (_onCodeRoute()) _routeCode();
  const toolCodeBtn = el('tool-code-btn');
  if (toolCodeBtn) toolCodeBtn.addEventListener('click', () => { _codePage().then((p) => p.go()).catch(() => _routeCode()); });

  // `B2724`. Network, the page a person draws their machines on and Apollo works
  // from, at `#/network`. A page as Code is one: Back returns to the chat, and
  // the module is fetched only when the address asks for it.
  const _networkPage = () => import('./js/networkPage.js').then((m) => m.networkPage());
  const _onNetworkRoute = () => /^#\/network(\/|$)/.test(window.location.hash);
  const _networkPaged = () => document.documentElement.classList.contains('network-paged');
  const _routeNetwork = () => _networkPage().then((p) => p.route()).catch((err) => {
    console.error('The Network page did not load:', err);
    uiModule.showError('The Network page did not load. Reload the page and try again.');
  });
  document.addEventListener('pantheon:address', (e) => { if (_onNetworkRoute() || _networkPaged() || e.detail.was.startsWith('#/network')) _routeNetwork(); });
  if (_onNetworkRoute()) _routeNetwork();
  const toolNetworkBtn = el('tool-network-btn');
  if (toolNetworkBtn) toolNetworkBtn.addEventListener('click', () => { _networkPage().then((p) => p.go()).catch(() => _routeNetwork()); });

  // Pantheon Boards (`B2465`). Apollo first: with Apollo's page up, the
  // sidebar's Boards and `#rail-boards` open the board in Apollo's deck; from
  // anywhere else they open Boards as its own page at `#/boards`
  // (`boardsPage.js`), which has a switch back to Apollo. Fetched on first use.
  const _boardsPage = () => import('./js/boardsPage.js').then((m) => m.boardsPage());
  const _onBoardsRoute = () => /^#\/boards(\/|$)/.test(window.location.hash);
  const _boardsPaged = () => document.documentElement.classList.contains('boards-paged');
  const _routeBoards = () => _boardsPage().then((p) => p.route()).catch((err) => {
    console.error('The Boards page did not load:', err);
    uiModule.showError('The Boards page did not load. Reload the page and try again.');
  });
  document.addEventListener('pantheon:address', (e) => { if (_onBoardsRoute() || _boardsPaged() || e.detail.was.startsWith('#/boards')) _routeBoards(); });
  if (_onBoardsRoute()) _routeBoards();
  // `B2681`. An Autopilot notice opens Settings → Host access, where its
  // window is, then drops its own address so a reload does not reopen it.
  const _routeAutopilot = () => {
    if (!/^#\/autopilot\/[0-9a-f]{32}$/.test(window.location.hash)) return;
    history.replaceState(null, '', window.location.pathname + window.location.search);
    if (settingsModule) settingsModule.open('hosts');
  };
  window.addEventListener('hashchange', _routeAutopilot);
  _routeAutopilot();
  // One way in for the section's title, its rows and `#rail-boards`: `board`
  // is a row's board (`{id, key}`), or none for the board last open.
  const _openBoards = async (board = null) => {
    if (document.documentElement.classList.contains('apollo-view') && !_boardsPaged()) {
      try {
        const deck = await import('./js/apolloDeck.js');
        if (deck.isDeckMounted()) { deck.openBoard(board ? board.id : deck.openBoardId()); return; }
      } catch (_) { /* the page opens instead */ }
    }
    _boardsPage().then((p) => p.go({ board: board ? board.key : '' })).catch(() => _routeBoards());
  };
  const toolBoardsBtn = el('tool-boards-btn');
  if (toolBoardsBtn) toolBoardsBtn.addEventListener('click', () => _openBoards());
  // The sidebar's Boards section: each board with what waits on him, and the
  // same count on `#rail-boards` ("Add both").
  if (el('boards-section')) {
    import('./js/boardsSidebar.js').then((m) => m.mountBoardsSidebar({ open: _openBoards }))
      .catch((err) => console.error('The sidebar Boards list did not load:', err));
  }

  // `P24-12`. The Agents hall's door, the first of the sidebar's Tools, which
  // `#rail-agents` presses. A toggle like the Workbench's: a minimized window
  // comes back, an open one is raised, a closed one opens. Fetched on first press.
  const toolAgentsBtn = el('tool-agents-btn');
  if (toolAgentsBtn) {
    toolAgentsBtn.addEventListener('click', async () => {
      const Modals = await import('./js/modalManager.js?v=20261009census');
      if (Modals.toggle('agents-modal')) return;
      try {
        const ag = await import('./js/agents/agentsWindow.js');
        if (ag.isAgentsOpen() && _raiseIfOpen('agents-modal')) return;
        await ag.openAgents();
      } catch (err) {
        console.error('Agents did not load:', err);
        uiModule.showError('Agents did not load. Reload the page and try again.');
      }
    });
  }

  // Calendar tool button
  const toolCalendarBtn = el('tool-calendar-btn');
  if (toolCalendarBtn) {
    toolCalendarBtn.addEventListener('click', async () => {
      if (!calendarModule) return;
      const Modals = await import('./js/modalManager.js?v=20261009census');
      // toggle returns true when a registered modal was minimized/restored;
      // returns false when nothing is registered → open fresh.
      if (Modals.toggle('calendar-modal')) return;
      if (calendarModule.isCalendarOpen() && _raiseIfOpen('calendar-modal')) return;
      calendarModule.openCalendar();
    });
  }

  // Notes tool button
  const toolNotesBtn = el('tool-notes-btn');
  if (toolNotesBtn) {
    toolNotesBtn.addEventListener('click', () => {
      // `openPanel` brings an open Notes to the front.
      if (notesModule) notesModule.openPanel();
    });
  }
  // Refresh notes due-reminder badge on load and every 5 minutes
  if (notesModule && notesModule.refreshDueBadge) {
    notesModule.refreshDueBadge();
    setInterval(() => notesModule.refreshDueBadge(), 5 * 60 * 1000);
  }

  // URL-based panel routing — bookmark /calendar, /notes, /cookbook etc
  // and the matching tool opens automatically on page load.
  const urlPath = window.location.pathname;
  // Current width of the always-visible icon rail. The rail is resizable
  // and hides on narrow viewports, so read it live each call rather than
  // baking 48px in. Returns 0 when the rail isn't rendered.
  const _iconRailWidth = () => {
    const r = document.getElementById('icon-rail');
    if (!r) return 0;
    const cs = window.getComputedStyle(r);
    if (cs.display === 'none' || cs.visibility === 'hidden') return 0;
    return Math.round(r.getBoundingClientRect().width);
  };
  // `B1217` (fx-display, `P23-06`'s rest). `/notes` and `/email` folded the
  // wide sidebar to the rail before opening (`B483`'s fullscreen-with-rail) —
  // the last two of "nothing behind a window moves" (the UI/UX audit's § 4.2;
  // `/calendar` stopped in `P23-06`, `NAV-M-15`). The two windows still open
  // full-screen; the sidebar stays as the person left it. The restore below
  // stays: a window docked left (`modalSnap.js`) still folds the sidebar to
  // make room, and unfolds it through this when the dock clears.
  //
  // Paired restore: if something collapsed the sidebar for a window, re-expand
  // it when that window goes. Only restores if the user didn't manually
  // toggle in between (we clear the marker on manual hamburger clicks via a
  // MutationObserver on `.sidebar.hidden`).
  const _restoreSidebarIfRouteCollapsed = () => {
    if (document.body.dataset.routeCollapsedSidebar !== '1') return;
    delete document.body.dataset.routeCollapsedSidebar;
    const sb = document.getElementById('sidebar');
    if (!sb) return;
    sb.classList.remove('hidden');
    try { window.syncRailSide && window.syncRailSide(); } catch (_) {}
  };
  // Expose so closeEmailLibrary / notes close can call this without
  // needing to import app.js directly.
  window._restoreSidebarIfRouteCollapsed = _restoreSidebarIfRouteCollapsed;
  // Clear the marker the moment the sidebar becomes visible again (user
  // hamburger click, or our own _restoreSidebarIfRouteCollapsed call —
  // both endpoints are the same observable state change).
  {
    const sb = document.getElementById('sidebar');
    if (sb && typeof MutationObserver !== 'undefined') {
      new MutationObserver(() => {
        if (!sb.classList.contains('hidden')) {
          delete document.body.dataset.routeCollapsedSidebar;
        }
      }).observe(sb, { attributes: true, attributeFilter: ['class'] });
    }
  }
  const _routeOpen = {
    '/notes':    () => {
      if (!notesModule) return;
      notesModule.openPanel();
      // Promote to fullscreen-with-rail-visible: the same state dragging the
      // header to the top edge gives (`B1446` — this looked for a button and a
      // class that never existed, so the deep link never filled the window).
      // Retry on rAF in case the panel mounts a tick later.
      const _go = () => notesModule.enterFullscreen && notesModule.enterFullscreen();
      if (!_go()) {
        requestAnimationFrame(_go);
        setTimeout(_go, 50);
        setTimeout(_go, 200);
      }
    },
    '/calendar': () => calendarModule && calendarModule.openCalendar(),
    '/cookbook': () => document.getElementById('tool-cookbook-btn')?.click(),
    '/email':    () => {
      // Spawn a fresh chat first so a reply (or any AI work the user
      // chains off the email) lives in its own session instead of grafting
      // onto whatever was last open. The rail button has the full
      // default-chat / fallback-model resolution logic baked in, so just
      // delegate to it.
      try { document.getElementById('rail-new-session')?.click(); } catch (_) {}
      // The email library is opened by clicking the email section's HEADER
      // row (.section-header-flex), not the title span. Trigger that, then
      // snap the modal to fullscreen on the next frame.
      const hdr = document.querySelector('#email-section .section-header-flex');
      if (hdr) hdr.click();
      // The modal is built synchronously inside openEmailLibrary, so a
      // single frame later it's in the DOM and ready to be flagged.
      // Fullscreen leaves the icon-rail visible on the left so navigation
      // stays one click away (per #93). Width = viewport minus rail.
      // Just add the class — the CSS rule for .email-lib-fullscreen .modal-content
      // owns all the positioning (with !important so it beats openEmailLibrary's
      // post-mount centering rAF) and reads the rail width from --icon-rail-w.
      const _goFullscreen = () => {
        const modal = document.getElementById('email-lib-modal');
        if (!modal) return false;
        modal.classList.add('email-lib-fullscreen');
        return true;
      };
      _goFullscreen();
      requestAnimationFrame(_goFullscreen);
      setTimeout(_goFullscreen, 50);
      setTimeout(_goFullscreen, 200);
    },
    '/memory':   () => document.getElementById('tool-memory-btn')?.click(),
    '/gallery':  () => document.getElementById('tool-gallery-btn')?.click(),
    '/tasks':    () => document.getElementById('tool-tasks-btn')?.click(),
    '/library':  () => sessionModule && sessionModule.openLibrary && sessionModule.openLibrary(),
  };

  // `P23-01` (NAV-M-1, NAV-M-8, NAV-M-9). Every window has a URL now and the
  // URL follows what is on screen (`backStack.js`): `/brain`, `/skills`,
  // `/settings/<panel>`, `/workbench/<room>`, `/research`, `/theme`,
  // `/compare`, beside the eight above. `/settings` and the other five answered
  // a raw `{"detail":"Not Found"}` (`app.py` serves them all now), and nothing
  // ever wrote a window's URL back, so a reload forgot what was open.
  //
  // Two ways in, kept apart on purpose. A link typed or followed (no history
  // state of ours) runs the deep-link opener above for the path, as before —
  // `/email` and `/notes` still open full-screen. A reload, or Back into a page
  // an earlier load pushed, reopens what the entry names the way a door would,
  // each on its tab and with its `← <opener>` (`_openWindow`).
  let _wbModule = null;
  const _loadWorkbench = () => import('./js/workbench/workbench.js').then((m) => { _wbModule = m; return m; });
  // `B2557`: the inbox's link to the workflows published to your groups opens
  // the Automations room, whose shelf lists them.
  const _openPublishedFromHash = () => {
    if (window.location.hash !== '#/workflows/published') return;
    _loadWorkbench().then((wb) => wb.openWorkbench({
      room: 'automations', describeTrigger: tasksModule && tasksModule.scheduleLabel })).catch(() => {});
  };
  window.addEventListener('hashchange', _openPublishedFromHash);
  _openPublishedFromHash();
  const _openWindow = {
    'memory-modal':   () => document.getElementById('tool-memory-btn')?.click(),
    'agents-modal':   () => import('./js/agents/agentsWindow.js').then((m) => m.openAgents()),
    'skills-modal':   (tab) => import('./js/skills.js').then((m) => m.openSkillsWindow(tab || 'browse')),
    'workbench-modal': (tab) => _loadWorkbench().then((wb) => wb.openWorkbench({
      room: tab || undefined, describeTrigger: tasksModule && tasksModule.scheduleLabel })),
    'settings-modal': (tab) => settingsModule && settingsModule.open(tab || undefined),
    'cookbook-modal': () => document.getElementById('tool-cookbook-btn')?.click(),
    'calendar-modal': () => calendarModule && calendarModule.openCalendar(),
    'gallery-modal':  () => document.getElementById('tool-gallery-btn')?.click(),
    'tasks-modal':    () => document.getElementById('tool-tasks-btn')?.click(),
    // `B1194`: on its tab — a reload of the chat archive (`/library/archive`)
    // reopens the archive, which opens with the Library switched off.
    'doclib-modal':   (tab) => sessionModule && sessionModule.openLibrary && sessionModule.openLibrary(tab || undefined),
    'notes-panel':    () => notesModule && notesModule.openPanel(),
    'email-lib-modal': () => document.querySelector('#email-section .section-header-flex')?.click(),
    'research-overlay': () => researchPanelModule.openPanel(),
    'theme-modal':    () => document.getElementById('tool-theme-btn')?.click(),
    'compare-model-overlay': () => document.getElementById('tool-compare-btn')?.click(),
    'custom-preset-modal': () => presetsModule && presetsModule.openCustomPresetModal
      && presetsModule.openCustomPresetModal(),
  };
  backStack.setOpeners(_openWindow);
  // The tabs a URL names for the two windows whose modules another lane owns:
  // Settings' panel and the Workbench's room, read off their own nav.
  WindowManager.setTabHooks('settings-modal', {
    getTab: () => document.querySelector('#settings-modal [data-settings-tab].active')?.dataset?.settingsTab || null,
    setTab: (tab) => { if (tab && tab !== 'integrations' && settingsModule) settingsModule.open(tab); },
  });
  WindowManager.setTabHooks('workbench-modal', {
    getTab: () => document.querySelector('#workbench-rooms [data-room][aria-selected="true"]')?.dataset?.room || null,
    setTab: (room) => { if (room) document.querySelector(`#workbench-rooms [data-room="${CSS.escape(room)}"]`)?.click(); },
  });
  // `B1194`. The Library's tab, so the chat archive has a URL of its own
  // (`/library/archive`) that its door — not the Library's — answers. A tab the
  // window was drawn without (Documents, with the Library switched off) is not
  // there to press.
  WindowManager.setTabHooks('doclib-modal', {
    getTab: () => document.querySelector('#doclib-modal [data-doclib-tab].active')?.dataset?.doclibTab || null,
    setTab: (tab) => {
      const b = tab && document.querySelector(`#doclib-modal [data-doclib-tab="${CSS.escape(tab)}"]`);
      if (b && !b.classList.contains('active')) b.click();
    },
  });
  backStack.init();

  const _linked = backStack.windowForPath(urlPath);
  // `P23-03` (SET-M-2): a link to a tool switched off says why instead of
  // opening it. The guard wraps the link, not `_opener`, so the back stack is
  // still made ready when a link is refused.
  const _deepLink = guardRouteOpener(urlPath, _routeOpen[urlPath]
    || (_linked && _routeOpen['/' + backStack.ROUTES[_linked.id]] && !_linked.tab
      ? _routeOpen['/' + backStack.ROUTES[_linked.id]] : null)
    || (_linked ? () => backStack.openWindows([_linked]) : null));
  const _opener = async () => {
    try {
      // `B1194`. A reload reopens the windows its entry names through their
      // own doors, and a door asks the switches — unknown is on, so before
      // `/api/auth/features` and `/api/auth/status` answered, a window came
      // back as if nothing were switched off (driven at :8753: `/library/archive`
      // reloaded with the Library off drew its Documents tab, whose list
      // answered 403). Links already wait (`guardRouteOpener`).
      await whenToolVisibilityReady();
      if (!backStack.restoreFromHistory() && _deepLink) _deepLink();
      // `B1185`. The windows minimised when the last load ended come back as
      // their chips — opened by these same openers when pressed, not now.
      WindowManager.reviveMinimized();
    } finally {
      backStack.ready();
    }
  };
  // Defer the opener — at this point in init, the modules whose handlers we
  // trigger (#rail-new-session click handler, the email-section header click
  // handler in emailInbox, sessionModule) are still being wired up further
  // down in this same function. startupShell decides when it can run: as soon
  // as wiring completes, or — for the routes that read the session list —
  // once /api/sessions has settled.
  deferRouteOpener(urlPath, _opener);
  // A load whose session list never settles still gets its back stack.
  setTimeout(() => backStack.ready(), 8000);

  // Archive browser tool button
  const toolLibraryBtn = el('tool-library-btn');
  if (toolLibraryBtn) {
    toolLibraryBtn.addEventListener('click', () => {
      if (sessionModule) sessionModule.openLibrary();
    });
  }

  // "+" on the Library row → create a new blank document and open it in the
  // editor (mirrors the email section's compose "+"). stopPropagation so it
  // doesn't also fire the row's open-library click.
  const libraryNewDocBtn = el('library-new-doc-btn');
  if (libraryNewDocBtn) {
    libraryNewDocBtn.addEventListener('click', async (e) => {
      e.stopPropagation();
      if (libraryNewDocBtn.dataset.docNewWired === '1') return;
      try {
        if (documentModule && documentModule.newDocument) await documentModule.newDocument();
      } catch (err) {
        console.error('New document from Library failed:', err);
        if (uiModule && uiModule.showError) uiModule.showError('Could not create document');
      }
    });
  }

  // Manage Chats — opens Full Library modal (decoupled from Chats accordion toggle).
  // `B1194`: the chat archive's own door — on the Chats tab, which opens with
  // the Library switched off (the window then has Chats, Research, Archive).
  const chatsLibraryBtn = el('chats-library-btn');
  if (chatsLibraryBtn) {
    chatsLibraryBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      if (sessionModule) sessionModule.openLibrary('chats');
    });
  }

  const toolThemeBtn = el('tool-theme-btn');
  if (toolThemeBtn) {
    toolThemeBtn.addEventListener('click', () => {
      if (_raiseIfOpen('theme-modal')) return;   // `P23-01`: a door raises
      const tm = document.getElementById('theme-modal');
      if (tm) tm.classList.remove('hidden');
    });
  }


  // Sidebar user bar — settings, profile. An admin's panels are tabs in
  // Settings (`adminModule.open` is `settingsModule.open(tab)`), so the gear is
  // the one door to both (`B1444`: three admin-only launchers were wired here
  // and on the rail for buttons the markup never had).
  const userBarSettings = el('user-bar-settings');
  const userBarProfile = el('user-bar-profile');

  if (userBarSettings) {
    userBarSettings.addEventListener('click', () => settingsModule.open());
  }
  if (userBarProfile) {
    // Clicking the user (avatar + name) jumps straight to the Account tab
    // instead of landing on whatever was last selected.
    userBarProfile.addEventListener('click', () => settingsModule.open('account'));
  }
  // Fetch auth status — populate the user bar
  noteStatusAsked();   // `B1192`: admin-only loads wait for this answer
  // `B1228`: `getAuthStatus` is the one read `init.js` shares.
  getAuthStatus()
    .then(d => {
      window._isAdmin = !!d.is_admin;
      const userBarName = el('user-bar-name');
      const userBarAvatar = el('user-bar-avatar');
      if (userBarName && d.username) {
        let displayName = d.username;
        // Mask email addresses
        if (displayName.includes('@')) {
          const [local, domain] = displayName.split('@');
          const ext = domain.includes('.') ? domain.slice(domain.lastIndexOf('.')) : '';
          displayName = local.charAt(0) + '•••@••••' + ext;
        }
        userBarName.textContent = displayName;
        if (userBarAvatar) userBarAvatar.textContent = d.username.charAt(0).toUpperCase();
      }
      // `B2515`. The picture and the name the person chose, once they have one.
      noteProfileStatus(d);
      // `P23-03` (C-VIS, SET-M-1/3/15). The person's column of the one table
      // (`ui_visibility.js`). This block and `init.js` were two appliers with
      // two selector sets — one hid `#tool-doc-btn`, which no template renders,
      // and `#overflow-research-btn`, likewise; neither touched a rail twin, so
      // with the sidebar folded to the rail a person saw a tool their admin had
      // taken away exactly as before; and `applyUIVis` showed them all again on
      // the next Appearance flip. Now the status is handed to the applier,
      // which hides every door of the tool and records it in the one set.
      window._userPrivileges = d.privileges || null;
      // Forge is for admins (`SET-M-9`). `B1543`: a status naming nobody is a
      // non-admin, not auth-off's *unknown* — `statusVisibility` says why.
      applyToolVisibility(statusVisibility(d));
      // The Agent button goes, not the whole picker — Chat has to stay
      // reachable and has to be what the person is on (`P3-20`).
      if (!toolShown('agent')) {
        try {
          if (typeof window.__pantheonSetChatMode === 'function') window.__pantheonSetChatMode('chat');
        } catch (_) {}
      }
      // `B2740`: a browser nobody is at signs itself out, as the admin set it.
      if (d.authenticated && d.username) {
        startIdleSignOut({
          minutes: d.session_idle_minutes,
          leave: () => { window.location.href = '/login'; },
          warn: (msg, opts) => uiModule.showToast(msg, opts),
          calm: () => el('toast')?.classList.remove('show'),
        });
      }
    })
    // `B1525`: an admin-only load waiting on this answer stops waiting; unknown asks.
    .catch(() => { noteStatusFailed(); });

  // Session sort dropdown
  const sortBtn = el('session-sort-btn');
  const sortDropdown = el('session-sort-dropdown');
  if (sortBtn && sortDropdown) {
    sortBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      sortDropdown.style.display = sortDropdown.style.display === 'block' ? 'none' : 'block';
    });
    document.addEventListener('click', () => { sortDropdown.style.display = 'none'; });
    sortDropdown.addEventListener('click', (e) => e.stopPropagation());

    // Sort mode options (newest, oldest, last active) — toggleable
    sortDropdown.querySelectorAll('.sort-option').forEach(opt => {
      opt.addEventListener('click', () => {
        const mode = opt.dataset.sort;
        const current = sessionModule.getSortMode();
        // Toggle: clicking the active sort reverts to manual
        if (current === mode) {
          sessionModule.setSortMode(null);
          sortDropdown.style.display = 'none';
          uiModule.showToast('Manual order');
        } else {
          sessionModule.setSortMode(mode);
          sortDropdown.style.display = 'none';
          uiModule.showToast(`Sorted: ${opt.textContent.trim().toLowerCase()}`);
        }
        _syncSortChecks();
      });
    });

    // Sync checkmarks on sort options
    function _syncSortChecks() {
      const current = sessionModule.getSortMode();
      sortDropdown.querySelectorAll('.sort-option').forEach(o => {
        const check = o.querySelector('.sort-check') || document.createElement('span');
        check.className = 'sort-check';
        check.style.cssText = 'float:right;font-size:20px;line-height:1;position:relative;top:1px;color:var(--accent, var(--red));opacity:' + (o.dataset.sort === current ? '1' : '0');
        check.textContent = '\u2022';
        if (!o.querySelector('.sort-check')) o.appendChild(check);
      });
      // Highlight filter icon when a sort is active
      if (sortBtn) sortBtn.classList.toggle('active', !!current);
    }
    // Sync on dropdown open + initial load
    sortBtn.addEventListener('click', _syncSortChecks);
    _syncSortChecks();

    // AI auto-sort — spinner on the sort button itself. Used by both
    // the main "★ Tidy" button (AI) and the sub-row "Tidy" button
    // (no AI, Phase 1 cleanup only) via the skipLlm flag.
    async function _runTidy(skipLlm) {
      // `P9-10`. Both entry points delete, so both ask first, and both report
      // the deletions. This branch used to print `unfiled_remaining` and the
      // folder count on the AI path and say nothing at all about the chats it
      // had just removed.
      if (!await sessionModule.confirmChatTidy({ skipLlm })) return;
      const btnIcon = sortBtn.querySelector('.sort-icon');
      if (btnIcon) btnIcon.style.display = 'none';
      const wp = spinnerModule.create('', 'clean', 'whirlpool');
      const wpEl = wp.createElement();
      wpEl.style.cssText = 'width:13px;height:13px;display:inline-block;vertical-align:middle;margin-top:-5px;';
      sortBtn.appendChild(wpEl);
      wp.start();
      sortDropdown.style.display = 'none';
      try {
        const url = `${API_BASE}/api/sessions/auto-sort${skipLlm ? '?skip_llm=true' : ''}`;
        const res = await fetch(url, { method: 'POST' });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || 'Auto-sort failed');
        if (data.status === 'ok') {
          sessionModule.setSortMode(null); // clear sort — tidy creates manual folder order
          _syncSortChecks();
          // Tidy works in batches (15 most-recent unfiled per click) so the
          // user gets fast feedback and a manageable LLM call even with
          // hundreds of chats; `describeChatTidy` says what is left, and says
          // what was deleted first because that is the half with no undo.
          uiModule.showToast(sessionModule.describeChatTidy(data));
          if (sessionModule) await sessionModule.loadSessions();
        } else {
          uiModule.showToast(data.reason || 'Nothing to sort');
        }
      } catch (e) {
        uiModule.showError('Auto-sort: ' + e.message);
      } finally {
        wp.destroy();
        if (wpEl.parentNode) wpEl.parentNode.removeChild(wpEl);
        if (btnIcon) btnIcon.style.display = '';
      }
    }

    const autoSortBtn = el('auto-sort-sessions-btn');
    if (autoSortBtn) autoSortBtn.addEventListener('click', () => _runTidy(false));
  }




  // Feature visibility — the *everyone* column of the one table (`P23-03`).
  // Use prefetched data from login page if available.
  //
  // This was a four-key `map` (`web_search`, `deep_research`,
  // `document_editor`, `gallery`) beside a seven-switch card that promised
  // "turning one off hides its controls": *Memory* and *RAG* off hid nothing,
  // and *Web Search* off left the chip, because `applyModeToToggles` showed it
  // again on the next mode change (`SET-M-4/5`). The table names every
  // feature's doors; the applier hides them and keeps them hidden through
  // every later pass (`H05`'s precedence, kept: `applyUIVis` cannot undo it).
  // `B1228`: `getAuthFeatures` consumes `login.html`'s snapshot itself, and
  // is the one read `censor.js` shares.
  window._initFeaturesReady = getAuthFeatures().then(features => {
      applyToolVisibility({ features: features || {} });
      return features;
    })
    .catch(() => { applyToolVisibility({ features: null }); });

  // Hide Gallery when image generation is disabled in settings.
  // getSettings() consumes the login prefetch itself, so every other module
  // that asks for settings this load gets the same snapshot without a request.
  window._initSettingsReady = getSettings()
    .then(settings => {
      // NOTE: image_gen_enabled only governs *generating* images in chat — the
      // tool is blocked server-side (chat_routes / agent_loop). The Gallery
      // holds uploads and past images too, so it stays visible regardless;
      // use the `gallery` feature flag to hide the Gallery entirely.
      // Hide TTS overflow button when TTS is disabled or no provider configured
      const ttsOff = settings.tts_enabled === false || !settings.tts_provider || settings.tts_provider === 'disabled';
      const overflowTts = el('overflow-tts-btn');
      if (overflowTts) {
        overflowTts.style.display = ttsOff ? 'none' : '';
      }
    })
    .catch(() => {});

  // (Logout handler moved to sidebar user bar above)

  // Memory management
  const memoryModal = el('memory-modal');
  const closeMemoryBtn = el('close-memory-modal');

  // Theme popup close button
  const closeThemeBtn = el('close-theme-popup');
  if (closeThemeBtn && themeModule) {
    closeThemeBtn.addEventListener('click', () => {
      themeModule.closePopup();
    });
  }

  // Rename session modal
  const renameSessionModal = el('rename-session-modal');
  const closeRenameSession = el('close-rename-session');
  const cancelRenameSession = el('cancel-rename-session');
  const saveSessionName = el('save-session-name');
  const sessionNameInput = el('session-name-input');
  
  // Close handlers for rename session modal
  if (closeRenameSession) {
    closeRenameSession.addEventListener('click', () => {
      renameSessionModal.classList.add('hidden');
    });
  }
  
  if (cancelRenameSession) {
    cancelRenameSession.addEventListener('click', () => {
      renameSessionModal.classList.add('hidden');
    });
  }
  
  if (saveSessionName) {
    saveSessionName.addEventListener('click', async () => {
      const newName = sessionNameInput.value.trim();
      
      if (!newName) {
        uiModule.showError('Name the chat first.');
        return;
      }
      
      try {
        const response = await fetch(`${API_BASE}/api/session/${sessionModule.getCurrentSessionId()}`, {
          method: 'PATCH',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({ name: newName })
        });
        
        const result = await response.json();
        if (response.ok) {
          uiModule.showToast(`Renamed to ${newName}`);
          renameSessionModal.classList.add('hidden');
          sessionNameInput.value = '';
          // Update the current session name in the UI
          const meta = sessionModule.getSessions().find(s => s.id === sessionModule.getCurrentSessionId());
          if (meta) {
            meta.name = newName;
            // P23-05: the header names the chat, as `selectSession` writes it —
            // not "Session: <name> <model> [RAG] v<version>" until the next switch.
            sessionModule.paintChatName(el('current-meta'), meta.name);   // `B1530`: a fork keeps its drawn mark
          }
          // Refresh the sessions list
        await sessionModule.loadSessions();
        } else {
          throw new Error(result.detail || 'Could not rename the chat');
        }
      } catch (e) {
        uiModule.showError('Could not rename the chat: ' + e.message);
      }
    });
  }
  
  if (closeMemoryBtn) {
    closeMemoryBtn.addEventListener('click', () => {
      dismissModal(memoryModal);
    });
  }

  // Sidebar Memory button
  const toolMemoryBtn = el('tool-memory-btn');
  if (toolMemoryBtn && memoryModal) {
    toolMemoryBtn.addEventListener('click', () => {
      memoryModal.classList.remove('hidden');
      if (memoryModule && memoryModule.renderMemoryList) memoryModule.renderMemoryList();
      if (memoryModule && memoryModule.updateMemoryCount) memoryModule.updateMemoryCount();
    });
  }

  
  const memorySearchInput = el('memory-search');
  if (memorySearchInput) {
    memorySearchInput.addEventListener('input', () => {
      memoryModule.renderMemoryList();
      memoryModule.updateMemoryCount();
    });
  }
  
  const newMemoryInput = el('new-memory-input');
  if (newMemoryInput) {
    // keydown, not the deprecated keypress: keypress is not guaranteed to
    // fire for Enter everywhere, which left the Add Memory form with no
    // working submit path (#5828).
    newMemoryInput.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.isComposing) {
        e.preventDefault();
        memoryModule.addNewMemory();
      }
    });
  }
  const newMemoryAddBtn = el('new-memory-add-btn');
  if (newMemoryAddBtn) {
    newMemoryAddBtn.addEventListener('click', () => memoryModule.addNewMemory());
  }

// Voice recording is handled by the dual-purpose send/mic button (see below)

  // ── Toggle persistence — delegates to Storage module ──
  function loadToggleState() {
    return Storage.loadToggleState();
  }
  function saveToggleState(state) {
    Storage.saveToggleState(state);
  }

  // Mode-affected tools: default ON in Agent mode, default OFF in Chat mode,
  // but the user's explicit per-mode override is persisted and honored.
  const MODE_TOOLS = [
    { btnId: 'web-toggle-btn',  checkboxId: 'web-toggle',  stateKey: 'web' },
    { btnId: 'bash-toggle-btn', checkboxId: 'bash-toggle', stateKey: 'bash' },
  ];

  function _modeKey(stateKey, mode) { return `${stateKey}_${mode}`; }

  function loadToolPref(stateKey, mode) {
    const state = loadToggleState();
    const key = _modeKey(stateKey, mode);
    if (Object.prototype.hasOwnProperty.call(state, key)) return !!state[key];
    return mode === 'agent'; // default: ON in agent, OFF in chat
  }

  function saveToolPref(stateKey, mode, value) {
    const state = loadToggleState();
    state[_modeKey(stateKey, mode)] = value;
    saveToggleState(state);
  }

  const TOOL_TOGGLE_TOAST_LABELS = {
    web: 'Web search',
    bash: 'Shell',
  };

  function showToolToggleToast(stateKey, active) {
    const label = TOOL_TOGGLE_TOAST_LABELS[stateKey];
    if (!label || !uiModule?.showToast) return;
    uiModule.showToast(`${label} ${active ? 'on' : 'off'}`, 1800);
  }

  function syncPlanToggle(active) {
    const btn = el('plan-toggle-btn');
    const chk = el('plan-toggle');
    const status = el('plan-mode-status');
    const statusToggle = el('plan-mode-status-toggle');
    if (chk) chk.checked = !!active;
    document.body.classList.toggle('plan-mode-active', !!active);
    if (status) status.hidden = !active;
    if (statusToggle) {
      statusToggle.setAttribute('aria-pressed', String(!!active));
      statusToggle.setAttribute('aria-label', active ? 'Turn off plan mode' : 'Turn on plan mode');
    }
    if (btn) {
      btn.classList.toggle('active', !!active);
      btn.setAttribute('aria-pressed', String(!!active));
      // `B948`. The button names its key, read from the live table because
      // Settings can rebind it and the saved binds arrive after first paint.
      const combo = planModeCombo();
      // `P23-04` (CHAT-U-15, CHAT-U-10): the control's name is its tooltip;
      // the lit chip says it is on. On a touch screen the swipe is named too.
      const touch = ('ontouchstart' in window)
        || (typeof navigator !== 'undefined' && navigator.maxTouchPoints > 0);
      btn.title = 'Plan' + (combo ? ` (${formatKeybind(combo)})` : '') + (touch ? ' · or swipe the message box' : '');
      if (combo) btn.setAttribute('aria-keyshortcuts', ariaKeyshortcuts(combo));
      else btn.removeAttribute('aria-keyshortcuts');
    }
  }

  function planModeCombo() {
    const live = window._pantheonKeybinds;
    return (live && typeof live.plan_mode === 'string' ? live.plan_mode : KEYBIND_DEFAULTS.plan_mode) || '';
  }

  function setPlanMode(active, options = {}) {
    const on = !!active;
    const st = loadToggleState();
    st.plan_mode = on;
    saveToggleState(st);
    syncPlanToggle(on);
    if (on) {
      const resChk = el('research-toggle');
      if (resChk && resChk.checked) _syncResearchIndicator(false);
    }
    // `P23-04` (CHAT-U-15): no toast — the lit chip and the pill say it,
    // and Plan mode was being said four ways at once.
    void options;
  }

  function applyModeToToggles(mode) {
    MODE_TOOLS.forEach(({ btnId, checkboxId, stateKey }) => {
      const btn = el(btnId);
      if (!btn) return;
      // Hide bash button in chat mode
      if (mode === 'chat' && stateKey === 'bash') {
        btn.style.display = 'none';
        return;
      }
      // `SET-M-4` (P23-03). A chip the table hides stays hidden: this showed
      // every chip on every mode change, after the feature pass, so *Web
      // Search* switched off for everyone came back half a second later — and
      // the guard that followed it (`display === 'none'` straight after
      // writing `''`) could never be true.
      if (window.__pantheonFeatureHiddenIds && window.__pantheonFeatureHiddenIds.has(btnId)) return;
      // Show buttons in agent mode (or for web toggle in any mode)
      btn.style.display = '';
      const on = loadToolPref(stateKey, mode);
      btn.classList.toggle('active', on);
      if (checkboxId) { const chk = el(checkboxId); if (chk) chk.checked = on; }
    });
  }

	  // ── Agent / Chat mode toggle ──
	  (function initModeToggle() {
    const agentBtn = el('mode-agent-btn');
    const chatBtn = el('mode-chat-btn');
    if (!agentBtn || !chatBtn) return;
    const state = loadToggleState();
    let currentMode = state.mode || 'chat';

    // Immediately hide bash button in chat mode on page load
    if (currentMode === 'chat') {
      const bashBtn = el('bash-toggle-btn');
      if (bashBtn) bashBtn.style.display = 'none';
    }

    function setMode(mode) {
      currentMode = mode;
      const st = loadToggleState();
      st.mode = mode;
      saveToggleState(st);
      agentBtn.classList.toggle('active', mode === 'agent');
      chatBtn.classList.toggle('active', mode === 'chat');
      agentBtn.setAttribute('aria-pressed', String(mode === 'agent'));
      chatBtn.setAttribute('aria-pressed', String(mode === 'chat'));
      // Slide the pill to the active button
      const toggle = agentBtn.closest('.mode-toggle');
      if (toggle) toggle.classList.toggle('mode-chat', mode === 'chat');
      // Workspace pill + overflow entry are agent-only - hide immediately (no flash).
      try { workspaceModule.applyMode(mode); } catch (_) {}
      try { summonModule.applyMode(mode); } catch (_) {}
      try { composerMenuModule.applyMode(mode); } catch (_) {}
      // `B1936`. The send reads Web and Shell from these switches, so they
      // change with the mode, not half a second after it.
      applyModeToToggles(mode);
    }
    window.__pantheonSetChatMode = setMode;
    // Paired getter. `chat.js` applies a queued item's per-item mode for its
    // send and puts the user's mode back afterwards, which it cannot do without
    // reading the current one first — and a setter with no getter is how that
    // restore came to be missing in the first place.
    //
    // `CHAT-M-2` (P23-03). This returned `st.mode`, and `st` is a `const`
    // inside `setMode`, so every call threw a ReferenceError: the steer bar
    // and the queued-mode restore read nothing. `currentMode` is the one
    // `setMode` keeps.
    window.__pantheonGetChatMode = () => currentMode;
    // A chip the table shows again (an admin switched its feature back on,
    // live) is re-drawn for the mode it is in — Shell stays hidden in Chat.
    onToolVisibilityApplied(({ restored }) => {
      if (restored && restored.length) applyModeToToggles(currentMode);
    });
    agentBtn.addEventListener('click', () => {
      // Agent mode turns off research if active
      const resChk = el('research-toggle');
      if (resChk && resChk.checked) _syncResearchIndicator(false);
      setMode('agent');
    });
    chatBtn.addEventListener('click', () => setMode('chat'));
	    setMode(currentMode);
	  })();

  // `D-2026-10-09-01` §2. This chat's approval mode: one composer chip that
  // names the mode and opens its menu (`B1706`; it was an `aria-pressed`
  // toggle), the server the only place the state lives. The chat id
  // is passed as a getter rather than read from a global, so `sessions.js`
  // stays the one thing that knows which chat is open (`Law 7`).
  (function initApprovalMode() {
    approvalModeModule.init(
      () => (sessionModule && sessionModule.getCurrentSessionId
        ? sessionModule.getCurrentSessionId() : null),
    );
  })();

  (function initPlanToggle() {
    const btn = el('plan-toggle-btn');
    const state = loadToggleState();
    syncPlanToggle(!!state.plan_mode);
    window.__pantheonSetPlanMode = (active) => setPlanMode(active, { silent: true });
    const statusToggle = el('plan-mode-status-toggle');
    if (btn) {
      btn.addEventListener('click', () => {
        const st = loadToggleState();
        setPlanMode(!st.plan_mode);
      });
    }
    if (statusToggle) {
      statusToggle.addEventListener('click', () => setPlanMode(false));
    }
    if (btn) {
      const refresh = () => syncPlanToggle(!!loadToggleState().plan_mode);
      btn.addEventListener('pointerenter', refresh);
      btn.addEventListener('focus', refresh);
    }
    // `B948`. An unmodified Tab here toggled Plan mode and never left the box,
    // so nothing after it in the composer, or on the page, was reachable
    // forward. Tab moves the focus now and Plan mode has a key of its own in
    // the keybind registry. Someone who has used Plan mode is told so once,
    // the first time a Tab really does leave the box — never a Tab that
    // another handler (a slash completion) kept.
    const msgInput = el('message');
    if (msgInput && !msgInput._pantheonPlanKeyNotice) {
      msgInput._pantheonPlanKeyNotice = true;
      msgInput.addEventListener('keydown', (e) => {
        if (e.key !== 'Tab' || e.shiftKey || e.altKey || e.ctrlKey || e.metaKey || e.isComposing) return;
        const st = loadToggleState();
        if (st.plan_key_told || !('plan_mode' in st)) return;
        setTimeout(() => {
          const combo = planModeCombo();
          if (document.activeElement === msgInput || !combo || !uiModule?.showToast) return;
          const now = loadToggleState();
          if (now.plan_key_told) return;
          now.plan_key_told = true;
          saveToggleState(now);
          uiModule.showToast(`Plan mode moved to ${formatKeybind(combo)} - Tab now moves to the next control`, 5000);
        }, 0);
      });
    }
    const chatBar = document.querySelector('.chat-input-bar');
    if (chatBar && !chatBar._pantheonPlanSwipeToggle) {
      chatBar._pantheonPlanSwipeToggle = true;
      let touchStartX = 0;
      let touchStartY = 0;
      let touchStartAt = 0;
      chatBar.addEventListener('touchstart', (e) => {
        if (!e.touches || e.touches.length !== 1) return;
        const t = e.touches[0];
        touchStartX = t.clientX;
        touchStartY = t.clientY;
        touchStartAt = Date.now();
      }, { passive: true });
      chatBar.addEventListener('touchend', (e) => {
        if (!touchStartAt || !e.changedTouches || e.changedTouches.length !== 1) return;
        if (!window.matchMedia || !window.matchMedia('(max-width: 768px)').matches) return;
        const t = e.changedTouches[0];
        const dx = t.clientX - touchStartX;
        const dy = t.clientY - touchStartY;
        const dt = Date.now() - touchStartAt;
        touchStartAt = 0;
        if (dt > 700 || Math.abs(dx) < 56 || Math.abs(dy) > 28 || Math.abs(dx) < Math.abs(dy) * 2) return;
        const st = loadToggleState();
        setPlanMode(!st.plan_mode);
      }, { passive: true });
    }
  })();

  // `P23-04` (CHAT-M-18, CHAT-U-14). The tool "splash" bubbles are gone: the
  // first two switches of Web, Shell or Deep Research wrote an explainer into
  // the transcript as a `msg-ai` reply ("Searches the web for relevant
  // information…"), beside the toast that already says the switch flipped.
  // It looked like an answer, was never saved, and hid the welcome screen.

  // ── Checkbox-backed toggle buttons (with per-mode persistence) ──
  function setupToggle(btnId, checkboxId, stateKey) {
    const btn = el(btnId);
    if (!btn) return;
    // Restore per-mode saved state for both Agent and Chat modes.
    const mode = (loadToggleState().mode) || 'chat';
    const saved = loadToolPref(stateKey, mode);
    const chk = el(checkboxId);
    if (chk) chk.checked = saved;
    btn.classList.toggle('active', saved);
    btn.setAttribute('aria-pressed', String(saved));
    btn.addEventListener('click', () => {
      const curMode = (loadToggleState().mode) || 'chat';
      const chk = el(checkboxId);
      chk.checked = !chk.checked;
      btn.classList.toggle('active', chk.checked);
      btn.setAttribute('aria-pressed', String(chk.checked));
      saveToolPref(stateKey, curMode, chk.checked);
      showToolToggleToast(stateKey, chk.checked);
      // Web search and Research are mutually exclusive — Research takes priority
      if (stateKey === 'web' && chk.checked) {
        const resChk = el('research-toggle');
        if (resChk && resChk.checked) {
          _syncResearchIndicator(false);
        }
      }
    });
  }
  setupToggle('web-toggle-btn', 'web-toggle', 'web');
  setupToggle('bash-toggle-btn', 'bash-toggle', 'bash');
  try { workspaceModule.initWorkspace(); } catch (_) {}
  try { summonModule.initSummon(); } catch (_) {}

  // Document editor toggle (special: uses module panel, not a checkbox)
  function bringOpenDocumentToFrontOnMobile() {
    if (window.innerWidth > 768) return false;
    if (!documentModule || !documentModule.isPanelOpen || !documentModule.isPanelOpen()) return false;
    if (!document.body.classList.contains('email-front')) return false;
    document.body.classList.remove('email-front', 'email-doc-split-active');
    document.documentElement.style.removeProperty('--email-doc-split-left-x');
    document.documentElement.style.removeProperty('--email-doc-split-email-w');
    document.documentElement.style.removeProperty('--email-doc-split-right-x');
    const docPane = document.getElementById('doc-editor-pane');
    if (docPane) docPane.style.setProperty('z-index', '10010', 'important');
    const overflow = el('overflow-doc-btn');
    if (overflow) overflow.classList.add('active');
    const indicator = el('doc-indicator-btn');
    if (indicator) indicator.classList.add('active');
    const st = loadToggleState(); st.doc = true; saveToggleState(st);
    return true;
  }

  const overflowDocBtn = el('overflow-doc-btn');
  if (overflowDocBtn) {
    overflowDocBtn.addEventListener('click', async () => {
      if (!documentModule) return;
      if (bringOpenDocumentToFrontOnMobile()) return;
      if (documentModule.isPanelOpen()) {
        documentModule.closePanel();
        overflowDocBtn.classList.remove('active');
        const st = loadToggleState(); st.doc = false; saveToggleState(st);
      } else {
        // `P23-08` (DOCS-M-1): a pending "New Chat" is no longer materialized
        // here — `ensureDocPanel` opens the blank editor and the chat is made
        // on the first keystroke, then let go of if nobody writes in it.
        const sessionId = sessionModule.getCurrentSessionId();
        if (sessionId) {
          documentModule.loadSessionDocs(sessionId, { forceOpen: true });
        } else {
          documentModule.ensureDocPanel();
        }
        overflowDocBtn.classList.add('active');
        const st = loadToggleState(); st.doc = true; saveToggleState(st);
      }
    });
  }

  // Document indicator button (shown outside overflow when docs exist)
  const docIndicatorBtn = el('doc-indicator-btn');
  if (docIndicatorBtn) {
    docIndicatorBtn.addEventListener('click', () => {
      const ob = el('overflow-doc-btn');
      if (ob) ob.click();
    });
  }

  // ── RAG toggle (overflow + indicator) ──
  function _syncRagIndicator(active) {
    const indicator = el('rag-indicator-btn');
    const overflow = el('overflow-rag-btn');
    const chk = el('rag-toggle');
    if (chk) chk.checked = active;
    if (indicator) {
      indicator.style.display = active ? '' : 'none';
      indicator.classList.toggle('active', active);
    }
    if (overflow) overflow.classList.toggle('active', active);
    const s = loadToggleState(); s.rag = active; saveToggleState(s);
    updatePlusDot();
  }
  window._syncRagIndicator = _syncRagIndicator;
  window._syncResearchIndicator = _syncResearchIndicator;
  // Must be assigned at module level (not inside the function body) so the very
  // first external caller — group.js / sessions.js fire it before it has ever
  // run locally — finds it instead of silently no-op'ing (the "group indicator
  // sometimes doesn't appear" bug).
  window._syncGroupIndicator = _syncGroupIndicator;
  // Init RAG state on load
  {
    const st = loadToggleState();
    const ragState = st.rag || false;
    _syncRagIndicator(ragState);
  }

  // ── Overflow "..." menu (Research) ──
  function updatePlusDot() {
    const plusBtn = el('overflow-plus-btn');
    if (!plusBtn) return;
    const menu = el('overflow-menu');
    // `B1730`: a row the menu does not show (`hidden`, as the old TTS Mode row
    // is, which mirrors Conversation now) lights nothing: the dot points at
    // something a person can see once the menu is open.
    const anyActive = menu ? Array.from(menu.querySelectorAll('.overflow-menu-item.active')).some(item => item.style.display !== 'none' && !item.hidden) : false;
    plusBtn.classList.toggle('has-active', anyActive);
  }
  // External modules (compare) dispatch this when their overflow state changes
  document.addEventListener('overflow-state-change', () => updatePlusDot());

  // ── Prevent toolbar buttons from stealing focus (avoids mobile keyboard bounce) ──
  const chatInputBar = document.querySelector('.chat-input-bar');
  // ── Keep textarea focused when interacting with chat bar controls (mobile keyboard fix) ──
  const _msgTextarea = el('message');
  if (chatInputBar && _msgTextarea) {
    let _refocusOnBlur = false;
    function _flagRefocus(e) {
      if (e.target.closest('textarea, input')) return;
      // Don't refocus for attach — file picker needs full focus control
      if (e.target.closest('#overflow-attach-btn')) return;
      // Don't refocus for model picker button — focus should go to picker search input
      if (e.target.closest('.model-picker-btn')) return;
      // `B1706`: nor for the approval-mode chip — its menu takes the focus,
      // on the mode this chat is in, as the model picker's box does.
      if (e.target.closest('#approval-mode-btn')) return;
      // `B1740`: nor for the effort dial on the deck — its menu focuses its
      // first level when it opens, as the approval chip's menu does.
      if (e.target.closest('#reasoning-effort-btn')) return;
      // Don't refocus when tapping the +/chevron tools button — the user
      // is explicitly trying to dismiss the keyboard and open the tools
      // menu. Without this, the textarea blurs (keyboard down), then this
      // handler re-focuses it (keyboard bounces back up).
      if (e.target.closest('#overflow-plus-btn')) return;
      if (document.activeElement === _msgTextarea) _refocusOnBlur = true;
    }
    chatInputBar.addEventListener('touchstart', _flagRefocus, { passive: true });
    // Overflow menu is position:fixed — may not bubble through chatInputBar on mobile
    const _overflowMenu = el('overflow-menu');
    if (_overflowMenu) _overflowMenu.addEventListener('touchstart', _flagRefocus, { passive: true });
    // Model picker menu too
    const _pickerMenu = document.getElementById('model-picker-menu');
    if (_pickerMenu) _pickerMenu.addEventListener('touchstart', _flagRefocus, { passive: true });
    // Attach strip (outside chat-input-bar)
    const _attachStrip = el('attach-strip');
    if (_attachStrip) _attachStrip.addEventListener('touchstart', _flagRefocus, { passive: true });
    _msgTextarea.addEventListener('blur', () => {
      if (_refocusOnBlur) {
        _refocusOnBlur = false;
        setTimeout(() => _msgTextarea.focus(), 0);
      }
    });
    // Clear flag if touch ends without causing blur
    document.addEventListener('touchend', () => { setTimeout(() => { _refocusOnBlur = false; }, 50); }, { passive: true });
  }

  (function initOverflowMenu() {
    const plusBtn = el('overflow-plus-btn');
    const menu = el('overflow-menu');
    if (!plusBtn || !menu) return;
    // Lifted above the tool windows while open (it opened under them); it
    // keeps the place `positionMenu` gives it (`floatPlace.js`, lift only).
    bindFloat(plusBtn, menu, { place: false });

    // `.chat-input-bar` has `container-type: inline-size`, which makes it the
    // containing block for `position: fixed` descendants — so this menu gets
    // trapped in the composer's stacking context and renders BEHIND the
    // attach-strip (worse the more files you add). Portal it to <body> while
    // open so its fixed position + z-index apply against the viewport, then
    // restore it to its wrapper on close.
    const ownerWrap = menu.parentElement;
    let finishClose = null;
    const pickerWrap = el('model-picker-wrap');
    let _vvReposition = null;
    // Pin the menu's bottom 8px above the chevron (viewport-relative, since it's
    // portaled to <body>). Only cap height + show a scrollbar when the list is
    // genuinely taller than the room above the button.
    function positionMenu() {
      const r = plusBtn.getBoundingClientRect();
      menu.style.left = r.left + 'px';
      menu.style.right = 'auto';
      // `P25-00`: never past the screen's right edge. At 390 px the rows'
      // hints made the menu 431 px wide from x=23, 64 px off the screen; the
      // hints shorten instead (`.overflow-hint`).
      menu.style.maxWidth = Math.max(170, (window.innerWidth || 1024) - r.left - 8) + 'px';
      menu.style.bottom = 'auto';
      menu.style.maxHeight = '';      // reset so we can measure the natural height
      menu.style.overflowY = '';
      const avail = r.top - 16;        // room above the chevron
      const natural = menu.scrollHeight;
      const h = Math.min(natural, avail);
      if (natural > avail) {           // only cap + scroll when it doesn't fit
        menu.style.maxHeight = avail + 'px';
        menu.style.overflowY = 'auto';
      }
      menu.style.top = (r.top - 8 - h) + 'px';
    }
    // Tapping the chevron must NOT steal focus from the message box, or the
    // mobile keyboard collapses. preventDefault on pointerdown keeps the
    // textarea focused (keyboard stays up) while click still opens the menu.
    plusBtn.addEventListener('pointerdown', (e) => { e.preventDefault(); });
    plusBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      // Closing path needs to play the fold-in animation, not just flip
      // .hidden — route through closeOverflowMenu so the second-click
      // close looks the same as click-outside / Escape / item-pick.
      const isOpen = !menu.classList.contains('hidden') && !menu.classList.contains('closing');
      if (isOpen) {
        closeOverflowMenu();
        return;
      }
      // Settle the old listener and fallback before showing the same
      // node again. Otherwise an old close can hide the new menu.
      menu.classList.remove('closing');
      if (finishClose) finishClose();
      menu.classList.remove('hidden');
      plusBtn.classList.add('expanded');
      if (menu.parentElement !== document.body) document.body.appendChild(menu);
      // Hide pill bar label so it doesn't show through the menu
      if (pickerWrap) pickerWrap.style.visibility = 'hidden';
      // Keep the textarea focused so the keyboard stays up if it was open (the
      // pointerdown handler above prevents the focus-steal). Still watch
      // visualViewport so the menu follows the chevron if the viewport shifts.
      positionMenu();
      if (window.visualViewport && !_vvReposition) {
        _vvReposition = () => positionMenu();
        window.visualViewport.addEventListener('resize', _vvReposition);
        window.visualViewport.addEventListener('scroll', _vvReposition);
      }
    });
    function closeOverflowMenu() {
      if (menu.classList.contains('hidden')) return;
      if (menu.classList.contains('closing')) return;
      if (_vvReposition && window.visualViewport) {
        window.visualViewport.removeEventListener('resize', _vvReposition);
        window.visualViewport.removeEventListener('scroll', _vvReposition);
        _vvReposition = null;
      }
      if (menu.contains(document.activeElement)) plusBtn.focus({ preventScroll: true });
      menu.inert = true;
      menu.classList.add('closing');
      plusBtn.classList.remove('expanded');
      if (pickerWrap) pickerWrap.style.visibility = '';
      const finish = () => {
        finishClose = null;
        menu.inert = false;
        if (!menu.classList.contains('closing')) return; // reopened, keep the portal
        menu.classList.add('hidden');
        menu.classList.remove('closing');
        if (ownerWrap) ownerWrap.appendChild(menu);  // restore from <body> portal
      };
      if (prefersReducedMotion()) finish();
      else finishClose = whenShut(menu, finish, 400);
    }
    // Close menu when clicking any item inside it. preventDefault on pointerdown
    // so tapping an item (e.g. Attach files) doesn't steal focus from the message
    // box — keeps the mobile keyboard up.
    // `P25-01`: a row with a submenu opens it instead (`composerMenu.js`),
    // and a pick inside a submenu asks for the close with `composer-menu-close`.
    menu.querySelectorAll('.overflow-menu-item').forEach(item => {
      item.addEventListener('pointerdown', (e) => { e.preventDefault(); });
      if (item.dataset.submenu) return;
      item.addEventListener('click', () => closeOverflowMenu());
    });
    document.addEventListener('click', (e) => {
      if (e.target && e.target.closest && e.target.closest('.composer-submenu')) return;
      // A script's click is not the person clicking away: *Modes ›* flips a
      // chip with its own `click()` and the menu stays open to show it.
      if (!e.isTrusted) return;
      if (!menu.contains(e.target) && e.target !== plusBtn) closeOverflowMenu();
    });
    document.addEventListener('composer-menu-close', () => closeOverflowMenu());
    try { composerMenuModule.initComposerMenu(); } catch (_) {}
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && !menu.classList.contains('hidden')) closeOverflowMenu();
    });

    // Research toggle
    const researchBtn = el('research-toggle-btn');
    if (researchBtn) {
      const st = loadToggleState();
      const resState = st.research || false;
      el('research-toggle').checked = resState;
      researchBtn.classList.toggle('active', resState);
      researchBtn.style.display = resState ? '' : 'none';
      // Sync the tool sidebar on load
      const toolRes = el('tool-research-btn');
      if (toolRes) toolRes.classList.toggle('active', resState);
      // On load: if both research and web are ON, research wins
      if (resState) {
        const webChk = el('web-toggle');
        const webBtn = el('web-toggle-btn');
        if (webChk && webChk.checked) {
          webChk.checked = false;
          if (webBtn) webBtn.classList.remove('active');
          saveToolPref('web', (st.mode || 'chat'), false);
        }
      }

      researchBtn.addEventListener('click', () => {
        const chk = el('research-toggle');
        const turningOn = chk ? !chk.checked : false;
        _syncResearchIndicator(turningOn);
        if (turningOn) {
          // Clear character — mutually exclusive with research
          if (presetsModule && presetsModule.deactivateCharacter) presetsModule.deactivateCharacter();
          // Research and Web search are mutually exclusive
          const webChk = el('web-toggle');
          const webBtn = el('web-toggle-btn');
          if (webChk && webChk.checked) {
            webChk.checked = false;
            if (webBtn) webBtn.classList.remove('active');
            saveToolPref('web', (loadToggleState().mode || 'chat'), false);
          }
          // Research requires chat mode — force switch from agent
          const rs = loadToggleState();
          if (rs.mode === 'agent') {
            rs.mode = 'chat';
            saveToggleState(rs);
            const ab = el('mode-agent-btn'), cb = el('mode-chat-btn');
            if (ab) ab.classList.remove('active');
            if (cb) cb.classList.add('active');
            applyModeToToggles('chat');
          }
        }
      });
    }

    updatePlusDot();
  })();

  // `D-2026-10-09-01` §4. Wired after the composer's own controls are bound,
  // because the sheet drives them by clicking them: the mode toggle, Plan, Web,
  // Shell, the model picker and the context wheel keep every side effect they
  // already have, and the sheet keeps no state of its own (`Law 7`).
  try { initTurnSheet(document); } catch (e) { console.warn('turn sheet init failed:', e); }

  // The composer's other menus, lifted above the tool windows and floating
  // surfaces that used to cover them, and kept inside the page
  // (`floatPlace.js`): the model picker 16px above its chip, the effort and
  // approval menus 16px above the whole composer, right-aligned, where their
  // stylesheet hung them.
  (function floatComposerMenus() {
    const pickWrap = el('model-picker-wrap');
    const pickMenu = el('model-picker-menu');
    if (pickWrap && pickMenu) bindFloat(pickWrap, pickMenu, { side: 'top', align: 'end', gap: 16 });
    ['reasoning-effort-menu', 'approval-mode-menu'].forEach((id) => {
      const menu = el(id);
      if (!menu) return;
      const bar = () => menu.closest('.chat-input-bar') || menu.parentElement;
      bindFloat(bar, menu, { side: 'top', align: 'end', gap: 16 });
    });
  })();

  // ── Auto-collapse toolbar buttons into overflow when space is tight ──
  (function initToolbarOverflow() {
    const inputLeft = document.querySelector('.chat-input-left');
    const overflowMenu = el('overflow-menu');
    const overflowWrapper = document.querySelector('.overflow-wrapper');
    if (!inputLeft || !overflowMenu || !overflowWrapper) return;

    // Buttons that can be collapsed (in reverse priority — last collapsed first)
    // `plan-toggle-btn` (P6-12) goes first so it collapses before Shell and Web
    // — their relative order is untouched — and lands in the overflow menu with
    // a text label rather than being silently clipped by the bar's overflow.
    // `B1730`: Conversation first of all, a person's own mode the + menu's
    // Modes lists with the others, so it is the first to fold away.
    const collapsibleIds = ['conversation-toggle-btn', 'plan-toggle-btn', 'bash-toggle-btn', 'web-toggle-btn'];
    const collapsibleBtns = collapsibleIds.map(id => el(id)).filter(Boolean);
    // Map of toolbar btn id → overflow mirror element (created dynamically)
    const overflowMirrors = new Map();

    // `P25-01`: a collapsed chip is reached through *Modes ›* in the + menu
    // (`composerMenu.js`), which lists every mode with its state — so no
    // mirror is made here any more, and the Modes row's dot says a collapsed
    // mode is on.
    function syncMirrorStates() {
      overflowMirrors.forEach((mirror, btnId) => {
        const btn = el(btnId);
        if (btn) mirror.classList.toggle('active', btn.classList.contains('active'));
      });
      updatePlusDot();
    }

    function checkToolbarOverflow() {
      const inputBottom = inputLeft.parentElement;
      if (!inputBottom) return;
      const rightEl = document.querySelector('.chat-input-right');
      const available = inputBottom.clientWidth -
        (rightEl ? rightEl.offsetWidth : 0) - 16;

      // Uncollapse all to measure natural widths
      collapsibleBtns.forEach(btn => btn.classList.remove('toolbar-collapsed'));
      overflowMirrors.forEach(m => m.style.display = 'none');

      // Temporarily allow overflow for accurate measurement
      const prevOverflow = inputLeft.style.overflow;
      inputLeft.style.overflow = 'visible';
      inputLeft.style.flexWrap = 'nowrap';

      // Force reflow then measure each child
      void inputLeft.offsetWidth;

      // The + (attach) button lives in the box's own row now (2026-11-01), so
      // it takes none of the deck's room; measured only if it is in this row.
      const wrapperWidth = inputLeft.contains(overflowWrapper) ? overflowWrapper.offsetWidth + 4 : 0;

      // Measure each collapsible button's natural width
      const btnWidths = collapsibleBtns.map(btn => btn.offsetWidth + 4);

      // Measure non-collapsible, non-wrapper children (tool indicators etc)
      let otherWidth = 0;
      Array.from(inputLeft.children).forEach(c => {
        if (c === overflowWrapper) return;
        if (collapsibleBtns.includes(c)) return;
        if (c.offsetWidth) otherWidth += c.offsetWidth + 4;
      });

      let totalWidth = wrapperWidth + otherWidth + btnWidths.reduce((a, b) => a + b, 0);

      // Force-collapse shell & search when research mode + doc panel are both active
      const _resChk = el('research-toggle');
      const _researchOn = _resChk && _resChk.checked;
      const _docViewOn = document.body.classList.contains('doc-view');
      if (_researchOn && _docViewOn) {
        collapsibleBtns.forEach(btn => {
          btn.classList.add('toolbar-collapsed');
          const mirror = overflowMirrors.get(btn.id);
          if (mirror) mirror.style.display = '';
        });
        inputLeft.style.overflow = prevOverflow;
        inputLeft.style.flexWrap = '';
        syncMirrorStates();
        return;
      }

      // Collapse from lowest priority until it fits
      if (totalWidth > available) {
        for (let i = 0; i < collapsibleBtns.length; i++) {
          collapsibleBtns[i].classList.add('toolbar-collapsed');
          const mirror = overflowMirrors.get(collapsibleBtns[i].id);
          if (mirror) mirror.style.display = '';
          totalWidth -= btnWidths[i];
          if (totalWidth <= available) break;
        }
      }

      // Restore
      inputLeft.style.overflow = prevOverflow;
      inputLeft.style.flexWrap = '';
      syncMirrorStates();
    }

    // Observe active class changes to sync mirror states
    const observer = new MutationObserver(() => syncMirrorStates());
    collapsibleBtns.forEach(btn => {
      observer.observe(btn, { attributes: true, attributeFilter: ['class'] });
    });

    // Run on resize and on load
    window.addEventListener('resize', () => requestAnimationFrame(checkToolbarOverflow));
    // Run immediately (state is already restored by this point)
    checkToolbarOverflow();
    // Re-check when sidebar toggles (changes available width)
    document.addEventListener('overflow-state-change', () =>
      requestAnimationFrame(checkToolbarOverflow));
    // Also re-check when sidebar visibility changes
    const sidebarEl = el('sidebar');
    if (sidebarEl) {
      new MutationObserver(() => requestAnimationFrame(checkToolbarOverflow))
        .observe(sidebarEl, { attributes: true, attributeFilter: ['class'] });
    }
    // Re-check when doc panel opens/closes (body.doc-view toggled)
    new MutationObserver(() => requestAnimationFrame(checkToolbarOverflow))
      .observe(document.body, { attributes: true, attributeFilter: ['class'] });
    // Re-check when input bar itself resizes (e.g. doc panel drag)
    const inputBottom = inputLeft.parentElement;
    if (inputBottom) {
      new ResizeObserver(() => requestAnimationFrame(checkToolbarOverflow)).observe(inputBottom);
    }
    // And when the right-hand group grows or shrinks on its own: the approval
    // chip and the effort dial appear once the chat and the model are known,
    // and the context ring takes its figure after the first turn — none of
    // which changes the row's own size, so the observer above never saw them
    // and the mode toggle was drawn over the switches (measured 2026-11-01 at
    // a 486 px bar during a run).
    const rightGroup = document.querySelector('.chat-input-right');
    if (rightGroup) {
      new ResizeObserver(() => requestAnimationFrame(checkToolbarOverflow)).observe(rightGroup);
    }
  })();

  // ── Auto-hide model picker when textarea area is too narrow ──
  (function initModelPickerResponsive() {
    const inputTop = document.querySelector('.chat-input-top');
    const pickerWrap = el('model-picker-wrap');
    if (!inputTop || !pickerWrap) return;

    const PLACEHOLDER_COMPACT_WIDTH = 400;
    const PICKER_HIDE_WIDTH = 220;
    const TOOLBAR_HIDE_WIDTH = 160;
	    const textarea = el('message');
	    const inputBottom = document.querySelector('.chat-input-bottom');
	    const _isMobile = 'ontouchstart' in window || navigator.maxTouchPoints > 0;

	    // `P23-04` (CHAT-U-10). The box says what it is for. On a phone it
	    // alternated with "Swipe to toggle plan" every 5 s, for ever; the
	    // swipe is in the Plan chip's tooltip now (`syncPlanToggle`).
	    function setComposerPlaceholder(width) {
	      if (!textarea) return;
	      // `B1726`. While dictation says what it is doing in the box
	      // ("Listening . . .", "Transcribing . . ."), the box's own prompt
	      // waits; `voiceRecorder.js` gives it back, and says so (below).
	      if (textarea.dataset.dictation) return;
	      // The cockpit composer also names the two doors a person might not know.
	      const wide = document.documentElement.classList.contains('cockpit')
	        ? 'Message Pantheon  ·  / commands  ·  @ agents' : 'Message Pantheon…';
	      textarea.setAttribute('placeholder', width < PLACEHOLDER_COMPACT_WIDTH ? 'Message…' : (width < 520 ? 'Message Pantheon…' : wide));
	    }

		    function checkPickerOverflow() {
		      const w = inputTop.clientWidth || window.innerWidth || 0;
		      const hasText = !!(textarea && textarea.value && textarea.value.trim());
		      if (_isMobile) {
		        // Mobile has much less horizontal room: any typed text should get
		        // the full composer row, matching plan-mode's collision behavior.
		        pickerWrap.classList.toggle('picker-auto-hidden', hasText);
		        setComposerPlaceholder(w);
		        return;
		      }
		      // Hide model picker
		      pickerWrap.classList.toggle('picker-auto-hidden', w < PICKER_HIDE_WIDTH);
	      // Keep a prompt inside the composer even when the picker crowds the row.
	      // A blank placeholder makes the mobile/compact empty state feel broken.
	      setComposerPlaceholder(w);
      // Hide entire bottom toolbar (tools, mode toggle) — only send button remains
      if (inputBottom) {
        inputBottom.classList.toggle('toolbar-auto-hidden', w < TOOLBAR_HIDE_WIDTH);
      }
    }

    // A touch draft can be cleared without changing the row's height.
    // The resize observer alone then leaves the model picker under the text.
    if (_isMobile && textarea) textarea.addEventListener('input', checkPickerOverflow);
    const ro = new ResizeObserver(() => requestAnimationFrame(checkPickerOverflow));
    ro.observe(inputTop);
    // `B1726`. Dictation's pill takes the model picker's place while it shows,
    // so the box is measured again for its width; and when dictation ends the
    // prompt is the one for the width the box is now.
    window.addEventListener('pantheon:dictation', (e) => {
      const ended = !(e && e.detail && e.detail.state);
      requestAnimationFrame(() => {
        if (textarea) uiModule.autoResize(textarea);
        if (ended) checkPickerOverflow();
      });
    });
    checkPickerOverflow();
  })();

  // `B1730`. Conversation: each person's own switch for the agent saying its
  // replies out loud (`js/conversation.js`), the composer's chip. The + menu's
  // hidden "TTS Mode" row, which was this switch with no name and no home,
  // is the same switch now: it flips Conversation and shows its state.
  try { initConversation(); } catch (e) { console.warn('Conversation did not start', e); }
  (function initTTSToggle() {
    const ttsBtn = document.getElementById('overflow-tts-btn');
    if (!ttsBtn) return;
    ttsBtn.setAttribute('data-conversation-switch', '');
    ttsBtn.addEventListener('click', async () => {
      await toggleConversation();
      updatePlusDot();
    });
  })();


  // ── Compare indicator (sidebar only, no overflow) ──
  const compareIndicatorBtn = el('compare-indicator-btn');
  if (compareIndicatorBtn) {
    compareIndicatorBtn.addEventListener('click', () => {
      if (compareModule && compareModule.isActive()) {
        compareModule.closeCompare();
      }
    });
  }

  // ── Overflow RAG toggle ──
  const overflowRagBtn = el('overflow-rag-btn');
  const ragIndicatorBtn = el('rag-indicator-btn');
  if (overflowRagBtn) {
    overflowRagBtn.addEventListener('click', () => {
      const chk = el('rag-toggle');
      const isActive = chk ? !chk.checked : true;
      _syncRagIndicator(isActive);
    });
  }
  if (ragIndicatorBtn) {
    ragIndicatorBtn.addEventListener('click', () => {
      _syncRagIndicator(false);
    });
  }

  // ── Group toggle button (chatbox indicator) — click to deactivate ──
  const groupToggleBtn = el('group-toggle-btn');
  if (groupToggleBtn) {
    groupToggleBtn.addEventListener('click', () => {
      _syncGroupIndicator(false);
      groupModule.stopGroup();
    });
  }

  // ── Incognito mode toggle (on welcome screen) ──
  const incognitoBtn = el('incognito-btn');
  const INCOGNITO_EYE_OPEN = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>';
  const INCOGNITO_EYE_CLOSED = '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><line x1="8" y1="16" x2="16" y2="8"/><line x1="8" y1="8" x2="16" y2="16"/></svg>';
  const SESSION_ICON_CHAT = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>';
  const SESSION_ICON_INCOGNITO = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94"/><path d="M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19"/><path d="M14.12 14.12a3 3 0 1 1-4.24-4.24"/><line x1="1" y1="1" x2="23" y2="23"/></svg>';

  function _syncSessionIncognitoIcon(active) {
    const activeSession = document.querySelector('.list-item.active-session .session-icon');
    if (activeSession) {
      activeSession.innerHTML = active ? SESSION_ICON_INCOGNITO : SESSION_ICON_CHAT;
      activeSession.style.color = active ? 'var(--accent)' : '';
    }
  }

  if (incognitoBtn) {
    incognitoBtn.addEventListener('mousedown', (e) => e.preventDefault());
    incognitoBtn.addEventListener('click', () => {
      // Don't toggle mid-chat — incognito only changeable from welcome screen
      const ws = el('welcome-screen');
      if (ws && ws.classList.contains('hidden')) return;
      const chk = el('incognito-toggle');
      chk.checked = !chk.checked;
      incognitoBtn.classList.toggle('active', chk.checked);
      const tipEl = el('welcome-tip');
      // `P23-04` (§ 5, names): the control's name, said once.
      incognitoBtn.title = 'Nobody — no memory, nothing saved';
      const welcomeName = document.querySelector('.welcome-name');
      if (chk.checked) {
        try {
          if (sessionModule && sessionModule.setCurrentSessionId) sessionModule.setCurrentSessionId(null);
          const box = el('chat-history');
          if (box) box.innerHTML = '';
        } catch (_) {}
        incognitoBtn.innerHTML = INCOGNITO_EYE_CLOSED + '<span class="incognito-label">Nobody</span>';
        if (welcomeName) {
          welcomeName.dataset.originalHtml = welcomeName.innerHTML;
          welcomeName.innerHTML = '<svg class="welcome-boat" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><line x1="8" y1="16" x2="16" y2="8"/><line x1="8" y1="8" x2="16" y2="16"/></svg>Nobody';
          // Restart the L→R clip-wipe reveal on the new label
          welcomeName.style.animation = 'none';
          welcomeName.offsetHeight;
          welcomeName.style.animation = '';
        }
        if (ws) { ws.style.animation = 'none'; ws.offsetHeight; ws.style.animation = 'welcome-enter 0.3s ease-out both'; }
        const welcomeSub = el('welcome-sub');
        if (welcomeSub) {
          if (!welcomeSub.dataset.originalText) welcomeSub.dataset.originalText = welcomeSub.textContent;
          // `P23-05` (fx-chat's hand-off row 9): the heading says *Nobody*; the line
          // under it says what that means, once, and does not joke.
          welcomeSub.textContent = 'No memory, nothing saved.';
          welcomeSub.style.display = '';
        }
        if (tipEl) { tipEl.dataset.originalTip = tipEl.textContent; tipEl.textContent = ''; tipEl.style.opacity = '0.5'; tipEl.style.marginTop = '8px'; }
        // Default to plain chat: disable tools visually, switch to chat mode.
        // IMPORTANT: don't overwrite the user's persisted per-mode tool prefs
        // (`web_agent`, `bash_agent`, `web_chat`, `bash_chat`). Nobody mode is
        // ephemeral — their agent-mode defaults must come back on toggle-off.
        const beforeNobody = Storage.getJSON(Storage.KEYS.TOGGLES, {}) || {};
        if (!beforeNobody.nobody_prev_mode) beforeNobody.nobody_prev_mode = beforeNobody.mode || 'agent';
        Storage.setJSON(Storage.KEYS.TOGGLES, beforeNobody);
        const _offIds = ['web-toggle', 'bash-toggle', 'research-toggle'];
        _offIds.forEach(id => { const c = el(id); if (c) c.checked = false; });
        ['web-toggle-btn', 'bash-toggle-btn'].forEach(id => { const b = el(id); if (b) b.classList.remove('active'); });
        if (typeof window.__pantheonSetChatMode === 'function') {
          window.__pantheonSetChatMode('chat');
        } else {
          const _ab = el('mode-agent-btn'), _cb = el('mode-chat-btn');
          if (_ab) {
            _ab.classList.remove('active');
            _ab.setAttribute('aria-pressed', 'false');
          }
          if (_cb) {
            _cb.classList.add('active');
            _cb.setAttribute('aria-pressed', 'true');
          }
          const _toggle = _ab?.closest('.mode-toggle') || _cb?.closest('.mode-toggle');
          if (_toggle) _toggle.classList.add('mode-chat');
          const ts = Storage.getJSON(Storage.KEYS.TOGGLES, {});
          ts.mode = 'chat';
          Storage.setJSON(Storage.KEYS.TOGGLES, ts);
        }
        const ts = Storage.getJSON(Storage.KEYS.TOGGLES, {});
        ts.research = false;
        Storage.setJSON(Storage.KEYS.TOGGLES, ts);
      } else {
        incognitoBtn.innerHTML = INCOGNITO_EYE_OPEN + '<span class="incognito-label">Nobody</span>';
        if (welcomeName && welcomeName.dataset.originalHtml) {
          welcomeName.innerHTML = welcomeName.dataset.originalHtml;
          // Restart the L→R clip-wipe reveal on the restored label
          welcomeName.style.animation = 'none';
          welcomeName.offsetHeight;
          welcomeName.style.animation = '';
        }
        if (ws) { ws.style.animation = 'none'; ws.offsetHeight; ws.style.animation = 'welcome-enter 0.3s ease-out both'; }
        const welcomeSub2 = el('welcome-sub');
        if (welcomeSub2) {
          if (welcomeSub2.dataset.originalText) {
            welcomeSub2.textContent = welcomeSub2.dataset.originalText;
            delete welcomeSub2.dataset.originalText;
          }
          welcomeSub2.style.display = '';
        }
        if (tipEl && tipEl.dataset.originalTip) { tipEl.textContent = tipEl.dataset.originalTip; tipEl.style.opacity = ''; tipEl.style.marginTop = ''; }
        // Heal any previously-persisted false values from the old Nobody bug
        // so agent-mode defaults (web/bash ON) come back.
        const _ts = Storage.getJSON(Storage.KEYS.TOGGLES, {});
        const _restoreMode = _ts.nobody_prev_mode || 'agent';
        delete _ts.nobody_prev_mode;
        ['web_agent', 'bash_agent', 'web_chat', 'bash_chat'].forEach(k => {
          if (_ts[k] === false) delete _ts[k];
        });
        Storage.setJSON(Storage.KEYS.TOGGLES, _ts);
        if (typeof window.__pantheonSetChatMode === 'function') {
          window.__pantheonSetChatMode(_restoreMode === 'chat' ? 'chat' : 'agent');
        }
        // Reapply the current mode's real defaults to the visible toggles
        const _curMode = (Storage.getJSON(Storage.KEYS.TOGGLES, {}) || {}).mode || 'chat';
        try { applyModeToToggles(_curMode); } catch (_) {}
      }
      // If toggled off mid-chat (welcome screen hidden), hide the button
      if (!chk.checked && ws && ws.classList.contains('hidden')) {
        incognitoBtn.style.display = 'none';
      }
      // Show/hide persistent incognito indicator in top bar
      const _incInd = el('incognito-indicator');
      if (_incInd) _incInd.style.display = chk.checked ? '' : 'none';
      // Update active session icon in sidebar
      _syncSessionIncognitoIcon(chk.checked);
    });
  }

  // Incognito indicator click — deactivate incognito
  const incognitoIndicator = el('incognito-indicator');
  if (incognitoIndicator) {
    incognitoIndicator.addEventListener('click', () => {
      if (incognitoBtn) incognitoBtn.click();
      else {
        const chk = el('incognito-toggle');
        if (chk) { chk.checked = false; }
        incognitoIndicator.style.display = 'none';
      }
    });
  }

  // ── Deactivate incognito mode (called on new session) ──
  function _deactivateIncognito() {
    const chk = el('incognito-toggle');
    if (!chk || !chk.checked) return;
    if (incognitoBtn) incognitoBtn.click();
  }

  // ── UI Visibility (Customize UI modal) ──
  const UI_VIS_KEY = 'pantheon-ui-visibility';

  // Keys that need admin to toggle off (reserved for future use)
  const UI_VIS_ADMIN_ONLY = new Set([]);

  function loadUIVis() {
    return Storage.getJSON(UI_VIS_KEY, {});
  }

  function saveUIVis(state) {
    Storage.setJSON(UI_VIS_KEY, state);
  }

  // `H05`, then `P23-03`. Element ids the admin (or this person's privileges)
  // switched off outrank this browser's Appearance preferences — a "show in
  // sidebar" toggle is not a way to re-enable a tool somebody else turned off.
  // H05 kept a set here that only the features fetch filled; the privilege
  // pass never wrote to it, so any Appearance flip brought a privilege-hidden
  // tool back (`SET-M-3`). The set is the table's now (`ui_visibility.js`,
  // `window.__pantheonFeatureHiddenIds`), and `applyUIVis` hands this browser's
  // column to the same applier as its last step, so the order of the passes
  // cannot decide the outcome.
  //
  // The one guard every programmatic door goes through (`el.click()` on a
  // hidden sidebar row — the `open_*` shortcuts, the rail, `/open`, a link).
  installToolDoorGuard();

  function applyUIVis(state) {
    // resolveVisibility computes selector→visible (pure; ui_visibility.js),
    // including the tools-section parent rule that hides every tool rail
    // launcher when Tools is off. Apply the result to the DOM here.
    for (const [selector, visible] of Object.entries(resolveVisibility(state))) {
      document.querySelectorAll(selector).forEach(el => {
        el.style.display = visible ? '' : 'none';
      });
    }
    // The admin's switches outrank the user's Appearance preferences, so the
    // table runs after the preference pass and not before it (`H05`): it hides
    // every door of a tool any column took away, this browser's included.
    applyToolVisibility({ ui: state });
    // Drag reorder: use body class so dynamically created handles are covered
    const dragEnabled = state['section-drag-reorder'] === true;
    document.body.classList.toggle('rearrange-mode', dragEnabled);
    document.querySelectorAll('.section[draggable]').forEach(el => {
      el.setAttribute('draggable', dragEnabled ? 'true' : 'false');
    });
    // Text-only emojis toggle. Default is OFF so model-emitted shortcodes
    // like `:blush:` render through the normal emoji path.
    // `B2518`: line-icon emojis (off by default: the system's own emoji),
    // applied before text-only so the chat in view is redrawn the new way.
    document.body.classList.toggle('line-emojis', state['line-emojis'] === true);
    const _chatHistory = document.getElementById('chat-history');
    if (_chatHistory) markdownModule.restyleEmoji(_chatHistory);
    applyTextEmojis(state['text-emojis'] === true);
    // Hide thinking sections toggle (show-thinking: checked=show, unchecked=hide)
    document.body.classList.toggle('hide-thinking', state['show-thinking'] === false);
    // Fullwidth chat toggle (chat-fullwidth: checked=fullwidth, unchecked=big-padding
    document.body.classList.toggle('fullwidth-chat', state['chat-fullwidth'] === true);
  }

  // Rearrange toggles in session/model sort dropdowns
  function syncRearrangeChecks() {
    const on = loadUIVis()['section-drag-reorder'] === true;
    document.querySelectorAll('.rearrange-toggle .rearrange-check').forEach(ch => {
      ch.style.opacity = on ? '1' : '0';
    });
  }
  document.querySelectorAll('.rearrange-toggle').forEach(toggle => {
    toggle.addEventListener('click', () => {
      const state = loadUIVis();
      const wasOn = state['section-drag-reorder'] === true;
      state['section-drag-reorder'] = !wasOn;
      saveUIVis(state);
      applyUIVis(state);
      syncRearrangeChecks();
      uiModule.showToast(!wasOn ? 'Rearrange enabled' : 'Rearrange disabled');
      // Close the dropdown the toggle lives in — the sort dropdown's own
      // click-stopPropagation means it won't close on its own.
      const dd = toggle.closest('[id$="-sort-dropdown"]');
      if (dd) dd.style.display = 'none';
    });
  });

  // Esc exits rearrange mode (no matter where focus/mouse is) — matches the
  // global Esc-cancels-select pattern. Capture phase so a sort dropdown that
  // happens to be open doesn't swallow it first.
  document.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape') return;
    if (!document.body.classList.contains('rearrange-mode')) return;
    e.preventDefault();
    e.stopPropagation();
    const state = loadUIVis();
    state['section-drag-reorder'] = false;
    saveUIVis(state);
    applyUIVis(state);
    syncRearrangeChecks();
    uiModule.showToast('Rearrange disabled');
  }, true);
  // Sync checkmarks when dropdowns open
  const _sessionSortBtn = el('session-sort-btn');
  if (_sessionSortBtn) _sessionSortBtn.addEventListener('click', syncRearrangeChecks);
  syncRearrangeChecks();

  // ── Text-only emoji conversion ──
  // Regex matching most emoji codepoints (Emoji_Presentation + common sequences)
  const EMOJI_RE = /(?:\p{Emoji_Presentation}|\p{Extended_Pictographic})(?:\uFE0F|\u200D(?:\p{Emoji_Presentation}|\p{Extended_Pictographic}))*/gu;

  // Common emoji → text description map
  const EMOJI_MAP = {
    '😀':'grinning','😃':'smiley','😄':'smile','😁':'grin','😆':'laughing','😅':'sweat smile',
    '🤣':'rofl','😂':'joy','🙂':'slightly smiling','🙃':'upside down','😉':'wink',
    '😊':'blush','😇':'innocent','🥰':'smiling hearts','😍':'heart eyes','🤩':'star struck',
    '😘':'kissing heart','😗':'kissing','😚':'kissing closed eyes','😙':'kissing smiling eyes',
    '🥲':'smiling tear','😋':'yum','😛':'tongue','😜':'winking tongue','🤪':'zany',
    '😝':'squinting tongue','🤑':'money mouth','🤗':'hugging','🤭':'hand over mouth',
    '🤫':'shushing','🤔':'thinking','🫡':'saluting','🤐':'zipper mouth','🤨':'raised eyebrow',
    '😐':'neutral','😑':'expressionless','😶':'no mouth','🫥':'dotted line face',
    '😏':'smirk','😒':'unamused','🙄':'eye roll','😬':'grimacing','🤥':'lying',
    '😌':'relieved','😔':'pensive','😪':'sleepy','🤤':'drooling','😴':'sleeping',
    '😷':'mask','🤒':'thermometer','🤕':'head bandage','🤢':'nauseated','🤮':'vomiting',
    '🥵':'hot','🥶':'cold','🥴':'woozy','😵':'dizzy','🤯':'exploding head',
    '🤠':'cowboy','🥳':'party','🥸':'disguised','😎':'sunglasses','🤓':'nerd',
    '🧐':'monocle','😕':'confused','🫤':'diagonal mouth','😟':'worried','🙁':'slightly frowning',
    '😮':'open mouth','😯':'hushed','😲':'astonished','😳':'flushed','🥺':'pleading',
    '🥹':'holding back tears','😦':'frowning open mouth','😧':'anguished','😨':'fearful',
    '😰':'anxious sweat','😥':'sad relieved','😢':'crying','😭':'sobbing','😱':'screaming',
    '😖':'confounded','😣':'persevering','😞':'disappointed','😓':'downcast sweat',
    '😩':'weary','😫':'tired','🥱':'yawning','😤':'triumph','😡':'pouting',
    '😠':'angry','🤬':'swearing','😈':'smiling devil','👿':'angry devil',
    '💀':'skull','☠️':'skull crossbones','💩':'poop','🤡':'clown','👹':'ogre','👺':'goblin',
    '👻':'ghost','👽':'alien','👾':'space invader','🤖':'robot',
    '😺':'smiling cat','😸':'grinning cat','😹':'tears of joy cat','😻':'heart eyes cat',
    '😼':'wry cat','😽':'kissing cat','🙀':'weary cat','😿':'crying cat','😾':'pouting cat',
    '🙈':'see no evil','🙉':'hear no evil','🙊':'speak no evil',
    '👋':'wave','🤚':'raised back of hand','🖐️':'hand with fingers splayed','✋':'raised hand',
    '🖖':'vulcan salute','🫱':'rightward hand','🫲':'leftward hand',
    '👌':'ok hand','🤌':'pinched fingers','🤏':'pinching hand','✌️':'victory',
    '🤞':'crossed fingers','🫰':'hand with index finger and thumb crossed',
    '🤟':'love you','🤘':'rock on','🤙':'call me','👈':'point left','👉':'point right',
    '👆':'point up','🖕':'middle finger','👇':'point down','☝️':'index up',
    '🫵':'point at viewer','👍':'thumbs up','👎':'thumbs down','✊':'raised fist',
    '👊':'fist bump','🤛':'left fist','🤜':'right fist','👏':'clap','🙌':'raising hands',
    '🫶':'heart hands','👐':'open hands','🤲':'palms up','🤝':'handshake','🙏':'pray',
    '✍️':'writing','💅':'nail polish','🤳':'selfie','💪':'flexed biceps',
    '❤️':'red heart','🧡':'orange heart','💛':'yellow heart','💚':'green heart',
    '💙':'blue heart','💜':'purple heart','🖤':'black heart','🤍':'white heart',
    '🩷':'pink heart','🩵':'light blue heart','🩶':'grey heart','🤎':'brown heart',
    '💔':'broken heart','❤️‍🔥':'heart on fire','❤️‍🩹':'mending heart',
    '💕':'two hearts','💞':'revolving hearts','💓':'heartbeat','💗':'growing heart',
    '💖':'sparkling heart','💘':'heart with arrow','💝':'heart with ribbon',
    '💟':'heart decoration','🔥':'fire','💯':'100','✨':'sparkles','⭐':'star',
    '🌟':'glowing star','💫':'dizzy star','🎉':'party popper','🎊':'confetti ball',
    '🎈':'balloon','🎁':'gift','🏆':'trophy','🥇':'1st place','🥈':'2nd place','🥉':'3rd place',
    '⚡':'zap','💡':'light bulb','🔑':'key','🔒':'locked','🔓':'unlocked',
    '🔔':'bell','🔕':'bell off','📢':'loudspeaker','📣':'megaphone',
    '💬':'speech bubble','💭':'thought bubble','🗯️':'anger bubble',
    '✅':'check mark','❌':'cross mark','❓':'question','❗':'exclamation',
    '⚠️':'warning','🚫':'prohibited','⛔':'no entry','🔴':'red circle','🟢':'green circle',
    '🔵':'blue circle','🟡':'yellow circle','⚪':'white circle','⚫':'black circle',
    '🟠':'orange circle','🟣':'purple circle','🟤':'brown circle',
    '📁':'folder','📂':'open folder','📄':'document','📝':'memo','📎':'paperclip',
    '📌':'pin','📍':'round pin','🔗':'link','📊':'bar chart','📈':'chart up','📉':'chart down',
    '🔍':'magnifying glass left','🔎':'magnifying glass right',
    '🌐':'globe','🌍':'globe europe','🌎':'globe americas','🌏':'globe asia',
    '🕐':'clock 1','🕑':'clock 2','🕒':'clock 3','🕓':'clock 4',
    '⏰':'alarm clock','⏳':'hourglass flowing','⌛':'hourglass done',
    '🚀':'rocket','✈️':'airplane','🚗':'car','🚂':'train','🚢':'ship',
    '🏠':'house','🏢':'building','🏗️':'construction','🏭':'factory',
    '🎵':'musical note','🎶':'musical notes','🎤':'microphone','🎧':'headphones',
    '📷':'camera','📸':'camera flash','🎬':'clapperboard','📺':'television',
    '💻':'laptop','🖥️':'desktop','📱':'mobile phone','☎️':'telephone',
    '🔧':'wrench','🔨':'hammer','⚙️':'gear','🧲':'magnet','🧪':'test tube','🔬':'microscope',
    '📚':'books','📖':'open book','✏️':'pencil','🖊️':'pen','🖋️':'fountain pen',
    '🎯':'bullseye','♟️':'chess pawn','🎲':'game die','🧩':'puzzle piece',
    '🍕':'pizza','🍔':'burger','🍟':'fries','🌮':'taco','🍣':'sushi','🍩':'donut',
    '☕':'coffee','🍺':'beer','🍷':'wine','🥤':'cup with straw',
    '🐶':'dog','🐱':'cat','🐭':'mouse','🐹':'hamster','🐰':'rabbit','🦊':'fox',
    '🐻':'bear','🐼':'panda','🐨':'koala','🐯':'tiger','🦁':'lion','🐮':'cow',
    '🐷':'pig','🐸':'frog','🐵':'monkey','🐔':'chicken','🐧':'penguin','🐦':'bird',
    '🦅':'eagle','🦆':'duck','🦉':'owl','🐺':'wolf','🐗':'boar','🐴':'horse',
    '🦄':'unicorn','🐝':'bee','🐛':'bug','🦋':'butterfly','🐌':'snail','🐞':'ladybug',
    '🐍':'snake','🐢':'turtle','🐙':'octopus','🦀':'crab','🐠':'tropical fish',
    '🐳':'whale','🐋':'whale','🦈':'shark','🐊':'crocodile','🦕':'sauropod','🦖':'t-rex',
    '🌸':'cherry blossom','🌹':'rose','🌻':'sunflower','🌺':'hibiscus','🌷':'tulip',
    '🌱':'seedling','🌲':'evergreen tree','🌳':'deciduous tree','🍀':'four leaf clover',
    '🍎':'red apple','🍐':'pear','🍊':'tangerine','🍋':'lemon','🍌':'banana',
    '🍉':'watermelon','🍇':'grapes','🍓':'strawberry','🫐':'blueberries','🍑':'peach',
    '🌈':'rainbow','☀️':'sun','🌤️':'sun behind cloud','⛅':'sun behind cloud','☁️':'cloud',
    '🌧️':'rain','⛈️':'thunder','❄️':'snowflake','🌊':'wave',
    '👀':'eyes','👁️':'eye','👂':'ear','👃':'nose','👄':'mouth','👅':'tongue',
    '🧠':'brain','🦴':'bone','🦷':'tooth','👶':'baby','🧒':'child','👦':'boy','👧':'girl',
    '🧑':'person','👨':'man','👩':'woman','🧓':'older person',
    '👮':'police officer','🧑‍💻':'technologist','👨‍💻':'man technologist',
    '👩‍💻':'woman technologist',
    '🎓':'graduation cap','🧢':'billed cap','👑':'crown','💎':'gem','👓':'glasses','🕶️':'sunglasses',
    '🩸':'drop of blood','💊':'pill','🩹':'bandage','🧬':'dna','🦠':'microbe',
    '☢️':'radioactive','☣️':'biohazard','♻️':'recycling',
    '🏳️':'white flag','🏴':'black flag','🚩':'red flag','🏁':'checkered flag',
    '➡️':'right arrow','⬅️':'left arrow','⬆️':'up arrow','⬇️':'down arrow',
    '↗️':'upper right arrow','↘️':'lower right arrow','↙️':'lower left arrow','↖️':'upper left arrow',
    '↩️':'left curve','↪️':'right curve','🔄':'counterclockwise','🔃':'clockwise',
    '➕':'plus','➖':'minus','➗':'division','✖️':'multiply','♾️':'infinity',
    '‼️':'double exclamation','⁉️':'exclamation question',
    '©️':'copyright','®️':'registered','™️':'trademark',
  };

  function emojiToText(str) {
    return str.replace(EMOJI_RE, (match) => {
      const desc = EMOJI_MAP[match];
      if (desc) return ':' + desc + ':';
      // Fallback: use the emoji's Unicode name if available, or skip
      return ':emoji:';
    });
  }

  const _DEOJ_SKIP = '.sources-section, .thinking-toggle, .memory-used-pill';

  /** Walk all text nodes inside an element and replace emojis with text descriptions */
  function deEmojify(root) {
    if (!root || !root.querySelectorAll) return;
    // `B2518`: a system emoji's span goes too, so its spelled-out name is set
    // in the text's own font, not the emoji face.
    root.querySelectorAll('.emoji-sys').forEach((span) => {
      if (span.closest(_DEOJ_SKIP)) return;
      span.replaceWith(document.createTextNode(emojiToText(span.textContent || '')));
    });
    // Line-icon spans from svgifyEmoji — Unicode lives in aria-label only
    root.querySelectorAll('.emoji[aria-label]').forEach((span) => {
      if (span.closest(_DEOJ_SKIP)) return;
      const label = span.getAttribute('aria-label') || '';
      span.replaceWith(document.createTextNode(emojiToText(label)));
    });
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    for (const node of nodes) {
      // Skip UI elements that use unicode symbols as functional icons
      if (node.parentElement && node.parentElement.closest(_DEOJ_SKIP)) continue;
      if (EMOJI_RE.test(node.textContent)) {
        EMOJI_RE.lastIndex = 0; // reset regex state
        node.textContent = emojiToText(node.textContent);
      }
    }
  }

  /** Apply or remove text-emoji mode on all chat messages */
  function applyTextEmojis(enabled) {
    document.body.classList.toggle('text-emojis', enabled);
    if (enabled) {
      document.querySelectorAll('.msg .body').forEach(deEmojify);
    }
  }

  // Observe chat history for new/changed messages — de-emojify on the fly
  let _deEmojifyTimer = null;
  const _chatObs = new MutationObserver(() => {
    if (!document.body.classList.contains('text-emojis')) return;
    clearTimeout(_deEmojifyTimer);
    _deEmojifyTimer = setTimeout(() => {
      document.querySelectorAll('.msg .body').forEach(deEmojify);
    }, 150);
  });
  const _chatBox = document.getElementById('chat-history');
  if (_chatBox) _chatObs.observe(_chatBox, { childList: true, subtree: true });

  // Migrate old toolbar visibility key if present
  (function migrateOldToolbarVis() {
    const OLD_KEY = 'pantheon-toolbar-visibility';
    try {
      const old = Storage.getJSON(OLD_KEY, null);
      if (old && typeof old === 'object') {
        const current = loadUIVis();
        let migrated = false;
        Object.entries(old).forEach(([btnId, val]) => {
          if (current[btnId] === undefined) {
            current[btnId] = val;
            migrated = true;
          }
        });
        if (migrated) saveUIVis(current);
        Storage.remove(OLD_KEY);
      }
    } catch {}
  })();

  // Expose UI visibility functions for admin.js
  window.loadUIVis = loadUIVis;
  window.saveUIVis = saveUIVis;
  window.applyUIVis = applyUIVis;
  window.UI_VIS_ADMIN_ONLY = UI_VIS_ADMIN_ONLY;
  window.UI_VIS_DEFAULT_OFF = UI_VIS_DEFAULT_OFF;

  (function initUIVisibility() {
    // Apply saved visibility on load
    applyUIVis(loadUIVis());

    // The only two modals without a per-module makeWindowDraggable call. Wire
    // them onto the shared helper, drag-only, to match their old behavior.
    try {
      ['custom-preset-modal', 'rename-session-modal'].forEach((id) => {
        const m = document.getElementById(id);
        if (!m) return;
        const content = m.querySelector('.modal-content');
        const header = m.querySelector('.modal-header');
        if (!content || !header) return;
        makeWindowDraggable(m, {
          content, header,
          skipSelector: '.close-btn',
          enableDock: false,
          enableResize: false,
        });
        // Re-center on open (these persist in the DOM). Guard on the
        // hidden→visible edge so it never fires mid-drag.
        let wasHidden = m.classList.contains('hidden');
        new MutationObserver(() => {
          const isHidden = m.classList.contains('hidden');
          if (wasHidden && !isHidden) {
            content.style.position = '';
            content.style.left = '';
            content.style.top = '';
            content.style.right = '';
            content.style.bottom = '';
            content.style.margin = '';
          }
          wasHidden = isHidden;
        }).observe(m, { attributes: true, attributeFilter: ['class'] });
      });
    } catch (e) { console.error('Dialog drag init error:', e); }
  })();

  // ── Modal minimize → dock ──
  // Adds a "_" button next to every modal's close button. Clicking it hides
  // the modal and adds an entry to a fixed bottom dock; clicking the dock
  // entry restores the modal. Works for hand-rolled and dynamically-created
  // modals via a MutationObserver on document.body.
  (function initModalMinimize() {
    // custom-preset-modal (the Prompt window) is handled by the new
    // modalManager dock (registered in _AUTO_WIRE), so the legacy dock must
    // not also inject a `_`/chip for it.
    const SKIP_IDS = new Set(['styled-confirm-overlay', 'custom-preset-modal']);
    const dockEntries = new Map(); // modal element -> dock entry element

    let dock = document.getElementById('modal-dock');
    if (!dock) {
      dock = document.createElement('div');
      dock.id = 'modal-dock';
      document.body.appendChild(dock);
    }

    // Keep the dock clear of the sidebar (which can be collapsed, resized,
    // hidden, or flipped to the right side).
    function updateDockOffset() {
      const sidebar = document.getElementById('sidebar');
      const iconRail = document.getElementById('icon-rail');
      let leftPx = 0;
      let rightPx = 0;
      const sidebarRight = sidebar && sidebar.classList.contains('right-side');
      const sidebarVisible = sidebar &&
        !sidebar.classList.contains('hidden') &&
        sidebar.offsetWidth > 0;
      const railVisible = iconRail && iconRail.offsetWidth > 0;
      const sidebarW = sidebarVisible ? sidebar.offsetWidth : 0;
      const railW = railVisible ? iconRail.offsetWidth : 0;
      if (sidebarRight) {
        rightPx = sidebarW + railW;
      } else {
        leftPx = sidebarW + railW;
      }
      dock.style.left = leftPx + 'px';
      dock.style.right = rightPx + 'px';
    }
    updateDockOffset();
    // Recompute when sidebar resizes, collapses, or moves sides
    if (window.ResizeObserver) {
      const ro = new ResizeObserver(updateDockOffset);
      const sb = document.getElementById('sidebar');
      const ir = document.getElementById('icon-rail');
      if (sb) ro.observe(sb);
      if (ir) ro.observe(ir);
    }
    window.addEventListener('resize', updateDockOffset);
    // Side-flip / collapse toggles class names on body or sidebar
    new MutationObserver(updateDockOffset).observe(document.body, {
      attributes: true, attributeFilter: ['class'],
    });
    const sbEl = document.getElementById('sidebar');
    if (sbEl) {
      new MutationObserver(updateDockOffset).observe(sbEl, {
        attributes: true, attributeFilter: ['class', 'style'],
      });
    }

    function modalTitle(modal) {
      const h = modal.querySelector('.modal-header h4, .modal-header h3, .modal-header h2');
      if (h && h.textContent.trim()) return h.textContent.trim();
      if (modal.id) return modal.id.replace(/-modal$|-overlay$|-popup$/, '').replace(/-/g, ' ');
      return 'Window';
    }

    function removeDockEntry(modal) {
      const entry = dockEntries.get(modal);
      if (entry) {
        entry.remove();
        dockEntries.delete(modal);
      }
    }

    function restoreModal(modal) {
      modal.classList.remove('minimized');
      modal.classList.remove('hidden');
      removeDockEntry(modal);
      // Bring to front (matches existing focus-on-click behavior)
      modal.style.zIndex = '';
    }

    function minimizeModal(modal) {
      if (modal.classList.contains('hidden')) return;
      modal.classList.add('minimized');
      if (dockEntries.has(modal)) return;

      const entry = document.createElement('div');
      entry.className = 'modal-dock-item';
      entry.title = `Restore ${modalTitle(modal)}`;

      const label = document.createElement('span');
      label.className = 'modal-dock-label';
      label.textContent = modalTitle(modal);

      const closeX = document.createElement('button');
      closeX.className = 'modal-dock-close';
      closeX.textContent = '×';
      closeX.title = 'Close';
      closeX.addEventListener('click', (e) => {
        e.stopPropagation();
        modal.classList.remove('minimized');
        modal.classList.add('hidden');
        modal.style.display = '';
        removeDockEntry(modal);
      });

      entry.appendChild(label);
      entry.appendChild(closeX);
      // `B1576`. Restores its window from the keyboard too: focusable, and
      // pressed on Enter/Space by `a11y.js`'s delegated activation. Not a `<button>`
      // — it holds the × (a button of its own).
      entry.tabIndex = 0;
      entry.dataset.a11yActivatable = '1';
      entry.addEventListener('click', () => restoreModal(modal));
      dock.appendChild(entry);
      dockEntries.set(modal, entry);
    }

    function injectMinimizeButton(modal) {
      if (!modal || !modal.classList || !modal.classList.contains('modal')) return;
      if (modal.id && SKIP_IDS.has(modal.id)) return;
      // Modals managed by the new modalManager (Modals.register) get their own
      // .modal-minimize-btn and chips via the .minimized-dock-chip system.
      // Skip them entirely so we don't double-up minimize buttons or chips.
      if (modal.id && /^email-reader-/.test(modal.id)) return;
      // `B1544`. This read `window.Modals`, which nothing assigns, so it never
      // skipped anything: Settings, Calendar and every other window the
      // manager wires got whichever `_` was injected first — this dock's
      // `.minimize-btn` or the manager's `.modal-minimize-btn` — and which won
      // depended on load timing. A reload could therefore minimise Settings
      // into this older dock, where `B1185`'s kept chips never see it.
      if (modal.id && (WindowManager.isAutoWired(modal.id) || WindowManager.isRegistered(modal.id))) return;
      const header = modal.querySelector('.modal-header');
      if (!header) return;
      if (header.querySelector('.minimize-btn, .modal-minimize-btn')) return;
      const closeBtn = header.querySelector('.close-btn, .modal-close');
      if (!closeBtn) return;

      const minBtn = document.createElement('button');
      minBtn.className = 'minimize-btn';
      minBtn.type = 'button';
      minBtn.title = 'Minimize';
      minBtn.textContent = '_';
      minBtn.addEventListener('mousedown', (e) => e.stopPropagation()); // don't start drag
      minBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        minimizeModal(modal);
      });
      closeBtn.parentElement.insertBefore(minBtn, closeBtn);

      // Watch this modal's class so close-from-elsewhere clears the dock entry
      new MutationObserver(() => {
        if (modal.classList.contains('hidden') && !modal.classList.contains('minimized')) {
          removeDockEntry(modal);
        }
      }).observe(modal, { attributes: true, attributeFilter: ['class'] });
    }

    // Initial pass over existing modals
    document.querySelectorAll('.modal').forEach(injectMinimizeButton);

    // Watch for dynamically-created modals
    new MutationObserver((mutations) => {
      for (const m of mutations) {
        for (const n of m.addedNodes) {
          if (n.nodeType !== 1) continue;
          if (n.classList && n.classList.contains('modal')) {
            injectMinimizeButton(n);
          }
          if (n.querySelectorAll) {
            n.querySelectorAll('.modal').forEach(injectMinimizeButton);
          }
        }
      }
    }).observe(document.body, { childList: true, subtree: true });
  })();

  // Preset button (in overflow menu)
  const overflowPresetBtn = el('overflow-preset-btn');
  if (overflowPresetBtn) {
    overflowPresetBtn.addEventListener('click', () => {
      if (presetsModule && presetsModule.openCustomPresetModal) {
        presetsModule.openCustomPresetModal();
      }
    });
  }


  // Sidebar layout (extracted to js/sidebar-layout.js)
  initSidebarLayout(Storage, {
    documentModule, _closeCompareIfActive, _deactivateIncognito,
    presetsModule, sessionModule, el, _defaultChat, _syncResearchIndicator
  });

  // Mobile: horizontal swipe on a tabbed window switches tabs. Works for any
  // tab bar whose buttons are siblings and switch on click (Prompt, Library,
  // Brain, Theme) — we just click the prev/next tab so the existing switch
  // logic runs. Swipes that start on interactive controls (sliders, inputs,
  // the chip dock) are ignored so they don't fight text selection / dragging.
  (function initTabSwipe() {
    if (window.innerWidth > 768) return;
    // [tab-bar selector, tab-button selector] for each tabbed window.
    const SYSTEMS = [
      ['.preset-tabs', '.preset-tab'],
      ['.lib-tabs', '.lib-tab'],
      ['.memory-tabs', '.memory-tab'],
      ['.admin-tabs', '.admin-tab'],
    ];
    const _IGNORE = '.chat-input-bar, input, textarea, select, [contenteditable="true"], .preset-range, ' +
      '.note-cl-row, .minimized-dock-chip, canvas, .email-card-reader';
    let sx = 0, sy = 0, tracking = false;

    document.addEventListener('touchstart', (e) => {
      if (window.innerWidth > 768 || e.touches.length !== 1) { tracking = false; return; }
      if (e.target.closest && e.target.closest(_IGNORE)) { tracking = false; return; }
      sx = e.touches[0].clientX; sy = e.touches[0].clientY; tracking = true;
    }, { passive: true });

    document.addEventListener('touchend', (e) => {
      if (!tracking) return;
      tracking = false;
      const t = e.changedTouches[0];
      if (!t) return;
      const dx = t.clientX - sx, dy = t.clientY - sy;
      // Require a deliberate, mostly-horizontal swipe.
      if (Math.abs(dx) < 60 || Math.abs(dx) < Math.abs(dy) * 1.5) return;
      for (const [barSel, tabSel] of SYSTEMS) {
        const bar = document.querySelector(barSel);
        if (!bar || bar.offsetParent === null) continue;  // not the visible window
        // Only act if the swipe happened inside this bar's window (not some
        // other on-screen element).
        const host = bar.closest('.modal, #notes-pane, .preset-modal-content, .admin-card') || bar.parentElement;
        const startEl = document.elementFromPoint(sx, sy);
        if (host && startEl && !host.contains(startEl)) continue;
        const tabs = [...bar.querySelectorAll(tabSel)];
        if (tabs.length < 2) continue;
        let idx = tabs.findIndex(tb => tb.classList.contains('active'));
        if (idx < 0) idx = 0;
        // Swipe left (dx<0) → next tab; swipe right (dx>0) → previous.
        const nextIdx = dx < 0 ? idx + 1 : idx - 1;
        if (nextIdx < 0 || nextIdx >= tabs.length) return;  // at an edge
        tabs[nextIdx].click();
        return;
      }
    }, { passive: true });
  })();

  // Elastic overscroll (rubber-band bounce) — desktop wheel only, on chat-history not container
  (function initElasticScroll() {
    const hist = el('chat-history');
    if (!hist) return;
    const SNAP_BACK = 'transform 0.25s cubic-bezier(0.25, 0.46, 0.45, 0.94)';

    let wheelPull = 0;
    let wheelTimer = null;
    hist.addEventListener('wheel', (e) => {
      const atTop = hist.scrollTop <= 0 && e.deltaY < 0;
      const atBottom = hist.scrollTop + hist.clientHeight >= hist.scrollHeight - 1 && e.deltaY > 0;
      if (!atTop && !atBottom) { wheelPull = 0; return; }

      wheelPull += e.deltaY * -0.03;
      wheelPull = Math.max(-7, Math.min(7, wheelPull));
      hist.style.transition = 'none';
      hist.style.transform = `translateY(${wheelPull}px)`;

      clearTimeout(wheelTimer);
      wheelTimer = setTimeout(() => {
        wheelPull = 0;
        hist.style.transition = SNAP_BACK;
        hist.style.transform = '';
      }, 120);
    }, { passive: true });
  })();

  async function _handleNewChatAction({ preferModel = true, focus = true } = {}) {
      if (!sessionModule) return;
      if (_closeCompareIfActive()) return;
      _deactivateIncognito();
      // Clear character on new chat
      if (presetsModule && presetsModule.deactivateCharacter) presetsModule.deactivateCharacter();
      // Clear research mode if active
      const _resChk = el('research-toggle');
      if (_resChk && _resChk.checked) _syncResearchIndicator(false);
      if (preferModel && await _createDirectChatFromPreferredModel()) return;
      // No models at all — show welcome screen
      _startFreshChat();
      const docBtn3 = el('overflow-doc-btn');
      if (docBtn3) docBtn3.classList.remove('active', 'has-docs');
      document.querySelectorAll('.session-item.active').forEach(s => s.classList.remove('active'));
      if (focus) {
        const input = el('message');
        if (input) { try { input.focus(); } catch (_) {} }
      }
  }

  // New session button on icon rail
  const railNewSession = el('rail-new-session');
  if (railNewSession) {
    railNewSession.addEventListener('click', async (e) => {
      if (e) { e.preventDefault(); e.stopPropagation(); }
      await _handleNewChatAction();
    });
  }

  // Logo click → new chat (same logic as rail new-session button)
  const brandBtn = el('sidebar-brand-btn');
  if (brandBtn) {
    brandBtn.addEventListener('click', async (e) => {
      if (e) { e.preventDefault(); e.stopPropagation(); }
      await _handleNewChatAction();
    });
  }

  const sidebarNewChatBtn = el('sidebar-new-chat-btn');
  if (sidebarNewChatBtn) {
    sidebarNewChatBtn.addEventListener('click', async (e) => {
      if (e) { e.preventDefault(); e.stopImmediatePropagation(); }
      await _handleNewChatAction();
    });
  }

  // `B2415`: "New labeled chat" — the label picker, then a new chat the same
  // way as *New chat*, carrying the labels to the server with its first message.
  const sidebarNewLabeledBtn = el('sidebar-new-labeled-chat-btn');
  if (sidebarNewLabeledBtn) {
    sidebarNewLabeledBtn.addEventListener('click', async (e) => {
      if (e) { e.preventDefault(); e.stopImmediatePropagation(); }
      if (!sessionModule || !sessionModule.startLabeledChat) return;
      await sessionModule.startLabeledChat(() => _handleNewChatAction());
    });
  }

  // Delete session button on icon rail
  const railDelete = el('rail-delete-session');
  if (railDelete) {
    railDelete.addEventListener('click', async () => {
      if (!sessionModule) return;
      const currentId = sessionModule.getCurrentSessionId();
      if (!currentId) return;
      const sessions = sessionModule.getSessions();
      const current = sessions.find(s => s.id === currentId);
      const name = current ? current.name : 'this chat';
      if (!await uiModule.styledConfirm(`Delete "${name}"?`, { confirmText: 'Delete', danger: true })) return;
      try {
        // Find the next session below the current one before deleting
        const idx = sessions.findIndex(s => s.id === currentId);
        const nextSession = sessions.filter(s => !s.archived && s.id !== currentId)[Math.max(0, idx)] ||
                            sessions.find(s => !s.archived && s.id !== currentId);
        const res = await fetch(`${API_BASE}/api/session/${currentId}`, { method: 'DELETE' });
        if (res.ok) {
          await sessionModule.loadSessions();
          if (nextSession) {
            await sessionModule.selectSession(nextSession.id);
          }
          uiModule.showToast('Chat deleted');
        } else {
          uiModule.showError('Could not delete the chat');
        }
      } catch (e) {
        uiModule.showError('Could not delete the chat: ' + e);
      }
    });
  }

  // Textarea auto-resize
  const textarea = el('message');
  if (textarea) {
    _syncMobileEnterKeyHint(textarea);
    window.addEventListener('pantheon:chat-busy-change', () => _syncMobileEnterKeyHint(textarea));
    uiModule.autoResize(textarea);
    let previousTextareaValue = textarea.value || '';
    // `B1086`. A line break asked for with Shift+Enter is a line break, at any
    // width. The two listeners below turn a line-break INPUT into "queue it"
    // when the chat counts as busy at ≤768 px, because a phone keyboard's
    // Enter arrives as `insertLineBreak` with no Enter keydown worth reading.
    // A hardware keyboard's Shift+Enter arrives as the same input, after a
    // keydown that says Shift — and the input alone could not tell them
    // apart, so at 390 px it was submitted instead (and the submit took the
    // caret; measured in Chromium, `document.activeElement` was <body>). The
    // keydown path below already exempts Shift; this carries the same answer
    // to the input that follows it.
    let shiftEnter = false;
    textarea.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') shiftEnter = !!e.shiftKey;
    }, true);
    textarea.addEventListener('keyup', (e) => { if (e.key === 'Enter') shiftEnter = false; });
    textarea.addEventListener('blur', () => { shiftEnter = false; });
    textarea.addEventListener('beforeinput', (e) => {
      if (_isLineBreakInputEvent(e) && !shiftEnter && _shouldQueueFromMobileLineBreak(textarea)) {
        e.preventDefault();
        e.stopPropagation();
        _submitMobileQueuedInput(textarea);
      }
    });
    textarea.addEventListener('input', (e) => {
      const currentValue = textarea.value || '';
      const insertedLineBreak = _isLineBreakInputEvent(e)
        || _countLineBreaks(currentValue) > _countLineBreaks(previousTextareaValue);
      if (insertedLineBreak && !shiftEnter && _shouldQueueFromMobileLineBreak(textarea)) {
        textarea.value = currentValue.replace(/\n+$/g, '');
        previousTextareaValue = textarea.value || '';
        _submitMobileQueuedInput(textarea);
        return;
      }
      previousTextareaValue = currentValue;
      uiModule.autoResize(textarea);
      _syncMobileEnterKeyHint(textarea);
    });
    textarea.addEventListener('paste', () => {
      setTimeout(() => uiModule.autoResize(textarea), 1);
    });
    textarea.addEventListener('keydown', (e) => {
      const isMobile = _isMobileChatInput();

      if (_shouldQueueFromMobileEnter(e, textarea) || (e.key === 'Enter' && !e.shiftKey && !e.isComposing && !isMobile)) {
        // If ghost autocomplete is active, accept the suggestion instead of submitting
        if (window._ghostAutocomplete && window._ghostAutocomplete.isActive()) {
          e.preventDefault();
          e.stopPropagation();
          window._ghostAutocomplete.accept();
          return;
        }
        e.preventDefault();
        e.stopPropagation();
        // Check if already submitting before triggering form submission
        const form = el('chat-form');
        if (form) {
          if (_isForegroundChatBusy() && textarea.value && textarea.value.trim()) {
            if (chatModule && chatModule.queueStreamingComposerRequest && chatModule.queueStreamingComposerRequest()) {
              return;
            }
            window.__pantheonQueueStreamingSubmit = Date.now();
          }
          _submitChatFormDirect(form);
        }
      }
    });
  }

  // ── Ghost text autocomplete for /new and /create commands ──
  (function initGhostAutocomplete() {
    const textarea = el('message');
    const ghost = document.getElementById('message-ghost');
    if (!textarea || !ghost) return;

    let modelCache = null;     // { models: [{ mid, url, endpointId, displayName }], ts }
    let filtered = [];         // currently matching models
    let cycleIdx = 0;          // index into filtered[]
    let active = false;        // is ghost visible?
    const CACHE_TTL = 60000;   // re-fetch after 60s
    const CMD_RE = /^\/(new|create)\s/i;

    async function fetchModels() {
      if (modelCache && Date.now() - modelCache.ts < CACHE_TTL) return modelCache.models;
      try {
        const res = await fetch(`${API_BASE}/api/models`, { credentials: 'same-origin' });
        const data = await res.json();
        const models = [];
        (data.items || []).forEach(ep => {
          const displayNames = ep.models_display || ep.models || [];
          (ep.models || []).forEach((mid, i) => {
            models.push({
              mid,
              url: ep.url,
              endpointId: ep.endpoint_id || null,
              displayName: displayNames[i] || mid,
            });
          });
        });
        modelCache = { models, ts: Date.now() };
        return models;
      } catch (e) {
        console.warn('Ghost autocomplete: failed to fetch models', e);
        return modelCache ? modelCache.models : [];
      }
    }

    function hide() {
      active = false;
      filtered = [];
      cycleIdx = 0;
      ghost.textContent = '';
      ghost.style.display = 'none';
    }

    function show(typed, suggestion) {
      active = true;
      ghost.innerHTML = '';
      // Invisible portion matches what user typed (keeps alignment)
      const span1 = document.createElement('span');
      span1.style.visibility = 'hidden';
      span1.textContent = typed;
      // Visible faded suggestion portion
      const span2 = document.createElement('span');
      span2.className = 'ghost-suggestion';
      span2.textContent = suggestion;
      ghost.appendChild(span1);
      ghost.appendChild(span2);
      ghost.style.display = 'block';
    }

    function syncSize() {
      // Match ghost overlay dimensions to textarea
      const cs = getComputedStyle(textarea);
      ghost.style.width = cs.width;
      ghost.style.height = cs.height;
    }

    async function update() {
      const val = textarea.value;
      const match = val.match(CMD_RE);
      if (!match) { hide(); return; }

      const prefix = val.slice(match[0].length); // text after "/new " or "/create "
      const models = await fetchModels();
      if (!models.length) { hide(); return; }

      // Filter models whose mid or displayName starts with the typed prefix (case-insensitive)
      const lp = prefix.toLowerCase();
      filtered = models.filter(m =>
        m.mid.toLowerCase().startsWith(lp) || m.displayName.toLowerCase().startsWith(lp)
      );

      if (!filtered.length) { hide(); return; }

      // Clamp cycle index
      cycleIdx = cycleIdx % filtered.length;
      const chosen = filtered[cycleIdx];
      // Determine which name matched for completion
      const name = chosen.mid.toLowerCase().startsWith(lp) ? chosen.mid : chosen.displayName;
      const remainder = name.slice(prefix.length);
      if (!remainder && filtered.length <= 1) { hide(); return; }

      syncSize();
      show(val, remainder);
    }

    // --- Event listeners ---

    textarea.addEventListener('input', () => {
      cycleIdx = 0;
      update();
    });

    textarea.addEventListener('keydown', (e) => {
      if (!active) return;

      if (e.key === 'Tab') {
        // Tab fills the current suggestion into the textarea
        e.preventDefault();
        e.stopPropagation();
        const val = textarea.value;
        const match = val.match(CMD_RE);
        if (match && filtered.length) {
          const prefix = val.slice(match[0].length);
          const chosen = filtered[cycleIdx % filtered.length];
          const lp = prefix.toLowerCase();
          const name = chosen.mid.toLowerCase().startsWith(lp) ? chosen.mid : chosen.displayName;
          textarea.value = match[0] + name;
          textarea.dispatchEvent(new Event('input', { bubbles: true }));
        }
        return;
      }

      if (e.key === 'ArrowDown') {
        e.preventDefault();
        e.stopPropagation();
        cycleIdx = (cycleIdx + 1) % filtered.length;
        update();
        return;
      }

      if (e.key === 'ArrowUp') {
        e.preventDefault();
        e.stopPropagation();
        cycleIdx = (cycleIdx - 1 + filtered.length) % filtered.length;
        update();
        return;
      }

      if (e.key === 'Escape') {
        e.preventDefault();
        hide();
        return;
      }
    });

    textarea.addEventListener('blur', hide);

    // Observe textarea resize (from autoResize) to keep ghost in sync
    const ro = new ResizeObserver(() => { if (active) syncSize(); });
    ro.observe(textarea);

    // Public API for the Enter handler above
    window._ghostAutocomplete = {
      isActive() { return active && filtered.length > 0; },
      accept() {
        if (!active || !filtered.length) return;
        const val = textarea.value;
        const match = val.match(CMD_RE);
        if (!match) { hide(); return; }
        const prefix = val.slice(match[0].length);
        const chosen = filtered[cycleIdx % filtered.length];
        const lp = prefix.toLowerCase();
        const name = chosen.mid.toLowerCase().startsWith(lp) ? chosen.mid : chosen.displayName;
        textarea.value = match[0] + name;
        hide();
        // Trigger input event so autoResize fires
        textarea.dispatchEvent(new Event('input', { bubbles: true }));
        // Now submit the form (the /new command handler will process it)
        setTimeout(() => {
          const form = el('chat-form');
          _submitChatFormDirect(form);
        }, 0);
      }
    };
  })();

  // Keyboard shortcuts (extracted to js/keyboard-shortcuts.js)
  initKeyboardShortcuts({
    el, Storage, sessionModule, uiModule, chatModule,
    adminModule, settingsModule, searchChatModule,
    _closeCompareIfActive, _deactivateIncognito, API_BASE
  });
  
}

// ============================================
// INITIALIZATION ON PAGE LOAD
// ============================================
function startPantheonApp() {
  tasksModule?.startNotificationPolling?.();
  if (window.__pantheonAppStarted) return;
  window.__pantheonAppStarted = true;
  const _bumpChatPriority = (ms = 10000) => {
    try {
      window.__pantheonChatBusyUntil = Math.max(window.__pantheonChatBusyUntil || 0, Date.now() + ms);
    } catch (_) {}
  };
  _bumpChatPriority(10000);
  // Set CSS variables
  document.documentElement.style.setProperty('--line-height', '20px');
  initRailHoverLabels();

  // Smooth keyboard open/close on mobile — keep chat scrolled to bottom
  if (window.visualViewport && 'ontouchstart' in window) {
    let _prevVPH = visualViewport.height;
    visualViewport.addEventListener('resize', () => {
      const delta = visualViewport.height - _prevVPH;
      _prevVPH = visualViewport.height;
      // Keyboard opened (viewport shrank significantly)
      if (delta < -50) {
        const hist = document.getElementById('chat-history');
        if (hist) {
          hist.style.scrollBehavior = 'smooth';
          hist.scrollTop = hist.scrollHeight;
          // Reset after animation
          setTimeout(() => { hist.style.scrollBehavior = ''; }, 300);
        }
      }
    });
  }

  // Initialize all event listeners
  try { initializeEventListeners(); } catch(e) { console.error('Event init error:', e); }

  // Reveal the toolbar now that all toggle/overflow state is resolved
  // (hidden via inline style="visibility:hidden" in HTML to prevent FOUC)
  const _inputBottom = document.querySelector('.chat-input-bottom');
  if (_inputBottom) _inputBottom.style.visibility = '';

  fileHandlerModule.init(API_BASE);
  // `B893`. Attachments belong to the chat they were picked in. This is the one
  // place the file handler is told how to find out which chat that is; it reads
  // the id rather than being pushed one, because `currentSessionId` is assigned
  // at six sites in `sessions.js` and a hook per site is the defect this fixes.
  if (fileHandlerModule.setSessionResolver) {
    fileHandlerModule.setSessionResolver(
      () => (sessionModule && sessionModule.getCurrentSessionId
        ? sessionModule.getCurrentSessionId()
        : null));
  }
  modelsModule.init(API_BASE);
  ragModule.init(API_BASE);
  presetsModule.init(API_BASE);
  searchModule.init();
  chatModule.init(API_BASE);
  chatModule.initListeners();
  groupModule.init(API_BASE);
  // Initialize compare module
  if (compareModule) {
    compareModule.init(API_BASE);
  }
  researchPanelModule.init(API_BASE, markdownModule, sessionModule);
  // Initialize document editor module
  if (documentModule) {
    documentModule.init(API_BASE);
    // Restore document panel if it was open before refresh
    const _curSession = sessionModule && sessionModule.getCurrentSessionId();
    if (_curSession && localStorage.getItem('pantheon-doc-open-' + _curSession) === '1') {
      documentModule.loadSessionDocs(_curSession);
    }
  }  
  // Initialize search chat module
  if (searchChatModule) {
    searchChatModule.init(API_BASE);
  }

  // Search buttons — icon rail + sidebar
  const railSearchBtn = el('rail-search-btn');
  if (railSearchBtn) {
    railSearchBtn.addEventListener('click', () => {
      if (searchChatModule) searchChatModule.openSearch();
    });
  }

  // Rail tool buttons — delegate to sidebar tool buttons
  const _railToolMap = {
    'rail-compare':   'tool-compare-btn',
    'rail-research':  'tool-research-btn',
    'rail-cookbook':   'tool-cookbook-btn',
    'rail-archive':   'tool-library-btn',
    'rail-gallery':   'tool-gallery-btn',
    'rail-tasks':     'tool-tasks-btn',
    'rail-calendar':  'tool-calendar-btn',
    'rail-notes':     'tool-notes-btn',
    'rail-memory':    'tool-memory-btn',
    'rail-theme':     'tool-theme-btn',
    'rail-workbench': 'tool-workbench-btn',   // P22-02
    'rail-agents':    'tool-agents-btn',      // P24-12
    'rail-code':      'tool-code-btn',        // code-ide P12
    'rail-network':   'tool-network-btn',     // B2724
    'rail-boards':    'tool-boards-btn',      // B2465
    'rail-email':     'email-section-title',
  };
  Object.entries(_railToolMap).forEach(([railId, toolId]) => {
    const railBtn = el(railId);
    if (railBtn) {
      railBtn.addEventListener('click', () => {
        const toolBtn = el(toolId);
        if (toolBtn) toolBtn.click();
      });
    }
  });

  // Rail chats — click to open the completed background session
  const _railChatsBtn = el('rail-chats');
  if (_railChatsBtn) {
    _railChatsBtn.addEventListener('click', () => {
      const targetSid = _railChatsBtn.dataset.targetSession;
      if (targetSid && window.sessionModule) {
        window.sessionModule.selectSession(targetSid);
      }
      // Clear notification — session will call clearStreamComplete on load
      _railChatsBtn.classList.remove('rail-notify', 'rail-notify-success');
      delete _railChatsBtn.dataset.targetSession;
      _syncRailDynamic();
    });
  }

  // Rail documents — toggle doc panel on/off (not library)
  const _railDocsBtn = el('rail-documents');
  if (_railDocsBtn) {
    _railDocsBtn.addEventListener('click', () => {
      const ob = el('overflow-doc-btn');
      if (ob) ob.click();
    });
  }

  // Rail: settings button — the same opener #user-bar-settings uses above, and
  // the one /settings, the model picker and the guided tour reach in the end.
  //
  // CORRECTED 2026-08-30 (P1-05). Until now this unhid #sidebar, called
  // syncRailSide() and smooth-scrolled .sidebar-inner to the bottom, under the
  // comment "Scroll to bottom where settings typically are". Recorded because
  // the guess was tried and is wrong in three separate ways: #settings-modal is
  // a body-level .modal overlay, so there is nothing in the sidebar to scroll
  // to; unhiding the sidebar is a state change nobody asked for, and
  // syncRailSide() then reacted to it by setting the rail's own display to
  // none, taking the clicked gear off screen; and sidebar-layout.js already
  // excludes #rail-settings from the delegated open-and-scroll handler that
  // every section launcher does want. Going through the module rather than
  // clicking #user-bar-settings also keeps the rail working when that button is
  // switched off in Customize UI (ui_visibility.js, 'sidebar-settings-btn').
  const _railSettings = el('rail-settings');
  if (_railSettings) {
    _railSettings.addEventListener('click', () => settingsModule.open());
  }

  // Sync the contextual rail icons. Tool launchers (calendar/compare/cookbook/
  // research/gallery/tasks/archive/memory/notes/theme/email) are now
  // always-visible launchers, so only the doc + background-chat indicators
  // are shown/hidden dynamically here.
  function _syncRailDynamic() {
    // Show doc icon if panel is open OR session has documents
    const docPanelOpen = window.documentModule && window.documentModule.isPanelOpen();
    const docIndicator = el('doc-indicator-btn');
    const hasDocs = docIndicator && docIndicator.classList.contains('visible');
    const docOpen = docPanelOpen || hasDocs;
    const hasChatNotif = el('rail-chats')?.classList.contains('rail-notify');

    const _show = (id, visible) => { const b = el(id); if (b) b.style.display = visible ? '' : 'none'; };
    _show('rail-documents', docOpen);
    _show('rail-chats', !!hasChatNotif);
  }
  window._syncRailDynamic = _syncRailDynamic;
  // Sync on the key events, and — `P23-07` (PERF-M-12) — when one of the three
  // things it reads changes: the body's `doc-view` (the document pane), the doc
  // indicator's `visible` and the chats rail button's `rail-notify`. This was
  // `setInterval(_syncRailDynamic, 1000)`: a wake-up a second for the life of
  // the tab, hidden or not, to look at three classes.
  document.addEventListener('overflow-state-change', _syncRailDynamic);
  if (typeof MutationObserver !== 'undefined') {
    const _railWatch = new MutationObserver(_syncRailDynamic);
    [document.body, el('doc-indicator-btn'), el('rail-chats')].forEach(node => {
      if (node) _railWatch.observe(node, { attributes: true, attributeFilter: ['class'] });
    });
  }
  _syncRailDynamic();

  const sidebarSearchBtn = el('sidebar-search-btn');
  if (sidebarSearchBtn) {
    sidebarSearchBtn.addEventListener('click', () => {
      if (searchChatModule) searchChatModule.openSearch();
    });
  }
  // Modify form submit to handle special modes
  const chatForm = document.getElementById('chat-form');
  const originalSubmit = chatModule.handleChatSubmit;
  let _submitting = false;
  const _messageInput = document.getElementById('message');
  if (_messageInput) {
    _messageInput.addEventListener('focus', () => _bumpChatPriority(15000));
    _messageInput.addEventListener('input', () => _bumpChatPriority(15000));
    _messageInput.addEventListener('pointerdown', () => _bumpChatPriority(15000), { passive: true });
  }

  function handleSubmit(e) {
    if (e) e.preventDefault();
    _bumpChatPriority(30000);
    // Debounce: prevent double-submit while a request is being initiated
    if (_submitting) return;
    _submitting = true;
    // Release after a short delay (stream start sets its own isStreaming guard)
    setTimeout(() => { _submitting = false; }, 300);

    // Compare mode: route submit to compare handler (same message to all panes)
    if (compareModule && compareModule.isActive()) {
      return compareModule.handleCompareSubmit(e);
    }

    // Group chat: route to group module
    if (groupModule && groupModule.isActive()) {
      console.log('[group] Submit intercepted');
      const msgInput = document.getElementById('message');
      const msg = msgInput ? msgInput.value.trim() : '';
      if (!msg) { console.log('[group] Empty message, skipping'); return; }
      console.log('[group] Sending:', msg);
      chatRenderer.hideWelcomeScreen();
      chatRenderer.addMessage('user', msg);
      msgInput.value = '';
      groupModule.sendMessage(msg);
      return;
    }

    chatRenderer.hideWelcomeScreen();
    return originalSubmit.call(chatModule, e);
  }

  chatForm.onsubmit = handleSubmit;

  // ── Dual-purpose send/mic button ──
  const sendBtn = document.querySelector('.send-btn');
  const messageInput = el('message');
  const modelPickerWrap = document.getElementById('model-picker-wrap');

  // ArrowUp/ArrowDown prompt recall on #message lives in
  // static/js/composerArrowUpRecall.js (wired from chat.js). Do not re-add a
  // copy here: two capture-phase listeners on the same textarea meant the one
  // without the draft guard won and ate unsent multi-line prompts (#5862).

  const _sendIcon = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><path d="M12 19V5M5 12l7-7 7 7"/></svg>';
  const _micIcon = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 1a3 3 0 0 0-3 3v8a3 3 0 0 0 6 0V4a3 3 0 0 0-3-3z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" y1="19" x2="12" y2="23"/><line x1="8" y1="23" x2="16" y2="23"/></svg>';
  const _stopIcon = '<svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>';
  const _newChatIcon = '<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>';

  // Expose icons globally so chat.js updateSubmitButton can use them
  window._pantheonBtnIcons = { send: _sendIcon, mic: _micIcon, stop: _stopIcon, newChat: _newChatIcon };

  // `B1718`. Dictation has its own button beside Send (`#composer-mic-btn`,
  // `voiceRecorder.js`), so the send button is the microphone only in a page
  // without that button; its states are unchanged (`FORBIDDEN.md`).
  function _sendBtnIsMic() {
    if (document.getElementById('composer-mic-btn')) return false;
    return voiceRecorderModule._sttProvider && voiceRecorderModule._sttProvider !== 'disabled';
  }

  function _hasAttachments() {
    return fileHandlerModule.getPendingCount && fileHandlerModule.getPendingCount() > 0;
  }

  // `P23-04` (CHAT-U-8). While a reply streams the button is Stop, whatever
  // is in the box: typing used to turn it into "Queue", so there was no Stop
  // while you had a draft. Enter queues the draft (the composer's keydown).
  // `B1559`. Called on every keystroke while streaming, so it may draw Stop but
  // not move the phase: `receiving` (the first token arrived, `chat.js`) is as
  // much Stop as `processing`, and resetting it to `processing` here put the
  // button back in its waiting look for as long as someone typed during a
  // reply. A phase is set only where there is none.
  function _updateStreamingSubmitButton() {
    if (!sendBtn || sendBtn.dataset.mode !== 'streaming') return false;
    const phase = sendBtn.dataset.phase;
    if ((phase === 'processing' || phase === 'receiving') && sendBtn.title === 'Stop generation') return true;
    sendBtn.dataset.phase = phase === 'receiving' ? 'receiving' : 'processing';
    sendBtn.classList.remove('mic-mode', 'newchat-mode', 'newchat-expanded', 'anim-spin', 'anim-launch', 'anim-land');
    sendBtn.innerHTML = _stopIcon;
    sendBtn.title = 'Stop generation';
    return true;
  }

  function _updateSendBtnIcon() {
    if (!sendBtn) return;
    if (sendBtn.dataset.mode === 'streaming') {
      _updateStreamingSubmitButton();
      return;
    }
    // Don't override if recording
    if (sendBtn.dataset.mode === 'recording') return;
    const prevMode = sendBtn.dataset.mode || '';
    const hasText = messageInput && messageInput.value.trim().length > 0;
    const hasFiles = _hasAttachments();
    let newMode;
    if (!hasText && !hasFiles && _sendBtnIsMic()) {
      clearTimeout(sendBtn._collapseTimer);
      sendBtn.innerHTML = _micIcon;
      sendBtn.title = 'Record voice';
      newMode = 'mic';
      sendBtn.classList.add('mic-mode');
      sendBtn.classList.remove('newchat-mode', 'newchat-expanded');
    } else if (!hasText && !hasFiles && !_sendBtnIsMic()) {
      clearTimeout(sendBtn._collapseTimer);
      // Group chat: always show send button, never newchat mode
      if (groupModule && groupModule.isActive()) {
        sendBtn.innerHTML = _sendIcon;
        sendBtn.title = 'Send to group';
        newMode = 'idle';
        sendBtn.classList.remove('mic-mode', 'newchat-mode', 'newchat-expanded');
      } else {
      // `P23-04` (CHAT-U-8). An empty box shows the send arrow, muted — on
      // a fresh chat and on an open one alike. It used to be "+ New" on an
      // open chat, so a mis-click while reading started a new chat, and it
      // sat exactly where Stop had been. New chat lives in the sidebar.
      sendBtn.innerHTML = _sendIcon;
      sendBtn.title = 'Send message';
      newMode = 'idle';
      sendBtn.classList.add('newchat-mode'); // muted gray style
      sendBtn.classList.remove('mic-mode', 'newchat-expanded');
      clearTimeout(sendBtn._expandTimer);
      } // close group-else
    } else {
      newMode = 'send';
      clearTimeout(sendBtn._expandTimer);
      const wasExpanded = sendBtn.classList.contains('newchat-expanded');
      const wasNewchat = prevMode === 'newchat' || prevMode === 'mic';
      if (wasExpanded || wasNewchat) {
        // Collapse pill if expanded, then spin arrow in (same as + spin-in)
        if (wasExpanded) sendBtn.classList.remove('newchat-expanded');
        const delay = wasExpanded ? 300 : 0;
        setTimeout(() => {
          if (sendBtn.dataset.mode !== 'send') return;
          sendBtn.innerHTML = _sendIcon;
          sendBtn.title = 'Send message';
          sendBtn.classList.remove('mic-mode', 'newchat-mode', 'anim-spin-swap');
          sendBtn.classList.add('anim-spin');
          sendBtn.addEventListener('animationend', () => sendBtn.classList.remove('anim-spin'), { once: true });
        }, delay);
      } else {
        sendBtn.innerHTML = _sendIcon;
        sendBtn.title = 'Send message';
        sendBtn.classList.remove('mic-mode', 'newchat-mode', 'newchat-expanded', 'anim-spin', 'anim-launch', 'anim-land');
      }
    }
    // Animate icon spin — when switching TO newchat or mic (the + or mic
    // appearing). The previous `prevMode && ...` guard skipped this after
    // streaming ended (dataset.mode is reset to '' there, an empty falsy
    // string), which let the lingering anim-land class from the stop icon's
    // entry replay on the +, making it look like the + comes from below.
    // Never animate into send mode (arrow) — it should just appear instantly.
    if (newMode !== prevMode && (newMode === 'newchat' || newMode === 'mic')) {
      if (!sendBtn.classList.contains('anim-spin')) {
        sendBtn.classList.remove('anim-launch', 'anim-land');
        sendBtn.classList.add('anim-spin');
        sendBtn.addEventListener('animationend', () => sendBtn.classList.remove('anim-spin'), { once: true });
      }
    }
    sendBtn.dataset.mode = newMode;
  }

  if (sendBtn) {
    sendBtn.addEventListener('click', (e) => {
      e.preventDefault();

      // If recording, stop recording
      if (sendBtn.dataset.mode === 'recording' || voiceRecorderModule.getIsRecording()) {
        voiceRecorderModule.stopRecording();
        return;
      }

      const hasText = messageInput && messageInput.value.trim().length > 0;
      const hasFiles = _hasAttachments();

      if (sendBtn.dataset.mode === 'streaming') {
        // `P23-04` (CHAT-U-8): a click on Stop stops, draft or no draft.
        handleSubmit(e);
        return;
      }

      // If input is empty and STT is enabled, start recording
      if (!hasText && !hasFiles && _sendBtnIsMic()) {
        sendBtn.innerHTML = _stopIcon;
        sendBtn.title = 'Stop recording';
        sendBtn.dataset.mode = 'recording';
        sendBtn.classList.add('recording');
        voiceRecorderModule.startRecording(
          (audioFile) => fileHandlerModule.addFiles([audioFile]),
          uiModule.showToast,
          uiModule.showError
        );
        return;
      }

      // Otherwise, send message
      handleSubmit(e);
    });
  }

  // Enter to send (shift+enter for newline), or new chat when empty
  if (messageInput) {
    messageInput.addEventListener('keydown', (e) => {
      if (e.defaultPrevented) return;
      const isMobile = _isMobileChatInput();

      if (_shouldQueueFromMobileEnter(e, messageInput) || (e.key === 'Enter' && !e.shiftKey && !e.isComposing && !isMobile)) {
        e.preventDefault();
        // Flush the debounced icon update so dataset.mode reflects the current
        // text state. Without this, a fast type-and-Enter would still see the
        // stale 'newchat' mode and open a new chat instead of sending.
        try { _updateSendBtnIcon(); } catch {}
        if (_isForegroundChatBusy() && messageInput.value && messageInput.value.trim()) {
          if (chatModule && chatModule.queueStreamingComposerRequest && chatModule.queueStreamingComposerRequest()) {
            return;
          }
          window.__pantheonQueueStreamingSubmit = Date.now();
        }
        _submitChatFormDirect(document.getElementById('chat-form'));
      }
    });
  }

  // Toggle mic/send icon on input change + hide model picker after enough text
  if (messageInput) {
    const _debouncedUpdateIcon = uiModule.debounce(_updateSendBtnIcon, 50);
		    const _MODEL_PICKER_HIDE_CHARS = 23;
		    const _syncModelPickerAutohide = () => {
		      const compactMobile = _isMobileChatInput() && !!(messageInput.value || '').trim();
		      const hidePicker = compactMobile || (messageInput.value || '').replace(/\s/g, '').length >= _MODEL_PICKER_HIDE_CHARS;
		      if (modelPickerWrap) {
		        modelPickerWrap.classList.toggle('model-picker-autohide', hidePicker);
		      }
	      const planStatus = el('plan-mode-status');
	      if (planStatus) {
	        planStatus.classList.toggle('plan-mode-status-autohide', hidePicker);
	      }
	    };
    window._syncModelPickerAutohide = _syncModelPickerAutohide;
    _syncModelPickerAutohide();
    messageInput.addEventListener('input', () => {
      _syncModelPickerAutohide();
      if (sendBtn && sendBtn.dataset.mode === 'streaming') {
        _updateSendBtnIcon();
      } else {
        _debouncedUpdateIcon();
      }
    }, { passive: true });
  }

  // Collapse "New Session" label on scroll
  const _chatScroll = document.getElementById('chat-container');
  if (_chatScroll && sendBtn) {
    _chatScroll.addEventListener('scroll', () => {
      if (sendBtn.classList.contains('newchat-expanded')) {
        sendBtn.classList.remove('newchat-expanded');
      }
    }, { passive: true });
  }

  // Expose globally so voiceRecorder can trigger update after async fetch
  window._updateSendBtnIcon = _updateSendBtnIcon;

  // Initial icon state
  _updateSendBtnIcon();

  // A restored window or a field the user picked can already own focus
  // when the startup fallback runs. Keep typing with that target.
  if (messageInput) {
    setTimeout(() => {
      if (document.activeElement === document.body) messageInput.focus();
    }, 100);
  }

  // Add drag and drop handlers for the chat container
  const chatContainer = el('chat-container');

  // Prevent default to allow drop. `B1740`: the dashed frame goes on the box
  // (the rounded capsule), not the bare wrapper around box and deck.
  const chatInputBar = chatContainer.querySelector('.chat-input-box') || chatContainer.querySelector('.chat-input-bar');
  function _showDropHighlight() {
    chatContainer.style.backgroundColor = 'rgba(0, 170, 255, 0.1)';
    chatContainer.style.transition = 'background-color 0.2s ease';
    if (chatInputBar) {
      chatInputBar.style.outline = '2px dashed color-mix(in srgb, var(--accent, #0af) 50%, transparent)';
      chatInputBar.style.outlineOffset = '-2px';
      chatInputBar.style.background = 'color-mix(in srgb, var(--accent, #0af) 8%, var(--bg))';
      chatInputBar.style.transition = 'outline 0.2s ease, background 0.2s ease';
    }
  }
  function _hideDropHighlight() {
    chatContainer.style.backgroundColor = '';
    if (chatInputBar) {
      chatInputBar.style.outline = '';
      chatInputBar.style.outlineOffset = '';
      chatInputBar.style.background = '';
    }
  }

  // fx5-vision (`B1286`). A Library document dropped on the chat goes with
  // the next message the way a dropped file does: its text, as a file in the
  // composer (so it is a card that can be removed, and its size is said if it
  // is cut). `application/x-pantheon-documents` is what a Library card's drag
  // carries (`documentFolders.startDocumentDrag`). True when it took the drop.
  async function attachDroppedDocuments(dt) {
    let ids = [];
    try { ids = JSON.parse((dt && dt.getData('application/x-pantheon-documents')) || '[]'); } catch (_) { ids = []; }
    if (!Array.isArray(ids) || !ids.length) return false;
    const EXT = { markdown: '.md', python: '.py', javascript: '.js', typescript: '.ts', json: '.json',
      csv: '.csv', html: '.html', yaml: '.yaml', sql: '.sql', xml: '.xml', css: '.css', shell: '.sh' };
    const files = [];
    for (const id of ids.slice(0, 10)) {
      try {
        const r = await fetch(`${API_BASE}/api/document/${encodeURIComponent(id)}`, { credentials: 'same-origin' });
        if (!r.ok) continue;
        const d = await r.json();
        const title = String(d.title || 'Document').replace(/[\\/:*?"<>|]+/g, ' ').replace(/\s+/g, ' ').trim() || 'Document';
        files.push(new File([String(d.current_content ?? d.content ?? '')],
          title + (EXT[String(d.language || '').toLowerCase()] || '.txt'), { type: 'text/plain' }));
      } catch (_) { /* that one is said below as not attached */ }
    }
    if (files.length) await fileHandlerModule.addFiles(files, { skipCrop: true });
    const missed = Math.min(ids.length, 10) - files.length;
    if (files.length) {
      uiModule.showToast(`Attached ${files.length} document${files.length > 1 ? 's' : ''}`);
    }
    if (missed > 0) {
      uiModule.showError(`${missed} document${missed > 1 ? 's' : ''} could not be attached.`);
    }
    return true;
  }

  chatContainer.addEventListener('dragover', (e) => {
    e.preventDefault();
    e.stopPropagation();
    _showDropHighlight();
  });

  chatContainer.addEventListener('drop', async (e) => {
    e.preventDefault();
    e.stopPropagation();
    _hideDropHighlight();
    const files = Array.from(e.dataTransfer.files);
    // fx5-vision (`B1286`): a Library card dragged onto the chat carries
    // document ids, not files, and was dropped on the floor here — no card, no
    // word, and the next message went without it (measured in Chromium).
    if (files.length === 0 && await attachDroppedDocuments(e.dataTransfer)) return;
    if (files.length === 0) return;
    await fileHandlerModule.addFiles(files);
    uiModule.showToast(`Added ${files.length} file${files.length > 1 ? 's' : ''} to chat`);
  });

  chatContainer.addEventListener('dragleave', (e) => {
    e.preventDefault();
    _hideDropHighlight();
  });
  
  // Make the attachment strip also a drop target
  const attachStrip = el('attach-strip');
  attachStrip.addEventListener('dragover', (e) => {
    e.preventDefault();
    attachStrip.style.backgroundColor = 'rgba(0, 170, 255, 0.1)';
    attachStrip.style.borderRadius = '4px';
  });
  
  attachStrip.addEventListener('drop', async (e) => {
    e.preventDefault();
    // `B1292`. The strip is inside `#chat-container`, whose own drop handler
    // adds the same files: a file dropped on an attachment went in twice
    // (driven on `0345288` and with the hand of cards alike). This one answers.
    e.stopPropagation();
    _hideDropHighlight();
    attachStrip.style.backgroundColor = '';

    const files = Array.from(e.dataTransfer.files);
    // fx5-vision (`B1286`) at the merge with fx5-cards: this handler now
    // answers for the strip, so a Library card dropped on the cards themselves
    // is attached here as it is on the rest of the chat.
    if (files.length === 0 && await attachDroppedDocuments(e.dataTransfer)) return;
    if (files.length === 0) return;
    await fileHandlerModule.addFiles(files);

    uiModule.showToast(`Added ${files.length} file${files.length > 1 ? 's' : ''} to chat`);

  });
  
  attachStrip.addEventListener('dragleave', (e) => {
    e.preventDefault();
    attachStrip.style.backgroundColor = '';
  });

  // ── Compare-mode file drop shield ──────────────────────────────────────────
  // Compare reuses #chat-container, but each pane renders into a sandboxed
  // <iframe>. Iframes swallow drag-and-drop events: a file dropped on a pane is
  // handled by the iframe, not the parent, so the browser loads the file *inside
  // the pane* ("behind" the app) instead of attaching it. The chatContainer drop
  // handler above never sees it because the event doesn't bubble out of the frame.
  //
  // Fix: while a file drag is active in Compare, raise a single full-window shield
  // that sits above every pane/iframe and becomes the drop target. The drop then
  // lands on the parent document and we route the files into the shared composer
  // (the same pending-files pipeline the picker and paste use). Scoped to Compare
  // via the .compare-active class, so normal chat and the tool dropzones (gallery,
  // RAG, document editor, …) are unaffected.
  let _cmpDropShield = null;
  const _isFileDrag = (e) => {
    const types = e.dataTransfer && e.dataTransfer.types;
    return !!types && Array.prototype.indexOf.call(types, 'Files') !== -1;
  };
  const _compareActive = () => {
    const c = el('chat-container');
    return !!c && c.classList.contains('compare-active');
  };
  const _showCmpShield = () => {
    if (!_cmpDropShield) {
      _cmpDropShield = document.createElement('div');
      _cmpDropShield.id = 'compare-drop-shield';
      _cmpDropShield.setAttribute('aria-hidden', 'true');
      _cmpDropShield.style.cssText = 'position:fixed;inset:0;z-index:2147483646;' +
        'display:none;align-items:center;justify-content:center;' +
        'background:color-mix(in srgb, var(--accent, #0af) 16%, rgba(0,0,0,0.5));' +
        'backdrop-filter:blur(2px);';
      const _box = document.createElement('div');
      _box.style.cssText = 'pointer-events:none;border:2px dashed rgba(255,255,255,0.9);' +
        'border-radius:14px;padding:20px 28px;background:rgba(0,0,0,0.4);' +
        'font:600 16px/1.4 system-ui,sans-serif;color:#fff;';
      _box.textContent = 'Drop files to attach';
      _cmpDropShield.appendChild(_box);
      document.body.appendChild(_cmpDropShield);
    }
    _cmpDropShield.style.display = 'flex';
  };
  const _hideCmpShield = () => { if (_cmpDropShield) _cmpDropShield.style.display = 'none'; };
  // Capture phase so we raise the shield before the pointer reaches an iframe.
  window.addEventListener('dragenter', (e) => {
    if (_isFileDrag(e) && _compareActive()) _showCmpShield();
  }, true);
  window.addEventListener('dragover', (e) => {
    if (!_isFileDrag(e) || !_compareActive()) return;
    e.preventDefault();                       // mark as a valid drop target
    if (e.dataTransfer) e.dataTransfer.dropEffect = 'copy';
    _showCmpShield();
  }, true);
  window.addEventListener('dragleave', (e) => {
    // Hide only when the drag actually leaves the window (no relatedTarget).
    if (_compareActive() && !e.relatedTarget) _hideCmpShield();
  }, true);
  window.addEventListener('dragend', _hideCmpShield, true);
  window.addEventListener('drop', async (e) => {
    if (!_isFileDrag(e) || !_compareActive()) return;
    e.preventDefault();
    _hideCmpShield();
    const files = Array.from(e.dataTransfer.files || []);
    if (!files.length) return;
    await fileHandlerModule.addFiles(files);
    uiModule.showToast(`Added ${files.length} file${files.length > 1 ? 's' : ''} to attach`);
  }, true);

  // Load initial data
  presetsModule.loadPresets(uiModule.showError);

  // Core wiring is complete for this turn — reveal the shell independently of
  // the session-list request.
  revealApplicationShellAfterPaint();

  if (sessionModule) {
    sessionModule.initDependencies({
      API_BASE: API_BASE,
      el: el,
      showToast: uiModule.showToast,
      showError: uiModule.showError,
      addMessage: chatModule.addMessage,
      renderContent: markdownModule.renderContent,
      scrollHistory: uiModule.scrollHistoryInstant
    });

    // sessionModule is now wired, so every route opener has the modules it
    // drives. The ones that read no session data open here rather than
    // queueing behind /api/sessions.
    runDeferredRouteOpener();

    // The shell is already usable at this point; session hydration is
    // sidebar-local and settles on its own schedule.
    settleSessionHydration(() => sessionModule.loadSessions());
  } else {
    console.error('Session module not loaded!');
    // Nothing will hydrate. Settle immediately so the sidebar exposes the
    // failure; session-dependent routes must remain unopened without data.
    settleSessionHydration(null);
  }

  const runNonCriticalStartup = (fn, delay = 4000) => {
    let tries = 0;
    const run = () => {
      // Use the composer wired above for the usual case. If a new shell
      // replaced it, resolve the current button before consulting its state.
      const submit = sendBtn?.isConnected ? sendBtn : document.querySelector('.send-btn');
      const busy = !!window.__pantheonChatBusy
        || Date.now() < (window.__pantheonChatBusyUntil || 0)
        || submit?.matches('.send-btn[data-mode="streaming"], .send-btn.send-pending');
      if (busy && tries < 12) {
        tries += 1;
        setTimeout(run, 2500);
        return;
      }
      try { fn(); } catch (e) { console.warn('non-critical startup task failed:', e); }
    };
    setTimeout(() => {
      if ('requestIdleCallback' in window) {
        window.requestIdleCallback(run, { timeout: 5000 });
      } else {
        run();
      }
    }, delay);
  };

  // Non-critical startup work must not compete with first paint, chat send, or
  // chat switching. Panels load their own data when opened; these are only warmups.
  runNonCriticalStartup(() => {
    modelsModule.refreshModels(false).then(() => {
      try { sessionModule.updateModelPicker(); } catch (_) {}
    }).catch(() => {});
  }, 3500);
  // `B1583`. The knowledge index's list is the operator's (`require_operator`,
  // `B1568`), and this warmup asked it of everyone nine seconds after boot: a
  // guest's page load got `GET /api/personal` 403 — seen in a full run, where
  // a slower boot put the warmup inside `test_a_guest_asks_for_nothing_only_an_admin_may_have`'s
  // window, and missed alone, where the drive had closed before it fired. It
  // asks the status first, as every other operator-only load does
  // (`viewerMayRunInstance`); opening the panel still asks, and says why.
  runNonCriticalStartup(() => {
    viewerMayRunInstance().then((may) => { if (may) ragModule.loadPersonalDocs(); })
      .finally(() => { window.__pantheonKnowledgeWarmupDone = true; });   // a drive's named condition
  }, 9000);
	  runNonCriticalStartup(() => memoryModule.loadMemories(), 12000);

	  // `B1718`. Speech beside Send: dictation into the box, and the voice chat
	  // (its button, its capsule over the composer, the chat it talks in).
	  initVoiceCall({
	    chatModule, sessionModule, showToast: uiModule.showToast,
	    steer: { canSteerNow, submitSteer },
	    openSettings: (tab) => settingsModule.open(tab),
	    beforeStart: () => { if (voiceRecorderModule.getIsRecording()) voiceRecorderModule.stopRecording(); },
	  });
	  voiceRecorderModule.initDictation({
	    onFileCreated: (audioFile) => fileHandlerModule.addFiles([audioFile]),
	    showToast: uiModule.showToast,
	    showError: uiModule.showError,
	    isCallOn: isVoiceCallActive,
	  });
	  // Ensure proper initial state
	  voiceRecorderModule.init();
	  if (censorModule) censorModule.init();

	  // ── Mobile pull-to-refresh for the active chat ──
	  (function initMobileChatPullRefresh() {
	    const historyEl = document.getElementById('chat-history');
	    const container = document.getElementById('chat-container');
	    if (!historyEl || !container || !('ontouchstart' in window || navigator.maxTouchPoints > 0)) return;

	    const THRESHOLD = 72;
	    const MAX_PULL = 104;
	    let startY = 0;
	    let pullY = 0;
	    let tracking = false;
	    let refreshing = false;
	    let spinner = null;
	    const indicator = document.createElement('div');
	    indicator.className = 'chat-pull-refresh';
	    indicator.setAttribute('aria-hidden', 'true');
	    indicator.innerHTML = '<div class="chat-pull-refresh-spinner"></div>';
	    container.prepend(indicator);
	    const spinnerMount = indicator.querySelector('.chat-pull-refresh-spinner');
	    try {
	      spinner = spinnerModule.createWhirlpool(18);
	      spinnerMount.replaceChildren(spinner.element);
	    } catch (_) {}

	    function setPull(px, active = false) {
	      pullY = Math.max(0, Math.min(MAX_PULL, px));
	      const pct = Math.min(1, pullY / THRESHOLD);
	      indicator.style.setProperty('--pull-refresh-y', `${pullY}px`);
	      indicator.style.setProperty('--pull-refresh-progress', `${pct}`);
	      indicator.classList.toggle('is-visible', active || refreshing || pullY > 2);
	      indicator.classList.toggle('is-ready', pct >= 1 && !refreshing);
	      indicator.classList.toggle('is-refreshing', refreshing);
	    }

	    async function runRefresh() {
	      if (refreshing) return;
	      if (_isForegroundChatBusy()) {
	        setPull(0, false);
	        return;
	      }
	      refreshing = true;
	      setPull(THRESHOLD, true);
	      const safetyTimer = setTimeout(() => {
	        refreshing = false;
	        setPull(0, false);
	      }, 8000);
	      try {
	        const sid = sessionModule && sessionModule.getCurrentSessionId && sessionModule.getCurrentSessionId();
	        if (sid && sessionModule.selectSession) {
	          await sessionModule.selectSession(sid, { keepSidebar: true, showLoading: false, immediateLoading: true });
	        } else if (sessionModule && sessionModule.loadSessions) {
	          await sessionModule.loadSessions();
	        }
	      } catch (err) {
	        console.warn('pull refresh failed:', err);
	      } finally {
	        clearTimeout(safetyTimer);
	        refreshing = false;
	        setPull(0, false);
	      }
	    }

	    historyEl.addEventListener('touchstart', (e) => {
	      if (refreshing || window.innerWidth > 768) return;
	      if (document.querySelector('.modal:not(.hidden)')) return;
	      if (historyEl.scrollTop > 0) return;
	      if (e.target && e.target.closest && e.target.closest('.chat-input-bar, textarea, input, button, select, a')) return;
	      tracking = true;
	      startY = e.touches[0].clientY;
	      setPull(0, false);
	    }, { passive: true });

	    historyEl.addEventListener('touchmove', (e) => {
	      if (!tracking || refreshing) return;
	      const dy = e.touches[0].clientY - startY;
	      if (dy <= 0) {
	        setPull(0, false);
	        return;
	      }
	      if (historyEl.scrollTop <= 0) {
	        e.preventDefault();
	        setPull(dy * 0.62, true);
	      }
	    }, { passive: false });

	    historyEl.addEventListener('touchend', () => {
	      if (!tracking) return;
	      tracking = false;
	      if (pullY >= THRESHOLD) runRefresh();
	      else setPull(0, false);
	    }, { passive: true });

	    historyEl.addEventListener('touchcancel', () => {
	      tracking = false;
	      if (!refreshing) setPull(0, false);
	    }, { passive: true });
	  })();

	  // Auto-focus message input on load
	  const msgEl = document.getElementById('message');
  if (msgEl) msgEl.focus();
  
  // Initialize mouse-based drag for sidebar sections
  const sidebar = document.getElementById('sidebar');
  const sidebarInner = sidebar ? sidebar.querySelector('.sidebar-inner') : sidebar;

  // ── Subtle elastic overscroll for sidebar ──
  if (sidebarInner) {
    const MAX_PULL = 8;
    let _overscroll = 0;
    let _resetTimer = null;
    sidebarInner.addEventListener('wheel', (e) => {
      const el = sidebarInner;
      const atTop = el.scrollTop <= 0 && e.deltaY < 0;
      const atBottom = el.scrollTop + el.clientHeight >= el.scrollHeight - 1 && e.deltaY > 0;
      if (!atTop && !atBottom) { _overscroll = 0; return; }
      // Accumulate overscroll with diminishing returns
      _overscroll += Math.abs(e.deltaY) * 0.15;
      const pull = Math.min(_overscroll, MAX_PULL);
      const dir = atTop ? 1 : -1;
      el.style.transition = 'none';
      el.style.transform = `translateY(${dir * pull}px)`;
      // Reset after scrolling stops
      clearTimeout(_resetTimer);
      _resetTimer = setTimeout(() => {
        el.style.transition = 'transform 0.3s cubic-bezier(0.25, 1, 0.5, 1)';
        el.style.transform = '';
        _overscroll = 0;
      }, 120);
    }, { passive: true });
  }

  // ── Global touch-scroll guard for sidebar ──
  // Suppress click events when the user was scrolling (finger moved).
  // This prevents accidental session/model/setting selection while swiping.
  if (sidebarInner && 'ontouchstart' in window) {
    let _sidebarTouchMoved = false;
    let _sidebarTouchStartY = 0;
    sidebarInner.addEventListener('touchstart', (e) => {
      _sidebarTouchMoved = false;
      _sidebarTouchStartY = e.touches[0].clientY;
    }, { passive: true });
    sidebarInner.addEventListener('touchmove', (e) => {
      // Only flag as scroll if finger moved more than 8px vertically
      if (Math.abs(e.touches[0].clientY - _sidebarTouchStartY) > 8) {
        _sidebarTouchMoved = true;
      }
    }, { passive: true });
    sidebarInner.addEventListener('click', (e) => {
      if (_sidebarTouchMoved) {
        e.stopPropagation();
        e.preventDefault();
        _sidebarTouchMoved = false;
      }
    }, true); // capture phase — intercepts before any child handlers
  }

  // Section collapse/expand + drag reorder (extracted to js/section-management.js)
  initSectionCollapse(Storage);
  initSectionDrag(Storage, loadUIVis);
  
  // Handle drag over and out for individual sections
  const sections = document.querySelectorAll('.section[draggable="true"]');
  sections.forEach(section => {
    section.addEventListener('dragover', (e) => {
      e.preventDefault();
      e.dataTransfer.dropEffect = 'move';
      
      // Only show visual feedback if we're not dragging over the active element
      const activeId = e.dataTransfer.getData('text/plain');
      if (activeId && activeId !== section.id) {
        section.setAttribute('dnd-over', 'true');
      }
    });
    
    section.addEventListener('dragleave', (e) => {
      // Check if we're actually leaving the element
      const rect = section.getBoundingClientRect();
      if (e.clientY < rect.top || e.clientY > rect.bottom || 
          e.clientX < rect.left || e.clientX > rect.right) {
        section.setAttribute('dnd-over', 'false');
      }
    });
  });
  
  // Restore saved order on load
  const savedOrder = Storage.get(Storage.KEYS.SECTION_ORDER);
  if (savedOrder) {
    try {
      const order = JSON.parse(savedOrder);
      const innerContainer = sidebarInner || document.getElementById('sidebar');

      // Create a document fragment to minimize reflows
      const fragment = document.createDocumentFragment();

      // First, collect all sections in the desired order
      for (const id of order) {
        const section = document.getElementById(id);
        if (section) {
          fragment.appendChild(section);
        }
      }

      // Append any remaining sections (in case new ones were added)
      sections.forEach(section => {
        if (!order.includes(section.id)) {
          fragment.appendChild(section);
        }
      });

      // Finally, add all sections back to the container
      innerContainer.appendChild(fragment);
    } catch (e) {
      console.error('Failed to restore sidebar order:', e);
    }
  }
  


  if (window.hljs) {
    console.log('Highlighting all code blocks on page load');
    document.querySelectorAll('pre code:not(.hljs)').forEach(block => {
      window.hljs.highlightElement(block);
    });
  }
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', startPantheonApp, { once: true });
} else {
  startPantheonApp();
}
