// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/document.js
/**
 * Document editor module — multi-document tabbed panel alongside chat.
 * Supports multiple open documents with tab switching, per-doc state,
 * and theme-aware styling.
 */


import uiModule from './ui.js';
import sessionModule from './sessions.js';
import emojiPicker from './emojiPicker.js';
import markdownModule from './markdown.js';
import mdRibbon from './mdRibbon.js';
import mdSlash from './mdSlash.js';   // `B2481`: the writing ribbon
import docTemplates from './docTemplates.js';   // `B2485`: templates to reuse
import mdDocx from './mdDocx.js';   // `B2486`: Word export that keeps the formatting
import mdOutline from './mdOutline.js';   // `B2487`: the outline menu
import mdComments from './mdComments.js';   // `B2488`: comments on the words
import { offerMentions } from './mentions.js';   // `B2557`: "@name" in a comment
import { openShareDialog } from './shareDialog.js';   // `B2557`: sharing a document
import { openPageSetup } from './pageSetupDialog.js';   // `B2558`: paper, header, footer
import pageLayout from './pageLayout.js';   // `B2558`: the printed page
import codeRunnerModule from './codeRunner.js';
import { langIcon } from './langIcons.js';
import spinnerModule from './spinner.js';
import { openLibrary, closeLibrary, isLibraryOpen, initLibrary, importFileAsDocuments } from './documentLibrary.js';
import signatureModule from './signature.js';
import * as Modals from './modalManager.js?v=20261009census';
import { bindMenuDismiss, dismissOrRemove, registerMenuDismiss } from './escMenuStack.js';
import { _matchesCombo } from './keyboard-shortcuts.js';   // H20: Find reads the registry
import { topPortalZ } from './toolWindowZOrder.js';
import { chevronIcon, playIcon } from './icons.js';

import { scrollBehavior } from './motion.js';
import { printHtmlInFrame } from './printFrame.js';   // `B1333`
import { PDF_FONT_COVERAGE } from './pdfFontCoverage.js';   // `B1687`
  let API_BASE = '';
  let isOpen = false;
  let _hlDebounce = null;
  let _isEditingTabTitle = false;
  let _autoDetectDebounce = null;
  let _autoTitleDebounce = null;
  let _autoSaveDebounce = null;
  let _creatingFromInput = null;
  let _createFailed = false;
  let _leavingEditor = false;
  let _viewTurn = 0;
  let _lastAutoSaveErrorAt = 0;
  let _animationInProgress = false;
  let _animationCancel = null;      // function to cancel current animation
  let _htmlPreviewActive = false;   // true when inline HTML preview iframe is showing
  let _emailAccountsCache = null;
  let _emailAccountsCacheAt = 0;
  let _emailHeaderManualExpandUntil = 0;
  let _emailStreamAnimFrame = null;
  let _emailStreamRenderedBody = '';
  let _emailStreamTargetBody = '';
  let _emailLocalDraftDebounce = null;
  let _emailRichbodySaveDebounce = null;
  const _EMAIL_LOCAL_DRAFT_PREFIX = 'pantheon.email.replyDraft.v1:';

  // Diff mode state
  let _diffModeActive = false;
  let _diffOldContent = null;
  let _diffNewContent = null;
  let _diffChunks = [];          // [{id, oldLines, newLines, startLine, resolved, accepted}]
  let _diffUnresolvedCount = 0;
  let _mdPreviewClickTimes = [];
  let _mdPreviewHintLastAt = 0;

  // `B1513`. `src/document_processor.attachment_language` names a language for
  // any suffix that reads like one — kotlin, swift, lua, log, diff, perl,
  // powershell — and since `B1233` the document keeps it. `#doc-language-select`
  // is a fixed list, and a `<select>` set to a value it has no option for shows
  // blank: the picker said nothing about a language the document had. So a
  // language the list lacks gets its option the first time a document carries
  // it (called from the picker's value setter), and the picker shows what the
  // document is. Answers whether it added one.
  function ensureLanguageOption(select, value) {
    const v = typeof value === 'string' ? value.trim() : '';
    if (!select || !v) return false;
    for (const opt of select.options) if (opt.value === v) return false;
    const opt = select.ownerDocument.createElement('option');
    opt.value = v;
    opt.textContent = v;
    opt.dataset.derived = '1';
    select.appendChild(opt);
    return true;
  }

  // Language auto-detection config
  const AUTO_DETECT_DELAY = 500;
  const AUTO_DETECT_MIN_CHARS = 30;
  const AUTO_DETECT_MIN_RELEVANCE = 8;
  const AUTO_DETECT_SAMPLE_SIZE = 2000;
  const HLJS_TO_DROPDOWN = {
    python: 'python', javascript: 'javascript', typescript: 'typescript',
    xml: 'html', html: 'html', css: 'css', markdown: 'markdown',
    json: 'json', yaml: 'yaml', bash: 'bash', shell: 'bash',
    sql: 'sql', rust: 'rust', go: 'go', java: 'java', c: 'c', cpp: 'cpp',
    csv: 'csv',
  };

  // Languages rendered in the sandboxed preview iframe. SVG and XML markup
  // render as inline content in an HTML document, so they share the HTML
  // "Run / Preview" path. (hljs maps detected `xml` → `html` already; this also
  // covers the doc being explicitly typed svg/xml.)
  const _isRenderLang = (l) => ['html', 'svg', 'xml'].includes((l || '').toLowerCase());
  // Languages that get the segmented Code / Run-or-View toggle in the toolbar
  // (the same UX as markdown's Edit / Preview switch). CSV's "run" view is the
  // table; Python/JS/etc.'s is the code-run output; HTML/SVG/XML render via
  // the iframe preview.
  const _hasViewToggle = (l) => {
    const lang = (l || '').toLowerCase();
    return [
      'csv', 'python', 'javascript', 'typescript', 'bash', 'sh', 'shell',
      'php', 'ruby', 'sql', 'java', 'go', 'rust',
      'c', 'cpp', 'c++', 'csharp', 'c#',
      'yaml', 'json', 'css',
      'ini', 'toml',
    ].includes(lang) || _isRenderLang(lang);
  };

  async function _getEmailAccountsCached() {
    const now = Date.now();
    if (_emailAccountsCache && (now - _emailAccountsCacheAt) < 30000) return _emailAccountsCache;
    try {
      const res = await fetch(`${API_BASE}/api/email/accounts`, { credentials: 'same-origin' });
      if (!res.ok) throw new Error('accounts failed');
      const data = await res.json();
      _emailAccountsCache = Array.isArray(data.accounts) ? data.accounts : [];
    } catch (_) {
      _emailAccountsCache = [];
    }
    _emailAccountsCacheAt = now;
    return _emailAccountsCache;
  }

  function _accountCanSend(account) {
    if (!account || !account.smtp_host || !account.smtp_user) return false;
    return !!(account.has_smtp_password || account.oauth_provider);
  }

  async function _resolveComposeSendAccountId() {
    const activeAccountId = window.__pantheonActiveEmailAccount || null;
    if (!activeAccountId) return null;
    const accounts = await _getEmailAccountsCached();
    const activeAccount = accounts.find(a => String(a.id) === String(activeAccountId));
    if (!activeAccount || _accountCanSend(activeAccount)) return activeAccountId;
    if (uiModule) uiModule.showToast('Selected email account is receive-only; using your SMTP account.');
    return null;
  }

  // Inject tab menu styles immediately (must exist before any hover)
  {
    const s = document.createElement('style');
    s.id = 'doc-tab-menu-styles';
    s.textContent = `.doc-tab-menu-btn{background:none!important;border:none!important;outline:none!important;box-shadow:none!important;color:var(--fg);opacity:0.25;cursor:pointer;padding:2px 4px!important;height:auto!important;line-height:1;transition:opacity .15s;flex-shrink:0;-webkit-appearance:none;appearance:none}.doc-tab-menu-btn:focus,.doc-tab-menu-btn:active{outline:none!important;box-shadow:none!important;background:none!important}.doc-tab:hover .doc-tab-menu-btn{opacity:.5}.doc-tab-menu-btn:hover{opacity:1!important}.doc-tab-dropdown .dropdown-item-compact{padding:6px 8px;border-radius:6px;cursor:pointer;white-space:nowrap;border-bottom:none;display:flex;align-items:center;gap:10px;font-size:11px}.doc-tab-dropdown .dropdown-item-compact:hover{background:color-mix(in srgb,var(--fg) 8%,transparent)}.doc-tab-dropdown .dropdown-item-compact .dropdown-icon{width:14px;height:14px;display:flex;align-items:center;justify-content:center;flex-shrink:0;opacity:0.5}.doc-tab-dropdown .dropdown-divider{height:1px;margin:3px 0;background:color-mix(in srgb,var(--border) 40%,transparent)}.doc-tab-action-delete{color:var(--red,#e06c75)!important}.doc-tab-action-delete .dropdown-icon{opacity:0.7!important}`;
    document.head.appendChild(s);
  }

  // Multi-document state
  let activeDocId = null;           // currently visible doc
  let _lastSessionId = '';          // session context for "+" button
  const docs = new Map();           // docId -> { id, title, language, content, version, sessionId }
  let _emailSendInFlight = false;
  // `B1941`: while "No attachments found" waits for its answer. One press on
  // Send reaches `_sendEmail` once per pointerdown, pointerup and click, and
  // `_emailSendInFlight` is set only after the answer, so one press asked
  // three times and "Send anyway" on each sent the email three times.
  let _emailSendConfirming = false;
  // `B1938`: counts AI Reply requests, so an answer knows a later one began.
  let _emailAiReplyGeneration = 0;
  // `P23-08` (DOCS-M-2): Create opens a blank editor and nothing is stored
  // until the first keystroke. While it is open this holds the chat the new
  // document will join ('' = none yet: one is made on the first keystroke).
  let _blankDoc = null;             // { sessionId } | null

  // `P23-08` (DOCS-M-1). Chats Pantheon made only to hold a draft — a Reply or
  // Compose's "Email: <subject>", the chat a document typed on the welcome
  // screen needs. Measured on `9560d50`: six Replies left six 0-message chats
  // in the list after their drafts were closed. Each id maps to the chat the
  // person was in before ('' = a new chat). When the draft closes (Close, tab ×,
  // chip ×, sent, deleted) and no other tab of that chat is open, the chat is
  // deleted if it still has no message — the server counts, `only_if_empty` —
  // and the person is put back where they were. Its documents stay in the
  // Library (`delete_session` detaches them). localStorage, so a reload still
  // knows which chats are helpers; a browser that does not know one leaves it.
  const _HELPER_CHATS_KEY = 'pantheon:doc-helper-chats:v1';
  const _HELPER_CHATS_MAX = 50;
  function _readHelperChats() {
    try {
      const parsed = JSON.parse(localStorage.getItem(_HELPER_CHATS_KEY) || '{}');
      return (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) ? parsed : {};
    } catch (_) { return {}; }
  }
  function _writeHelperChats(map) {
    try {
      const ids = Object.keys(map);
      while (ids.length > _HELPER_CHATS_MAX) delete map[ids.shift()];
      localStorage.setItem(_HELPER_CHATS_KEY, JSON.stringify(map));
    } catch (_) { /* private window: the chat is simply kept */ }
  }
  export function noteHelperChat(sessionId, { returnTo = '' } = {}) {
    if (!sessionId) return;
    const map = _readHelperChats();
    map[String(sessionId)] = returnTo ? String(returnTo) : '';
    _writeHelperChats(map);
  }
  async function _leaveDeletedChat(sessionId, returnTo) {
    if (!sessionModule) return;
    const current = sessionModule.getCurrentSessionId?.() || '';
    if (current === sessionId) {
      const back = returnTo && (sessionModule.getSessions?.() || [])
        .some(s => String(s.id) === returnTo && !s.archived);
      if (back) {
        // `B1242`: a replace, so no history entry names the chat just deleted.
        await sessionModule.selectSession?.(returnTo, { replace: true });
      } else {
        // The way the person's own New chat goes (`app.js`
        // `_handleNewChatAction`), as `documentLibrary.js` already reaches it.
        document.getElementById('sidebar-new-chat-btn')?.click();
      }
    }
    await sessionModule.loadSessions?.();
  }
  async function _releaseHelperChat(sessionId) {
    if (!sessionId) return false;
    const sid = String(sessionId);
    const map = _readHelperChats();
    if (!Object.prototype.hasOwnProperty.call(map, sid)) return false;
    for (const d of docs.values()) {
      if (String(d.sessionId || '') === sid) return false;   // another tab still uses it
    }
    const returnTo = map[sid] || '';
    let res;
    try {
      res = await fetch(`${API_BASE}/api/session/${encodeURIComponent(sid)}?only_if_empty=true`, {
        method: 'DELETE', credentials: 'same-origin',
      });
    } catch (_) { return false; }   // offline: still a helper, tried again on the next close
    // Deleted, kept because it has messages (409), or already gone: either way
    // it is no longer a chat to let go of.
    delete map[sid];
    _writeHelperChats(map);
    if (!res.ok) return false;
    if (_lastSessionId === sid) _lastSessionId = '';
    await _leaveDeletedChat(sid, returnTo);
    return true;
  }

  const _docOpenKey = (sessionId) => 'pantheon-doc-open-' + sessionId;
  const _docMinimizedKey = (sessionId) => 'pantheon-doc-minimized-' + sessionId;

  function _markDocVisibleState(sessionId, state) {
    if (!sessionId) return;
    if (state === 'open') {
      localStorage.setItem(_docOpenKey(sessionId), '1');
      localStorage.removeItem(_docMinimizedKey(sessionId));
    } else if (state === 'minimized') {
      localStorage.removeItem(_docOpenKey(sessionId));
      localStorage.setItem(_docMinimizedKey(sessionId), '1');
    } else {
      localStorage.removeItem(_docOpenKey(sessionId));
      localStorage.removeItem(_docMinimizedKey(sessionId));
    }
  }

  export function init(apiBase) {
    API_BASE = apiBase;
    initLibrary({
      apiBase,
      esc: _esc,
      getDocs: () => docs,
      isOpen: () => isOpen,
      createDocument,
      newDocument,
      loadDocument,
      switchToDoc,
      openPanel,
      addDocToTabs,
      syncDocIndicator: _syncDocIndicator,
    });
    const sidebarNewDocBtn = document.getElementById('library-new-doc-btn');
    if (sidebarNewDocBtn && !sidebarNewDocBtn.dataset.docNewWired) {
      sidebarNewDocBtn.dataset.docNewWired = '1';
      sidebarNewDocBtn.addEventListener('click', async (e) => {
        e.preventDefault();
        e.stopPropagation();
        try {
          await newDocument();
        } catch (err) {
          console.error('Failed to create document from sidebar button:', err);
          if (uiModule) uiModule.showError('Failed to create document');
        }
      });
    }
    _maybeOpenDocFromHash();
    window.addEventListener('hashchange', _maybeOpenDocFromHash);
  }

  /** Update overflow-doc-btn accent indicator, toolbar indicator, and session list icon */
  function _syncDocIndicator() {
    const btn = document.getElementById('overflow-doc-btn');
    // Has docs = at least one non-empty doc in the map
    const hasDocs = docs.size > 0;
    if (btn) btn.classList.toggle('has-docs', hasDocs);
    // Show/hide the toolbar doc indicator when docs exist
    const indicator = document.getElementById('doc-indicator-btn');
    if (indicator) indicator.classList.toggle('visible', hasDocs);
    // Hide overflow menu item when indicator is shown outside
    if (btn) btn.style.display = hasDocs ? 'none' : '';
    // Update session list icon
    const sid = sessionModule?.getCurrentSessionId();
    if (sid && sessionModule.setSessionHasDocs) {
      sessionModule.setSessionHasDocs(sid, hasDocs);
    }
  }

  // ---- Tab bar rendering ----

  function updateArrowVisibility(scrollArea, leftBtn, rightBtn) {
    const atLeft = scrollArea.scrollLeft <= 0;
    const atRight = scrollArea.scrollLeft + scrollArea.clientWidth >= scrollArea.scrollWidth - 1;
    leftBtn.style.display = atLeft ? 'none' : '';
    rightBtn.style.display = atRight ? 'none' : '';
    // Toggle the edge-mask classes so the fade gradient drops to flat on the
    // side that has nothing to scroll to. Without this the left/right fade
    // reads as a permanent shadow even when no arrow is showing.
    scrollArea.classList.toggle('is-at-left', atLeft);
    scrollArea.classList.toggle('is-at-right', atRight);
  }

  // Mobile swipe-to-dismiss for the doc sheet. Mirrors the shared bottom-sheet
  // gesture in ui.js (finger-following drag, velocity-based dismiss, rubber-band
  // on up-drag, spring snap-back) so it feels identical to the other windows —
  // but dismisses through the doc panel's own closePanel() lifecycle.
  function _wireSwipeDismiss(el) {
    if (!el) return;
    const DISMISS_THRESHOLD = 50;    // px
    const VELOCITY_THRESHOLD = 0.3;  // px/ms — fast flick dismisses below threshold
    const RUBBER_RESISTANCE = 0.35;  // resistance when dragging up past origin
    let startY = 0, startX = 0, lastY = 0, lastT = 0, velocity = 0;
    let dragging = false, cancelled = false;
    const getPane = () => document.getElementById('doc-editor-pane');
    let pane = null;

    el.addEventListener('touchstart', (e) => {
      if (window.innerWidth > 768 || e.touches.length !== 1) return;
      pane = getPane();
      if (!pane) return;
      const t = e.touches[0];
      startY = t.clientY; startX = t.clientX; lastY = startY; lastT = e.timeStamp;
      velocity = 0; dragging = false; cancelled = false;
    }, { passive: true });

    el.addEventListener('touchmove', (e) => {
      if (cancelled || !pane || window.innerWidth > 768) return;
      const t = e.touches[0];
      const dx = Math.abs(t.clientX - startX);
      const dy = t.clientY - startY;
      if (!dragging) {
        if (dx > 40 && dx > Math.abs(dy) * 2) { cancelled = true; return; } // horizontal → tab scroll
        if (Math.abs(dy) > 8) {
          dragging = true;
          // Clear the open animation — its `both` fill-mode otherwise pins
          // transform and overrides our inline finger-following transform.
          pane.style.animation = 'none';
          pane.style.transition = 'none';
          pane.style.willChange = 'transform';
        } else return;
      }
      const dt = e.timeStamp - lastT;
      if (dt > 0) velocity = velocity * 0.6 + ((t.clientY - lastY) / dt) * 0.4;
      lastY = t.clientY; lastT = e.timeStamp;
      e.preventDefault();
      pane.style.transform = dy > 0 ? `translateY(${dy}px)` : `translateY(${dy * RUBBER_RESISTANCE}px)`;
    }, { passive: false });

    const endSwipe = () => {
      if (!dragging || !pane) { pane = null; return; }
      const p = pane; pane = null; dragging = false;
      p.style.willChange = '';
      const dy = lastY - startY;
      const shouldDismiss = dy > DISMISS_THRESHOLD || (dy > 20 && velocity > VELOCITY_THRESHOLD);
      if (shouldDismiss) {
        closePanel('down');
      } else {
        p.style.transition = 'transform 0.25s cubic-bezier(0.2, 0.9, 0.3, 1.05)';
        p.style.transform = '';
        setTimeout(() => { p.style.transition = ''; }, 260);
      }
    };
    el.addEventListener('touchend', endSwipe, { passive: true });
    el.addEventListener('touchcancel', endSwipe, { passive: true });
  }

  function renderTabs() {
    if (_isEditingTabTitle) return;  // Don't rebuild while editing a title
    const tabBar = document.getElementById('doc-tab-bar');
    if (!tabBar) return;

    // Build tab HTML with scroll arrows
    // Only the tabs scroll. New document stays beside Library and Close.
    let html = '';
    html += '<button class="doc-tab-arrow doc-tab-arrow-left" id="doc-tab-left" title="Scroll left">&#x2039;</button>';
    html += '<div class="doc-tab-scroll" id="doc-tab-scroll">';
    const curSession = sessionModule?.getCurrentSessionId() || '';
    let _anyTab = false;
    for (const [id, doc] of docs) {
      // Only show tabs for the current session
      if (doc.sessionId && curSession && doc.sessionId !== curSession) continue;
      _anyTab = true;
      const isActive = id === activeDocId;
      const title = doc.title || 'Untitled';
      const shortTitle = title.length > 24 ? title.slice(0, 22) + '...' : title;
      const menuBtn = `<button class="doc-tab-menu-btn" data-doc-id="${id}" title="Document actions"><svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><circle cx="12" cy="5" r="2.5"/><circle cx="12" cy="12" r="2.5"/><circle cx="12" cy="19" r="2.5"/></svg></button>`;
      const ver = doc.version || doc.version_count || 1;
      const verChip = `<button type="button" class="doc-tab-version" data-doc-id="${id}" title="Version history" aria-label="Version history for ${_esc(title)}, v${ver}" aria-expanded="${_versionView?.id === id}">v${ver}</button>`;
      // Language icon before the title — same family as the meta-line / picker
      // icons. Hidden via :empty CSS when the doc has no useful language.
      const lic = (doc.language && doc.language !== 'text')
        ? langIcon(doc.language, 12, { style: 'opacity:0.65;flex-shrink:0;color:currentColor;margin-right:4px;' })
        : '';
      const langChip = `<span class="doc-tab-lang">${lic}</span>`;
      html += `<div class="doc-tab${isActive ? ' active' : ''}" draggable="true" data-doc-id="${id}" title="${_esc(title)}">
        ${verChip}${langChip}<button type="button" class="doc-tab-title" aria-label="${_esc(title)}" aria-pressed="${isActive}">${_esc(shortTitle)}</button>
        <button type="button" class="doc-tab-close" data-doc-id="${id}" aria-label="Close tab ${_esc(title)}" title="Close tab">&times;</button>
      </div>`;
    }
    // Empty state (panel open, no doc yet): show a ghost "Untitled" tab so it's
    // obvious you're in a fresh document rather than staring at a blank pane.
    // `P23-08`: beside other tabs too, while Create's blank editor is open.
    if ((!_anyTab || _blankDoc) && isOpen && !activeDocId) {
      html += `<div class="doc-tab active doc-tab-ghost" title="New document — start typing"><span class="doc-tab-title">Untitled</span></div>`;
    }
    html += '</div>';
    html += '<button class="doc-tab-arrow doc-tab-arrow-right" id="doc-tab-right" title="Scroll right">&#x203A;</button>';
    html += `<button class="doc-tab-new" id="doc-tab-new-btn" aria-label="New document" title="New document"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg></button>`;
    // Every other document is one press away: the Library, on its Documents
    // tab. The tabs only ever hold this chat's documents, so without this an
    // open editor had no road to the rest (the owner, 2026-10-31). Outside the
    // scrolling strip, so a row of tabs never pushes it out of sight.
    html += `<button class="doc-tab-new doc-tab-library" id="doc-tab-library-btn" title="All documents (Library)" aria-label="All documents"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></svg></button>`;
    // Outside the scrolling strip. A tab's × and minimizing the sheet are
    // different actions. Docked and floating panes already have a named Close.
    html += '<button id="doc-panel-exit" type="button" aria-label="Close Documents" title="Close Documents">Close</button>';
    // A delayed title update can rebuild the strip after someone has
    // already switched to another tab. Keep their focus on that button.
    const before = document.activeElement;
    const restore = before?.closest?.('#doc-tab-bar') === tabBar && before.tagName === 'BUTTON';
    const focusedId = restore && before.closest('.doc-tab')?.dataset.docId;
    tabBar.innerHTML = html;
    if (restore && document.activeElement === document.body) {
      const target = before.id ? document.getElementById(before.id)
        : Array.from(tabBar.querySelectorAll('.doc-tab button')).find(b =>
          b.className === before.className && b.closest('.doc-tab').dataset.docId === focusedId);
      target?.focus({ preventScroll: true });
    }
    document.getElementById('doc-panel-exit')?.addEventListener('click', () => closePanel());

    // Wire scroll arrows
    const scrollArea = document.getElementById('doc-tab-scroll');
    const leftBtn = document.getElementById('doc-tab-left');
    const rightBtn = document.getElementById('doc-tab-right');
    if (scrollArea && leftBtn && rightBtn) {
      leftBtn.addEventListener('click', () => scrollArea.scrollBy({ left: -120, behavior: scrollBehavior() }));
      rightBtn.addEventListener('click', () => scrollArea.scrollBy({ left: 120, behavior: scrollBehavior() }));
      updateArrowVisibility(scrollArea, leftBtn, rightBtn);
      scrollArea.addEventListener('scroll', () => updateArrowVisibility(scrollArea, leftBtn, rightBtn));
    }

    // Mobile: the tab bar doubles as a drag zone — swipe down to dismiss.
    if (!tabBar._swipeWired) { tabBar._swipeWired = true; _wireSwipeDismiss(tabBar); }

    // Bring the clicked tab fully into view — the scroll area has an 18px
    // fade-mask at each edge plus the < / > arrow buttons; without this, the
    // rightmost tab stays partially under the fade so the user can't see its
    // close button or version chip.
    const _scrollTabIntoView = (tab, behavior = 'smooth') => {
      const sa = document.getElementById('doc-tab-scroll');
      if (!sa || !tab) return;
      const EDGE_PAD = 30;
      const tabLeft = tab.offsetLeft;
      const tabRight = tabLeft + tab.offsetWidth;
      const visLeft = sa.scrollLeft + EDGE_PAD;
      const visRight = sa.scrollLeft + sa.clientWidth - EDGE_PAD;
      if (tabRight > visRight) {
        sa.scrollTo({ left: sa.scrollLeft + tabRight - visRight, behavior });
      } else if (tabLeft < visLeft) {
        sa.scrollTo({ left: Math.max(0, sa.scrollLeft + tabLeft - visLeft), behavior });
      }
    };
    // Wire tab clicks (delayed to allow dblclick on title)
    let _tabClickTimer = null;
    tabBar.querySelectorAll('.doc-tab').forEach(tab => {
      tab.addEventListener('click', (e) => {
        // Check if click was on or inside the close/play button
        if (e.target.closest('.doc-tab-close') || e.target.closest('.doc-tab-play') || e.target.closest('.doc-tab-menu-btn') || e.target.closest('.doc-tab-version')) return;
        if (_isEditingTabTitle) return;
        if (!e.detail && e.target.classList.contains('doc-tab-title')) {
          const id = tab.dataset.docId;
          Promise.resolve(switchToDoc(id)).then(() => {
            if (id !== activeDocId) return;
            const current = tabBar.querySelector('.doc-tab.active .doc-tab-title');
            current?.focus({ preventScroll: true });
            _scrollTabIntoView(current?.parentElement, scrollBehavior());
          });
          return;
        }
        // Allow a double-click to rename the document.
        if (e.target.classList.contains('doc-tab-title')) {
          clearTimeout(_tabClickTimer);
          _tabClickTimer = setTimeout(() => { switchToDoc(tab.dataset.docId); _scrollTabIntoView(tab); }, 250);
        } else {
          switchToDoc(tab.dataset.docId);
          _scrollTabIntoView(tab);
        }
      });
      tab.querySelector('button.doc-tab-title')?.addEventListener('keydown', e => {
        if (e.key !== 'F2') return;
        const id = tab.dataset.docId;
        if (!docs.has(id) || docs.get(id).shared) return;
        e.preventDefault();
        startTitleEdit(e.currentTarget, id, docs.get(id));
      });
      tab.addEventListener('dblclick', (e) => {
        if (e.target.closest('.doc-tab-version, .doc-tab-close')) return;
        clearTimeout(_tabClickTimer);
        const titleSpan = tab.querySelector('.doc-tab-title');
        if (!titleSpan) return;
        e.stopPropagation();
        const docId = tab.dataset.docId;
        const doc = docs.get(docId);
        if (!doc) return;
        startTitleEdit(titleSpan, docId, doc);
      });
    });

    // Wire close buttons — use delegation from tab bar for reliability
    // Remove previous handler to prevent accumulation across renderTabs calls
    if (tabBar._closeHandler) tabBar.removeEventListener('click', tabBar._closeHandler);
    tabBar._closeHandler = async (e) => {
      const verBtn = e.target.closest('.doc-tab-version');
      if (verBtn) {
        e.stopPropagation();
        const docId = verBtn.dataset.docId;
        if (docId && docId !== activeDocId) await switchToDoc(docId);
        if (docId && isOpen && activeDocId === docId) toggleVersionHistory();
        else if (isOpen && document.activeElement === verBtn) {
          const retry = document.getElementById('doc-save-retry');
          if (retry && !retry.hidden) {
            retry.focus();
            _scrollTabIntoView(tabBar.querySelector('.doc-tab.active'), scrollBehavior());
          }
        }
        return;
      }
      const playBtn = e.target.closest('.doc-tab-play');
      if (playBtn) {
        e.stopPropagation();
        const docId = playBtn.dataset.docId;
        if (docId) {
          if (docId !== activeDocId) await switchToDoc(docId);
          if (isOpen && docId === activeDocId) toggleHtmlPreview();
        }
        return;
      }
      const menuBtnEl = e.target.closest('.doc-tab-menu-btn');
      if (menuBtnEl) {
        e.stopPropagation();
        const docId = menuBtnEl.dataset.docId;
        if (docId) showDocTabMenu(menuBtnEl, docId);
        return;
      }
      const closeBtn = e.target.closest('.doc-tab-close');
      if (!closeBtn) return;
      e.stopPropagation();
      const docId = closeBtn.dataset.docId;
      if (docId) closeTab(docId);
    };
    tabBar.addEventListener('click', tabBar._closeHandler);

    // Wire drag-to-reorder
    initTabDragReorder(tabBar);

    const libBtn = document.getElementById('doc-tab-library-btn');
    if (libBtn) libBtn.addEventListener('click', () => openLibrary({ tab: 'documents' }));

    // Wire new doc button
    const newBtn = document.getElementById('doc-tab-new-btn');
    if (newBtn) {
      // `P23-08` (DOCS-M-2): a blank editor; stored on the first keystroke.
      newBtn.addEventListener('click', () => { _openBlankDocument().catch(() => {}); });
    }

    // Scroll active tab into view after DOM is laid out
    requestAnimationFrame(() => {
      const at = document.getElementById('doc-tab-scroll')?.querySelector('.doc-tab.active');
      _scrollTabIntoView(at, 'auto');
    });
  }

  /** Start inline editing of a tab title */
  function startTitleEdit(titleSpan, docId, doc) {
    if (_isEditingTabTitle) return;
    _isEditingTabTitle = true;

    const fullTitle = doc.title || '';
    const input = document.createElement('input');
    input.type = 'text';
    input.className = 'doc-tab-title-input';
    input.value = fullTitle;

    titleSpan.replaceWith(input);
    input.focus();
    input.select();

    function commitEdit() {
      if (!_isEditingTabTitle) return;
      const newTitle = input.value.trim();
      if (!newTitle) { cancelEdit(); return; }
      _isEditingTabTitle = false;
      doc.title = newTitle;
      if (docId === activeDocId) {
        const titleInput = document.getElementById('doc-title-input');
        if (titleInput) titleInput.value = newTitle;
      }
      updateTitle(docId, newTitle);
      renderTabs();
    }

    function cancelEdit() {
      _isEditingTabTitle = false;
      renderTabs();
    }

    input.addEventListener('blur', commitEdit);
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        input.removeEventListener('blur', commitEdit);
        commitEdit();
      } else if (e.key === 'Escape') {
        e.preventDefault();
        input.removeEventListener('blur', commitEdit);
        cancelEdit();
      }
    });
  }

  /** Drag-to-reorder tabs */
  function initTabDragReorder(tabBar) {
    let dragId = null;

    tabBar.querySelectorAll('.doc-tab').forEach(tab => {
      tab.addEventListener('dragstart', (e) => {
        dragId = tab.dataset.docId;
        tab.classList.add('dragging');
        e.dataTransfer.effectAllowed = 'move';
      });

      tab.addEventListener('dragend', () => {
        tab.classList.remove('dragging');
        dragId = null;
        tabBar.querySelectorAll('.doc-tab').forEach(t => t.classList.remove('drag-over'));
      });

      tab.addEventListener('dragover', (e) => {
        e.preventDefault();
        e.dataTransfer.dropEffect = 'move';
        if (tab.dataset.docId !== dragId) {
          tab.classList.add('drag-over');
        }
      });

      tab.addEventListener('dragleave', () => {
        tab.classList.remove('drag-over');
      });

      tab.addEventListener('drop', (e) => {
        e.preventDefault();
        tab.classList.remove('drag-over');
        const targetId = tab.dataset.docId;
        if (!dragId || dragId === targetId) return;

        // Reorder the docs Map: move dragId before targetId
        const entries = [...docs.entries()];
        const fromIdx = entries.findIndex(([k]) => k === dragId);
        const toIdx = entries.findIndex(([k]) => k === targetId);
        if (fromIdx === -1 || toIdx === -1) return;

        const [moved] = entries.splice(fromIdx, 1);
        entries.splice(toIdx, 0, moved);

        docs.clear();
        for (const [k, v] of entries) docs.set(k, v);

        renderTabs();
      });
    });
  }

  /** Show empty state when no documents exist yet */
  function showEmptyState() {
    activeDocId = null;
    const title = document.getElementById('doc-title-input');
    if (title) title.value = '';
    _applySharedMode(null);
    const textarea = document.getElementById('doc-editor-textarea');
    const langSelect = document.getElementById('doc-language-select');
    const badge = document.getElementById('doc-version-badge');

    if (textarea) textarea.value = '';
    if (textarea) textarea.placeholder = 'Start typing or paste text to create a document...';
    if (textarea) textarea.disabled = false;
    if (langSelect) langSelect.value = '';
    if (badge) badge.textContent = '';
    _hideLoadingOverlay();
    syncHighlighting();
    renderTabs();
  }

  let _loadingSpinner = null;
  function _showLoadingOverlay() {
    const wrap = document.getElementById('doc-editor-wrap');
    if (!wrap) return;
    let overlay = wrap.querySelector('.doc-loading-overlay');
    if (!overlay) {
      overlay = document.createElement('div');
      overlay.className = 'doc-loading-overlay';
      wrap.appendChild(overlay);
    }
    overlay.innerHTML = '';
    overlay.style.display = '';
    _loadingSpinner = spinnerModule.create('', 'clean', 'whirlpool');
    const el = _loadingSpinner.createElement();
    overlay.appendChild(el);
    _loadingSpinner.start();
  }

  function _hideLoadingOverlay() {
    if (_loadingSpinner) { _loadingSpinner.destroy(); _loadingSpinner = null; }
    const overlay = document.querySelector('.doc-loading-overlay');
    if (overlay) overlay.style.display = 'none';
  }

  /** Show/hide the unified action button in the header based on current language */
  function _isFormBackedDoc(content) {
    const c = content || '';
    return /<!--\s*pdf_form_source\s+upload_id="[^"]+"/.test(c)
        || /<!--\s*pdf_source\s+upload_id="[^"]+"/.test(c);
  }

  // Force the on-screen keyboard down on touch. Firefox mobile ignores a plain
  // blur, so use the readonly trick (a readonly field shows no keyboard), then
  // drop readonly so the user can type again.
  function _dismissDocKb() {
    if (!(('ontouchstart' in window) || (navigator.maxTouchPoints || 0) > 0)) return;
    const ta = document.getElementById('doc-editor-textarea');
    const ae = document.activeElement;
    const el = (ae && (ae.tagName === 'INPUT' || ae.tagName === 'TEXTAREA')) ? ae : ta;
    if (!el) return;
    try {
      el.setAttribute('readonly', 'readonly');
      el.blur();
      setTimeout(() => { try { el.removeAttribute('readonly'); } catch (_) {} }, 120);
    } catch (_) { try { el.blur(); } catch (_) {} }
  }

  async function _downloadFilledPdf() {
    if (!activeDocId) return;
    _dismissDocKb();   // export shouldn't leave the keyboard up
    await _saveActiveDocBeforeExport();
    try {
      const r = await fetch(`${API_BASE}/api/document/${activeDocId}/export-pdf`);
      if (!r.ok) {
        const t = await r.text();
        throw new Error(t || r.statusText);
      }
      const blob = await r.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      const cd = r.headers.get('Content-Disposition') || '';
      const m = cd.match(/filename\*?=(?:UTF-8'')?"?([^"';]+)/i);
      const _slug = (s) => (s || 'form').replace(/\.pdf$/i, '').replace(/\s+/g, '_').replace(/[^A-Za-z0-9._-]/g, '').replace(/_+/g, '_').replace(/^_|_$/g, '') || 'form';
      a.download = (m && decodeURIComponent(m[1])) || (_slug(docs.get(activeDocId)?.title) + '_annotated.pdf');
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) {
      if (uiModule) uiModule.showError('Export failed: ' + e.message);
      else alert('Export failed: ' + e.message);
    }
  }

  async function _saveActiveDocBeforeExport() {
    // Flush in-flight edits from BOTH editing surfaces so the server-side
    // export reads the values the user actually sees:
    //  - Markdown view: textarea.value may differ from doc.content if the
    //    user typed but the existing 2s autosave hasn't fired.
    //  - PDF view: there may be a pending debounced _pdfPaneSaveTimer that
    //    hasn't flushed the user's input changes yet.
    if (_pdfPaneSaveTimer) {
      clearTimeout(_pdfPaneSaveTimer);
      await _savePdfPaneToMarkdown();
    }
    const ta = document.getElementById('doc-editor-textarea');
    const doc = docs.get(activeDocId);
    if (!ta || !doc || !activeDocId) return;
    const live = ta.value;
    if (live === doc.content) return;
    try {
      await fetch(`${API_BASE}/api/document/${activeDocId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ content: live }),
      });
      doc.content = live;
    } catch (e) {
      console.warn('Pre-export save failed:', e);
    }
  }

  async function _openExportPdfModal() {
    if (!activeDocId) return;
    await _saveActiveDocBeforeExport();

    const overlay = document.createElement('div');
    overlay.className = 'modal pdf-export-overlay';
    overlay.style.cssText = 'pointer-events:auto;background:rgba(0,0,0,0.5);backdrop-filter:blur(4px);';
    overlay.innerHTML = `
      <div class="modal-content" style="width:min(780px,94vw);">
        <div class="modal-header">
          <h4>Export filled PDF</h4>
          <button id="pdf-export-close" class="modal-close" title="Close">×</button>
        </div>
        <div id="pdf-export-summary" style="font-size:0.78rem;opacity:0.7;margin:0 0 6px;">Loading field values…</div>
        <div id="pdf-export-body" class="modal-body" style="font-size:0.85rem;">
          <div style="opacity:0.6;">Fetching mapping…</div>
        </div>
        <div class="modal-footer" style="display:flex;justify-content:flex-end;gap:8px;padding-top:8px;border-top:1px solid var(--border);margin-top:6px;align-items:center;">
          <span id="pdf-export-status" style="font-size:0.75rem;opacity:0.7;margin-right:auto;"></span>
          <button id="pdf-export-cancel" class="confirm-btn confirm-btn-secondary">Cancel</button>
          <button id="pdf-export-download" class="confirm-btn confirm-btn-primary" disabled>Download PDF</button>
        </div>
      </div>
    `;
    document.body.appendChild(overlay);

    const close = () => overlay.remove();
    overlay.addEventListener('click', (e) => { if (e.target === overlay) close(); });
    overlay.querySelector('#pdf-export-close').addEventListener('click', close);
    overlay.querySelector('#pdf-export-cancel').addEventListener('click', close);

    let fields = [];
    try {
      const res = await fetch(`${API_BASE}/api/document/${activeDocId}/export-pdf/preview`, { method: 'POST' });
      if (!res.ok) {
        const err = await res.text();
        throw new Error(err || res.statusText);
      }
      const data = await res.json();
      fields = data.fields || [];

      const filledNow = data.filled || 0;
      const total = data.total || fields.length;
      overlay.querySelector('#pdf-export-summary').textContent =
        `${filledNow} of ${total} fields filled. Review and adjust below before downloading.`;

      const body = overlay.querySelector('#pdf-export-body');
      body.innerHTML = '';

      // Group by page
      const byPage = new Map();
      for (const f of fields) {
        const p = f.page || 1;
        if (!byPage.has(p)) byPage.set(p, []);
        byPage.get(p).push(f);
      }
      const pages = Array.from(byPage.keys()).sort((a, b) => a - b);

      // Jump bar: page links + scroll-to-top/bottom shortcuts
      const jumpBar = document.createElement('div');
      jumpBar.style.cssText = 'position:sticky;top:0;background:var(--panel);padding:6px 0;margin-bottom:8px;border-bottom:1px solid var(--border);display:flex;gap:6px;flex-wrap:wrap;align-items:center;font-size:0.72rem;z-index:1;';
      jumpBar.innerHTML = '<span style="opacity:0.6;margin-right:4px;">Jump to:</span>';
      const pageAnchors = {};
      const _smallBtnClass = 'confirm-btn confirm-btn-secondary';
      const _smallBtnStyle = 'padding:2px 8px;font-size:0.72rem;';
      for (const p of pages) {
        const a = document.createElement('button');
        a.textContent = String(p);
        a.title = `Jump to page ${p}`;
        a.className = _smallBtnClass;
        a.style.cssText = _smallBtnStyle;
        a.addEventListener('click', () => pageAnchors[p]?.scrollIntoView({ behavior: scrollBehavior(), block: 'start' }));
        jumpBar.appendChild(a);
      }
      const sep = document.createElement('span');
      sep.style.cssText = 'opacity:0.4;margin:0 4px;';
      sep.textContent = '|';
      jumpBar.appendChild(sep);
      const topBtn = document.createElement('button');
      topBtn.textContent = '↑ Top';
      topBtn.className = _smallBtnClass;
      topBtn.style.cssText = _smallBtnStyle;
      topBtn.addEventListener('click', () => body.scrollTo({ top: 0, behavior: scrollBehavior() }));
      jumpBar.appendChild(topBtn);
      const botBtn = document.createElement('button');
      botBtn.textContent = '↓ Bottom';
      botBtn.title = 'Jump to the last page (signature fields are usually here)';
      botBtn.className = _smallBtnClass;
      botBtn.style.cssText = _smallBtnStyle;
      botBtn.addEventListener('click', () => body.scrollTo({ top: body.scrollHeight, behavior: scrollBehavior() }));
      jumpBar.appendChild(botBtn);
      body.appendChild(jumpBar);

      for (const p of pages) {
        const sec = document.createElement('div');
        sec.className = 'pdf-export-section';
        sec.id = `pdf-export-page-${p}`;
        pageAnchors[p] = sec;
        sec.innerHTML = `<div class="pdf-export-section-title">Page ${p}</div>`;
        for (const f of byPage.get(p)) {
          const row = document.createElement('div');
          row.className = 'pdf-export-row';
          const label = document.createElement('label');
          label.textContent = f.label || f.name;
          label.title = `${f.name} (${f.type})`;
          row.appendChild(label);

          const isSignature = f.type === 'signature' || /sign(?:ed|ature)/i.test((f.name || '') + ' ' + (f.label || ''));
          const isDate = f.type === 'text' && /\b(date|dated)\b/i.test(`${f.name || ''} ${f.label || ''}`);
          let input;
          if (isSignature) {
            const wrap = document.createElement('div');
            wrap.style.cssText = 'display:flex;align-items:center;gap:8px;';
            const btn = document.createElement('button');
            btn.className = 'confirm-btn confirm-btn-secondary';
            btn.style.cssText = 'padding:3px 10px;font-size:0.78rem;';
            const thumb = document.createElement('img');
            thumb.style.cssText = 'max-height:32px;max-width:140px;object-fit:contain;border:1px solid var(--border);border-radius:3px;background:#fff;display:none;';
            const clearBtn = document.createElement('button');
            clearBtn.textContent = '×';
            clearBtn.title = 'Remove signature from this field';
            clearBtn.className = 'confirm-btn confirm-btn-secondary';
            clearBtn.style.cssText = 'padding:0 8px;font-size:0.85rem;line-height:1;display:none;';
            const apply = (sig) => {
              wrap.dataset.signatureId = sig.id;
              thumb.src = sig.dataUrl;
              thumb.style.display = '';
              clearBtn.style.display = '';
              btn.textContent = 'Change';
            };
            const clear = () => {
              delete wrap.dataset.signatureId;
              thumb.removeAttribute('src');
              thumb.style.display = 'none';
              clearBtn.style.display = 'none';
              btn.textContent = 'Sign here';
            };
            btn.textContent = 'Sign here';
            btn.addEventListener('click', async () => {
              const sig = await signatureModule.pick();
              if (sig) apply(sig);
            });
            clearBtn.addEventListener('click', clear);
            wrap.appendChild(btn);
            wrap.appendChild(thumb);
            wrap.appendChild(clearBtn);
            wrap.dataset.fieldName = f.name;
            wrap.dataset.fieldType = 'signature';
            const last = signatureModule.getLastUsed && signatureModule.getLastUsed();
            if (last) apply(last);
            input = wrap;
          } else if (isDate) {
            const wrap = document.createElement('div');
            wrap.style.cssText = 'display:flex;gap:6px;align-items:center;';
            const ti = document.createElement('input');
            ti.type = 'text';
            ti.value = f.value == null ? '' : String(f.value);
            ti.className = 'pdf-export-input';
            ti.style.cssText = 'flex:1;';
            ti.dataset.fieldName = f.name;
            ti.dataset.fieldType = f.type;
            const today = document.createElement('button');
            today.textContent = 'Today';
            today.title = "Set to today's date";
            today.className = 'confirm-btn confirm-btn-secondary';
            today.style.cssText = 'padding:3px 8px;font-size:0.72rem;';
            today.addEventListener('click', () => {
              const d = new Date();
              const dd = String(d.getDate()).padStart(2, '0');
              const mm = String(d.getMonth() + 1).padStart(2, '0');
              const yyyy = d.getFullYear();
              ti.value = `${dd}/${mm}/${yyyy}`;
            });
            wrap.appendChild(ti);
            wrap.appendChild(today);
            input = wrap;
          } else if (f.type === 'checkbox') {
            input = document.createElement('input');
            input.type = 'checkbox';
            input.checked = !!f.value;
          } else if (f.type === 'choice' && (f.options || []).length) {
            input = document.createElement('select');
            input.className = 'pdf-export-input';
            const blank = document.createElement('option');
            blank.value = '';
            blank.textContent = '— (none) —';
            input.appendChild(blank);
            for (const o of f.options) {
              const opt = document.createElement('option');
              opt.value = o; opt.textContent = o;
              if (o === f.value) opt.selected = true;
              input.appendChild(opt);
            }
          } else {
            input = document.createElement('input');
            input.type = 'text';
            input.value = f.value == null ? '' : String(f.value);
            input.className = 'pdf-export-input';
            input.style.cssText = 'width:100%;';
          }
          if (!isSignature && !isDate) {
            input.dataset.fieldName = f.name;
            input.dataset.fieldType = f.type;
          }
          row.appendChild(input);
          sec.appendChild(row);
        }
        body.appendChild(sec);
      }

      const downloadBtn = overlay.querySelector('#pdf-export-download');
      downloadBtn.disabled = false;
      downloadBtn.addEventListener('click', async () => {
        const values = {};
        const signatures = {};
        for (const el of overlay.querySelectorAll('[data-field-name]')) {
          const name = el.dataset.fieldName;
          const ftype = el.dataset.fieldType;
          if (ftype === 'signature') {
            if (el.dataset.signatureId) signatures[name] = el.dataset.signatureId;
          } else if (ftype === 'checkbox') {
            values[name] = el.checked;
          } else {
            values[name] = el.value;
          }
        }
        downloadBtn.disabled = true;
        overlay.querySelector('#pdf-export-status').textContent = 'Building PDF…';
        try {
          const r = await fetch(`${API_BASE}/api/document/${activeDocId}/export-pdf`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ values, signatures }),
          });
          if (!r.ok) {
            const t = await r.text();
            throw new Error(t || r.statusText);
          }
          const blob = await r.blob();
          const url = URL.createObjectURL(blob);
          const a = document.createElement('a');
          a.href = url;
          const cd = r.headers.get('Content-Disposition') || '';
          const m = cd.match(/filename\*?=(?:UTF-8'')?"?([^"';]+)/i);
          const _slug = (s) => (s || 'form').replace(/\.pdf$/i, '').replace(/\s+/g, '_').replace(/[^A-Za-z0-9._-]/g, '').replace(/_+/g, '_').replace(/^_|_$/g, '') || 'form';
          a.download = (m && decodeURIComponent(m[1])) || (_slug(docs.get(activeDocId)?.title) + '_annotated.pdf');
          document.body.appendChild(a);
          a.click();
          a.remove();
          setTimeout(() => URL.revokeObjectURL(url), 1000);
          close();
        } catch (e) {
          overlay.querySelector('#pdf-export-status').textContent = 'Error: ' + e.message;
          downloadBtn.disabled = false;
        }
      });
    } catch (e) {
      overlay.querySelector('#pdf-export-body').innerHTML =
        `<div style="color:#c00;">Failed to load preview: ${_escHtml((e && e.message) || e)}</div>`;
    }
  }

  // Tracks which form-backed docs the user has toggled into PDF view
  // (per-doc, in-memory). Survives switches between docs in the same session.
  const _pdfViewState = new Map();
  const _pdfPaneFieldsByDoc = new Map(); // docId -> [{name, type, inputEl, ...}]
  const _pdfPaneAnnotationsByDoc = new Map(); // docId -> [{id, page, x, y, w, h, el, wrap}]
  const _pdfUndoStackByDoc = new Map(); // docId -> markdown snapshots
  let _pdfPaneSaveTimer = null;

  // Match a freeform-annotation bullet line in the markdown source.
  // Coords are percentages of page width/height (0–100) so they scale with
  // however wide the PDF pane is rendered. `kind` and `lh` (line-height)
  // are optional for backward compat with earlier annotation formats.
  function _annotationRegexGlobal() {
    return /^[ \t]*-\s+(.*?)\s*<!--\s*annotation\s+id=([\w-]+)\s+page=(\d+)\s+x=([\d.]+)\s+y=([\d.]+)\s+w=([\d.]+)\s+h=([\d.]+)(?:\s+kind=(\w+))?(?:\s+lh=([\d.]+))?\s*-->[ \t]*$/gm;
  }

  // Bullet lines are single-line, so newlines in the value are escaped to
  // \n (backslash-n) for storage and unescaped on parse. Backslashes are
  // escaped first so the reverse mapping is unambiguous.
  function _escapeAnnotationValue(s) {
    return String(s == null ? '' : s).replace(/\\/g, '\\\\').replace(/\n/g, '\\n');
  }
  function _unescapeAnnotationValue(s) {
    return String(s || '').replace(/\\(.)/g, (m, c) => c === 'n' ? '\n' : c === '\\' ? '\\' : m);
  }

  function _parseAnnotations(md) {
    const out = [];
    const re = _annotationRegexGlobal();
    let m;
    while ((m = re.exec(md || '')) !== null) {
      const rawVal = m[1] === '_(empty)_' ? '' : _unescapeAnnotationValue(m[1]);
      out.push({
        value: rawVal,
        id: m[2],
        page: parseInt(m[3], 10),
        x: parseFloat(m[4]),
        y: parseFloat(m[5]),
        w: parseFloat(m[6]),
        h: parseFloat(m[7]),
        kind: m[8] || 'text',
        lineHeight: m[9] ? parseFloat(m[9]) : 1.3,
      });
    }
    return out;
  }

  function _annotationLine(a) {
    const kind = a.kind || 'text';
    const lh = (a.lineHeight && Number.isFinite(a.lineHeight)) ? a.lineHeight : 1.3;
    const escaped = a.value === '' || a.value == null ? '_(empty)_' : _escapeAnnotationValue(a.value);
    return `- ${escaped} <!-- annotation id=${a.id} page=${a.page} x=${a.x.toFixed(2)} y=${a.y.toFixed(2)} w=${a.w.toFixed(2)} h=${a.h.toFixed(2)} kind=${kind} lh=${lh.toFixed(2)} -->`;
  }

  // Strip every annotation bullet + the "## Annotations" section, then
  // re-emit them at the end. Cleanest way to keep the section in sync with
  // the live set of refs without diffing line-by-line.
  function _writeAnnotations(md, annotations) {
    let out = (md || '').replace(_annotationRegexGlobal(), '');
    out = out.replace(/\n##\s+Annotations\s*\r?\n+/g, '\n');
    out = out.replace(/\n{3,}/g, '\n\n');
    if (!annotations.length) return out;
    if (!out.endsWith('\n')) out += '\n';
    out += '\n## Annotations\n\n';
    for (const a of annotations) out += _annotationLine(a) + '\n';
    return out;
  }

  function _newAnnotationId() {
    return 'ann-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 7);
  }

  function _pdfMarkdownFromLive(docId = activeDocId) {
    const doc = docs.get(docId);
    if (!doc) return null;
    const annotations = _pdfPaneAnnotationsByDoc.get(docId) || [];
    return _writeAnnotations(doc.content || '', annotations.map(a => {
      let value = '';
      if (a.kind === 'check') {
        value = '✓';
      } else if (a.kind === 'signature') {
        const sid = a.el && a.el.dataset && a.el.dataset.signatureId;
        value = sid ? `signature:${sid}` : '';
      } else {
        value = (a.el && typeof a.el.value === 'string') ? a.el.value : '';
      }
      return {
        id: a.id, page: a.page, x: a.x, y: a.y, w: a.w, h: a.h,
        kind: a.kind || 'text',
        lineHeight: a.lineHeight || 1.3,
        value,
      };
    }));
  }

  function _pushPdfUndoSnapshot(docId = activeDocId) {
    const md = _pdfMarkdownFromLive(docId);
    if (md == null) return;
    const stack = _pdfUndoStackByDoc.get(docId) || [];
    if (stack[stack.length - 1] === md) return;
    stack.push(md);
    if (stack.length > 50) stack.shift();
    _pdfUndoStackByDoc.set(docId, stack);
  }

  async function _undoPdfPaneAction() {
    const docId = activeDocId;
    const stack = _pdfUndoStackByDoc.get(docId) || [];
    const prev = stack.pop();
    if (!prev) return false;
    _pdfUndoStackByDoc.set(docId, stack);
    if (_pdfPaneSaveTimer) {
      clearTimeout(_pdfPaneSaveTimer);
      _pdfPaneSaveTimer = null;
    }
    const doc = docs.get(docId);
    if (!doc) return false;
    doc.content = prev;
    const ta = document.getElementById('doc-editor-textarea');
    if (ta) ta.value = prev;
    _setPdfSaveStatus('saving');
    try {
      const res = await fetch(`${API_BASE}/api/document/${docId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ content: prev }),
      });
      if (!res.ok) throw new Error(res.statusText || String(res.status));
      _setPdfSaveStatus('saved');
      _renderPdfPane();
      return true;
    } catch (e) {
      _setPdfSaveStatus('error', e.message || 'Undo failed');
      return true;
    }
  }

  // Active drop mode for the PDF toolbar — toolbar buttons set this; the
  // next click on a page consumes it. null means clicks do nothing.
  let _pdfDropMode = null;
  // Per-doc last-used line spacing for text annotations. Once the user picks
  // 1.6 for one box, every text box dropped after that defaults to 1.6.
  const _pdfLastLineHeight = new Map(); // docId -> number
  function _setPdfDropMode(mode) {
    _pdfDropMode = mode;
    const pane = document.getElementById('doc-pdf-view');
    if (pane) pane.style.cursor = mode ? 'crosshair' : '';
    // Highlight the active toolbar button so users see which mode is on.
    for (const id of ['doc-pdf-add-text-btn', 'doc-pdf-add-check-btn', 'doc-pdf-add-sign-btn']) {
      const b = document.getElementById(id);
      if (!b) continue;
      const want = (mode === 'text' && id === 'doc-pdf-add-text-btn')
        || (mode === 'check' && id === 'doc-pdf-add-check-btn')
        || (mode === 'signature' && id === 'doc-pdf-add-sign-btn');
      b.style.outline = want ? '2px solid var(--accent-primary, var(--red))' : '';
    }
  }
  // Cache of signature data URLs by id, populated lazily as the PDF view
  // renders inline signatures and as the user picks new ones.
  const _sigCache = new Map();

  // Mirror of Python _encode_name in src/pdf_form_doc.py — keep in sync.
  // Percent-encode everything that's not A-Za-z0-9 _ . -
  function _encodeFieldName(name) {
    let out = '';
    for (const ch of name || '') {
      if (/[A-Za-z0-9_.\-]/.test(ch)) {
        out += ch;
      } else {
        const enc = new TextEncoder().encode(ch);
        for (const b of enc) out += '%' + b.toString(16).toUpperCase().padStart(2, '0');
      }
    }
    return out;
  }

  // Proximity-based handle visibility — show ×/drag/resize handles whenever
  // the cursor gets within ~30px of an annotation, not only when it's inside.
  // Attached once to the pane; reads the current doc's refs at fire time.
  let _pdfPaneProximityWired = false;
  function _wirePdfPaneProximity(pane) {
    if (_pdfPaneProximityWired || !pane) return;
    _pdfPaneProximityWired = true;
    let raf = 0;
    const buffer = 44;
    pane.addEventListener('mousemove', (ev) => {
      if (raf) return;
      raf = requestAnimationFrame(() => {
        raf = 0;
        const refs = _pdfPaneAnnotationsByDoc.get(activeDocId) || [];
        for (const ref of refs) {
          if (!ref || !ref.wrap || !ref._setHandlesVisible) continue;
          const r = ref.wrap.getBoundingClientRect();
          const dx = Math.max(r.left - ev.clientX, 0, ev.clientX - r.right);
          const dy = Math.max(r.top - ev.clientY, 0, ev.clientY - r.bottom);
          ref._setHandlesVisible(Math.hypot(dx, dy) <= buffer);
        }
      });
    });
    pane.addEventListener('mouseleave', () => {
      const refs = _pdfPaneAnnotationsByDoc.get(activeDocId) || [];
      for (const ref of refs) ref._setHandlesVisible && ref._setHandlesVisible(false);
    });
  }

  async function _pdfResponseErrorMessage(res) {
    const text = await res.text().catch(() => '');
    try {
      const data = JSON.parse(text);
      if (typeof data?.detail === 'string') return data.detail;
      if (data?.detail) return JSON.stringify(data.detail);
    } catch (_) {}
    return text || res.statusText || `HTTP ${res.status}`;
  }

  /**
   * `B1157` (f-import). The PDF pane when pages cannot be drawn: the text the
   * import read (the document's own markdown, its hidden `pdf_source` /
   * field / annotation markers taken out), on a page, under one line saying
   * why — the server's words. Text, never markup: it is whatever the PDF held.
   */
  function _showPdfTextInstead(pane, docId, why) {
    const doc = docs.get(docId);
    const text = String((doc && doc.content) || '')
      .replace(/<!--[\s\S]*?-->/g, '')
      .replace(/[ \t]+$/gm, '')
      .replace(/\n{3,}/g, '\n\n')
      .trim();
    pane.replaceChildren();
    const box = document.createElement('div');
    box.className = 'doc-pdf-text-fallback';
    const note = document.createElement('p');
    note.className = 'doc-pdf-text-note';
    note.setAttribute('role', 'note');
    // `P23-08` (DOCS-M-6). It was "Showing the text read from this PDF." and
    // the server's install line (`pip install -r requirements-optional.txt`),
    // which nobody but the admin can act on. Doc 2 § 5: what happened, then
    // who can change it.
    note.textContent = why
      || 'Shown as text. Page view needs an optional component (PyMuPDF) that an admin can install.';
    const page = document.createElement('div');
    page.className = 'doc-pdf-text-page';
    page.textContent = text || 'No text could be read from this PDF.';
    box.appendChild(note);
    box.appendChild(page);
    pane.appendChild(box);
  }

  async function _renderPdfPane() {
    const pane = document.getElementById('doc-pdf-view');
    if (!pane || !activeDocId) return;
    _wirePdfPaneProximity(pane);
    const docId = activeDocId;
    // Keep the save pill across re-renders by detaching/re-attaching it
    const savedPill = document.getElementById('doc-pdf-save-pill');
    // `P23-08` (DOCS-M-6): the document answer already said its pages cannot
    // be drawn here (`can_render_pages`) — show the text, ask nothing.
    if (docs.get(docId)?.canRenderPages === false) {
      _showPdfTextInstead(pane, docId);
      if (savedPill) pane.appendChild(savedPill);
      return;
    }
    pane.innerHTML = '<div style="color:#bbb;font-size:13px;text-align:center;padding:40px;">Loading PDF…</div>';
    if (savedPill) pane.appendChild(savedPill);
    let data;
    try {
      const res = await fetch(`${API_BASE}/api/document/${docId}/render-pages`);
      if (res.status === 503) {
        // `B1157` (f-import: on a default install an imported PDF opened to
        // an error). 503 is the server saying it cannot draw pages here — the
        // page renderer, PyMuPDF, is optional and the default image has none
        // (`_load_pdf_viewer_fitz`). Measured in Chromium before this: the
        // pane said "Failed to load PDF view: PDF viewer requires PyMuPDF…"
        // in red where the PDF should be, while the text the import read was
        // in the document all along. So the text is shown, with the server's
        // own sentence above it as the one line saying why.
        // `P23-08`: an answer from before `can_render_pages` (or a server
        // that lost the module since) says the same as the flag would have.
        await _pdfResponseErrorMessage(res);
        if (docId !== activeDocId) return;
        const cached = docs.get(docId);
        if (cached) cached.canRenderPages = false;
        _showPdfTextInstead(pane, docId);
        if (savedPill) pane.appendChild(savedPill);
        return;
      }
      if (!res.ok) throw new Error(await _pdfResponseErrorMessage(res));
      data = await res.json();
    } catch (e) {
      pane.innerHTML = `<div style="color:#fbb;padding:40px;text-align:center;">Failed to load PDF view: ${_escHtml(e.message || String(e))}</div>`;
      if (savedPill) pane.appendChild(savedPill);
      return;
    }
    if (docId !== activeDocId) return;

    pane.innerHTML = '';
    if (savedPill) pane.appendChild(savedPill);
    const fieldRefs = [];
    // Reset annotation refs for this doc before the page loop — we rebuild them
    // page by page from the live markdown.
    const annotationRefs = [];
    _pdfPaneAnnotationsByDoc.set(docId, annotationRefs);
    const liveMd = (docs.get(docId) && docs.get(docId).content) || '';
    const allAnnotations = _parseAnnotations(liveMd);
    // Recover the last-used line spacing from existing text annotations so the
    // pref survives page reload, not just the in-memory life of this session.
    if (!_pdfLastLineHeight.has(docId)) {
      for (let i = allAnnotations.length - 1; i >= 0; i--) {
        const a = allAnnotations[i];
        if (a.kind === 'text' && a.lineHeight) {
          _pdfLastLineHeight.set(docId, a.lineHeight);
          break;
        }
      }
    }
    for (const page of data.pages) {
      // Lock the wrap to the page's exact aspect ratio so percentage-positioned
      // inputs stay aligned no matter how wide the panel is rendered.
      const pageWrap = document.createElement('div');
      pageWrap.style.cssText = `position:relative;margin:0 auto 16px auto;width:${page.width}px;max-width:calc(100% - 24px);aspect-ratio:${page.width} / ${page.height};background:#fff;box-shadow:0 4px 16px rgba(0,0,0,0.4);container-type:size;`;
      const img = document.createElement('img');
      img.src = `${API_BASE}/api/document/${docId}/page/${page.page}.png`;
      img.style.cssText = 'display:block;width:100%;height:100%;user-select:none;-webkit-user-drag:none;pointer-events:none;';
      img.draggable = false;
      pageWrap.appendChild(img);

      // Scale-aware overlay so inputs track if the page wrap shrinks below
      // its natural width (we set width:page.width but max-width:100% caps it).
      // Each field is positioned via percentages of the page rect.
      for (const f of page.fields) {
        const [x0, y0, x1, y1] = f.rect_px;
        const wPct = ((x1 - x0) / page.width) * 100;
        const hPct = ((y1 - y0) / page.height) * 100;
        const lPct = (x0 / page.width) * 100;
        const tPct = (y0 / page.height) * 100;
        const isSig = f.type === 'signature' || /sign(?:ed|ature)/i.test((f.name || '') + ' ' + (f.label || ''));
        let el;
        const baseStyle = `position:absolute;left:${lPct}%;top:${tPct}%;width:${wPct}%;height:${hPct}%;box-sizing:border-box;font-family:inherit;`;
        if (isSig) {
          // Inline signature: click to pick / change. The selected signature
          // ID is mirrored into the markdown bullet as `signature:<id>` via
          // the existing debounced save flow, which the export route reads.
          el = document.createElement('div');
          el.style.cssText = baseStyle + 'cursor:pointer;display:flex;align-items:center;justify-content:center;overflow:hidden;';
          el.dataset.fieldName = f.name;
          el.dataset.fieldType = 'signature';

          // Parse pre-existing selection from value: `signature:<id>` shape
          const initialSigId = (typeof f.value === 'string' && f.value.startsWith('signature:'))
            ? f.value.slice('signature:'.length).trim() : '';
          const renderSigUI = async (sigId) => {
            el.innerHTML = '';
            if (sigId) {
              el.dataset.signatureId = sigId;
              const img = document.createElement('img');
              img.style.cssText = 'max-width:100%;max-height:100%;object-fit:contain;pointer-events:none;';
              // Look up the signature data URL via the saved-list cache or fetch
              try {
                if (!_sigCache.has(sigId)) {
                  const r = await fetch(`${API_BASE}/api/signatures`);
                  const data = await r.json();
                  for (const s of data.signatures || []) _sigCache.set(s.id, s.data_url);
                }
                const dataUrl = _sigCache.get(sigId);
                if (dataUrl) img.src = dataUrl;
                else throw new Error('not found');
                el.appendChild(img);
                el.style.border = '1px solid color-mix(in srgb, var(--accent, var(--red)) 45%, transparent)';
                el.style.background = 'transparent';
              } catch {
                el.removeAttribute('data-signature-id');
                renderSigUI('');
              }
            } else {
              delete el.dataset.signatureId;
              el.style.border = '1px dashed color-mix(in srgb, var(--accent, var(--red)) 65%, transparent)';
              el.style.background = 'color-mix(in srgb, var(--accent, var(--red)) 10%, transparent)';
              const span = document.createElement('span');
              span.style.cssText = 'color:var(--accent, var(--red));font-size:11px;';
              span.textContent = 'Sign here';
              el.appendChild(span);
            }
          };
          el.addEventListener('click', async (ev) => {
            ev.stopPropagation();
            const sig = await signatureModule.pick();
            if (sig) {
              _sigCache.set(sig.id, sig.dataUrl);
              await renderSigUI(sig.id);
              _schedulePdfPaneSave();
            }
          });
          renderSigUI(initialSigId);
        } else if (f.type === 'checkbox') {
          el = document.createElement('input');
          el.type = 'checkbox';
          el.checked = !!f.value;
          el.style.cssText = baseStyle + 'cursor:pointer;';
        } else if (f.type === 'choice' && (f.options || []).length) {
          el = document.createElement('select');
          const blank = document.createElement('option');
          blank.value = ''; blank.textContent = '—';
          el.appendChild(blank);
          for (const opt of f.options) {
            const o = document.createElement('option');
            o.value = opt; o.textContent = opt;
            if (opt === f.value) o.selected = true;
            el.appendChild(o);
          }
          el.style.cssText = baseStyle + 'border:1px solid color-mix(in srgb, var(--accent, var(--red)) 45%, transparent);background:rgba(255,255,255,0.85);font-size:11px;padding:0 2px;';
        } else {
          el = document.createElement('input');
          el.type = 'text';
          el.value = f.value == null ? '' : String(f.value);
          // Pick a font-size that roughly fits the field height. Smaller
          // multiplier than line-height to leave breathing room and match
          // what AcroForm renderers typically use.
          const fontPx = Math.max(8, Math.min(14, Math.round((y1 - y0) * 0.4)));
          el.style.cssText = baseStyle + `border:1px solid color-mix(in srgb, var(--accent, var(--red)) 45%, transparent);background:rgba(255,255,255,0.85);font-size:${fontPx}px;padding:0 2px;`;
        }
        if (!isSig) {
          el.dataset.fieldName = f.name;
          el.dataset.fieldType = f.type;
          el.addEventListener('input', _schedulePdfPaneSave);
          el.addEventListener('change', _schedulePdfPaneSave);
        }
        pageWrap.appendChild(el);
        // Signature fields are also persisted via the markdown bullet — the
        // click handler invokes _schedulePdfPaneSave directly after picking.
        fieldRefs.push({ name: f.name, type: isSig ? 'signature' : f.type, el });

        // Date-field shortcut: any text field whose name or label hints at
        // a date gets a small "Today" button anchored to its right edge.
        const isDate = f.type === 'text' && /\b(date|dated)\b/i.test(`${f.name} ${f.label}`);
        if (isDate) {
          const today = document.createElement('button');
          today.type = 'button';
          today.textContent = 'Today';
          today.title = "Set to today's date";
          today.style.cssText = `position:absolute;left:calc(${lPct}% + ${wPct}%);top:${tPct}%;height:${hPct}%;margin-left:4px;padding:0 6px;border:1px solid color-mix(in srgb, var(--accent, var(--red)) 55%, transparent);background:rgba(255,255,255,0.95);color:var(--accent, var(--red));border-radius:3px;cursor:pointer;font-size:10px;line-height:1;white-space:nowrap;`;
          today.addEventListener('click', () => {
            const d = new Date();
            const dd = String(d.getDate()).padStart(2, '0');
            const mm = String(d.getMonth() + 1).padStart(2, '0');
            const yyyy = d.getFullYear();
            el.value = `${dd}/${mm}/${yyyy}`;
            _schedulePdfPaneSave();
          });
          pageWrap.appendChild(today);
        }
      }
      // Freeform annotations for this page
      for (const ann of allAnnotations) {
        if (ann.page !== page.page) continue;
        const built = _buildAnnotation(pageWrap, ann);
        annotationRefs.push(built.ref);
      }
      // Click on empty page area drops a new annotation when a drop mode is
      // active (toolbar buttons set the mode). Without a mode, clicking does
      // nothing — keeps page interactions predictable so users don't get
      // surprise boxes from stray clicks.
      pageWrap.addEventListener('click', (ev) => {
        if (ev.target !== pageWrap && ev.target.tagName !== 'IMG') return;
        if (!_pdfDropMode) return;
        const rect = pageWrap.getBoundingClientRect();
        const xPct = ((ev.clientX - rect.left) / rect.width) * 100;
        const yPct = ((ev.clientY - rect.top) / rect.height) * 100;
        // Default sizes per kind. Center the box on the click so the value
        // shows up where the user pointed (text input width is wider than tall,
        // so centering vertically is what matters).
        const sizes = {
          text: { w: 8, h: 2.5 },
          check: { w: 2.5, h: 2.5 },
          signature: { w: 22, h: 6 },
        };
        const size = sizes[_pdfDropMode] || sizes.text;
        // Check stamps drop centered on the click (you point at the box you
        // want to tick). Text + signature anchor top-left at the click so the
        // first character lands exactly where the cursor was.
        const centered = _pdfDropMode === 'check';
        const x = Math.max(0, Math.min(100 - size.w, centered ? xPct - size.w / 2 : xPct));
        const y = Math.max(0, Math.min(100 - size.h, centered ? yPct - size.h / 2 : yPct));
        const ann = {
          id: _newAnnotationId(),
          page: page.page,
          x, y, w: size.w, h: size.h,
          value: _pdfDropMode === 'check' ? '[ ]' : '',
          kind: _pdfDropMode,
          // For text drops, inherit the doc's last-used line spacing so the
          // user's "1.6" choice sticks across every new box they place.
          lineHeight: _pdfDropMode === 'text' ? (_pdfLastLineHeight.get(docId) || 1.3) : undefined,
        };
        _pushPdfUndoSnapshot(docId);
        const built = _buildAnnotation(pageWrap, ann);
        annotationRefs.push(built.ref);
        if (_pdfDropMode === 'text') {
          built.ref.el.focus();
        } else if (_pdfDropMode === 'signature') {
          // Trigger the signature picker right away — users always want to
          // pick the signature when they place the box.
          built.ref.el.click();
        }
        _schedulePdfPaneSave();
        // Mode stays armed — keep placing more until the user clicks the
        // toolbar button again to turn it off.
      });

      pane.appendChild(pageWrap);
    }
    _pdfPaneFieldsByDoc.set(docId, fieldRefs);
  }

  // Render one annotation as a positioned wrapper with type-appropriate
  // content (text input / checkbox / signature picker) plus delete and drag
  // handles. Returns { ref } so the caller can track it for save.
  function _buildAnnotation(pageWrap, ann) {
    const kind = ann.kind || 'text';
    const wrap = document.createElement('div');
    wrap.className = 'pdf-annotation-wrap';
    wrap.style.cssText = `position:absolute;left:${ann.x}%;top:${ann.y}%;width:${ann.w}%;height:${ann.h}%;box-sizing:border-box;z-index:2;`;
    wrap.dataset.annId = ann.id;
    wrap.dataset.annKind = kind;

    let input;
    if (kind === 'check') {
      // Stamp-style checkmark drawn as an SVG so it scales with the box —
      // a glyph at fixed font-size always over- or under-fills.
      input = document.createElement('div');
      input.style.cssText = `width:100%;height:100%;display:flex;align-items:center;justify-content:center;user-select:none;pointer-events:none;`;
      input.innerHTML = `<svg viewBox="0 0 24 24" preserveAspectRatio="xMidYMid meet" style="width:100%;height:100%;display:block;"><path d="M4 12 L10 18 L20 6" fill="none" stroke="#111" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
    } else if (kind === 'signature') {
      input = document.createElement('div');
      input.style.cssText = `width:100%;height:100%;box-sizing:border-box;border:1px dashed color-mix(in srgb, var(--accent, var(--red)) 65%, transparent);background:color-mix(in srgb, var(--accent, var(--red)) 10%, transparent);display:flex;align-items:center;justify-content:center;cursor:pointer;overflow:hidden;font-size:10px;color:var(--accent, var(--red));`;
      input.textContent = (ann.value && ann.value.startsWith('signature:')) ? '' : 'Sign here';
      input.dataset.signatureId = (ann.value && ann.value.startsWith('signature:')) ? ann.value.slice(10) : '';
    } else {
      // Multi-line text input. Browser resize disabled — we use the custom
      // bottom-right handle for resizing so position metadata stays in sync.
      // Font size uses cqh (container-query height) so the text scales with
      // the rendered page when the doc panel resizes — keeps annotations
      // visually anchored to the PDF instead of looking small/large after
      // a fullscreen toggle.
      input = document.createElement('textarea');
      input.value = ann.value || '';
      input.placeholder = 'Type…';
      input.rows = 1;
      input.spellcheck = false;
      const lh = ann.lineHeight || 1.3;
      input.style.cssText = `width:100%;height:100%;box-sizing:border-box;border:1px dashed color-mix(in srgb, var(--accent, var(--red)) 65%, transparent);background:color-mix(in srgb, var(--accent, var(--red)) 10%, transparent);font-family:inherit;font-size:1.5cqh;line-height:${lh};padding:1px 4px;color:#111;resize:none;overflow:auto;white-space:pre-wrap;`;
    }

    // Touch devices have no cursor, so the hover/proximity reveal never fires —
    // there, show the handles permanently and make them finger-sized so the
    // box edges are actually grabbable.
    const _isTouch = typeof matchMedia === 'function' && matchMedia('(hover: none)').matches;
    const HS = _isTouch ? 28 : 20;       // handle size (px)
    // Sit the handles just outside the box — inner edge meets the corner (no
    // gap, no overlap) so they don't cover the text you're typing but stay close.
    const OFF = -HS;
    const HIDE = _isTouch ? '' : 'none'; // initial display ('' = shown on touch)

    // × delete button
    const del = document.createElement('button');
    del.type = 'button';
    del.textContent = '✖';
    del.title = 'Delete annotation';
    del.style.cssText = `position:absolute;top:${OFF}px;right:${OFF}px;width:${HS}px;height:${HS}px;padding:0 0 0 1px;border:1px solid var(--accent, var(--red));background:#fff;color:var(--accent, var(--red));border-radius:50%;cursor:pointer;font-size:11px;line-height:1;display:${HIDE};font-weight:bold;touch-action:none;`;

    // ☰ drag handle — same size as the × button.
    const grip = document.createElement('div');
    grip.title = 'Drag to move';
    grip.textContent = '☰';
    grip.style.cssText = `position:absolute;top:${OFF}px;left:${OFF}px;width:${HS}px;height:${HS}px;border:1px solid color-mix(in srgb, var(--accent, var(--red)) 65%, transparent);background:#fff;color:var(--accent, var(--red));border-radius:3px;cursor:move;font-size:11px;line-height:${HS - 2}px;text-align:center;display:${HIDE};touch-action:none;`;

    // ↘ resize handle — same size as the × button.
    const resize = document.createElement('div');
    resize.title = 'Drag to resize';
    resize.style.cssText = `position:absolute;bottom:${OFF}px;right:${OFF}px;width:${HS}px;height:${HS}px;border:1px solid color-mix(in srgb, var(--accent, var(--red)) 65%, transparent);background:#fff;color:var(--accent, var(--red));border-radius:3px;cursor:nwse-resize;display:${HIDE};touch-action:none;`;
    resize.innerHTML = '<svg width="14" height="14" viewBox="0 0 10 10" style="display:block;margin:auto;height:100%;"><path d="M2 8 L8 2 M5 8 L8 5" stroke="currentColor" stroke-width="1.4" fill="none" stroke-linecap="round"/></svg>';

    let menuBtn = null;
    if (kind === 'text') {
      menuBtn = document.createElement('button');
      menuBtn.type = 'button';
      menuBtn.textContent = '…';
      menuBtn.title = 'Text annotation options';
      menuBtn.style.cssText = `position:absolute;bottom:${OFF}px;left:${OFF}px;width:${HS}px;height:${HS}px;padding:0;border:1px solid color-mix(in srgb, var(--accent, var(--red)) 65%, transparent);background:#fff;color:var(--accent, var(--red));border-radius:50%;cursor:pointer;font-size:15px;line-height:0.8;display:${HIDE};font-weight:bold;touch-action:none;`;
    }

    // Set handle visibility together; clicking/tapping the annotation itself
    // brings hidden controls back.
    const _setHandlesVisible = (show) => {
      const dismissed = wrap.dataset.controlsDismissed === '1';
      const v = (show && !dismissed) ? '' : 'none';
      del.style.display = v;
      grip.style.display = v;
      resize.style.display = v;
      if (menuBtn) menuBtn.style.display = v;
    };
    if (!_isTouch) {
      wrap.addEventListener('mouseenter', () => _setHandlesVisible(true));
      // Handles intentionally sit outside the annotation rectangle. Hiding on
      // wrap mouseleave makes them disappear while moving toward those controls;
      // pane-level proximity below owns hiding once the cursor is genuinely away.
      for (const h of [del, grip, resize, menuBtn].filter(Boolean)) {
        h.addEventListener('mouseenter', () => _setHandlesVisible(true));
      }
    }
    wrap.addEventListener('pointerdown', (ev) => {
      if (ev.target === del || ev.target === grip || ev.target === resize || ev.target === menuBtn) return;
      wrap.dataset.controlsDismissed = '0';
      _setHandlesVisible(true);
    });

    const ref = { id: ann.id, page: ann.page, x: ann.x, y: ann.y, w: ann.w, h: ann.h, el: input, wrap, kind, _setHandlesVisible };

    if (kind === 'check') {
      // Stamp checkmark — value is fixed, nothing to listen for.
      ref.value = '✓';
    } else if (kind === 'signature') {
      const _renderSig = async (sigId) => {
        input.innerHTML = '';
        if (!sigId) {
          input.dataset.signatureId = '';
          input.style.background = 'color-mix(in srgb, var(--accent, var(--red)) 10%, transparent)';
          input.style.border = '1px dashed color-mix(in srgb, var(--accent, var(--red)) 65%, transparent)';
          const span = document.createElement('span');
          span.textContent = 'Sign here';
          input.appendChild(span);
          return;
        }
        input.dataset.signatureId = sigId;
        try {
          if (!_sigCache.has(sigId)) {
            const r = await fetch(`${API_BASE}/api/signatures`);
            const data = await r.json();
            for (const s of data.signatures || []) _sigCache.set(s.id, s.data_url);
          }
          const dataUrl = _sigCache.get(sigId);
          if (!dataUrl) throw new Error('not found');
          const img = document.createElement('img');
          img.src = dataUrl;
          img.style.cssText = 'max-width:100%;max-height:100%;object-fit:contain;pointer-events:none;';
          input.appendChild(img);
          input.style.background = 'transparent';
          input.style.border = '1px solid color-mix(in srgb, var(--accent, var(--red)) 45%, transparent)';
        } catch {
          _renderSig('');
        }
      };
      input.addEventListener('click', async (ev) => {
        ev.stopPropagation();
        const sig = await signatureModule.pick();
        if (sig) {
          _pushPdfUndoSnapshot();
          _sigCache.set(sig.id, sig.dataUrl);
          await _renderSig(sig.id);
          ref.value = `signature:${sig.id}`;
          _schedulePdfPaneSave();
        }
      });
      // Render any pre-existing signature value
      _renderSig(input.dataset.signatureId);
    } else {
      // Grow the wrap to fit typed content. Width grows for the longest line,
      // height grows for total content height. Never shrinks — user-driven
      // resizes (the corner handle) are preserved.
      let _mirror = null;
      const _autoGrow = () => {
        const pageRect = pageWrap.getBoundingClientRect();
        if (!pageRect.height || !pageRect.width) return;

        // --- Width: measure the longest line via a hidden mirror div with
        // the same typography as the textarea ---
        if (!_mirror) {
          _mirror = document.createElement('div');
          _mirror.style.cssText = 'position:absolute;visibility:hidden;white-space:pre;font-family:inherit;padding:1px 4px;left:-9999px;top:-9999px;';
          document.body.appendChild(_mirror);
        }
        const cs = window.getComputedStyle(input);
        _mirror.style.fontSize = cs.fontSize;
        _mirror.style.fontWeight = cs.fontWeight;
        _mirror.style.fontFamily = cs.fontFamily;
        _mirror.style.letterSpacing = cs.letterSpacing;
        let widestPx = 0;
        const lines = (input.value || input.placeholder || '').split('\n');
        for (const line of lines) {
          _mirror.textContent = line || ' ';
          if (_mirror.offsetWidth > widestPx) widestPx = _mirror.offsetWidth;
        }
        const neededWPct = ((widestPx + 12) / pageRect.width) * 100;
        if (neededWPct > ref.w) {
          ref.w = Math.min(100 - ref.x, neededWPct);
          wrap.style.width = ref.w + '%';
        }

        // --- Height: same trick as before, briefly let textarea fit content ---
        const prev = input.style.height;
        input.style.height = 'auto';
        const neededHpx = input.scrollHeight + 4;
        input.style.height = prev || '100%';
        const neededHpct = (neededHpx / pageRect.height) * 100;
        if (neededHpct > ref.h) {
          ref.h = Math.min(100 - ref.y, neededHpct);
          wrap.style.height = ref.h + '%';
        }
      };
      input.addEventListener('input', () => {
        if (wrap.dataset.textUndoCaptured !== '1') {
          _pushPdfUndoSnapshot();
          wrap.dataset.textUndoCaptured = '1';
        }
        ref.value = input.value;
        _autoGrow();
        _schedulePdfPaneSave();
      });
      input.addEventListener('change', () => {
        ref.value = input.value;
        _autoGrow();
        _schedulePdfPaneSave();
      });
      input.addEventListener('focus', () => {
        _pushPdfUndoSnapshot();
        wrap.dataset.textUndoCaptured = '1';
      });
      input.addEventListener('keydown', (ev) => {
        if (ev.key === 'Escape') input.blur();
      });
      // Initial fit in case the saved value is taller than the saved height
      // (e.g. line-height was bumped up after the box was placed).
      requestAnimationFrame(_autoGrow);
      // Expose so the line-spacing slider can re-fit each annotation when
      // the doc-wide spacing is changed.
      ref._autoGrow = _autoGrow;
    }

    del.addEventListener('click', (ev) => {
      ev.stopPropagation();
      _pushPdfUndoSnapshot();
      _removeAnnotation(ref);
    });
    // Drag to reposition. Coordinates are stored as percentages of the page
    // wrap so they survive resizing.
    grip.addEventListener('pointerdown', (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      _pushPdfUndoSnapshot();
      try { grip.setPointerCapture(ev.pointerId); } catch (_) {}
      // Hide the × and resize handles while moving so they don't obscure the
      // box — easier to see exactly where it lands. Restored on release.
      del.style.display = 'none';
      resize.style.display = 'none';
      if (menuBtn) menuBtn.style.display = 'none';
      const start = { mx: ev.clientX, my: ev.clientY, x: ref.x, y: ref.y };
      const rect = pageWrap.getBoundingClientRect();
      const onMove = (e) => {
        const dxPct = ((e.clientX - start.mx) / rect.width) * 100;
        const dyPct = ((e.clientY - start.my) / rect.height) * 100;
        ref.x = Math.max(0, Math.min(100 - ref.w, start.x + dxPct));
        ref.y = Math.max(0, Math.min(100 - ref.h, start.y + dyPct));
        wrap.style.left = ref.x + '%';
        wrap.style.top = ref.y + '%';
      };
      const onUp = () => {
        document.removeEventListener('pointermove', onMove);
        document.removeEventListener('pointerup', onUp);
        _setHandlesVisible(true);
        _schedulePdfPaneSave();
      };
      document.addEventListener('pointermove', onMove);
      document.addEventListener('pointerup', onUp);
    });

    // Drag bottom-right corner to resize. Width/height stored as percentages.
    resize.addEventListener('pointerdown', (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      _pushPdfUndoSnapshot();
      try { resize.setPointerCapture(ev.pointerId); } catch (_) {}
      // Hide the × and move handles while resizing — clean view of the box edge.
      del.style.display = 'none';
      grip.style.display = 'none';
      if (menuBtn) menuBtn.style.display = 'none';
      const start = { mx: ev.clientX, my: ev.clientY, w: ref.w, h: ref.h };
      const rect = pageWrap.getBoundingClientRect();
      const onMove = (e) => {
        const dwPct = ((e.clientX - start.mx) / rect.width) * 100;
        const dhPct = ((e.clientY - start.my) / rect.height) * 100;
        ref.w = Math.max(1, Math.min(100 - ref.x, start.w + dwPct));
        ref.h = Math.max(0.8, Math.min(100 - ref.y, start.h + dhPct));
        wrap.style.width = ref.w + '%';
        wrap.style.height = ref.h + '%';
      };
      const onUp = () => {
        document.removeEventListener('pointermove', onMove);
        document.removeEventListener('pointerup', onUp);
        _setHandlesVisible(true);
        _schedulePdfPaneSave();
      };
      document.addEventListener('pointermove', onMove);
      document.addEventListener('pointerup', onUp);
    });

    // Text options menu — opened from the floating … button so the spacing
    // controls are not always visible while typing.
    if (kind === 'text') {
      const popover = document.createElement('div');
      popover.className = 'pdf-annotation-text-menu';
      popover.style.cssText = `position:absolute;bottom:${OFF + HS + 4}px;left:${OFF}px;display:none;background:#fff;border:1px solid var(--accent, var(--red));border-radius:4px;padding:6px 8px;box-shadow:0 2px 8px rgba(0,0,0,0.2);z-index:10;flex-direction:column;align-items:stretch;gap:6px;font-size:10px;color:#222;white-space:nowrap;`;
      popover.innerHTML = `
        <div style="display:flex;align-items:center;gap:6px;">
          <span>Line spacing</span>
          <input type="range" min="1" max="3" step="0.05" value="${ann.lineHeight || 1.3}" style="width:90px;accent-color:var(--accent, var(--red));" />
          <input type="number" class="lh-val" min="0.5" max="5" step="0.01" value="${(ann.lineHeight || 1.3).toFixed(2)}" style="width:54px;font-size:10px;padding:1px 7px 1px 3px;border:1px solid var(--accent, var(--red));border-radius:3px;text-align:right;accent-color:var(--accent, var(--red));" />
        </div>
        <button type="button" class="pdf-ann-today" style="height:22px;padding:0 7px;border:1px solid color-mix(in srgb, var(--accent, var(--red)) 55%, transparent);background:color-mix(in srgb, var(--accent, var(--red)) 10%, transparent);color:var(--accent, var(--red));border-radius:4px;cursor:pointer;font-size:10px;font-family:inherit;text-align:left;">Today</button>
      `;
      const slider = popover.querySelector('input[type="range"]');
      const valInput = popover.querySelector('.lh-val');
      const todayBtn = popover.querySelector('.pdf-ann-today');
      const _applyLh = (v, fromSlider) => {
        if (!Number.isFinite(v)) return;
        if (popover.dataset.lhUndoCaptured !== '1') {
          _pushPdfUndoSnapshot();
          popover.dataset.lhUndoCaptured = '1';
        }
        v = Math.max(0.5, Math.min(5, v));
        // Apply to every text annotation in the doc so spacing stays
        // consistent — exports were "all over the place" because each box
        // could have its own lh; treat it as a doc-level setting.
        const allRefs = _pdfPaneAnnotationsByDoc.get(activeDocId) || [];
        for (const r of allRefs) {
          if (r.kind !== 'text') continue;
          r.lineHeight = v;
          if (r.el && r.el.style) r.el.style.lineHeight = String(v);
          // Spacing change can push content past the box height — fire each
          // ref's auto-grow so the wrap expands to fit the new line height.
          if (typeof r._autoGrow === 'function') r._autoGrow();
        }
        ref.lineHeight = v;
        input.style.lineHeight = String(v);
        if (fromSlider) valInput.value = v.toFixed(2);
        else slider.value = String(Math.max(parseFloat(slider.min), Math.min(parseFloat(slider.max), v)));
        _pdfLastLineHeight.set(activeDocId, v);
        _schedulePdfPaneSave();
      };
      slider.addEventListener('input', () => _applyLh(parseFloat(slider.value), true));
      valInput.addEventListener('input', () => _applyLh(parseFloat(valInput.value), false));
      // Reject invalid typed values on blur — snap back to the live ref value.
      valInput.addEventListener('blur', () => {
        const v = parseFloat(valInput.value);
        if (!Number.isFinite(v)) valInput.value = (ref.lineHeight || 1.3).toFixed(2);
        popover.dataset.lhUndoCaptured = '0';
      });
      todayBtn.addEventListener('click', () => {
        _pushPdfUndoSnapshot();
        const d = new Date();
        const dd = String(d.getDate()).padStart(2, '0');
        const mm = String(d.getMonth() + 1).padStart(2, '0');
        const yyyy = d.getFullYear();
        const text = `${dd}/${mm}/${yyyy}`;
        const start = input.selectionStart ?? input.value.length;
        const end = input.selectionEnd ?? start;
        input.value = input.value.slice(0, start) + text + input.value.slice(end);
        const next = start + text.length;
        try { input.setSelectionRange(next, next); } catch (_) {}
        ref.value = input.value;
        if (typeof ref._autoGrow === 'function') ref._autoGrow();
        _schedulePdfPaneSave();
        input.focus({ preventScroll: true });
      });
      // Stop popover clicks from bubbling to pageWrap (would create new ann)
      popover.addEventListener('mousedown', (e) => e.stopPropagation());
      popover.addEventListener('click', (e) => e.stopPropagation());
      menuBtn?.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        popover.style.display = popover.style.display === 'flex' ? 'none' : 'flex';
      });
      wrap.appendChild(popover);
      ref.lineHeight = ann.lineHeight || 1.3;
    }

    wrap.appendChild(input);
    wrap.appendChild(del);
    wrap.appendChild(grip);
    wrap.appendChild(resize);
    if (menuBtn) wrap.appendChild(menuBtn);
    pageWrap.appendChild(wrap);
    return { wrap, ref };
  }

  function _removeAnnotation(ref) {
    if (!ref || !ref.wrap) return;
    const docId = activeDocId;
    const refs = _pdfPaneAnnotationsByDoc.get(docId) || [];
    const idx = refs.indexOf(ref);
    if (idx >= 0) refs.splice(idx, 1);
    ref.wrap.remove();
    _schedulePdfPaneSave();
  }

  // Prompt user for an instruction and ask the backend's VL pipeline to
  // propose annotations for every blank/labeled spot on the PDF. Resulting
  // annotations are appended into the doc's markdown and the PDF pane is
  // re-rendered so the user can review / edit / drag / delete each one.
  async function _aiFillAnnotations() {
    const docId = activeDocId;
    if (!docId) return;
    const doc = docs.get(docId);
    if (!doc) return;

    const instruction = window.prompt(
      'What should the AI fill in?\n(e.g. "My name is Jane Doe, address 123 Main St, dob 1990-01-15")'
    );
    if (!instruction || !instruction.trim()) return;

    _setPdfSaveStatus('saving');
    const btn = document.getElementById('doc-pdf-ai-fill-btn');
    if (btn) { btn.disabled = true; btn.textContent = 'Thinking…'; }
    try {
      const res = await fetch(`${API_BASE}/api/document/${docId}/ai-fill-annotations`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ instruction: instruction.trim() }),
      });
      if (!res.ok) {
        const t = await res.text().catch(() => res.statusText);
        throw new Error(t || res.statusText);
      }
      const data = await res.json();
      const proposed = (data && data.annotations) || [];
      if (!proposed.length) {
        _setPdfSaveStatus('idle');
        if (uiModule && uiModule.showToast) uiModule.showToast('AI found nothing to fill');
        return;
      }
      // Merge into markdown via the same _writeAnnotations path: parse current,
      // append proposed (each gets a fresh id), persist, then re-render.
      const existing = _parseAnnotations(doc.content || '');
      const combined = existing.slice();
      for (const a of proposed) {
        combined.push({
          id: _newAnnotationId(),
          page: parseInt(a.page, 10) || 1,
          x: Math.max(0, Math.min(100, parseFloat(a.x) || 0)),
          y: Math.max(0, Math.min(100, parseFloat(a.y) || 0)),
          w: Math.max(0.5, Math.min(100, parseFloat(a.w) || 22)),
          h: Math.max(0.3, Math.min(100, parseFloat(a.h) || 3.5)),
          value: String(a.value || ''),
        });
      }
      const newMd = _writeAnnotations(doc.content || '', combined);
      doc.content = newMd;
      const ta = document.getElementById('doc-editor-textarea');
      if (ta) ta.value = newMd;
      const r2 = await fetch(`${API_BASE}/api/document/${docId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ content: newMd }),
      });
      if (!r2.ok) {
        const t = await r2.text().catch(() => r2.statusText);
        throw new Error(t || r2.statusText);
      }
      _setPdfSaveStatus('saved');
      if (uiModule && uiModule.showToast) uiModule.showToast(`AI added ${proposed.length} annotations`);
      _renderPdfPane();
    } catch (e) {
      console.error('AI fill failed:', e);
      _setPdfSaveStatus('error', `AI fill failed: ${e.message || e}`);
    } finally {
      if (btn) { btn.disabled = false; btn.textContent = 'AI fill'; }
    }
  }

  function _schedulePdfPaneSave() {
    _setPdfSaveStatus('dirty');
    if (_pdfPaneSaveTimer) clearTimeout(_pdfPaneSaveTimer);
    _pdfPaneSaveTimer = setTimeout(() => _savePdfPaneToMarkdown(), 600);
  }

  function _setPdfSaveStatus(status, msg) {
    const pill = document.getElementById('doc-pdf-save-pill');
    if (!pill) return;
    const palette = {
      idle:   { txt: '',           bg: 'transparent',           fg: 'transparent' },
      dirty:  { txt: 'Editing…',   bg: 'var(--panel)',          fg: 'var(--fg)' },
      saving: { txt: 'Saving…',    bg: 'var(--panel)',          fg: 'var(--fg)' },
      saved:  { txt: 'Saved',      bg: 'rgba(34,197,94,0.85)',  fg: '#fff' },
      error:  { txt: msg || 'Save failed', bg: 'var(--red)',    fg: 'var(--bg)' },
    };
    const p = palette[status] || palette.idle;
    pill.textContent = p.txt;
    pill.style.background = p.bg;
    pill.style.color = p.fg;
    pill.style.display = p.txt ? '' : 'none';
    if (status === 'saved') {
      setTimeout(() => {
        if (pill.textContent === 'Saved') _setPdfSaveStatus('idle');
      }, 1200);
    }
  }

  async function _savePdfPaneToMarkdown(opts = {}) {
    _pdfPaneSaveTimer = null;
    const docId = activeDocId;
    const fields = _pdfPaneFieldsByDoc.get(docId) || [];
    const annotations = _pdfPaneAnnotationsByDoc.get(docId) || [];
    if (!docId || (!fields.length && !annotations.length)) return false;
    const doc = docs.get(docId);
    if (!doc) return false;

    let md = doc.content || '';
    let changed = 0;
    for (const ref of fields) {
      // Server-side render percent-encodes everything outside [A-Za-z0-9_.-].
      // Match that exactly so spaces / newlines / parens / commas / `?` in
      // raw AcroForm names don't break the regex.
      const encName = _encodeFieldName(ref.name);
      const re = new RegExp(
        `^(\\s*-\\s+)(.*?)(\\s*<!--\\s*field=${encName.replace(/[.*+?^${}()|[\\]\\\\]/g, '\\$&')}\\s+type=\\w+\\s*-->\\s*)$`,
        'm'
      );
      const m = md.match(re);
      if (!m) continue;
      const body = m[2];
      let newBody = body;
      if (ref.type === 'checkbox') {
        const mark = ref.el.checked ? '[x]' : '[ ]';
        newBody = body.replace(/^\s*\[[ xX]\]/, mark);
      } else if (ref.type === 'choice') {
        const v = ref.el.value || '_(not selected)_';
        newBody = body.replace(/(\][\s]*:[ ]*).*$/, `$1${v}`);
      } else if (ref.type === 'signature') {
        const sid = ref.el.dataset.signatureId || '';
        const v = sid ? `signature:${sid}` : '_(unsigned)_';
        newBody = body.replace(/(:\*\*[ ]*).*$/, `$1${v}`);
      } else {
        const v = ref.el.value === '' ? '_(empty)_' : ref.el.value;
        newBody = body.replace(/(:\*\*[ ]*).*$/, `$1${v}`);
      }
      if (newBody !== body) {
        md = md.replace(re, `${m[1]}${newBody}${m[3]}`);
        changed++;
      }
    }
    // Rewrite the freeform-annotations section from the live ref set so
    // creates / edits / moves / deletes all persist in one shot.
    md = _writeAnnotations(md, annotations.map(a => {
      let value = '';
      if (a.kind === 'check') {
        value = '✓';
      } else if (a.kind === 'signature') {
        const sid = a.el && a.el.dataset && a.el.dataset.signatureId;
        value = sid ? `signature:${sid}` : '';
      } else {
        value = (a.el && typeof a.el.value === 'string') ? a.el.value : '';
      }
      return {
        id: a.id, page: a.page, x: a.x, y: a.y, w: a.w, h: a.h,
        kind: a.kind || 'text',
        lineHeight: a.lineHeight || 1.3,
        value,
      };
    }));
    if (md === doc.content) {
      _setPdfSaveStatus('idle');
      return true;
    }
    doc.content = md;
    const ta = document.getElementById('doc-editor-textarea');
    if (ta) ta.value = md;
    _setPdfSaveStatus('saving');
    try {
      const res = await fetch(`${API_BASE}/api/document/${docId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ content: md }),
        keepalive: !!opts.keepalive,
      });
      if (!res.ok) {
        const t = await res.text().catch(() => res.statusText);
        _setPdfSaveStatus('error', `Save failed: ${res.status}`);
        console.warn('PDF-pane save HTTP error:', res.status, t);
        return false;
      }
      _setPdfSaveStatus('saved');
      return true;
    } catch (e) {
      _setPdfSaveStatus('error', e.message || 'Save failed');
      console.warn('PDF-pane save failed:', e);
      return false;
    }
  }

  // Flush any pending debounced save before navigating away
  window.addEventListener('beforeunload', (event) => {
    if (_pendingEdits()) {
      event.preventDefault();
      event.returnValue = '';
    }
    if (_pdfPaneSaveTimer) {
      clearTimeout(_pdfPaneSaveTimer);
      _savePdfPaneToMarkdown({ keepalive: true });
    }
  });

  async function _refreshPdfPreviewIframe() {
    // Re-render the pane from the backend's current parsed values.
    // Flush any debounced user edit first so we don't clobber it.
    const pane = document.getElementById('doc-pdf-view');
    if (!pane || !activeDocId) return;
    if (pane.style.display === 'none') return;
    if (_pdfPaneSaveTimer) {
      clearTimeout(_pdfPaneSaveTimer);
      await _savePdfPaneToMarkdown();
    }
    _renderPdfPane();
  }

  async function _setPdfViewActive(active) {
    const pane = document.getElementById('doc-pdf-view');
    const wrap = document.getElementById('doc-editor-wrap');
    const btn = document.getElementById('doc-pdf-view-btn');
    if (!pane || !wrap) return;
    if (active) {
      _pdfViewState.set(activeDocId, true);
      wrap.style.display = 'none';
      pane.style.display = '';
      _renderPdfPane();
      btn?.classList.add('active');
    } else {
      // Flush any pending debounced edit before tearing down the field refs.
      if (_pdfPaneSaveTimer) {
        clearTimeout(_pdfPaneSaveTimer);
        await _savePdfPaneToMarkdown();
      }
      _pdfViewState.set(activeDocId, false);
      pane.style.display = 'none';
      // Preserve the save pill across renders
      const savedPill = document.getElementById('doc-pdf-save-pill');
      pane.innerHTML = '';
      if (savedPill) pane.appendChild(savedPill);
      _pdfPaneFieldsByDoc.delete(activeDocId);
      _pdfPaneAnnotationsByDoc.delete(activeDocId);
      wrap.style.display = '';
      btn?.classList.remove('active');
    }
  }

  // Hide the top header bar when nothing in it is visible. With Undo + the type
  // picker moved to the footer, a plain doc on mobile would otherwise show an
  // empty bar (the "second footer"). Reflow-free (reads inline display only) so
  // it's safe to call from _syncHeaderActions on every stream patch. On desktop
  // the bar always shows (it still hosts Fullscreen + the version badge); on
  // mobile it shows only when a contextual control is active.
  function _syncHeaderBarVisibility() {
    const hdr = document.getElementById('doc-editor-actions');
    if (!hdr) return;
    // Email docs hide the whole header (they use their own send footer) — never
    // resurrect it here.
    if (docs.get(activeDocId)?.language === 'email') { hdr.style.display = 'none'; return; }
    const vis = (id) => {
      const e = document.getElementById(id);
      if (!e || !e.parentElement) return false;
      // Only count items still LIVING in the header itself — the runtime
      // rearrangement (in `openPanel`) moves several buttons into the footer, and
      // we don't want a button parked elsewhere to keep this top row alive.
      if (!hdr.contains(e)) return false;
      return e.style.display !== 'none';
    };
    // Hide the whole header when nothing visible lives here anymore. Without
    // this every desktop view rendered an empty doc-editor-header above the
    // real action footer — a duplicate row.
    const visible = vis('doc-stream-indicator')
      || vis('doc-version-badge')
      || vis('doc-export-pdf-btn')
      || vis('doc-pdf-view-btn');
    hdr.style.display = visible ? '' : 'none';
  }

  function _syncHeaderActions() {
    const actionBtn = document.getElementById('doc-header-preview-btn');
    const exportBtn = document.getElementById('doc-export-pdf-btn');
    const pdfViewBtn = document.getElementById('doc-pdf-view-btn');
    const pdfPane = document.getElementById('doc-pdf-view');
    const langSelect = document.getElementById('doc-language-select');
    const live = document.getElementById('doc-editor-textarea')?.value
      || docs.get(activeDocId)?.content
      || '';
    const isForm = _isFormBackedDoc(live);
    // Footer main button: for a doc opened from an email attachment, morph the
    // Save button into "Attach" (send the filled file back to the sender via
    // the signed-reply flow). Otherwise it forces a new saved version.
    const _copyBtn = document.getElementById('doc-footer-copy-btn');
    if (_copyBtn) {
      const _ad = docs.get(activeDocId);
      const _replyable = !!(_ad && _ad.sourceEmailUid && _ad.sourceEmailFolder);
      if (_replyable && _copyBtn.dataset.mode !== 'reply') {
        _copyBtn.dataset.mode = 'reply';
        _copyBtn.title = 'Reply to the sender with this filled file attached';
        _copyBtn.innerHTML = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21.44 11.05l-9.19 9.19a6 6 0 0 1-8.49-8.49l9.19-9.19a4 4 0 0 1 5.66 5.66l-9.2 9.19a2 2 0 0 1-2.83-2.83l8.49-8.48"/></svg>Attach';
      } else if (!_replyable && _copyBtn.dataset.mode !== 'save') {
        _copyBtn.dataset.mode = 'save';
        _copyBtn.title = 'Save new version';
        _copyBtn.innerHTML = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/><polyline points="17 21 17 13 7 13 7 21"/><polyline points="7 3 7 8 15 8"/></svg>Save';
      }
    }
    // Standalone Export PDF / PDF-toggle icon buttons are retired — for a
    // form-backed doc the language selector itself toggles between
    // "pdf" (rendered view) and "markdown" (source view).
    if (exportBtn) exportBtn.style.display = 'none';
    if (pdfViewBtn) pdfViewBtn.style.display = 'none';
    if (true) {
      const explicit = _pdfViewState.get(activeDocId);
      const active = isForm && explicit !== false;
      // Sync the language select's displayed value to the current view.
      if (isForm && langSelect) {
        const want = active ? 'pdf' : 'markdown';
        if (langSelect.value !== want) langSelect.value = want;
      }
      if (pdfPane) {
        if (active) {
          if (pdfPane.style.display === 'none') {
            const wrap = document.getElementById('doc-editor-wrap');
            if (wrap) wrap.style.display = 'none';
            pdfPane.style.display = '';
            _renderPdfPane();
          }
        } else if (pdfPane.style.display !== 'none') {
          pdfPane.style.display = 'none';
          pdfPane.innerHTML = '';
          const wrap = document.getElementById('doc-editor-wrap');
          if (wrap) wrap.style.display = '';
        }
      }
    }
    if (!actionBtn) return;

    const lang = (document.getElementById('doc-language-select')?.value || '').toLowerCase();
    _syncMdVisual(lang);   // `B2479`
    const canPreview = ['markdown', 'csv'].includes(lang) || _isRenderLang(lang);
    const canRun = ['javascript', 'js', 'python', 'py', 'bash', 'sh', 'shell', 'zsh'].includes(lang);

    const _eyeIco = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>';
    const _penIco = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17 3a2.83 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z"/></svg>';
    const _playIco = playIcon({ size: 14 });
    const _codeIco = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>';

    // Check active states
    const _mdPreview = document.getElementById('doc-md-preview');
    const _csvPreview = document.getElementById('doc-csv-preview');
    const _htmlPreview = document.getElementById('doc-html-preview');
    const _outputPanel = document.getElementById('doc-run-output');
    const _mdActive = _mdPreview && _mdPreview.style.display !== 'none';
    const _csvActive = _csvPreview && _csvPreview.style.display !== 'none';
    const _htmlActive = _htmlPreview && _htmlPreview.style.display !== 'none';
    const _outputActive = _outputPanel && _outputPanel.style.display !== 'none';

    let show = false;
    actionBtn.classList.remove('active');

    // The markdown Edit/Preview toggle is a two-icon switch; other modes use
    // the single dynamic preview button.
    const mdToggle = document.getElementById('doc-md-view-toggle');
    if (mdToggle) mdToggle.style.display = (lang === 'markdown') ? 'inline-flex' : 'none';
    const renderToggle = document.getElementById('doc-render-view-toggle');
    if (renderToggle) {
      renderToggle.style.display = _hasViewToggle(lang) ? 'inline-flex' : 'none';
      // Swap the "run" side's icon to match what the language actually does:
      //   CSV → 4-quadrant grid (table view)
      //   HTML / SVG / XML → eye (rendered preview)
      //   Python / JS / TS / bash → play triangle (run code)
      const runBtn = renderToggle.querySelector('[data-renderview="run"]');
      if (runBtn) {
        let icon, title;
        if (lang === 'csv') {
          icon = '<svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor" stroke="none"><rect x="3" y="3" width="7" height="7"/><rect x="14" y="3" width="7" height="7"/><rect x="3" y="14" width="7" height="7"/><rect x="14" y="14" width="7" height="7"/></svg>';
          title = 'Table view';
        } else if (_isRenderLang(lang)) {
          icon = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>';
          title = 'Preview';
        } else {
          icon = playIcon({ size: 13 });
          title = 'Run';
        }
        if (runBtn.dataset.lastIcon !== lang) {
          runBtn.innerHTML = icon;
          runBtn.title = title;
          runBtn.dataset.lastIcon = lang;
        }
      }
      // Swap the "code" side's icon too — CSV's "code" really means "edit
      // the underlying spreadsheet text", so a pencil reads better than the
      // </> brackets used for actual code.
      const codeBtn = renderToggle.querySelector('[data-renderview="code"]');
      if (codeBtn) {
        const codeIco = (lang === 'csv')
          ? '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17 3a2.83 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z"/></svg>'
          : '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg>';
        const codeTitle = (lang === 'csv') ? 'Edit' : 'Edit code';
        if (codeBtn.dataset.lastIcon !== lang) {
          codeBtn.innerHTML = codeIco;
          codeBtn.title = codeTitle;
          codeBtn.dataset.lastIcon = lang;
        }
      }
      // Reflect which side is currently active so the toggle shows the same
      // visual feedback markdown's Edit/Preview switch does (background tint
      // + the "punch" pop animation from .md-view-toggle .md-view-opt.active).
      // For CSV the run side = table view; for HTML/SVG/XML = iframe preview;
      // for runnable langs = output panel open.
      let _viewActive = false;
      if (lang === 'csv') _viewActive = _csvActive;
      else if (_isRenderLang(lang)) _viewActive = _htmlActive;
      else _viewActive = _outputActive;
      const _codeBtn2 = renderToggle.querySelector('[data-renderview="code"]');
      const _runBtn2 = renderToggle.querySelector('[data-renderview="run"]');
      _codeBtn2?.classList.toggle('active', !_viewActive);
      _runBtn2?.classList.toggle('active', _viewActive);
    }

    if (lang === 'markdown') {
      show = false;
      if (mdToggle) {
        const _visual = _mdVisualWanted(lang);
        mdToggle.querySelector('[data-mdview="visual"]')?.classList.toggle('active', !_mdActive && _visual);
        mdToggle.querySelector('[data-mdview="edit"]')?.classList.toggle('active', !_mdActive && !_visual);
        mdToggle.querySelector('[data-mdview="preview"]')?.classList.toggle('active', _mdActive);
        mdToggle.classList.toggle('is-preview-active', !!_mdActive);
      }
    } else if (lang === 'csv') {
      show = true;
      actionBtn.innerHTML = _csvActive ? _penIco : '<span style="font-size:12px;font-weight:600;">⊞</span>';
      actionBtn.title = _csvActive ? 'Edit' : 'Table View';
      if (_csvActive) actionBtn.classList.add('active');
    } else if (_isRenderLang(lang)) {
      // SVG/HTML/XML use the segmented Code </> | Run ▶ light-switch toggle
      // (like markdown's edit/preview switch) instead of the single button.
      show = false;
      if (renderToggle) {
        renderToggle.querySelector('[data-renderview="code"]')?.classList.toggle('active', !_htmlActive);
        renderToggle.querySelector('[data-renderview="run"]')?.classList.toggle('active', _htmlActive);
      }
    } else if (canRun) {
      show = true;
      actionBtn.innerHTML = _outputActive ? _codeIco : _playIco;
      actionBtn.title = _outputActive ? 'Hide output' : 'Run';
      if (_outputActive) actionBtn.classList.add('active');
    }

    // The unified segmented Code/Run-or-View toggle (`#doc-render-view-toggle`)
    // covers CSV / Python / JS / bash / HTML / SVG / XML. When it's shown,
    // suppress the single morph button to avoid two redundant controls.
    if (_hasViewToggle(lang)) show = false;
    actionBtn.style.display = show ? '' : 'none';
    document.querySelectorAll('.md-toolbar-edit-only').forEach(el => {
      el.style.display = (lang === 'markdown' && _mdActive) ? 'none' : '';
    });
    const fsBtn = document.getElementById('doc-fontsize-btn');
    if (fsBtn) {
      const doc = activeDocId && docs.get(activeDocId);
      const isPdfDoc = !!(doc && _isFormBackedDoc(doc.content || ''));
      fsBtn.style.display = (isPdfDoc || (lang === 'markdown' && _mdActive)) ? 'none' : '';
    }
    const mdToolbar = document.getElementById('doc-md-toolbar');
    if (mdToolbar) {
      mdToolbar.classList.toggle('md-preview-active', lang === 'markdown' && !!_mdActive);
      mdToolbar.classList.toggle('md-write-active', lang === 'markdown' && !_mdActive);
    }
    _syncMdRibbon(lang === 'markdown' && !_mdActive && !isForm);   // `B2481`
    if (_mdPreview) _mdPreview.classList.toggle('md-preview-active', lang === 'markdown' && !!_mdActive);
    if (mdToolbar && mdToolbar._syncOverflow) requestAnimationFrame(mdToolbar._syncOverflow);

    // Now that the contextual buttons' visibility is settled, collapse the bar
    // if it ended up empty (the common plain-doc-on-mobile case).
    _syncHeaderBarVisibility();
  }

  // ── Email document type helpers ──

  function _unfoldEmailHeaderLines(header) {
    const lines = [];
    for (const rawLine of String(header || '').replace(/\r\n/g, '\n').split('\n')) {
      if (/^[ \t]/.test(rawLine) && lines.length) {
        lines[lines.length - 1] += ' ' + rawLine.trim();
      } else {
        lines.push(rawLine);
      }
    }
    return lines;
  }

  function _parseEmailHeader(content) {
    const empty = { to: '', cc: '', bcc: '', subject: '', inReplyTo: '', references: '', sourceUid: '', sourceFolder: '', forwardAttachments: false, attachments: [], body: content || '' };
    if (!content) return empty;
    const parts = content.split(/\n---\n/);
    if (parts.length < 2) return empty;
    const header = parts[0];
    const body = parts.slice(1).join('\n---\n');
    const fields = { to: '', cc: '', bcc: '', subject: '', inReplyTo: '', references: '', sourceUid: '', sourceFolder: '', forwardAttachments: false, attachments: [], body: body };
    for (const line of _unfoldEmailHeaderLines(header)) {
      const m = line.match(/^(To|Cc|Bcc|Subject|In-Reply-To|References|X-Source-UID|X-Source-Folder|X-Forward-Attachments|X-Attachments):\s*(.*)$/i);
      if (m) {
        let key = m[1].toLowerCase();
        if (key === 'in-reply-to') key = 'inReplyTo';
        else if (key === 'x-source-uid') key = 'sourceUid';
        else if (key === 'x-source-folder') key = 'sourceFolder';
        else if (key === 'x-forward-attachments') {
          fields.forwardAttachments = /^(1|true|yes)$/i.test((m[2] || '').trim());
          continue;
        }
        else if (key === 'x-attachments') {
          fields.attachments = m[2].trim().split('|').map(a => {
            const [index, filename, size] = a.split(':');
            return { index: parseInt(index), filename, size: parseInt(size) };
          });
          continue;
        }
        fields[key] = m[2].trim();
      }
    }
    return fields;
  }

  function _buildEmailContent(to, subject, inReplyTo, references, body, sourceUid, sourceFolder, cc, bcc) {
    let header = `To: ${to}`;
    if (cc) header += `\nCc: ${cc}`;
    if (bcc) header += `\nBcc: ${bcc}`;
    header += `\nSubject: ${subject}`;
    if (inReplyTo) header += `\nIn-Reply-To: ${inReplyTo}`;
    if (references) header += `\nReferences: ${references}`;
    if (sourceUid) header += `\nX-Source-UID: ${sourceUid}`;
    if (sourceFolder) header += `\nX-Source-Folder: ${sourceFolder}`;
    return header + '\n---\n' + body;
  }

  function _looksLikeWrappedEmailContent(text) {
    const t = String(text || '').replace(/\r\n/g, '\n').trim();
    return /\n---\n/.test(t) && /^(To|Cc|Bcc|Subject|In-Reply-To|References|X-Source-UID|X-Source-Folder):\s*/im.test(t);
  }

  function _decodeBase64EmailWrapper(block) {
    const compact = String(block || '').replace(/\s+/g, '');
    if (compact.length < 24 || compact.length % 4 !== 0 || !/^[A-Za-z0-9+/]+={0,2}$/.test(compact)) return null;
    try {
      const bin = atob(compact);
      let decoded = '';
      if (typeof TextDecoder !== 'undefined') {
        const bytes = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i += 1) bytes[i] = bin.charCodeAt(i);
        decoded = new TextDecoder('utf-8', { fatal: false }).decode(bytes);
      } else {
        decoded = decodeURIComponent(escape(bin));
      }
      decoded = decoded.replace(/\r\n/g, '\n');
      return _looksLikeWrappedEmailContent(decoded) ? decoded : null;
    } catch (_) {
      return null;
    }
  }

  function _sanitizeOutgoingEmailBody(raw) {
    let text = String(raw || '').replace(/\r\n/g, '\n');
    const trimmed = text.trim();
    const decodedWhole = _decodeBase64EmailWrapper(trimmed);
    if (decodedWhole) text = _parseEmailHeader(decodedWhole).body || '';
    else if (_looksLikeWrappedEmailContent(trimmed)) text = _parseEmailHeader(trimmed).body || '';

    const parts = text.split(/(\n{2,})/);
    let changed = false;
    const clean = parts.map(part => {
      if (/^\n+$/.test(part)) return part;
      const decoded = _decodeBase64EmailWrapper(part);
      if (!decoded) return part;
      changed = true;
      return _parseEmailHeader(decoded).body || '';
    }).join('');

    if (!changed && /<[^>]+>/.test(text) && typeof document !== 'undefined') {
      // `B1903`. Parsed in a document with no browsing context, which fetches
      // nothing: a live `<div>` loaded each `<img>` the quote named.
      const probe = document.implementation.createHTMLDocument('').createElement('div');
      probe.innerHTML = text;
      const plain = (probe.textContent || '').trim();
      const plainClean = plain ? _sanitizeOutgoingEmailBody(plain) : plain;
      if (plainClean !== plain) return plainClean;
    }

    return (changed ? clean : text)
      .replace(/\n{3,}/g, '\n\n')
      .trim();
  }

  function _emailLocalDraftKey(sourceUid, sourceFolder, inReplyTo) {
    const uid = String(sourceUid || '').trim();
    if (!uid) return '';
    const folder = String(sourceFolder || 'INBOX').trim() || 'INBOX';
    const msg = String(inReplyTo || '').trim();
    return _EMAIL_LOCAL_DRAFT_PREFIX + encodeURIComponent(`${folder}|${uid}|${msg}`);
  }

  function _loadEmailLocalDraft(fields) {
    const key = _emailLocalDraftKey(fields?.sourceUid, fields?.sourceFolder, fields?.inReplyTo);
    if (!key) return null;
    try {
      const raw = localStorage.getItem(key);
      if (!raw) return null;
      const draft = JSON.parse(raw);
      if (!draft || typeof draft !== 'object') return null;
      const updatedAt = Number(draft.updatedAt || 0);
      if (updatedAt && Date.now() - updatedAt > 45 * 24 * 60 * 60 * 1000) {
        localStorage.removeItem(key);
        return null;
      }
      return draft;
    } catch (_) {
      return null;
    }
  }

  function _emailFieldsWithLocalDraft(fields) {
    const draft = _loadEmailLocalDraft(fields);
    if (!draft) return fields;
    const keepRealField = (draftValue, fieldValue) => {
      const d = draftValue == null ? '' : String(draftValue);
      return d.trim() ? d : (fieldValue || '');
    };
    return {
      ...fields,
      to: keepRealField(draft.to, fields.to),
      cc: keepRealField(draft.cc, fields.cc),
      bcc: keepRealField(draft.bcc, fields.bcc),
      subject: keepRealField(draft.subject, fields.subject),
      inReplyTo: keepRealField(draft.inReplyTo, fields.inReplyTo),
      references: keepRealField(draft.references, fields.references),
      sourceUid: keepRealField(draft.sourceUid, fields.sourceUid),
      sourceFolder: keepRealField(draft.sourceFolder, fields.sourceFolder),
      body: _sanitizeOutgoingEmailBody(draft.body ?? fields.body),
    };
  }

  function _persistEmailLocalDraftNow() {
    const doc = activeDocId && docs.get(activeDocId);
    if (!doc || doc.language !== 'email') return;
    const sourceUid = document.getElementById('doc-email-source-uid')?.value || '';
    const sourceFolder = document.getElementById('doc-email-source-folder')?.value || 'INBOX';
    const inReplyTo = document.getElementById('doc-email-in-reply-to')?.value || '';
    const key = _emailLocalDraftKey(sourceUid, sourceFolder, inReplyTo);
    if (!key) return;
    const rich = document.getElementById('doc-email-richbody');
    const textarea = document.getElementById('doc-editor-textarea');
    const body = (rich && rich.style.display !== 'none') ? rich.innerHTML : (textarea?.value || '');
    const payload = {
      to: document.getElementById('doc-email-to')?.value || '',
      cc: document.getElementById('doc-email-cc')?.value || '',
      bcc: document.getElementById('doc-email-bcc')?.value || '',
      subject: document.getElementById('doc-email-subject')?.value || '',
      inReplyTo,
      references: document.getElementById('doc-email-references')?.value || '',
      sourceUid,
      sourceFolder,
      body,
      updatedAt: Date.now(),
    };
    try { localStorage.setItem(key, JSON.stringify(payload)); } catch (_) {}
  }

  function _persistEmailLocalDraftSoon() {
    clearTimeout(_emailLocalDraftDebounce);
    _emailLocalDraftDebounce = setTimeout(_persistEmailLocalDraftNow, 800);
  }

  function _clearEmailLocalDraft(sourceUid, sourceFolder, inReplyTo) {
    const key = _emailLocalDraftKey(sourceUid, sourceFolder, inReplyTo);
    if (!key) return;
    try { localStorage.removeItem(key); } catch (_) {}
  }

  function _clearCurrentEmailLocalDraft() {
    _clearEmailLocalDraft(
      document.getElementById('doc-email-source-uid')?.value || '',
      document.getElementById('doc-email-source-folder')?.value || 'INBOX',
      document.getElementById('doc-email-in-reply-to')?.value || '',
    );
  }

  // ── WYSIWYG email body helpers ──
  function _emailPlainTextToHtml(text) {
    const d = document.createElement('div');
    d.textContent = text == null ? '' : String(text);
    return d.innerHTML.replace(/\n/g, '<br>');
  }

  function _emailHtmlToPlainText(html) {
    if (typeof document === 'undefined') return String(html || '');
    // `B1903`. The sender's markup, parsed where nothing is fetched or run; an
    // element of that document keeps the `<div>` parsing context, so the text
    // is what the live `<div>` gave.
    const d = document.implementation.createHTMLDocument('').createElement('div');
    d.innerHTML = String(html || '');
    return d.textContent || '';
  }

  function _emailQuoteMarkerMatch(text) {
    const raw = String(text || '');
    return raw.match(/(?:<p[^>]*>\s*)?-{5,}\s*Previous message\s*-{5,}(?:\s*<\/p>)?/i)
      || raw.match(/-{5,}\s*Previous message\s*-{5,}/i);
  }

  function _emailBodyFragmentToHtml(text) {
    const t = (text || '').trim();
    if (!t) return '';
    // If it already contains a formatting/structural HTML tag, it's a saved
    // WYSIWYG body — sanitize it before rendering. (Checking a leading '<' isn't enough: a
    // rich body often starts with plain text, e.g. "Hi <b>there</b>".)
    if (/<\/?(b|i|u|s|strong|em|del|strike|a|p|div|br|ul|ol|li|h[1-3]|blockquote|span|code|pre)\b[^>]*>/i.test(t)) {
      return markdownModule.sanitizeAllowedHtml
        ? markdownModule.sanitizeAllowedHtml(t)
        : _emailPlainTextToHtml(t);
    }
    // Email body: keep author-typed `:shortcode:` text literal. Issue #345
    // (shortcode → emoji) is scoped to chat; do not rewrite colons in mail.
    try { return markdownModule.mdToHtml(text, { shortcodes: false }); }
    catch (_) { return _emailPlainTextToHtml(text); }
  }

  function _emailBodyToHtml(text) {
    const raw = String(text || '');
    const marker = _emailQuoteMarkerMatch(raw);
    if (!marker) {
      const t = raw.trim();
      if (/<\/?(b|i|u|s|strong|em|del|strike|a|p|div|br|ul|ol|li|h[1-3]|blockquote|span|code|pre)\b[^>]*>/i.test(t)) {
        return markdownModule.sanitizeAllowedHtml
          ? markdownModule.sanitizeAllowedHtml(t)
          : _emailPlainTextToHtml(t);
      }
      return _emailBodyFragmentToHtml(raw);
    }
    const replyPart = raw.slice(0, marker.index);
    const quotedPart = raw.slice(marker.index);
    const quotedText = _emailHtmlToPlainText(quotedPart)
      .replace(/\u00a0/g, ' ')
      .replace(/[ \t]+\n/g, '\n')
      .replace(/\n{3,}/g, '\n\n')
      .trim();
    const replyHtml = _emailBodyFragmentToHtml(replyPart);
    if (!quotedText) return replyHtml;
    const firstQuoted = quotedText
      .split(/\n\s*-{5,}\s*Previous message\s*-{5,}\s*\n/i)[0]
      .trim();
    const truncatedQuote = firstQuoted.length > 1800
      ? `${firstQuoted.slice(0, 1800).replace(/\s+\S*$/, '').trim()}\n\n[Quoted thread truncated]`
      : firstQuoted;
    return `${replyHtml}<div class="email-quoted-history" contenteditable="false">${_emailPlainTextToHtml(truncatedQuote)}</div>`;
  }
  // Mirror the rich body's plain text into the hidden textarea so the existing
  // send / draft / change-detection plumbing (which reads the textarea) stays
  // valid. The rich body's HTML is read separately on send (body_html).
  function _syncEmailRichbody(rich) {
    const ta = document.getElementById('doc-editor-textarea');
    if (!ta) return;
    ta.value = rich.innerText;
    const doc = activeDocId && docs.get(activeDocId);
    if (doc && doc.language === 'email') {
      const fields = _parseEmailHeader(doc.content || '');
      doc.content = _buildEmailContent(
        document.getElementById('doc-email-to')?.value || fields.to || '',
        document.getElementById('doc-email-subject')?.value || fields.subject || '',
        document.getElementById('doc-email-in-reply-to')?.value || fields.inReplyTo || '',
        document.getElementById('doc-email-references')?.value || fields.references || '',
        rich.innerHTML,
        document.getElementById('doc-email-source-uid')?.value || fields.sourceUid || '',
        document.getElementById('doc-email-source-folder')?.value || fields.sourceFolder || '',
        document.getElementById('doc-email-cc')?.value || fields.cc || '',
        document.getElementById('doc-email-bcc')?.value || fields.bcc || '',
      );
    }
  }
  function _scheduleEmailRichbodySave() {
    _persistEmailLocalDraftSoon();
    clearTimeout(_emailRichbodySaveDebounce);
    _emailRichbodySaveDebounce = setTimeout(() => { saveDocument({ silent: true }); }, 2500);
  }
  function _wireEmailRichbody(rich) {
    if (rich._wired) { _syncEmailRichbody(rich); return; }
    rich._wired = true;
    rich.addEventListener('input', () => {
      _syncEmailRichbody(rich);
      _scheduleEmailRichbodySave();
    });
    // Highlight toolbar buttons (B / I / S, headings, lists) when the caret
    // sits inside formatted text. queryCommandState reflects the live
    // selection — we just translate that into .is-active classes the CSS
    // already understands.
    let syncActiveFrame = 0;
    const syncActiveNow = () => {
      syncActiveFrame = 0;
      if (!rich.isConnected || rich.style.display === 'none') return;
      // Only sync when focus is inside the rich body — otherwise selection
      // outside it (e.g. clicking the toolbar itself) gives misleading state.
      if (!rich.contains(document.activeElement) && document.activeElement !== rich) return;
      const tb = document.getElementById('doc-md-toolbar');
      if (!tb) return;
      const set = (sel, on) => { const b = tb.querySelector(sel); if (b) b.classList.toggle('is-active', !!on); };
      try {
        set('[data-md="bold"]',   document.queryCommandState('bold'));
        set('[data-md="italic"]', document.queryCommandState('italic'));
        set('[data-md="strike"]', document.queryCommandState('strikeThrough'));
      } catch (_) {}
      // Block-level: heading / list dropdown toggles read their active state
      // from the current block tag.
      const cur = _currentBlockTag(rich);
      const hBtn = tb.querySelector('[data-dd="heading"]');
      if (hBtn) hBtn.classList.toggle('is-active', cur === 'h1' || cur === 'h2' || cur === 'h3');
      try {
        const inList = document.queryCommandState('insertOrderedList') || document.queryCommandState('insertUnorderedList');
        const lBtn = tb.querySelector('[data-dd="list"]');
        if (lBtn) lBtn.classList.toggle('is-active', !!inList);
      } catch (_) {}
    };
    const syncActive = () => {
      if (syncActiveFrame) return;
      syncActiveFrame = requestAnimationFrame(syncActiveNow);
    };
    rich.addEventListener('keyup',    syncActive);
    rich.addEventListener('mouseup',  syncActive);
    rich.addEventListener('focus',    syncActive);
    // selectionchange fires on the document; filter to selections inside rich.
    document.addEventListener('selectionchange', () => {
      const sel = window.getSelection();
      if (sel && sel.rangeCount && rich.contains(sel.anchorNode)) syncActive();
    });
    rich._syncActive = syncActive;
  }
  function _emailRichbodyActive() {
    const r = document.getElementById('doc-email-richbody');
    return r && r.style.display !== 'none' ? r : null;
  }

  function _captureEmailBodyFocusState() {
    const rich = _emailRichbodyActive();
    const ta = document.getElementById('doc-editor-textarea');
    const active = document.activeElement;
    if (rich && (active === rich || rich.contains(active))) {
      const sel = window.getSelection();
      const range = sel && sel.rangeCount ? sel.getRangeAt(0) : null;
      return {
        type: 'rich',
        range: range && rich.contains(range.commonAncestorContainer) ? range.cloneRange() : null,
      };
    }
    if (ta && active === ta) {
      return {
        type: 'textarea',
        start: ta.selectionStart,
        end: ta.selectionEnd,
      };
    }
    return null;
  }

  function _restoreEmailBodyFocusState(state) {
    if (!state) return;
    requestAnimationFrame(() => {
      if (state.type === 'rich') {
        const rich = _emailRichbodyActive();
        if (!rich) return;
        rich.focus({ preventScroll: true });
        if (state.range) {
          const sel = window.getSelection();
          if (sel) {
            sel.removeAllRanges();
            sel.addRange(state.range);
          }
        }
      } else if (state.type === 'textarea') {
        const ta = document.getElementById('doc-editor-textarea');
        if (!ta) return;
        ta.focus({ preventScroll: true });
        if (Number.isFinite(state.start) && Number.isFinite(state.end)) {
          try { ta.setSelectionRange(state.start, state.end); } catch (_) {}
        }
      }
    });
  }

  function _renderStreamingEmailBody(body, { immediate = false } = {}) {
    const rich = document.getElementById('doc-email-richbody');
    const textarea = document.getElementById('doc-editor-textarea');
    if (!rich) return;

    _emailStreamTargetBody = body || '';
    if (!_emailStreamRenderedBody && textarea && textarea.value) {
      _emailStreamRenderedBody = textarea.value;
    }

    const applyBody = (value) => {
      if (textarea) {
        textarea.value = value;
        textarea.scrollTop = textarea.scrollHeight;
      }
      rich.innerHTML = _emailBodyToHtml(value);
      rich.scrollTop = rich.scrollHeight;
    };

    if (immediate) {
      if (_emailStreamAnimFrame) cancelAnimationFrame(_emailStreamAnimFrame);
      _emailStreamAnimFrame = null;
      _emailStreamRenderedBody = _emailStreamTargetBody;
      applyBody(_emailStreamRenderedBody);
      return;
    }

    if (_emailStreamTargetBody.length < _emailStreamRenderedBody.length ||
        !_emailStreamTargetBody.startsWith(_emailStreamRenderedBody)) {
      _emailStreamRenderedBody = '';
    }

    if (_emailStreamAnimFrame) return;
    const tick = () => {
      const remaining = _emailStreamTargetBody.length - _emailStreamRenderedBody.length;
      if (remaining <= 0) {
        _emailStreamAnimFrame = null;
        return;
      }
      const step = Math.max(1, Math.min(8, Math.ceil(remaining / 18)));
      _emailStreamRenderedBody = _emailStreamTargetBody.slice(0, _emailStreamRenderedBody.length + step);
      applyBody(_emailStreamRenderedBody);
      _emailStreamAnimFrame = requestAnimationFrame(tick);
    };
    _emailStreamAnimFrame = requestAnimationFrame(tick);
  }

  function _emailQuoteStartIndex(lines) {
    for (let i = 0; i < lines.length; i++) {
      const line = String(lines[i] || '').trim();
      if (
        /^[-_=–—\s]{3,}(previous|original|forwarded)\s+(message|email|mail)[-_=–—\s]{3,}$/i.test(line)
        || /^On .+ wrote:\s*$/i.test(line)
        || /^-{2,}\s*Original Message\s*-{2,}$/i.test(line)
      ) {
        return i;
      }
      // Some pasted/converted threads lose the separator and start directly
      // with mail headers. Treat that as quoted history only when the nearby
      // lines look like a real header block.
      if (/^From:\s+\S/i.test(line)) {
        const nearby = lines.slice(i + 1, i + 8).map(l => String(l || '').trim());
        if (nearby.some(l => /^To:\s+/i.test(l)) || nearby.some(l => /^Subject:\s+/i.test(l))) {
          return i;
        }
      }
    }
    return -1;
  }

  function _emailQuoteStartOffset(text) {
    const original = String(text || '');
    if (!original) return -1;
    const boundary = String.raw`(?:^|\n|<br\s*\/?>|<\/(?:p|div|blockquote|li|tr|h[1-6])>)`;
    const patterns = [
      new RegExp(`${boundary}\\s*(?:[-_=–—\\s]|&nbsp;){3,}(?:previous|original|forwarded)\\s+(?:message|email|mail)(?:[-_=–—\\s]|&nbsp;){3,}`, 'i'),
      new RegExp(`${boundary}\\s*On\\s+.{1,700}?\\s+wrote:\\s*`, 'i'),
      new RegExp(`${boundary}\\s*-{2,}\\s*Original Message\\s*-{2,}`, 'i'),
    ];
    let best = -1;
    for (const re of patterns) {
      const m = re.exec(original);
      if (!m) continue;
      let idx = m.index;
      const prefix = m[0].match(/^(?:\n|<br\s*\/?>|<\/(?:p|div|blockquote|li|tr|h[1-6])>)/i);
      if (prefix) idx += prefix[0].length;
      if (best < 0 || idx < best) best = idx;
    }
    const fromRe = new RegExp(`${boundary}\\s*From:\\s*\\S`, 'i');
    const fromMatch = fromRe.exec(original);
    if (fromMatch) {
      let idx = fromMatch.index;
      const prefix = fromMatch[0].match(/^(?:\n|<br\s*\/?>|<\/(?:p|div|blockquote|li|tr|h[1-6])>)/i);
      if (prefix) idx += prefix[0].length;
      const nearby = original.slice(idx, idx + 1200);
      if (/(?:^|\n|<br\s*\/?>|<\/(?:p|div|blockquote|li|tr|h[1-6])>)\s*(?:To|Subject):\s*/i.test(nearby)) {
        if (best < 0 || idx < best) best = idx;
      }
    }
    return best;
  }

  function _splitEmailReplyQuote(text) {
    const original = String(text || '');
    if (!original) return { body: '', quote: '', stripped: false };
    const literal = '---------- Previous message ----------';
    const literalIdx = original.indexOf(literal);
    if (literalIdx >= 0) {
      return {
        body: original.slice(0, literalIdx).trim(),
        quote: original.slice(literalIdx).trim(),
        stripped: true,
      };
    }
    const htmlQuoteOffset = _emailQuoteStartOffset(original);
    if (htmlQuoteOffset >= 0) {
      const body = original.slice(0, htmlQuoteOffset).trim();
      const quote = original.slice(htmlQuoteOffset).trim();
      return { body, quote, stripped: true };
    }
    const lines = original.split('\n');
    const quoteIdx = _emailQuoteStartIndex(lines);
    if (quoteIdx < 0) return { body: original.trim(), quote: '', stripped: false };
    const body = lines.slice(0, quoteIdx).join('\n').trim();
    const quote = lines.slice(quoteIdx).join('\n').trim();
    return { body, quote, stripped: true };
  }

  function _stripEmailReplyQuoteText(text) {
    const split = _splitEmailReplyQuote(text);
    return { body: split.body, stripped: split.stripped };
  }

  function _emailReplyOwnText(text) {
    return _stripEmailReplyQuoteText(text).body;
  }

  function _setEmailBodyText(textarea, value) {
    if (!textarea) return;
    textarea.value = value || '';
    syncHighlighting();
    const rich = _emailRichbodyActive();
    if (rich) rich.innerHTML = _emailBodyToHtml(textarea.value);
    _persistEmailLocalDraftSoon();
  }

  async function _streamEmailBodyText(textarea, value) {
    if (!textarea) return;
    const finalText = String(value || '');
    const maxFrames = 90;
    const chunk = Math.max(8, Math.ceil(finalText.length / maxFrames));
    textarea.value = '';
    const rich = _emailRichbodyActive();
    if (rich) rich.innerHTML = '';
    for (let i = 0; i < finalText.length; i += chunk) {
      const next = finalText.slice(0, i + chunk);
      textarea.value = next;
      if (rich) rich.innerHTML = _emailBodyToHtml(next);
      _persistEmailLocalDraftSoon();
      await new Promise(resolve => requestAnimationFrame(resolve));
    }
    _setEmailBodyText(textarea, finalText);
  }

  function _focusEmailBodyEnd() {
    const target = _emailRichbodyActive() || document.getElementById('doc-editor-textarea');
    if (!target) return;
    target.focus();
    if (target.isContentEditable) {
      const range = document.createRange();
      const quote = target.querySelector('.email-quoted-history');
      if (quote) {
        let slot = quote.previousElementSibling;
        if (!slot || slot.classList.contains('email-quoted-history')) {
          slot = document.createElement('div');
          slot.className = 'email-reply-edit-slot';
          slot.innerHTML = '<br>';
          target.insertBefore(slot, quote);
        }
        range.selectNodeContents(slot);
        range.collapse(false);
      } else {
        range.selectNodeContents(target);
        range.collapse(false);
      }
      const sel = window.getSelection();
      if (sel) {
        sel.removeAllRanges();
        sel.addRange(range);
      }
    } else if (typeof target.setSelectionRange === 'function') {
      const len = target.value.length;
      target.setSelectionRange(len, len);
    }
  }

  function _syncEmailHeaderSummary() {
    const to = document.getElementById('doc-email-to')?.value?.trim() || 'No recipient';
    const subject = document.getElementById('doc-email-subject')?.value?.trim() || 'No subject';
    const cc = document.getElementById('doc-email-cc')?.value?.trim() || '';
    const bcc = document.getElementById('doc-email-bcc')?.value?.trim() || '';
    const summary = document.getElementById('doc-email-collapse-summary');
    if (!summary) return;
    const extras = [];
    if (cc) extras.push('Cc');
    if (bcc) extras.push('Bcc');
    summary.textContent = `${to} · ${subject}${extras.length ? ` · ${extras.join('/')}` : ''}`;
    summary.title = summary.textContent;
  }

  function _setEmailHeaderInputValue(id, value, { preserveFocused = true, preserveNonEmpty = false } = {}) {
    const el = document.getElementById(id);
    if (!el) return;
    const next = value || '';
    if (preserveFocused && document.activeElement === el) return;
    if (preserveNonEmpty && !next && el.value) return;
    if (el.value !== next) el.value = next;
  }

  function _setEmailHeaderCollapsed(collapsed, { manual = true } = {}) {
    const header = document.getElementById('doc-email-header');
    const btn = document.getElementById('doc-email-collapse-btn');
    if (!header) return;
    if (window.innerWidth > 768) collapsed = false;
    header.classList.toggle('doc-email-header-collapsed', !!collapsed);
    if (btn) {
      btn.setAttribute('aria-expanded', String(!collapsed));
      btn.title = collapsed ? 'Show email fields' : 'Hide email fields';
    }
    const doc = activeDocId && docs.get(activeDocId);
    if (doc && manual) doc._emailHeaderCollapsed = !!collapsed;
    if (manual && !collapsed) _emailHeaderManualExpandUntil = Date.now() + 1400;
    _syncEmailHeaderSummary();
  }

  function _shouldAutoCollapseEmailHeader() {
    return window.innerWidth <= 768;
  }

  function _maybeAutoCollapseEmailHeader() {
    const doc = activeDocId && docs.get(activeDocId);
    if (!doc || doc.language !== 'email') return;
    if (Date.now() < _emailHeaderManualExpandUntil) return;
    if (document.activeElement?.closest?.('#doc-email-fields')) return;
    if (_shouldAutoCollapseEmailHeader()) _setEmailHeaderCollapsed(true, { manual: false });
  }

  function _showEmailFields(doc, { applyLocalDraft = true, forceHeaderFields = false } = {}) {
    const emailHeader = document.getElementById('doc-email-header');
    const emailActions = document.getElementById('doc-email-actions');
    // Show MD toolbar for email too (B, I, etc.)
    const mdToolbar = document.getElementById('doc-md-toolbar');
    if (mdToolbar) {
      mdToolbar.style.display = '';
      if (mdToolbar._syncOverflow) requestAnimationFrame(mdToolbar._syncOverflow);
    }
    // Hide toolbar items that have no clean WYSIWYG equivalent in email (Code).
    document.querySelectorAll('.md-toolbar-email-hide').forEach(el => { el.style.display = 'none'; });
    // Show email-only toolbar items (AI reply button).
    document.querySelectorAll('.md-toolbar-email-only').forEach(el => { el.style.display = 'inline-flex'; });
    if (emailHeader) emailHeader.style.display = '';
    if (emailActions) emailActions.style.display = '';
    // Emails have their own complete footer (Close / More / Send), so hide the
    // generic documents action bar AND the generic bottom footer. The TYPE
    // picker is the exception — relocate it into the email footer so the
    // type-switching affordance is in the same footer slot across all docs.
    const docActions = document.getElementById('doc-editor-actions');
    if (docActions) docActions.style.display = 'none';
    const docFooter = document.getElementById('doc-actions-footer');
    if (docFooter) docFooter.style.display = 'none';
    if (emailActions) {
      const _lang = document.getElementById('doc-language-select');
      const _sendSplit = emailActions.querySelector('.email-send-split');
      if (_lang && _sendSplit) emailActions.insertBefore(_lang, _sendSplit);
    }
    // Colored system-emoji font for email compose
    document.getElementById('doc-editor-textarea')?.classList.add('email-mode');
    document.getElementById('doc-editor-code')?.classList.add('email-mode');
    document.getElementById('doc-editor-highlight')?.classList.add('email-mode');
    let fields = _parseEmailHeader(doc.content || '');
    if (applyLocalDraft) fields = _emailFieldsWithLocalDraft(fields);
    const preserveEmailHeader = !!(fields.sourceUid || fields.inReplyTo || fields.references);
    const subjectInput = document.getElementById('doc-email-subject');
    const textarea = document.getElementById('doc-editor-textarea');
    _setEmailHeaderInputValue('doc-email-to', fields.to, { preserveFocused: !forceHeaderFields, preserveNonEmpty: preserveEmailHeader && !forceHeaderFields });
    _setEmailHeaderInputValue('doc-email-subject', fields.subject, { preserveFocused: !forceHeaderFields, preserveNonEmpty: preserveEmailHeader && !forceHeaderFields });
    _setEmailHeaderCollapsed(!!(doc && doc._emailHeaderCollapsed), { manual: false });
    if (subjectInput && !subjectInput._emailTabBodyBound) {
      subjectInput._emailTabBodyBound = true;
      subjectInput.addEventListener('keydown', (e) => {
        if (e.key === 'Tab' && !e.shiftKey) {
          e.preventDefault();
          _focusEmailBodyEnd();
        }
      });
    }
    _setEmailHeaderInputValue('doc-email-in-reply-to', fields.inReplyTo, { preserveFocused: !forceHeaderFields, preserveNonEmpty: preserveEmailHeader && !forceHeaderFields });
    _setEmailHeaderInputValue('doc-email-references', fields.references, { preserveFocused: !forceHeaderFields, preserveNonEmpty: preserveEmailHeader && !forceHeaderFields });
    _setEmailHeaderInputValue('doc-email-source-uid', fields.sourceUid || '', { preserveFocused: !forceHeaderFields, preserveNonEmpty: preserveEmailHeader && !forceHeaderFields });
    _setEmailHeaderInputValue('doc-email-source-folder', fields.sourceFolder || '', { preserveFocused: !forceHeaderFields, preserveNonEmpty: preserveEmailHeader && !forceHeaderFields });
    _syncEmailAiButton();   // `B1212`: *Reply* or *Draft*, from the In-Reply-To just set
    // Show/hide unread button only if we have a source UID (came from inbox)
    const unreadBtn = document.getElementById('doc-email-unread-btn');
    if (unreadBtn) unreadBtn.style.display = fields.sourceUid ? '' : 'none';
    // Render attachment chips
    const attDiv = document.getElementById('doc-email-attachments');
    if (attDiv) {
      attDiv.innerHTML = '';
      if (fields.attachments && fields.attachments.length > 0 && fields.sourceUid) {
        attDiv.style.display = '';
        for (const att of fields.attachments) {
          // B02, second gate. `isPdf` used to decide whether the attachment
          // could reach `attachment-as-doc` AT ALL: the PDF chip called it, and
          // every other chip went straight to the download route. So this file
          // held a second, narrower copy of emailLibrary.js's `_OPENABLE_RE` —
          // one suffix instead of six — and dropping only the regex would have
          // left the backend's decode fallback still unreachable from here.
          //
          // `isPdf` now chooses the chip's PRIMARY action only: a PDF opens on
          // click as it always has, everything else downloads on click as it
          // always has (Law 1 — the Save dialog the comment below defends is
          // untouched), and every non-PDF additionally carries the same "Open"
          // affordance the email reader uses. One `_openAsDoc` below serves
          // both, so the as-doc call and its download fallback exist once.
          const isPdf = (att.filename || '').toLowerCase().endsWith('.pdf');
          const sizeKb = _attachmentSizeText(att.size);   // `P23-08` (DOCS-M-13)
          const openHtml = '<span class="email-attachment-open" title="Open in document editor"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="8" y1="13" x2="16" y2="13"/><line x1="8" y1="17" x2="16" y2="17"/><line x1="8" y1="9" x2="10" y2="9"/></svg><span class="email-attachment-open-label">Open</span></span>';
          const chipHtml = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 17.93 8.8l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48"/></svg><span>${_escHtml(att.filename)}</span><span class="att-size">${sizeKb}</span>`;
          const folderQs = encodeURIComponent(fields.sourceFolder || 'INBOX');
          const dlUrl = `${API_BASE}/api/email/attachment/${encodeURIComponent(fields.sourceUid)}/${att.index}?folder=${folderQs}`;
          // The one as-doc call site in this file. When the backend declines
          // (binary bytes → `Unsupported attachment type`) the click lands on
          // the download route instead of dead-ending in a toast — this is the
          // idiom emailLibrary.js was missing and now shares.
          const _openAsDoc = async () => {
            try {
              const res = await fetch(`${API_BASE}/api/email/attachment-as-doc/${encodeURIComponent(fields.sourceUid)}/${att.index}?folder=${folderQs}`, { method: 'POST' });
              const data = await res.json();
              if (data.doc_id) {
                await loadDocument(data.doc_id);
                return;
              }
              if (uiModule) uiModule.showError(`Couldn't open ${att.filename} in the editor: ${data.error || 'unsupported'} — downloading it instead.`);
              window.open(dlUrl, '_blank');
            } catch (e) {
              console.error('Open attachment as doc failed:', e);
              if (uiModule) uiModule.showError(`Couldn't open ${att.filename}`);
            }
          };
          // Helper: swap chip content for a whirlpool spinner while busy.
          const _withSpinner = async (chip, fn) => {
            if (chip.dataset.loading === '1') return;
            chip.dataset.loading = '1';
            const orig = chip.innerHTML;
            chip.innerHTML = '';
            const sp = spinnerModule.createWhirlpool(14);
            sp.style.marginRight = '6px';
            chip.appendChild(sp);
            const lbl = document.createElement('span');
            lbl.textContent = att.filename;
            chip.appendChild(lbl);
            try { await fn(); }
            finally { chip.dataset.loading = ''; chip.innerHTML = orig; }
          };
          if (isPdf) {
            // PDF: open in the in-app PDF viewer as a new doc tab
            const chip = document.createElement('button');
            chip.type = 'button';
            chip.className = 'email-attachment-chip email-attachment-chip-pdf';
            // Full filename on hover — chip ellipsis-truncates long names.
            chip.title = att.filename;
            chip.innerHTML = chipHtml;
            chip.addEventListener('click', () => _withSpinner(chip, _openAsDoc));
            attDiv.appendChild(chip);
          } else {
            // Non-PDF: download via fetch+blob+anchor — browser-native download
            // with target=_blank was unreliable in some browsers (the click did
            // nothing). The blob path forces a real Save dialog every time.
            const chip = document.createElement('button');
            chip.type = 'button';
            chip.className = 'email-attachment-chip';
            // Full filename on hover for the chip ellipsis-truncated label.
            chip.title = `Download ${att.filename}`;
            chip.innerHTML = chipHtml + openHtml;
            const _download = async () => {
              try {
                const res = await fetch(dlUrl);
                if (!res.ok) throw new Error(`HTTP ${res.status}`);
                const blob = await res.blob();
                const url = URL.createObjectURL(blob);
                const a = document.createElement('a');
                a.href = url; a.download = att.filename;
                document.body.appendChild(a);
                a.click();
                a.remove();
                setTimeout(() => URL.revokeObjectURL(url), 1000);
              } catch (e) {
                console.error('Download attachment failed:', e);
                if (uiModule) uiModule.showError('Download failed: ' + e.message);
              }
            };
            chip.addEventListener('click', (ev) => {
              // Delegated, not bound to the span: `_withSpinner` restores the
              // chip by re-assigning innerHTML, which would drop a listener
              // attached to the span itself. Same shape emailLibrary.js uses.
              const onOpen = ev && ev.target && ev.target.closest && ev.target.closest('.email-attachment-open');
              if (onOpen) {
                ev.stopPropagation();
                ev.preventDefault();
                return _withSpinner(chip, _openAsDoc);
              }
              return _withSpinner(chip, _download);
            });
            attDiv.appendChild(chip);
          }
        }
      } else {
        attDiv.style.display = 'none';
      }
    }
    if (textarea) {
      textarea.value = fields.body;
      // Store original body for change detection on close
      if (doc) doc._originalBody = fields.body;
      syncHighlighting();
    }
    // WYSIWYG: swap the source editor for the rich body and render the markdown.
    // The textarea above stays as the plain-text mirror (kept in sync below) so
    // send / draft / change-detection still read it.
    const _rich = document.getElementById('doc-email-richbody');
    const _srcWrap = document.getElementById('doc-editor-wrap');
    if (_rich && _srcWrap) {
      _srcWrap.style.display = 'none';
      _rich.style.display = '';
      if (_emailStreamAnimFrame) cancelAnimationFrame(_emailStreamAnimFrame);
      _emailStreamAnimFrame = null;
      _emailStreamRenderedBody = fields.body || '';
      _emailStreamTargetBody = fields.body || '';
      _rich.innerHTML = _emailBodyToHtml(fields.body);
      _wireEmailRichbody(_rich);
      setTimeout(() => {
        try {
          const _isTouch = ('ontouchstart' in window) || (navigator.maxTouchPoints || 0) > 0;
          if (!_isTouch) _focusEmailBodyEnd();
          _rich.scrollTop = 0;
        } catch (_) {}
      }, 50);
    }
    // Render compose attachments (if any uploaded for this doc)
    _renderComposeAttachments();
    // Populate CC/BCC from parsed header, show rows if populated
    const ccRow = document.getElementById('doc-email-cc-row');
    const bccRow = document.getElementById('doc-email-bcc-row');
    const ccToggle = document.getElementById('doc-email-show-cc');
    _setEmailHeaderInputValue('doc-email-cc', fields.cc || '', { preserveFocused: !forceHeaderFields, preserveNonEmpty: preserveEmailHeader && !forceHeaderFields });
    _setEmailHeaderInputValue('doc-email-bcc', fields.bcc || '', { preserveFocused: !forceHeaderFields, preserveNonEmpty: preserveEmailHeader && !forceHeaderFields });
    const hasCcBcc = !!(
      fields.cc ||
      fields.bcc ||
      document.getElementById('doc-email-cc')?.value ||
      document.getElementById('doc-email-bcc')?.value
    );
    if (ccRow) ccRow.style.display = hasCcBcc ? '' : 'none';
    if (bccRow) bccRow.style.display = hasCcBcc ? '' : 'none';
    if (ccToggle) ccToggle.style.display = hasCcBcc ? 'none' : '';
    _syncEmailHeaderSummary();
    _stageForwardedSourceAttachments(fields).catch(err => console.error('Forward attachment staging failed:', err));
  }

  function _syncStreamingEmailFields(doc) {
    if (!doc) return;
    const fields = _parseEmailHeader(doc.content || '');
    const rich = document.getElementById('doc-email-richbody');
    const srcWrap = document.getElementById('doc-editor-wrap');
    const textarea = document.getElementById('doc-editor-textarea');
    if (!rich || rich.style.display === 'none') {
      _showEmailFields(doc);
      return;
    }

    _setEmailHeaderInputValue('doc-email-to', fields.to, { preserveNonEmpty: true });
    _setEmailHeaderInputValue('doc-email-subject', fields.subject, { preserveNonEmpty: true });
    _setEmailHeaderInputValue('doc-email-in-reply-to', fields.inReplyTo, { preserveNonEmpty: true });
    _setEmailHeaderInputValue('doc-email-references', fields.references, { preserveNonEmpty: true });
    _setEmailHeaderInputValue('doc-email-source-uid', fields.sourceUid || '', { preserveNonEmpty: true });
    _setEmailHeaderInputValue('doc-email-source-folder', fields.sourceFolder || '', { preserveNonEmpty: true });
    _setEmailHeaderInputValue('doc-email-cc', fields.cc || '', { preserveNonEmpty: true });
    _setEmailHeaderInputValue('doc-email-bcc', fields.bcc || '', { preserveNonEmpty: true });

    const unreadBtn = document.getElementById('doc-email-unread-btn');
    if (unreadBtn) unreadBtn.style.display = fields.sourceUid ? '' : 'none';
    const ccRow = document.getElementById('doc-email-cc-row');
    const bccRow = document.getElementById('doc-email-bcc-row');
    const ccToggle = document.getElementById('doc-email-show-cc');
    const hasCcBcc = !!(fields.cc || fields.bcc);
    if (ccRow) ccRow.style.display = hasCcBcc ? '' : 'none';
    if (bccRow) bccRow.style.display = hasCcBcc ? '' : 'none';
    if (ccToggle) ccToggle.style.display = hasCcBcc ? 'none' : '';

    if (srcWrap) srcWrap.style.display = 'none';
    rich.style.display = '';
    _renderStreamingEmailBody(fields.body || '');
    if (doc._originalBody == null) doc._originalBody = fields.body || '';
    _syncEmailHeaderSummary();
  }

  async function _uploadComposeFiles(files) {
    const list = Array.from(files || []);
    if (list.length === 0) return;
    const doc = docs.get(activeDocId);
    if (!doc) return;
    if (doc.language !== 'email') return;
    if (!doc._composeAtts) doc._composeAtts = [];

    for (const file of list) {
      try {
        const fd = new FormData();
        fd.append('file', file);
        const res = await fetch(`${API_BASE}/api/email/compose-upload`, {
          method: 'POST',
          body: fd,
        });
        const data = await res.json();
        if (data.success) {
          doc._composeAtts.push({
            token: data.token,
            filename: data.filename,
            size: data.size,
          });
        } else {
          if (uiModule) uiModule.showError(`Failed to upload ${file.name}: ${data.error || ''}`);
        }
      } catch (err) {
        if (uiModule) uiModule.showError(`Failed to upload ${file.name}`);
      }
    }
    _renderComposeAttachments();
  }

  async function _stageForwardedSourceAttachments(fields) {
    const doc = docs.get(activeDocId);
    if (!doc || doc.language !== 'email') return;
    if (!fields?.forwardAttachments || !fields.sourceUid || !Array.isArray(fields.attachments) || fields.attachments.length === 0) return;
    const sourceKey = `${fields.sourceFolder || 'INBOX'}:${fields.sourceUid}:${fields.attachments.map(a => a.index).join(',')}`;
    if (doc._forwardedAttachmentSourceKey === sourceKey) return;
    doc._forwardedAttachmentSourceKey = sourceKey;
    if (!doc._composeAtts) doc._composeAtts = [];
    const existingForwarded = new Set(doc._composeAtts.filter(a => a.forwardedSourceKey === sourceKey).map(a => String(a.sourceIndex)));
    let added = 0;
    for (const att of fields.attachments) {
      const sourceIndex = String(att.index);
      if (existingForwarded.has(sourceIndex)) continue;
      try {
        const folderQs = encodeURIComponent(fields.sourceFolder || 'INBOX');
        const res = await fetch(`${API_BASE}/api/email/compose-from-attachment/${encodeURIComponent(fields.sourceUid)}/${encodeURIComponent(att.index)}?folder=${folderQs}`, {
          method: 'POST',
          credentials: 'same-origin',
        });
        const data = await res.json();
        if (!data.success) throw new Error(data.error || 'failed');
        doc._composeAtts.push({
          token: data.token,
          filename: data.filename || att.filename,
          size: data.size || att.size || 0,
          forwardedSourceKey: sourceKey,
          sourceIndex,
        });
        added += 1;
      } catch (err) {
        console.error('Failed to stage forwarded attachment:', err);
        if (uiModule) uiModule.showError(`Forward attachment failed: ${att.filename || 'attachment'}`);
      }
    }
    if (added) {
      _renderComposeAttachments();
      clearTimeout(_autoSaveDebounce);
      _autoSaveDebounce = setTimeout(() => { saveDocument({ silent: true }); }, 800);
    }
  }

  async function _handleAttachUpload(e) {
    // `B1826`. A copy: the FileList is live in Chromium, and the reset below
    // empties it, so the uploader was handed nothing.
    const files = Array.from(e.target.files || []);
    e.target.value = ''; // reset for next upload
    await _uploadComposeFiles(files);
  }

  let _pantheonAttachMenu = null;

  function _closePantheonAttachMenu() {
    if (_pantheonAttachMenu) {
      _pantheonAttachMenu.remove();
      _pantheonAttachMenu = null;
    }
    document.removeEventListener('click', _attachMenuOutsideClick, true);
    document.removeEventListener('keydown', _attachMenuEscape, true);
  }

  function _attachMenuOutsideClick(e) {
    if (_pantheonAttachMenu && !_pantheonAttachMenu.contains(e.target)) _closePantheonAttachMenu();
  }

  function _attachMenuEscape(e) {
    if (e.key !== 'Escape') return;
    _closePantheonAttachMenu();
  }

  function _positionPantheonAttachMenu(anchor, menu) {
    const r = anchor?.getBoundingClientRect?.();
    if (!r) return;
    menu.style.left = `${Math.max(8, Math.min(r.left, window.innerWidth - 310))}px`;
    menu.style.top = `${r.bottom + 6}px`;
    requestAnimationFrame(() => {
      const mr = menu.getBoundingClientRect();
      if (mr.bottom > window.innerHeight - 8) {
        menu.style.top = `${Math.max(8, r.top - mr.height - 6)}px`;
      }
    });
  }

  function _pantheonAttachLabel(item, kind) {
    if (kind === 'gallery') {
      return item.caption || item.prompt || item.filename || 'Gallery image';
    }
    return item.title || 'Untitled document';
  }

  async function _stagePantheonAttachment(kind, id) {
    const doc = docs.get(activeDocId);
    if (!doc || doc.language !== 'email') return null;
    if (!doc._composeAtts) doc._composeAtts = [];
    const res = await fetch(`${API_BASE}/api/email/compose-from-pantheon`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ kind, id }),
    });
    let data = null;
    try { data = await res.json(); } catch (_) {}
    if (!res.ok || !data?.success) throw new Error(data?.error || data?.detail || `HTTP ${res.status}`);
    doc._composeAtts.push({
      token: data.token,
      filename: data.filename,
      size: data.size || 0,
    });
    return data;
  }

  async function _stagePantheonZip(items) {
    const doc = docs.get(activeDocId);
    if (!doc || doc.language !== 'email') return null;
    if (!doc._composeAtts) doc._composeAtts = [];
    const res = await fetch(`${API_BASE}/api/email/compose-from-pantheon-zip`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ items }),
    });
    let data = null;
    try { data = await res.json(); } catch (_) {}
    if (!res.ok || !data?.success) throw new Error(data?.error || data?.detail || `HTTP ${res.status}`);
    doc._composeAtts.push({
      token: data.token,
      filename: data.filename,
      size: data.size || 0,
    });
    return data;
  }

  function _afterPantheonAttachmentsAdded(count, label) {
    _renderComposeAttachments();
    clearTimeout(_autoSaveDebounce);
    _autoSaveDebounce = setTimeout(() => { saveDocument({ silent: true }); }, 800);
    if (uiModule) uiModule.showToast(count > 1 ? `Attached ${count} items` : `Attached ${label || 'item'}`);
  }

  async function _attachPantheonItem(kind, id, label, opts = {}) {
    try {
      const data = await _stagePantheonAttachment(kind, id);
      if (!data) return;
      _afterPantheonAttachmentsAdded(1, label || data.filename);
      if (!opts.keepOpen) _closePantheonAttachMenu();
    } catch (err) {
      console.error('Failed to attach Pantheon item:', err);
      if (uiModule) uiModule.showError('Failed to attach from Pantheon');
    }
  }

  function _selectedPantheonAttachRows(menu) {
    return Array.from(menu?.querySelectorAll?.('.email-pantheon-attach-row.is-selected') || []);
  }

  function _syncPantheonAttachSelection(menu) {
    const selected = _selectedPantheonAttachRows(menu);
    const bar = menu?.querySelector?.('.email-pantheon-attach-actions');
    const count = menu?.querySelector?.('.email-pantheon-attach-count');
    const attachBtn = menu?.querySelector?.('.email-pantheon-attach-selected');
    if (bar) bar.style.display = '';
    if (count) count.textContent = selected.length ? `${selected.length} selected` : 'Select items to attach';
    if (attachBtn) attachBtn.disabled = selected.length === 0;
  }

  async function _attachSelectedPantheonItems(menu) {
    const rows = _selectedPantheonAttachRows(menu);
    if (!rows.length) return;
    const btn = menu.querySelector('.email-pantheon-attach-selected');
    if (btn) {
      btn.disabled = true;
      btn.classList.add('is-loading');
    }
    let added = 0;
    try {
      const items = rows.map(row => ({ kind: row.dataset.kind, id: row.dataset.id })).filter(x => x.kind && x.id);
      let zip = false;
      if (items.length > 5) {
        const ask = window.styledConfirm || uiModule?.styledConfirm;
        zip = ask
          ? await ask(`Attach ${items.length} files as one zip?`, { confirmText: 'Zip', cancelText: 'Separate' })
          : window.confirm(`Attach ${items.length} files as one zip?`);
      }
      if (zip) {
        await _stagePantheonZip(items);
        added = 1;
      } else {
        for (const item of items) {
          await _stagePantheonAttachment(item.kind, item.id);
          added += 1;
        }
      }
      _afterPantheonAttachmentsAdded(added, zip ? 'pantheon-attachments.zip' : undefined);
      _closePantheonAttachMenu();
    } catch (err) {
      console.error('Failed to attach selected Pantheon items:', err);
      if (uiModule) uiModule.showError(added ? `Attached ${added}, then failed` : 'Failed to attach from Pantheon');
      _renderComposeAttachments();
    } finally {
      if (btn) {
        btn.classList.remove('is-loading');
        btn.disabled = false;
      }
    }
  }

  async function _loadPantheonAttachItems(menu, kind) {
    const list = menu.querySelector('.email-pantheon-attach-list');
    if (!list) return;
    menu.dataset.odyAttachKind = kind;
    list.replaceChildren(spinnerModule.createLoadingRow('Loading…', 14));
    // `B2031`: a tab's kind is its own `data-pan-attach-kind`. `P0-31` renamed
    // that attribute and left this read and the tab press on the old name,
    // which no button has, so no tab lit on opening, a press lit both, and
    // Gallery listed documents. `menu.dataset.odyAttachKind` above is the
    // menu's own note of what it shows, for the search box.
    menu.querySelectorAll('[data-pan-attach-kind]').forEach(btn => {
      btn.classList.toggle('active', btn.dataset.panAttachKind === kind);
    });
    const q = (menu.querySelector('.email-pantheon-attach-search')?.value || '').trim();
    try {
      const params = new URLSearchParams({ sort: 'recent', limit: '20' });
      if (q) params.set('search', q);
      const endpoint = kind === 'gallery'
        ? `${API_BASE}/api/gallery/library?${params}`
        : `${API_BASE}/api/documents/library?${params}`;
      const res = await fetch(endpoint, { credentials: 'same-origin' });
      const data = await res.json();
      if (!res.ok) throw new Error(data?.error || data?.detail || `HTTP ${res.status}`);
      const items = kind === 'gallery'
        ? (Array.isArray(data?.items) ? data.items : Array.isArray(data?.images) ? data.images : [])
        : (Array.isArray(data?.documents) ? data.documents : Array.isArray(data?.items) ? data.items : []);
      if (!items.length) {
        // `B730`: nothing matched the search (and the way back), or nothing
        // there at all — two states, said as two, in the shared shape.
        if (q) {
          uiModule.renderEmptyState(list, {
            kind: 'filtered', title: 'No matches', icon: null,
            action: { label: 'Clear search', onClick: () => {
              const input = menu.querySelector('.email-pantheon-attach-search');
              if (input) input.value = '';
              _loadPantheonAttachItems(menu, kind);
            } },
          });
        } else {
          uiModule.renderEmptyState(list, {
            kind: 'empty', icon: null,
            title: `No ${kind === 'gallery' ? 'images' : 'documents'} yet`,
          });
        }
        _syncPantheonAttachSelection(menu);
        return;
      }
      list.innerHTML = '';
      for (const item of items) {
        const label = _pantheonAttachLabel(item, kind);
        const row = document.createElement('button');
        row.type = 'button';
        row.className = `email-pantheon-attach-row ${kind === 'gallery' ? 'is-gallery' : ''}`;
        row.dataset.id = item.id || '';
        row.dataset.kind = kind;
        if (kind === 'gallery') {
          const src = item.url ? `${API_BASE}${item.url}` : '';
          row.innerHTML = `
            <span class="email-pantheon-attach-dot" aria-hidden="true"></span>
            <span class="email-pantheon-attach-thumb">${src ? `<img src="${_escHtml(src)}" alt="">` : ''}</span>
            <span class="email-pantheon-attach-main">
              <span class="email-pantheon-attach-title">${_escHtml(label)}</span>
              <span class="email-pantheon-attach-meta">${_escHtml(item.filename || 'image')}</span>
            </span>
          `;
        } else {
          row.innerHTML = `
            <span class="email-pantheon-attach-dot" aria-hidden="true"></span>
            <span class="email-pantheon-attach-icon">${langIcon(item.language || 'text', 14, { style: 'opacity:0.8;' })}</span>
            <span class="email-pantheon-attach-main">
              <span class="email-pantheon-attach-title">${_escHtml(label)}</span>
              <span class="email-pantheon-attach-meta">${_escHtml(item.language || 'text')}</span>
            </span>
          `;
        }
        row.addEventListener('click', (ev) => {
          ev.preventDefault();
          row.classList.toggle('is-selected');
          _syncPantheonAttachSelection(menu);
        });
        row.addEventListener('dblclick', () => _attachPantheonItem(kind, item.id, label, { keepOpen: false }));
        list.appendChild(row);
      }
      _syncPantheonAttachSelection(menu);
    } catch (err) {
      console.error('Failed to load Pantheon attach items:', err);
      // `B730`. "Could not load" said nothing a person could act on.
      uiModule.renderEmptyState(list, {
        kind: 'error', title: `Could not load ${kind === 'gallery' ? 'images' : 'documents'}`, icon: null,
        reason: String((err && err.message) || err), onRetry: () => _loadPantheonAttachItems(menu, kind),
      });
    }
  }

  function _showComposeAttachMenu(anchor) {
    if (_activeDocLanguage() !== 'email') {
      document.getElementById('doc-md-image-input')?.click();
      return;
    }
    _closePantheonAttachMenu();
    const menu = document.createElement('div');
    menu.className = 'email-pantheon-attach-menu';
    menu.innerHTML = `
      <button type="button" class="email-pantheon-attach-local">
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="17 8 12 3 7 8"/><line x1="12" y1="3" x2="12" y2="15"/></svg>
        Upload file
      </button>
      <div class="email-pantheon-attach-tabs">
        <button type="button" data-pan-attach-kind="document" class="active">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/><path d="M8 13h8"/><path d="M8 17h6"/></svg>
          <span>Documents</span>
        </button>
        <button type="button" data-pan-attach-kind="gallery">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="M21 15l-5-5L5 21"/></svg>
          <span>Gallery</span>
        </button>
      </div>
      <label class="email-pantheon-attach-search-wrap">
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="11" cy="11" r="8"/><path d="m21 21-4.35-4.35"/></svg>
        <input type="search" class="email-pantheon-attach-search" placeholder="Search attachments">
      </label>
      <div class="email-pantheon-attach-list"></div>
      <div class="email-pantheon-attach-actions">
        <span class="email-pantheon-attach-count"></span>
        <button type="button" class="email-pantheon-attach-selected" disabled>
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 17.93 8.8l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48"></path></svg>
          <span>Attach</span>
        </button>
      </div>
    `;
    document.body.appendChild(menu);
    _pantheonAttachMenu = menu;
    _positionPantheonAttachMenu(anchor, menu);
    menu.querySelector('.email-pantheon-attach-local')?.addEventListener('click', () => {
      _closePantheonAttachMenu();
      document.getElementById('doc-email-file-input')?.click();
    });
    // `B2031`: the tab's own attribute, as in `_loadPantheonAttachItems`.
    menu.querySelectorAll('[data-pan-attach-kind]').forEach(btn => {
      btn.addEventListener('click', () => _loadPantheonAttachItems(menu, btn.dataset.panAttachKind));
    });
    let attachSearchTimer = null;
    menu.querySelector('.email-pantheon-attach-search')?.addEventListener('input', () => {
      clearTimeout(attachSearchTimer);
      attachSearchTimer = setTimeout(() => {
        _loadPantheonAttachItems(menu, menu.dataset.odyAttachKind || 'document');
      }, 220);
    });
    menu.querySelector('.email-pantheon-attach-selected')?.addEventListener('click', () => _attachSelectedPantheonItems(menu));
    setTimeout(() => {
      document.addEventListener('click', _attachMenuOutsideClick, true);
      document.addEventListener('keydown', _attachMenuEscape, true);
    }, 0);
    _loadPantheonAttachItems(menu, 'document');
  }

  function _isMarkdownImageFile(file) {
    if (!file) return false;
    if ((file.type || '').toLowerCase().startsWith('image/')) return true;
    return /\.(avif|bmp|gif|jpe?g|png|svg|webp)$/i.test(file.name || '');
  }

  function _markdownImageAlt(name) {
    const base = String(name || 'image').replace(/\.[^.]+$/, '').trim() || 'image';
    return base.replace(/[\[\]\n\r]/g, ' ').replace(/\s+/g, ' ').trim() || 'image';
  }

  function _activeDocLanguage() {
    const doc = activeDocId && docs.get(activeDocId);
    return ((doc && doc.language) || document.getElementById('doc-language-select')?.value || '').toLowerCase();
  }

  function _scheduleMarkdownImageAutosave(ta) {
    updateLineNumbers(ta.value);
    const codeEl = document.getElementById('doc-editor-code');
    if (codeEl && !codeEl.dataset.hasDiff) {
      codeEl.textContent = ta.value + '\n';
      codeEl.style.minHeight = ta.scrollHeight + 'px';
    }
    clearTimeout(_hlDebounce);
    _hlDebounce = setTimeout(syncHighlighting, 80);
    clearTimeout(_autoTitleDebounce);
    _autoTitleDebounce = setTimeout(() => autoTitleFromContent(ta.value), 600);
    _queueTextSave(800);
  }

  function _insertMarkdownImages(uploadedFiles) {
    const ta = document.getElementById('doc-editor-textarea');
    if (!ta) return;
    const files = Array.isArray(uploadedFiles) ? uploadedFiles : [];
    if (!files.length) return;

    const start = ta.selectionStart || 0;
    const end = ta.selectionEnd || start;
    const before = ta.value.slice(0, start);
    const after = ta.value.slice(end);
    const lines = files.map(file => {
      const id = encodeURIComponent(file.id || file.file_id || '');
      const alt = _markdownImageAlt(file.name || file.filename);
      return id ? `![${alt}](/api/upload/${id})` : '';
    }).filter(Boolean);
    if (!lines.length) return;

    const prefix = before && !before.endsWith('\n') ? '\n' : '';
    const suffix = after && !after.startsWith('\n') ? '\n' : '';
    const insert = `${prefix}${lines.join('\n\n')}${suffix}`;
    _replaceRange(ta, start, end, insert);
    const caret = start + insert.length;
    ta.selectionStart = caret;
    ta.selectionEnd = caret;
    ta.focus();
    _scheduleMarkdownImageAutosave(ta);
    _refreshMarkdownPreviewIfVisible(activeDocId, ta.value);
  }

  async function _uploadMarkdownImages(files) {
    const images = Array.from(files || []).filter(_isMarkdownImageFile);
    if (!images.length) {
      if (uiModule) uiModule.showError('Choose an image file');
      return;
    }
    if (_activeDocLanguage() !== 'markdown') {
      if (uiModule) uiModule.showError('Switch the document to markdown before inserting images');
      return;
    }

    const fd = new FormData();
    images.forEach(file => fd.append('files', file));
    try {
      const res = await fetch(`${API_BASE}/api/upload`, {
        method: 'POST',
        credentials: 'same-origin',
        body: fd,
      });
      let data = null;
      try { data = await res.json(); } catch (_) {}
      if (!res.ok) throw new Error((data && (data.error || data.detail)) || `HTTP ${res.status}`);
      const uploaded = Array.isArray(data?.files) ? data.files : [];
      if (!uploaded.length) throw new Error('No uploaded files returned');
      _insertMarkdownImages(uploaded);
      // `B03`. The success toast was counted off `images` — the files chosen —
      // while only `uploaded` were inserted, so a partial batch announced
      // "Images inserted" for images that the server had refused and that are
      // nowhere in the document. Count what landed, and name what did not
      // through the one helper the chat composer also calls.
      const rejected = Array.isArray(data?.rejected) ? data.rejected : [];
      if (rejected.length && uiModule) {
        uiModule.showUploadRejections(rejected, {
          suffix: uploaded.length === 1 ? '1 image inserted.' : `${uploaded.length} images inserted.`,
        });
      } else if (uiModule) {
        uiModule.showToast(uploaded.length === 1 ? 'Image inserted' : 'Images inserted');
      }
    } catch (err) {
      console.error('Failed to insert markdown image:', err);
      if (uiModule) uiModule.showError('Failed to insert image');
    }
  }

  async function _handleMarkdownImageUpload(e) {
    const files = Array.from(e.target.files || []); // `B1826`: copied before the reset
    e.target.value = '';
    await _uploadMarkdownImages(files);
  }

  function _renderComposeAttachments() {
    const container = document.getElementById('doc-email-compose-atts');
    if (!container) return;
    const doc = docs.get(activeDocId);
    const atts = doc?._composeAtts || [];
    if (atts.length === 0) {
      container.style.display = 'none';
      container.innerHTML = '';
      return;
    }
    container.style.display = '';
    container.innerHTML = '';
    for (const att of atts) {
      const chip = document.createElement('span');
      chip.className = 'email-compose-chip';
      const sizeKb = _attachmentSizeText(att.size);   // `P23-08` (DOCS-M-13)
      chip.innerHTML = `
        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 17.93 8.8l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48"/></svg>
        <span class="compose-chip-name">${_escHtml(att.filename)}</span>
        <span class="att-size">${sizeKb}</span>
        <button class="compose-chip-remove" title="Remove">×</button>
      `;
      chip.querySelector('.compose-chip-remove').addEventListener('click', async (e) => {
        e.stopPropagation();
        try {
          await fetch(`${API_BASE}/api/email/compose-upload/${encodeURIComponent(att.token)}`, { method: 'DELETE' });
        } catch (_) {}
        const d = docs.get(activeDocId);
        if (d) d._composeAtts = d._composeAtts.filter(a => a.token !== att.token);
        _renderComposeAttachments();
      });
      container.appendChild(chip);
    }
  }

  // Split a To/Cc/Bcc text field into recipients + the in-progress fragment
  // the user is currently typing (after the last comma). Returns a tuple so
  // we can show suggestions for just the fragment without disturbing the
  // already-confirmed recipients.
  function _splitRecipientsAndFragment(rawValue) {
    const cut = (rawValue || '').lastIndexOf(',');
    if (cut < 0) return { confirmed: '', fragment: (rawValue || '').trimStart() };
    return {
      confirmed: rawValue.slice(0, cut + 1).trimStart(),
      fragment: rawValue.slice(cut + 1).trimStart(),
    };
  }

  // Replace the in-progress fragment in `input` with the chosen email,
  // append ", " so the user can type the next recipient immediately, then
  // hide the suggestion dropdown.
  function _commitRecipient(input, sugg, email) {
    if (!input) return;
    const { confirmed } = _splitRecipientsAndFragment(input.value);
    // Preserve a single trailing space between commas for readability.
    const head = confirmed ? confirmed.replace(/\s+$/, '') + ' ' : '';
    input.value = head + email + ', ';
    if (sugg) sugg.style.display = 'none';
    input.focus();
    // Caret to end so the next keystroke lands in the right place.
    const end = input.value.length;
    try { input.setSelectionRange(end, end); } catch (_) {}
  }

  // Search contacts for an autocomplete dropdown. `input` is the To/Cc/Bcc
  // text field, `sugg` is its sibling .email-autocomplete div. Suggestions
  // are scoped to the LAST comma-separated fragment so already-entered
  // recipients aren't disturbed.
  async function _searchContacts(input, sugg) {
    if (!input || !sugg) return;
    const { fragment } = _splitRecipientsAndFragment(input.value);
    if (!fragment || fragment.length < 1) { sugg.style.display = 'none'; return; }
    try {
      const res = await fetch(`${API_BASE}/api/contacts/search?q=${encodeURIComponent(fragment)}`);
      const data = await res.json();
      if (!data.results || data.results.length === 0) {
        sugg.style.display = 'none';
        return;
      }
      // Already-entered emails in this field — skip in the dropdown so
      // users don't accidentally add the same person twice.
      const already = new Set(
        (input.value || '').split(',').map(s => {
          const m = s.match(/<([^>]+)>/);
          return (m ? m[1] : s).trim().toLowerCase();
        }).filter(Boolean)
      );
      sugg.innerHTML = '';
      sugg.dataset.navStarted = '0';
      let count = 0;
      for (const c of data.results) {
        for (const em of (c.emails || [])) {
          if (already.has(em.toLowerCase())) continue;
          const item = document.createElement('div');
          item.className = 'contact-suggestion';
          item.setAttribute('role', 'option');
          item.setAttribute('aria-selected', 'false');
          item.innerHTML = `<span class="contact-name">${_escHtml(c.name)}</span><span class="contact-email">${_escHtml(em)}</span>`;
          item.addEventListener('mouseenter', () => {
            sugg.dataset.navStarted = '1';
            sugg.querySelectorAll('.contact-suggestion').forEach(it => {
              it.classList.toggle('active', it === item);
              it.setAttribute('aria-selected', it === item ? 'true' : 'false');
            });
          });
          // mousedown fires before blur so the click doesn't get lost
          item.addEventListener('mousedown', (e) => { e.preventDefault(); _commitRecipient(input, sugg, em); });
          item.addEventListener('click', (e) => { e.preventDefault(); _commitRecipient(input, sugg, em); });
          sugg.appendChild(item);
          count += 1;
        }
      }
      if (count === 0) { sugg.style.display = 'none'; return; }
      sugg.style.display = '';
    } catch (e) {
      sugg.style.display = 'none';
    }
  }

  // Bind input/keydown/blur for a recipient field so it gets the same
  // autocomplete-and-commit behavior. Used by To/Cc/Bcc.
  function _wireRecipientAutocomplete(inputId, suggId) {
    const input = document.getElementById(inputId);
    const sugg = document.getElementById(suggId);
    if (!input || !sugg) return;
    let timer = null;
    input.addEventListener('input', () => {
      if (timer) clearTimeout(timer);
      timer = setTimeout(() => _searchContacts(input, sugg), 150);
    });
    input.addEventListener('blur', () => {
      setTimeout(() => { sugg.style.display = 'none'; }, 200);
    });
    input.addEventListener('keydown', (e) => {
      const open = sugg.style.display !== 'none';
      const items = open ? sugg.querySelectorAll('.contact-suggestion') : [];
      const active = open ? sugg.querySelector('.contact-suggestion.active') : null;
      let idx = active ? Array.from(items).indexOf(active) : -1;
      const setActive = (nextIdx) => {
        items.forEach((it, i) => {
          const on = i === nextIdx;
          it.classList.toggle('active', on);
          it.setAttribute('aria-selected', on ? 'true' : 'false');
        });
        if (items[nextIdx]) {
          items[nextIdx].scrollIntoView({ block: 'nearest' });
        }
      };
      if (open && e.key === 'ArrowDown') {
        e.preventDefault();
        if (!items.length) return;
        if (sugg.dataset.navStarted !== '1') {
          idx = Math.max(0, idx);
          sugg.dataset.navStarted = '1';
        } else {
          idx = Math.min(items.length - 1, idx + 1);
        }
        setActive(idx);
      } else if (open && e.key === 'ArrowUp') {
        e.preventDefault();
        if (!items.length) return;
        sugg.dataset.navStarted = '1';
        idx = Math.max(0, idx - 1);
        setActive(idx);
      } else if (e.key === 'Enter') {
        // If a suggestion is highlighted, commit it. Otherwise — if the
        // current fragment already looks like a complete email — commit
        // the raw text so users who type a brand-new address don't have
        // to add the comma themselves.
        if (active) {
          e.preventDefault();
          const em = active.querySelector('.contact-email')?.textContent?.trim();
          if (em) _commitRecipient(input, sugg, em);
        } else {
          const { fragment } = _splitRecipientsAndFragment(input.value);
          if (/^[^@\s,]+@[^@\s,]+\.[^@\s,]+$/.test(fragment.trim())) {
            e.preventDefault();
            _commitRecipient(input, sugg, fragment.trim());
          }
        }
      } else if (e.key === 'Tab' && active) {
        e.preventDefault();
        const em = active.querySelector('.contact-email')?.textContent?.trim();
        if (em) _commitRecipient(input, sugg, em);
      } else if (e.key === 'Escape') {
        sugg.style.display = 'none';
      } else if (e.key === ',' || (e.key === ' ' && input.value.trim().endsWith(','))) {
        // Typing a comma directly also accepts a highlighted suggestion.
        if (active) {
          e.preventDefault();
          const em = active.querySelector('.contact-email')?.textContent?.trim();
          if (em) _commitRecipient(input, sugg, em);
        }
      }
    });
  }

  function _hideEmailFields() {
    const emailHeader = document.getElementById('doc-email-header');
    const emailActions = document.getElementById('doc-email-actions');
    if (emailHeader) emailHeader.style.display = 'none';
    if (emailActions) emailActions.style.display = 'none';
    // Restore toolbar items that were hidden for email (Code dropdown).
    document.querySelectorAll('.md-toolbar-email-hide').forEach(el => { el.style.display = ''; });
    // Re-hide email-only toolbar items (AI reply button).
    document.querySelectorAll('.md-toolbar-email-only').forEach(el => { el.style.display = 'none'; });
    // Restore the generic documents action bar + its bottom footer (Close /
    // Copy / Export) for non-email docs.
    const docActions = document.getElementById('doc-editor-actions');
    if (docActions) docActions.style.display = '';
    const docFooter = document.getElementById('doc-actions-footer');
    if (docFooter) docFooter.style.display = '';
    // Return the type picker to its non-email home (right before the
    // Copy/Export split) — _showEmailFields moved it into the email footer.
    if (docFooter) {
      const _lang = document.getElementById('doc-language-select');
      const _split = docFooter.querySelector('#doc-copy-export-split');
      if (_lang && _split) docFooter.insertBefore(_lang, _split);
    }
    // Restore the source editor and hide the WYSIWYG email body.
    const _rich = document.getElementById('doc-email-richbody');
    if (_rich) _rich.style.display = 'none';
    const _srcWrap = document.getElementById('doc-editor-wrap');
    if (_srcWrap) _srcWrap.style.display = '';
    // Drop the email-mode class so editors return to monospace monochrome
    document.getElementById('doc-editor-textarea')?.classList.remove('email-mode');
    document.getElementById('doc-editor-code')?.classList.remove('email-mode');
    document.getElementById('doc-editor-highlight')?.classList.remove('email-mode');
  }

  const _ATTACH_RE = /\b(attach(ed|ment|ments|ing)?|enclosed|enclosing|PFA|find attached|see attached|ci-joint|en pi[eè]ce jointe|ajout[eé]|joint|jointe|anbei|im Anhang|beigef[uü]gt|添付|fichier joint)\b/i;

  function _bodyMentionsAttachment(text) {
    if (!text) return false;
    // Only check the user's own text, not quoted replies
    const parts = text.split(/^>|^On .* wrote:/m);
    const own = parts[0] || '';
    return _ATTACH_RE.test(own);
  }

  function _confirmMissingAttachment() {
    return new Promise(resolve => {
      const overlay = document.createElement('div');
      overlay.className = 'modal';
      overlay.style.display = 'flex';
      // `B1941`: Go back is this window's close control (`data-action`), so
      // Escape presses it. Escape only hides a window that has none (`ui.js`),
      // which left this question unanswered and Send waiting on it.
      overlay.innerHTML = `
        <div class="modal-content" style="width:360px;max-width:90vw;">
          <div class="modal-header"><h4>No attachments found</h4></div>
          <div class="modal-body" style="padding:16px;font-size:13px;opacity:0.8;">
            Your message mentions an attachment, but nothing is attached. Send anyway?
          </div>
          <div class="modal-footer" style="display:flex;gap:8px;justify-content:flex-end;">
            <button class="memory-toolbar-btn" id="att-warn-cancel" data-action="close">Go back</button>
            <button class="memory-toolbar-btn" id="att-warn-send" style="background:var(--accent-primary,var(--red));color:#fff;border-color:var(--accent-primary,var(--red));">Send anyway</button>
          </div>
        </div>
      `;
      document.body.appendChild(overlay);
      const cleanup = (val) => { overlay.remove(); resolve(val); };
      overlay.querySelector('#att-warn-cancel').addEventListener('click', () => cleanup(false));
      overlay.querySelector('#att-warn-send').addEventListener('click', () => cleanup(true));
      overlay.addEventListener('click', (e) => { if (e.target === overlay) cleanup(false); });
    });
  }

  /**
   * `B1158` (f-import: `_sendEmail` did not ask whether the open document is
   * an email). The footer's Send button lives in the panel for every document
   * and is only hidden for the others, and `_hideEmailFields` hides the To,
   * Cc and Subject inputs without emptying them — measured: after an email
   * draft, the next document opened keeps the draft's `To`. So anything that
   * reached `_sendEmail()` with another document open (a programmatic click
   * on the hidden button, `B400`'s stray click before it was closed) sent THAT
   * document's text to the old recipient. The same question Ctrl+Enter asks,
   * plus the type picker's value: a document switched to Email this moment
   * shows its Send button before `updateLanguage`'s PATCH has answered.
   */
  // `P23-08` (DOCS-M-13). An attachment's size as a chip reads it: bytes below
  // 1 KB (a 170-byte file read "0 KB", which looks empty), nothing when unknown.
  // The mail reader's chips say it the same way (`emailLibrary.js`).
  function _attachmentSizeText(bytes) {
    const n = Number(bytes);
    if (!Number.isFinite(n) || n <= 0) return '';
    if (n < 1024) return `${n} B`;
    if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`;
    return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  }

  function _activeDocIsEmail() {
    const doc = activeDocId && docs.get(activeDocId);
    if (!doc) return false;
    const picked = document.getElementById('doc-language-select')?.value;
    return doc.language === 'email' || picked === 'email';
  }

  async function _sendEmail() {
    // Says nothing: nothing was asked of an email.
    if (!_activeDocIsEmail()) return;
    // `B1941`: "No attachments found" is open, and its answer decides this send.
    if (_emailSendConfirming) return;
    if (_emailSendInFlight) {
      if (uiModule) uiModule.showToast('Already sending');
      return;
    }
    if (uiModule) uiModule.showToast('Preparing send', { duration: 1200 });
    const sendDocId = activeDocId;
    const to = document.getElementById('doc-email-to')?.value?.trim();
    const cc = document.getElementById('doc-email-cc')?.value?.trim() || '';
    const bcc = document.getElementById('doc-email-bcc')?.value?.trim() || '';
    const subject = document.getElementById('doc-email-subject')?.value?.trim();
    const inReplyTo = document.getElementById('doc-email-in-reply-to')?.value?.trim();
    const references = document.getElementById('doc-email-references')?.value?.trim();
    const sourceUid = document.getElementById('doc-email-source-uid')?.value?.trim();
    const sourceFolder = document.getElementById('doc-email-source-folder')?.value?.trim() || 'INBOX';
    // WYSIWYG: the rich body's HTML becomes the email's HTML part (server
    // sanitizes it). `body` (plain text mirror) stays the text/plain fallback.
    const _rich = _emailRichbodyActive();
    if (_rich) _syncEmailRichbody(_rich);
    const textarea = document.getElementById('doc-editor-textarea');
    const rawBody = (_rich ? (_rich.innerText || _rich.textContent || '') : (textarea?.value || '')).trim();
    const body = _sanitizeOutgoingEmailBody(rawBody);
    let bodyHtml = _rich ? _rich.innerHTML : null;
    if (_rich && body !== rawBody) bodyHtml = _emailBodyToHtml(body);
    const doc = docs.get(activeDocId);
    const attachments = (doc?._composeAtts || []).map(a => a.token);
    if (!to || !body) {
      if (uiModule) uiModule.showError('To and body are required');
      return;
    }
    if (inReplyTo && !_emailReplyOwnText(body)) {
      if (uiModule) uiModule.showError('Reply body is empty');
      return;
    }
    // Warn if body mentions attachments but none are actually attached
    if (attachments.length === 0 && _bodyMentionsAttachment(body)) {
      _emailSendConfirming = true;
      let proceed = false;
      try { proceed = await _confirmMissingAttachment(); } finally { _emailSendConfirming = false; }
      if (!proceed) return;
    }
    const btn = Array.from(document.querySelectorAll('#doc-email-send-btn')).find((candidate) => candidate.offsetParent !== null) || document.getElementById('doc-email-send-btn');
    let sendSpinner = null;
    let origBtnHtml = '';
    _emailSendInFlight = true;
    if (btn) {
      btn.disabled = true;
      origBtnHtml = btn.innerHTML;
      sendSpinner = spinnerModule.createWhirlpool(14);
      sendSpinner.element.style.cssText = 'display:inline-block;vertical-align:-2px;margin-right:6px;width:14px;height:14px;';
      btn.innerHTML = '';
      btn.appendChild(sendSpinner.element);
      btn.appendChild(document.createTextNode('Sending'));
    }
    try {
      if (uiModule) uiModule.showToast('Sending', { duration: 2200, leadingIcon: 'spinner' });

      const activeAccountId = await _resolveComposeSendAccountId();
      const res = await fetch(`${API_BASE}/api/email/send`, {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          to, cc: cc || null, bcc: bcc || null, subject, body, body_html: bodyHtml,
          in_reply_to: inReplyTo || null, references: references || null,
          attachments: attachments.length > 0 ? attachments : null,
          account_id: activeAccountId,
          source_uid: sourceUid || null,
          source_folder: sourceFolder || null,
          wait_for_delivery: true,
        }),
      });
      let data = null;
      try {
        data = await res.json();
      } catch (_) {
        data = { success: false, error: `Send failed (${res.status})` };
      }
      if (!res.ok && data && !data.error) data.error = `Send failed (${res.status})`;
      if (data.success) {
        if (uiModule) {
          uiModule.showToast('Message sent', {
            duration: 7000,
            leadingIcon: 'check',
            action: 'View Message',
            onAction: () => {
              import('./emailLibrary.js?v=20261009approvalcensus').then(mod => {
                const open = mod.openEmailLibrary || (mod.default && mod.default.openEmailLibrary);
                if (open) open({
                  account_id: data.account_id || activeAccountId || null,
                  folder: data.sent_folder || 'Sent',
                  uid: data.sent_uid || null,
                });
              }).catch(() => {});
            },
          });
        }
        // Auto-save recipients to the configured contacts backend (CardDAV).
        // The compose fields accept plain emails and "Name <email>" chips.
        const _contactPieces = [to, cc, bcc].join(',').split(/[,;]/).map(s => s.trim()).filter(Boolean);
        const _seenContacts = new Set();
        for (const piece of _contactPieces) {
          const match = piece.match(/^(.*?)<([^>]+)>$/);
          const email = (match ? match[2] : piece).trim();
          const name = (match ? match[1] : '').replace(/^["']|["']$/g, '').trim();
          if (!email || !/@/.test(email)) continue;
          const key = email.toLowerCase();
          if (_seenContacts.has(key)) continue;
          _seenContacts.add(key);
          fetch(`${API_BASE}/api/contacts/add`, {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ name, email }),
          }).catch(() => {});
        }
        // Mark the source email as answered if this was a reply
        if (sourceUid) {
          _clearEmailLocalDraft(sourceUid, sourceFolder, inReplyTo);
          const markParams = new URLSearchParams({ folder: sourceFolder });
          if (data.account_id || activeAccountId) markParams.set('account_id', data.account_id || activeAccountId);
          fetch(`${API_BASE}/api/email/mark-answered/${encodeURIComponent(sourceUid)}?${markParams.toString()}`, { method: 'POST' }).catch(() => {});
          // Tell the inbox to refresh so the answered state shows
          window.dispatchEvent(new CustomEvent('email-answered', { detail: { uid: sourceUid, folder: sourceFolder, account_id: data.account_id || activeAccountId || null } }));
        }
        // Delete the compose document after successful send.
        if (sendDocId) {
          fetch(`${API_BASE}/api/document/${sendDocId}`, { method: 'DELETE' }).catch(() => {});
          const wasActiveSentDoc = activeDocId === sendDocId;
          const sentSessionId = docs.get(sendDocId)?.sessionId || '';
          docs.delete(sendDocId);
          _releaseHelperChat(sentSessionId).catch(() => {});   // `P23-08` (DOCS-M-1)
          if (wasActiveSentDoc) {
            activeDocId = null;
            const nextId = _visibleDocIdsForCurrentSession().find(id => docs.has(id));
            if (nextId) switchToDoc(nextId);
            else closePanel();
          } else {
            renderTabs();
          }
          _syncDocIndicator();
        }
      } else {
        if (uiModule) uiModule.showError(data.error || 'Failed to send');
      }
    } catch (e) {
      if (uiModule) uiModule.showError(e?.message ? `Failed to send email: ${e.message}` : 'Failed to send email');
    } finally {
      _emailSendInFlight = false;
      if (sendSpinner) sendSpinner.destroy();
      if (btn) {
        btn.disabled = false;
        if (origBtnHtml) btn.innerHTML = origBtnHtml;
      }
    }
  }

  async function _saveDraft() {
    const to = document.getElementById('doc-email-to')?.value?.trim();
    const cc = document.getElementById('doc-email-cc')?.value?.trim() || '';
    const bcc = document.getElementById('doc-email-bcc')?.value?.trim() || '';
    const subject = document.getElementById('doc-email-subject')?.value?.trim();
    const inReplyTo = document.getElementById('doc-email-in-reply-to')?.value?.trim();
    const references = document.getElementById('doc-email-references')?.value?.trim();
    const _rich = _emailRichbodyActive();
    if (_rich) _syncEmailRichbody(_rich);
    const textarea = document.getElementById('doc-editor-textarea');
    const rawBody = (_rich ? (_rich.innerText || _rich.textContent || '') : (textarea?.value || '')).trim();
    const body = _sanitizeOutgoingEmailBody(rawBody);
    let bodyHtml = _rich ? _rich.innerHTML : null;
    if (_rich && body !== rawBody) bodyHtml = _emailBodyToHtml(body);
    const btn = document.getElementById('doc-email-draft-btn');
    if (btn) { btn.disabled = true; btn.textContent = 'Saving...'; }
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 18000);
    try {
      const res = await fetch(`${API_BASE}/api/email/draft`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        signal: controller.signal,
        body: JSON.stringify({
          to: to || '',
          cc: cc || null,
          bcc: bcc || null,
          subject: subject || '',
          body: body || '',
          body_html: bodyHtml,
          in_reply_to: inReplyTo || null,
          references: references || null,
          account_id: window.__pantheonActiveEmailAccount || null,
        }),
      });
      const data = await res.json();
      if (data.success) {
        if (uiModule) uiModule.showToast('Draft saved to mailbox');
      } else {
        if (uiModule) uiModule.showError(data.error || 'Failed to save draft');
      }
    } catch (e) {
      const timedOut = e && e.name === 'AbortError';
      if (uiModule) uiModule.showError(timedOut ? 'Saving draft timed out' : 'Failed to save draft');
    } finally {
      clearTimeout(timeout);
      if (btn) { btn.disabled = false; btn.textContent = 'Draft'; }
    }
  }

  function _discardEmail() {
    if (!activeDocId) return;
    // Just close — the Draft button handles saving explicitly
    _closeWithoutDeleting(true);
  }

  function _visibleDocIdsForCurrentSession() {
    const curSession = sessionModule?.getCurrentSessionId() || '';
    const ids = [];
    for (const [id, doc] of docs) {
      if (doc.sessionId && curSession && doc.sessionId !== curSession) continue;
      ids.push(id);
    }
    return ids;
  }

  function _closeWithoutDeleting(deleteDoc = false) {
    if (!activeDocId) return;
    const closingSessionId = docs.get(activeDocId)?.sessionId || '';
    if (deleteDoc) {
      fetch(`${API_BASE}/api/document/${activeDocId}`, { method: 'DELETE' }).catch(() => {});
    }
    // Save the current state to the doc first so it persists in the library
    saveCurrentToMap();
    if (!deleteDoc) {
      saveDocument({ silent: true }).catch(() => {});
    }
    docs.delete(activeDocId);
    _releaseHelperChat(closingSessionId).catch(() => {});   // `P23-08` (DOCS-M-1)
    const remaining = Array.from(docs.keys());
    if (remaining.length > 0) {
      switchToDoc(remaining[0]);
    } else {
      closePanel();
    }
    renderTabs();
  }

  // Fast AI reply + optional context popover for the doc-editor email Reply button.
  // Mirrors the email reader's AI reply choice popover: textarea for an
  // optional steering note, then one Submit button.
  let _docAiReplyChoiceMenu = null;
  const _AI_REPLY_CONTEXT_STORE_PREFIX = 'pantheon:email-ai-reply-context:v1:';
  function _docAiReplyContextKey() {
    try {
      const sourceUid = document.getElementById('doc-email-source-uid')?.value?.trim() || '';
      const sourceFolder = document.getElementById('doc-email-source-folder')?.value?.trim() || 'INBOX';
      const inReplyTo = document.getElementById('doc-email-in-reply-to')?.value?.trim() || '';
      const to = document.getElementById('doc-email-to')?.value?.trim() || '';
      const subject = document.getElementById('doc-email-subject')?.value?.trim() || '';
      const stable = sourceUid
        ? `uid:${sourceFolder}:${sourceUid}`
        : inReplyTo
          ? `msg:${inReplyTo}`
          : activeDocId
            ? `doc:${activeDocId}`
            : `compose:${to}:${subject}`;
      return _AI_REPLY_CONTEXT_STORE_PREFIX + stable;
    } catch (_) {
      return '';
    }
  }
  function _loadDocAiReplyContext(key) {
    if (!key) return '';
    try { return localStorage.getItem(key) || ''; } catch (_) { return ''; }
  }
  function _saveDocAiReplyContext(key, value) {
    if (!key) return;
    try {
      const text = String(value || '');
      if (text.trim()) localStorage.setItem(key, text);
      else localStorage.removeItem(key);
    } catch (_) {}
  }
  function _clearDocAiReplyContext(key) {
    if (!key) return;
    try { localStorage.removeItem(key); } catch (_) {}
  }
  function _closeDocAiReplyChoice() {
    if (_docAiReplyChoiceMenu) {
      // Tear down through the menu's registered dismiss (drops its outside-click
      // listener + Escape-stack entry) rather than orphaning them with a raw
      // remove(); the onClose below nulls the ref.
      try { dismissOrRemove(_docAiReplyChoiceMenu); } catch (_) {}
      _docAiReplyChoiceMenu = null;
    }
  }
  function _showDocAiReplyChoice(btn) {
    _closeDocAiReplyChoice();
    if (!btn) return;
    const rect = btn.getBoundingClientRect();
    const menu = document.createElement('div');
    menu.className = 'doc-ai-reply-choice';
    const menuMaxW = Math.min(240, window.innerWidth - 16);
    const left = Math.max(8, Math.min(rect.left, window.innerWidth - menuMaxW - 8));
    const estHeight = 150;
    const spaceBelow = window.innerHeight - rect.bottom - 8;
    const spaceAbove = rect.top - 8;
    const top = (spaceBelow >= estHeight || spaceBelow >= spaceAbove)
      ? Math.max(8, Math.min(rect.bottom + 6, window.innerHeight - estHeight - 8))
      : Math.max(8, rect.top - estHeight - 6);
    menu.style.cssText = [
      'position:fixed',
      `left:${left}px`,
      `top:${top}px`,
      `max-width:${menuMaxW}px`,
      'box-sizing:border-box',
      'z-index:10060',
      'display:flex',
      'gap:6px',
      'padding:6px',
      'background:var(--bg,#111)',
      'border:1px solid var(--border,#333)',
      'border-radius:7px',
      'box-shadow:0 8px 24px rgba(0,0,0,.28)',
    ].join(';');
    menu.innerHTML = `
      <div style="display:flex;flex-direction:column;gap:6px;min-width:200px;">
        <textarea data-note-input rows="2" placeholder="Context (optional)" style="width:100%;box-sizing:border-box;resize:vertical;min-height:42px;font-family:inherit;font-size:11px;padding:5px 6px;border-radius:5px;border:1px solid var(--border,#333);background:var(--bg-elev,#1a1a1a);color:var(--fg);"></textarea>
        <div style="display:flex;align-items:center;gap:4px;">
          <button class="memory-toolbar-btn" data-mode="ai-reply-fast" title="Draft reply" style="display:inline-flex;align-items:center;justify-content:center;gap:5px;flex:1;">
            <svg width="11" height="11" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true" style="color:var(--accent, var(--red));"><path d="M12 0L14.59 8.41L23 12L14.59 15.59L12 24L9.41 15.59L1 12L9.41 8.41Z"/></svg>
            Submit
          </button>
        </div>
      </div>
    `;
    const noteInput = menu.querySelector('[data-note-input]');
    const contextKey = _docAiReplyContextKey();
    if (noteInput) {
      noteInput.value = _loadDocAiReplyContext(contextKey);
      noteInput.addEventListener('input', () => {
        _saveDocAiReplyContext(contextKey, noteInput.value || '');
      });
    }
    setTimeout(() => noteInput?.focus(), 0);
    menu.addEventListener('mousedown', (ev) => ev.stopPropagation());
    document.body.appendChild(menu);
    _docAiReplyChoiceMenu = menu;
    // Outside-click AND Escape both route through the central esc-stack via
    // bindMenuDismiss; onClose owns the actual teardown (node removal + state).
    const close = bindMenuDismiss(menu, () => {
      try { menu.remove(); } catch (_) {}
      if (_docAiReplyChoiceMenu === menu) _docAiReplyChoiceMenu = null;
    });
    menu.addEventListener('click', async (ev) => {
      const choice = ev.target.closest('[data-mode]');
      if (!choice) return;
      ev.preventDefault();
      ev.stopPropagation();
      const mode = choice.getAttribute('data-mode') || 'ai-reply-fast';
      const noteHint = (noteInput?.value || '').trim();
      _saveDocAiReplyContext(contextKey, noteInput?.value || '');
      close();
      await _aiReply({ mode, noteHint, contextKey });
    });
  }

  /**
   * `B1212`. The email toolbar's AI button says what it will do: *Reply* on a
   * mail that answers one (it carries `In-Reply-To`), *Draft* on a new one.
   * It said *Reply* on every compose — a mail that replies to nothing — both
   * as drawn and as put back after a draft. Called when the mail's fields are
   * shown and when a draft finishes, the two places the label is written.
   */
  function _syncEmailAiButton(btn = document.getElementById('doc-email-ai-reply-btn')) {
    if (!btn) return;
    const replying = !!(document.getElementById('doc-email-in-reply-to')?.value || '').trim();
    btn.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor" style="color:var(--accent, var(--red));flex-shrink:0;position:relative;top:-1px;"><path d="M12 0L14.59 8.41L23 12L14.59 15.59L12 24L9.41 15.59L1 12L9.41 8.41Z"/></svg>'
      + `<span style="font-size:11px;">${replying ? 'Reply' : 'Draft'}</span>`;
    btn.title = replying ? 'Draft a reply with AI (fast + optional context)'
      : 'Draft this mail with AI (fast + optional context)';
  }

  async function _aiReply(opts = {}) {
    const { mode = 'auto', noteHint = '', contextKey = '' } = (opts || {});
    const to = document.getElementById('doc-email-to')?.value?.trim() || '';
    const subject = document.getElementById('doc-email-subject')?.value?.trim() || '';
    const textarea = document.getElementById('doc-editor-textarea');
    if (!textarea) return;
    const currentBody = textarea.value || '';
    const inReplyTo = document.getElementById('doc-email-in-reply-to')?.value?.trim() || '';
    const sourceUid = document.getElementById('doc-email-source-uid')?.value?.trim() || '';
    const sourceFolder = document.getElementById('doc-email-source-folder')?.value?.trim() || 'INBOX';
    const sourceAccountId = docs.get(activeDocId)?.sourceEmailAccountId || window.__pantheonActiveEmailAccount || '';
    const cleanAiReplyText = (text) => {
      if (!text) return '';
      let t = String(text);
      const open = /<<<\s*(?:REPLY|SUMMARY|OUTPUT)\s*>>+/i;
      const close = /<<<\s*END\s*>>+/i;
      const m = open.exec(t);
      if (m) {
        const rest = t.slice(m.index + m[0].length);
        const c = close.exec(rest);
        t = c ? rest.slice(0, c.index) : rest;
      }
      return t
        .replace(/<<<\s*(?:REPLY|SUMMARY|OUTPUT)\s*>>+/gi, '')
        .replace(/<<<\s*END\s*>>+/gi, '')
        .replace(/<\/?\|(?:assistant|assistan|user|system|tool)\|>?|<\/\|end\|>?/gi, '')
        .trim();
    };
    const splitCurrent = _splitEmailReplyQuote(currentBody);
    const ownText = String(splitCurrent.body || '').trim();
    const isReplaceableDraft = !ownText || /^(\[AI reply draft will appear here\]|Drafting AI reply)/i.test(ownText);
    if (!isReplaceableDraft) {
      if (uiModule) uiModule.showToast('Reply already has text');
      return;
    }
    // `B1938`. The draft as it was asked for: this request, this document,
    // this editor (a panel opened again builds a new one) and this text. The
    // answer goes in only if all of it still holds when the answer comes.
    const generationId = ++_emailAiReplyGeneration;
    const generationDocId = activeDocId;
    const generationRich = _emailRichbodyActive();
    const generationRichHtml = generationRich ? generationRich.innerHTML : '';
    const draftStillUnchanged = () => generationId === _emailAiReplyGeneration
      && activeDocId === generationDocId
      && document.getElementById('doc-editor-textarea') === textarea
      && textarea.value === currentBody
      && (!generationRich || generationRich.innerHTML === generationRichHtml);

    // Use the current chat model
    let currentModel = '';
    let currentSessionId = '';
    try {
      currentModel = sessionModule?.getCurrentModel() || '';
      currentSessionId = sessionModule?.getCurrentSessionId() || '';
    } catch (_) {}

    const btn = document.getElementById('doc-email-ai-reply-btn');
    if (btn) { btn.disabled = true; btn.innerHTML = '<svg width="11" height="11" viewBox="0 0 24 24" fill="currentColor" style="vertical-align:-1px;margin-right:3px"><path d="M12 0L14.59 8.41L23 12L14.59 15.59L12 24L9.41 15.59L1 12L9.41 8.41Z"/></svg>Drafting...'; }

    try {
      // Empty-compose path: if there's no original body, send a placeholder
      // so the backend's "no body" guard doesn't fail. The user_hint carries
      // the user's compose intent; the model uses To/Subject + that hint.
      const bodyForApi = currentBody || (noteHint ? '(no prior email — compose a new message based on the To, Subject, and user instructions)' : currentBody);
      const res = await fetch(`${API_BASE}/api/email/ai-reply`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          to: to,
          subject: subject,
          original_body: bodyForApi,
          model: currentModel,
          session_id: currentSessionId,
          message_id: inReplyTo,
          uid: sourceUid,
          folder: sourceFolder,
          account_id: sourceAccountId,
          fast: true,
          user_hint: noteHint || '',
        }),
      });
      const data = await res.json();
      if (data.success && data.reply) {
        let cleanReply = cleanAiReplyText(data.reply);
        // Strip any "On <date>, <name> wrote:" attribution + everything
        // after it from the AI's output — the model sometimes re-quotes
        // the original thread, and we already have the real quote in
        // currentBody. Without this, AI's invented quote stacked on top
        // of the real one and looked like the history had been "edited".
        cleanReply = cleanReply.replace(/\n*On\b[\s\S]*?\bwrote:[\s\S]*$/m, '').trim();
        const quote = splitCurrent.quote || '';
        const newBody = cleanReply + (quote ? `\n\n${quote}` : '');
        // `B1938`. Checked and written in one step: what was typed while it
        // generated, or the other draft now on screen, is left as it is. So
        // the answer goes in at once, not a few letters a frame.
        if (!draftStillUnchanged()) {
          if (uiModule) uiModule.showToast('AI reply ready, but draft was edited');
          return;
        }
        _setEmailBodyText(textarea, newBody);
        _clearDocAiReplyContext(contextKey || _docAiReplyContextKey());
        if (uiModule) uiModule.showToast(`AI draft inserted (${data.model_used || 'AI'})`);
      } else {
        const rawMsg = data.error || 'Failed to generate reply';
        const msg = /empty response/i.test(rawMsg)
          ? 'AI reply failed: AI returned empty response.'
          : rawMsg;
        if (uiModule) uiModule.showError(msg);
      }
    } catch (e) {
      if (uiModule) uiModule.showError('Failed to generate AI reply');
    } finally {
      if (btn) { btn.disabled = false; _syncEmailAiButton(btn); }   // `B1212`
    }
  }

  async function _scheduleSend(anchorEl = null) {
    const to = document.getElementById('doc-email-to')?.value?.trim();
    const cc = document.getElementById('doc-email-cc')?.value?.trim() || '';
    const bcc = document.getElementById('doc-email-bcc')?.value?.trim() || '';
    const subject = document.getElementById('doc-email-subject')?.value?.trim();
    const inReplyTo = document.getElementById('doc-email-in-reply-to')?.value?.trim();
    const references = document.getElementById('doc-email-references')?.value?.trim();
    const _rich = _emailRichbodyActive();
    if (_rich) _syncEmailRichbody(_rich);
    const rawBody = (_rich
      ? (_rich.innerText || _rich.textContent || '')
      : (document.getElementById('doc-editor-textarea')?.value || '')
    ).trim();
    const body = _sanitizeOutgoingEmailBody(rawBody);
    const doc = docs.get(activeDocId);
    const attachments = (doc?._composeAtts || []).map(a => a.token);

    if (!to || !body) {
      if (uiModule) uiModule.showError('To and body are required');
      return;
    }
    if (inReplyTo && !_emailReplyOwnText(body)) {
      if (uiModule) uiModule.showError('Reply body is empty');
      return;
    }
    if (attachments.length === 0 && _bodyMentionsAttachment(body)) {
      const proceed = await _confirmMissingAttachment();
      if (!proceed) return;
    }

    // Create a small modal with datetime input and quick presets
    const overlay = document.createElement('div');
    overlay.className = 'modal';
    overlay.style.display = 'flex';
    overlay.innerHTML = `
      <div class="modal-content schedule-send-modal" style="width:400px;max-width:92vw;">
        <div class="modal-header">
          <h4>Schedule Send</h4>
          <button class="close-btn" id="sched-close" title="Close"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg></button>
        </div>
        <div class="modal-body schedule-send-body">
          <label class="schedule-send-label">Quick presets</label>
          <div class="schedule-send-presets">
            <button class="memory-toolbar-btn" data-preset="1h">In 1 hour</button>
            <button class="memory-toolbar-btn" data-preset="3h">In 3 hours</button>
            <button class="memory-toolbar-btn" data-preset="tomorrow">Tomorrow 9am</button>
            <button class="memory-toolbar-btn" data-preset="monday">Monday 9am</button>
          </div>
          <label class="schedule-send-label" for="sched-datetime">Or pick a specific time</label>
          <input type="datetime-local" id="sched-datetime" class="schedule-send-datetime" />
        </div>
        <div class="modal-footer schedule-send-footer">
          <button class="memory-toolbar-btn" id="sched-cancel">Cancel</button>
          <button class="memory-toolbar-btn schedule-send-confirm" id="sched-confirm"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>Schedule</button>
        </div>
      </div>
    `;
    document.body.appendChild(overlay);
    const modalContent = overlay.querySelector('.schedule-send-modal');
    const anchor = anchorEl || document.getElementById('doc-email-send-caret') || document.getElementById('doc-email-send-btn');
    if (modalContent && anchor) {
      const rect = anchor.getBoundingClientRect();
      const gap = 8;
      const width = Math.min(400, Math.max(280, window.innerWidth - 16));
      modalContent.style.width = `${width}px`;
      modalContent.style.position = 'fixed';
      modalContent.style.margin = '0';
      modalContent.style.transform = 'none';
      const left = Math.max(8, Math.min(window.innerWidth - width - 8, rect.right - width));
      const belowTop = rect.bottom + gap;
      const estimatedHeight = Math.min(320, window.innerHeight - 16);
      const top = belowTop + estimatedHeight <= window.innerHeight - 8
        ? belowTop
        : Math.max(8, rect.top - estimatedHeight - gap);
      modalContent.style.left = `${left}px`;
      modalContent.style.top = `${top}px`;
    }

    const dtInput = overlay.querySelector('#sched-datetime');
    // Default to 1 hour from now
    const now = new Date(Date.now() + 60 * 60 * 1000);
    const pad = (n) => String(n).padStart(2, '0');
    dtInput.value = `${now.getFullYear()}-${pad(now.getMonth()+1)}-${pad(now.getDate())}T${pad(now.getHours())}:${pad(now.getMinutes())}`;

    const escHandler = (e) => { if (e.key === 'Escape') cleanup(); };
    const cleanup = () => {
      overlay.remove();
      document.removeEventListener('keydown', escHandler);
    };
    overlay.querySelector('#sched-close').addEventListener('click', cleanup);
    overlay.querySelector('#sched-cancel').addEventListener('click', cleanup);
    overlay.addEventListener('click', (e) => { if (e.target === overlay) cleanup(); });
    document.addEventListener('keydown', escHandler);

    overlay.querySelectorAll('[data-preset]').forEach(btn => {
      btn.addEventListener('click', () => {
        const preset = btn.getAttribute('data-preset');
        const d = new Date();
        if (preset === '1h') d.setHours(d.getHours() + 1);
        else if (preset === '3h') d.setHours(d.getHours() + 3);
        else if (preset === 'tomorrow') { d.setDate(d.getDate() + 1); d.setHours(9, 0, 0, 0); }
        else if (preset === 'monday') {
          const daysUntilMon = (8 - d.getDay()) % 7 || 7;
          d.setDate(d.getDate() + daysUntilMon);
          d.setHours(9, 0, 0, 0);
        }
        dtInput.value = `${d.getFullYear()}-${pad(d.getMonth()+1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
      });
    });

    overlay.querySelector('#sched-confirm').addEventListener('click', async () => {
      const localDt = dtInput.value;
      if (!localDt) { if (uiModule) uiModule.showError('Please pick a time'); return; }
      // Convert local datetime to UTC ISO
      const utcIso = new Date(localDt).toISOString();
      try {
        const activeAccountId = await _resolveComposeSendAccountId();
        const res = await fetch(`${API_BASE}/api/email/schedule`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            to, cc: cc || null, bcc: bcc || null, subject, body,
            in_reply_to: inReplyTo || null,
            references: references || null,
            attachments: attachments.length > 0 ? attachments : null,
            send_at: utcIso,
            account_id: activeAccountId,
          }),
        });
        const data = await res.json();
        if (data.success) {
          if (uiModule) uiModule.showToast(`Scheduled for ${new Date(localDt).toLocaleString()}`);
          _clearCurrentEmailLocalDraft();
          cleanup();
          // Close the document
          _closeWithoutDeleting(true);
        } else {
          if (uiModule) uiModule.showError(data.error || 'Failed to schedule');
        }
      } catch (e) {
        if (uiModule) uiModule.showError('Failed to schedule');
      }
    });
  }

  async function _markUnreadAndClose() {
    const sourceUid = document.getElementById('doc-email-source-uid')?.value || '';
    const sourceFolder = document.getElementById('doc-email-source-folder')?.value || 'INBOX';
    if (sourceUid) {
      try {
        await fetch(`${API_BASE}/api/email/mark-unread/${sourceUid}?folder=${encodeURIComponent(sourceFolder)}`, { method: 'POST' });
      } catch (e) { console.error('Failed to mark unread:', e); }
    }
    _discardEmail();
  }

  function switchToDoc(docId) {
    if (!docs.has(docId)) return;
    if (docId !== activeDocId && _pendingEdits()) {
      return _settleEdits().then(ok => { if (ok) return switchToDoc(docId); });
    }
    _leaveDocumentOverlays();
    _viewTurn += 1;
    clearTimeout(_autoTitleDebounce);
    clearTimeout(_autoDetectDebounce);
    _hideLoadingOverlay();
    if (_diffModeActive) exitDiffMode(true);

    // Save current doc state before switching
    saveCurrentToMap();

    // Auto-delete the doc we're leaving if it's completely empty
    const prevId = activeDocId;
    if (prevId && prevId !== docId) _dropUntouchedEmptyDoc(prevId);

    _blankDoc = null;
    activeDocId = docId;
    clearSelection();
    const doc = docs.get(docId);

    // Populate editor
    const titleInput = document.getElementById('doc-title-input');
    const textarea = document.getElementById('doc-editor-textarea');
    const langSelect = document.getElementById('doc-language-select');
    const badge = document.getElementById('doc-version-badge');

    if (titleInput) titleInput.value = doc.title || '';
    // For email docs, _showEmailFields will set textarea to body only (not raw header)
    if (textarea && doc.language !== 'email') textarea.value = doc.content || '';
    if (langSelect) langSelect.value = doc.language || 'markdown';
    if (badge) { const _v = doc.version || 1; badge.textContent = `v${_v}`; badge.style.display = _v > 1 ? '' : 'none'; }
    { const _v = doc.version || 1; const _dbtn = document.getElementById('doc-diff-toggle-btn'); if (_dbtn) _dbtn.style.display = _v > 1 ? '' : 'none'; }
    syncHighlighting();
    // Deferred re-sync: ensure minHeight is correct after browser layout
    requestAnimationFrame(() => {
      const ta2 = document.getElementById('doc-editor-textarea');
      const code2 = document.getElementById('doc-editor-code');
      const pre2 = document.getElementById('doc-editor-highlight');
      if (ta2 && code2 && pre2) {
        code2.style.minHeight = ta2.scrollHeight + 'px';
        pre2.scrollTop = ta2.scrollTop;
      }
    });

    // Auto-detect language for docs with no language set
    if (!doc.userSetLanguage && !doc.language) {
      setTimeout(attemptAutoDetect, 100);
    }

    // Show/hide markdown toolbar based on language. PDF-backed docs are
    // markdown under the hood, so the toolbar shows up for them too — and
    // gets the PDF-specific buttons (Text/Check/Sign/AI) revealed below.
    const isMd = (doc.language || 'markdown') === 'markdown';
    const isPdf = _isFormBackedDoc(doc.content || '');

    // For PDF-backed docs, re-run text extraction on the backend so the AI
    // can see the contents on the very next message. Idempotent + skipped
    // once per session per doc to avoid hammering the VL model on every
    // switch — track via a sentinel on the doc object.
    if (isPdf && !doc._ocrTriggered && !doc.shared) {
      doc._ocrTriggered = true;
      (async () => {
        try {
          const r = await fetch(`${API_BASE}/api/document/${docId}/extract-pdf-text`, { method: 'POST', credentials: 'same-origin' });
          if (!r.ok) return;
          const j = await r.json().catch(() => ({}));
          if (j && j.extracted) {
            // Pull the fresh content into the local cache so subsequent AI
            // turns and the source view both reflect the extraction.
            const dr = await fetch(`${API_BASE}/api/document/${docId}`, { credentials: 'same-origin' });
            if (dr.ok) {
              const full = await dr.json();
              const cached = docs.get(docId);
              if (cached && full && full.current_content) {
                cached.content = full.current_content;
              }
            }
          }
        } catch (_) {}
      })();
    }
    const mdToolbar = document.getElementById('doc-md-toolbar');
    if (mdToolbar) {
      // Show for every doc type so users always have access to font-size /
      // diff toggle / language-specific controls. Items inside the toolbar
      // gate their own visibility on language (md edit/preview toggle, etc).
      mdToolbar.style.display = '';
      if (mdToolbar._syncOverflow) requestAnimationFrame(mdToolbar._syncOverflow);
    }
    // Toggle PDF-only toolbar group
    document.querySelectorAll('.md-toolbar-pdf-only').forEach(el => {
      el.style.display = isPdf ? '' : 'none';
    });
    // Font size does nothing for a PDF (annotations are placed, not styled) —
    // hide it on PDFs so the toolbar only shows what actually works.
    const _fsBtn = document.getElementById('doc-fontsize-btn');
    if (_fsBtn) _fsBtn.style.display = isPdf ? 'none' : '';
    // Exit CSV preview when switching docs, or auto-show for CSV
    const isCsv = doc.language === 'csv';
    const csvPreview = document.getElementById('doc-csv-preview');
    if (!isCsv) {
      if (csvPreview) csvPreview.style.display = 'none';
    } else {
      // Auto-show table view for CSV documents
      requestAnimationFrame(() => toggleCsvPreview());
    }

    // Exit HTML preview on switch
    exitHtmlPreview();

    // Show/hide email fields. Markdown preview uses the same editor wrapper
    // as email source mode, so clear it before showing the rich email body;
    // otherwise the source wrapper can reappear over the composer.
    const isEmail = doc.language === 'email';
    if (isEmail) {
      _setMarkdownPreviewActive(false, { remember: false });
      const forceHeaderFields = !!doc._skipLocalDraftOnce;
      const applyLocalDraft = forceHeaderFields ? false : true;
      doc._skipLocalDraftOnce = false;
      _showEmailFields(doc, { applyLocalDraft, forceHeaderFields });
    } else {
      _hideEmailFields();
      const wantsMarkdownPreview = (doc.language || 'markdown') === 'markdown' && doc._markdownPreviewActive === true;
      _setMarkdownPreviewActive(wantsMarkdownPreview, { remember: false });
    }

    renderTabs();
    _syncHeaderActions();
    _applySharedMode(doc);   // `B2557`

    // Restore any persisted suggestions for this doc
    if (_activeSuggestions.length === 0) {
      _restoreSuggestionsFromStorage(docId);
    }

  }

  // A document with no title, no text and no mail envelope is nothing a person
  // made: leaving it deletes it (switchToDoc's rule, shared with the blank editor).
  function _dropUntouchedEmptyDoc(docId) {
    const prev = docId && docs.get(docId);
    if (!prev || prev.shared || prev.shareCount || prev._dirty) return;
    if (prev.language !== 'email' && !(prev.content || '').trim() && !(prev.title || '').trim()) {
      fetch(`${API_BASE}/api/document/${docId}`, { method: 'DELETE' }).catch(() => {});
      docs.delete(docId);
      _syncDocIndicator();
    }
  }

  // `P23-08` (DOCS-M-2). Create — the Library's, the sidebar's "+", the tab
  // bar's "+" — opens this: an empty editor under a ghost "Untitled" tab, and
  // nothing stored. Measured on `9560d50`: three Creates closed untyped left
  // three "Untitled · empty" rows, which the Tidy then offered to delete. The
  // first keystroke stores it (`_autoCreateFromInput`, the path typing into an
  // empty editor already took), in the chat that was open — or, from the
  // welcome screen, a chat made then and let go of with the document.
  async function _openBlankDocument() {
    if (_pendingEdits() && !await _settleEdits()) return;
    _leaveDocumentOverlays();
    _viewTurn += 1;
    _closeNotesForDocumentOpen();
    if (activeDocId && docs.has(activeDocId)) {
      saveCurrentToMap();
      const leaving = activeDocId;
      if (_autoSaveDebounce) {
        clearTimeout(_autoSaveDebounce);
        _autoSaveDebounce = null;
        await saveDocument({ silent: true }).catch(() => {});
      }
      _dropUntouchedEmptyDoc(leaving);
    }
    const sessionId = docs.get(activeDocId)?.sessionId
      || (sessionModule && sessionModule.getCurrentSessionId && sessionModule.getCurrentSessionId())
      || '';
    _blankDoc = { sessionId };
    if (sessionId) _lastSessionId = sessionId;
    _ensureDocPaneMounted();
    // Leave whatever view the last document had (switchToDoc's resets).
    if (_diffModeActive) exitDiffMode(true);
    clearSelection();
    _hideEmailFields();
    _setMarkdownPreviewActive(false, { remember: false });
    const csvPreview = document.getElementById('doc-csv-preview');
    if (csvPreview) csvPreview.style.display = 'none';
    exitHtmlPreview();
    document.querySelectorAll('.md-toolbar-pdf-only').forEach(el => { el.style.display = 'none'; });
    showEmptyState();
    _syncHeaderActions();
    const textarea = document.getElementById('doc-editor-textarea');
    if (textarea) {
      textarea.focus();
      // The workspace moves a freshly created pane into its seat.
      // Restore the caret only if the move left focus on the body.
      requestAnimationFrame(() => requestAnimationFrame(() => {
        if (isOpen && _blankDoc && textarea.isConnected && document.activeElement === document.body) {
          textarea.focus({ preventScroll: true });
        }
      }));
    }
  }

  // Close a doc tab without breaking its chat association. The chat transcript
  // can contain durable document links, so detaching a non-empty doc from the
  // session makes it look like the document vanished from that chat.
  function _detachDocFromSession(docId, { toast = false } = {}) {
    const doc = docs.get(docId);
    const hasContent = doc && doc.content && doc.content.trim().length > 0;
    if (hasContent || doc?.title || doc?.shared || doc?.shareCount) {
      // Mail drafts also have an envelope and rich body. Keep their save
      // path, but never issue a write for an unrelated active tab.
      if (docId === activeDocId && doc.language === 'email') saveDocument({ silent: true }).catch(() => {});
      if (toast && uiModule) uiModule.showToast('Document closed');
    } else if (doc) {
      _dropUntouchedEmptyDoc(docId);
    }
    docs.delete(docId);
    _syncDocIndicator();
    _releaseHelperChat(doc?.sessionId).catch(() => {});   // `P23-08` (DOCS-M-1)
  }

  async function closeTab(docId) {
    const doc = docs.get(docId);
    if (!doc) return;
    if (docId === activeDocId) {
      if (_versionView) _closeVersionPanel();
      // A tab explicitly saves its current text even when restored from
      // a chip. Plain panel dismissal only flushes actual local edits.
      if (!_pendingEdits() && !doc.shared && !doc.shareCount && doc.language !== 'email' && doc.content?.trim()) {
        if (!await saveDocument({ silent: true })) {
          if (doc === docs.get(activeDocId)) {
            doc._dirty = 1;
            _saveNotice('Could not save. Your changes are still here.', true);
          }
          return;
        }
      }
      if (docId !== activeDocId || (_pendingEdits() && !await _settleEdits())) return;
    }
    if (docs.get(docId) !== doc) return;
    // Save current editor content to map so the check below uses fresh data
    saveCurrentToMap();
    _detachDocFromSession(docId, { toast: true });
    // Find next tab in the current session
    const curSession = sessionModule?.getCurrentSessionId() || '';
    let nextId = null;
    for (const [id, d] of docs) {
      if (!d.sessionId || !curSession || d.sessionId === curSession) {
        nextId = id;
        break;
      }
    }
    if (!nextId) {
      activeDocId = null;
      closePanel();
      return;
    }
    if (activeDocId === docId) {
      switchToDoc(nextId);
    } else {
      renderTabs();
    }
  }

  /** Auto-create a document when user types/pastes into empty editor */
  // True while createDocument's POST is in flight — suppresses the type-to-
  // auto-create path so clicking "New document" and immediately typing can't
  // spawn a SECOND untitled doc (the create round-trip hadn't set activeDocId
  // yet, so the input handler thought the editor was empty).
  let _creatingDoc = false;
  function _autoCreateFromInput(content) {
    if (_creatingFromInput) return _creatingFromInput;
    _createFailed = false;
    _creatingFromInput = _storeFirstEdit(content).finally(() => { _creatingFromInput = null; });
    return _creatingFromInput;
  }

  async function _storeFirstEdit(content) {
    const editor = document.getElementById('doc-editor-textarea');
    try {
      // `P23-08`: Create's blank editor names the chat it was opened in ('' =
      // none: make one now, the first content).
      let sessionId = _blankDoc
        ? _blankDoc.sessionId
        : (_lastSessionId || (sessionModule && sessionModule.getCurrentSessionId()));
      if (!sessionId) {
        sessionId = await _autoCreateSession();
      }
      if (_blankDoc) _blankDoc.sessionId = sessionId;
      const res = await fetch(`${API_BASE}/api/document`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        // `B1325`: typed in this editor — the person's own text.
        body: JSON.stringify({ session_id: sessionId, title: '', content, provenance: 'authored_here' }),
      });
      if (!res.ok) throw new Error(`Document create failed: HTTP ${res.status}`);
      const doc = await res.json();
      if (!doc || !doc.id) throw new Error('Document create failed: missing id');
      if (editor !== document.getElementById('doc-editor-textarea') || activeDocId) return false;
      _blankDoc = null;
      addDocToTabs(doc, sessionId);
      // Set the content into the map so switchToDoc preserves it
      const d = docs.get(doc.id);
      if (d) d.content = content;
      activeDocId = doc.id;
      _applySharedMode(d);
      // Update textarea (keep existing content the user typed)
      const textarea = document.getElementById('doc-editor-textarea');
      if (textarea) {
        textarea.placeholder = 'Document content...';
      }
      syncHighlighting();
      renderTabs();
      // Trigger auto-detect and auto-title. `P23-08`: from what the editor
      // holds by then — Create now stores on the first keystroke, and the
      // keys typed while that POST was out never reach the input listener's
      // own title timer (measured: a typed burst left the title empty).
      setTimeout(() => { if (doc.id === activeDocId && editor === document.getElementById('doc-editor-textarea')) attemptAutoDetect(); }, 100);
      setTimeout(() => {
        // The textarea is shared by every tab. A switch snapshots this
        // document in the map before populating the next one.
        const current = doc.id === activeDocId && editor === document.getElementById('doc-editor-textarea');
        autoTitleFromContent(current ? editor.value : docs.get(doc.id)?.content, doc.id);
      }, 300);
      // Only keys after the snapshot need a second write.
      if (editor.value !== content) _queueTextSave(2000);
      return true;
    } catch (e) {
      if (editor?.isConnected && !activeDocId) {
        _createFailed = true;
        _saveNotice('Could not create the document. Your text is still here.', true);
      }
      console.error('Failed to auto-create document from input:', e);
      return false;
    }
  }

  /** Save current editor state back into the docs map */
  function saveCurrentToMap() {
    if (!activeDocId || !docs.has(activeDocId)) return;
    const doc = docs.get(activeDocId);
    const textarea = document.getElementById('doc-editor-textarea');
    const titleInput = document.getElementById('doc-title-input');
    const langSelect = document.getElementById('doc-language-select');
    if (titleInput) doc.title = titleInput.value;
    // `B1233`: the picker shows `''` for a language it has no option for, and
    // copying that back made the document's language empty — which every
    // `(doc.language || 'markdown')` then read as markdown (the toolbar, the
    // preview). `text` has its option now; a language the picker still lacks
    // keeps the one it has rather than becoming markdown by accident.
    if (langSelect && langSelect.value) doc.language = langSelect.value;
    // For email docs, reconstruct full content with header
    if (doc.language === 'email' && textarea) {
      const to = document.getElementById('doc-email-to')?.value || '';
      const cc = document.getElementById('doc-email-cc')?.value || '';
      const bcc = document.getElementById('doc-email-bcc')?.value || '';
      const subject = document.getElementById('doc-email-subject')?.value || '';
      const inReplyTo = document.getElementById('doc-email-in-reply-to')?.value || '';
      const references = document.getElementById('doc-email-references')?.value || '';
      const sourceUid = document.getElementById('doc-email-source-uid')?.value || '';
      const sourceFolder = document.getElementById('doc-email-source-folder')?.value || '';
      // Persist the WYSIWYG body as HTML so reopening the draft keeps its
      // formatting (the textarea mirror is plain text). _emailBodyToHtml detects
      // the leading '<' on reload and restores it verbatim.
      const _rich = document.getElementById('doc-email-richbody');
      const _emailBody = (_rich && _rich.style.display !== 'none') ? _rich.innerHTML : textarea.value;
      doc.content = _buildEmailContent(to, subject, inReplyTo, references, _emailBody, sourceUid, sourceFolder, cc, bcc);
      _persistEmailLocalDraftSoon();
    } else if (textarea) {
      // Don't clobber a PDF/form-backed doc's source when the textarea is empty
      // (it's hidden behind the rendered PDF view, so its value isn't the source
      // of truth). Overwriting here dropped the pdf_form_source marker, so after
      // minimize→restore the doc came back blank.
      if (!(textarea.value === '' && _isFormBackedDoc(doc.content))) {
        doc.content = textarea.value;
      }
    }
  }

  // ---- Panel open/close ----

  function _closeNotesForDocumentOpen() {
    try {
      if (Modals.isRegistered('notes-panel')) {
        Modals.close('notes-panel');
        return;
      }
    } catch (_) {}
    if (!document.getElementById('notes-pane') && !document.getElementById('notes-pane-backdrop')) return;
    import('./notes.js')
      .then(mod => {
        const close = mod.closeNotes || mod.closePanel || mod.default?.closeNotes || mod.default?.closePanel;
        if (typeof close === 'function') close();
      })
      .catch(() => {
        try { document.getElementById('notes-pane')?.remove(); } catch (_) {}
        try { document.getElementById('notes-pane-backdrop')?.remove(); } catch (_) {}
      });
  }

  export function openPanel() {
    _closeNotesForDocumentOpen();
    if (isOpen) return;
    // Clear any pane/divider still sliding out from a just-fired close so we
    // don't end up with two #doc-editor-pane nodes (and a stale close stripping
    // doc-view). Paired with the isOpen guard in _finishClose above.
    document.getElementById('doc-editor-pane')?.remove();
    document.getElementById('doc-divider')?.remove();
    // If the doc was minimized as a chip and the user opened the panel via
    // a different path (toolbar button, indicator), clear that chip — the
    // doc is becoming visible again.
    if (Modals.isRegistered('doc-panel') && Modals.isMinimized('doc-panel')) {
      _minimizedDocId = null;
      Modals.unregister('doc-panel');
    }
    const container = document.getElementById('chat-container');
    if (!container) return;

    isOpen = true;
    // Doc was opened last → it goes in front of the email windows (clears the
    // email-front flag; the doc/email z-index alternation lives in CSS).
    document.body.classList.remove('email-front');
    // `B1793`: opening a document leaves the person's mode and Research as
    // they set them; a turn sent with the editor open goes as Agent for that
    // turn only (`chat.js`).
    _markDocVisibleState(_lastSessionId, 'open');

    document.body.classList.add('doc-view');

    // Sync toggle button state
    const toggleBtn = document.getElementById('overflow-doc-btn');
    if (toggleBtn) toggleBtn.classList.add('active');
    const docInd = document.getElementById('doc-indicator-btn');
    if (docInd) docInd.classList.add('active');

    // Create divider — grip in the middle (drag-to-resize), swapped for a
    // clickable collapse chevron on hover.
    const divider = document.createElement('div');
    divider.className = 'doc-divider';
    divider.id = 'doc-divider';
    // Single chevron that swaps direction based on cursor position:
    //   - cursor INSIDE the doc pane  →  › (collapse / close panel)
    //   - cursor OUTSIDE the doc pane →  ‹ (fullscreen — grow leftward)
    // The arrow rotates via CSS so the swap feels clean. The action follows
    // the glyph, so clicking always does what the arrow promises.
    // The secondary X button below it is only shown in fullscreen mode and
    // hides the pane outright (so fullscreen has an escape that isn't just
    // "exit fullscreen").
    divider.innerHTML = '<button type="button" class="doc-divider-collapse" title="Collapse panel" data-mode="collapse"><span>›</span></button>' +
      '<button type="button" class="doc-divider-hide" title="Hide panel" aria-label="Hide panel"><svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg></button>';
    const _divHide = divider.querySelector('.doc-divider-hide');
    if (_divHide) {
      _divHide.addEventListener('mousedown', (e) => e.stopPropagation());
      _divHide.addEventListener('click', (e) => { e.stopPropagation(); closePanel('down'); });
    }

    // Create the editor pane
    const pane = document.createElement('div');
    pane.id = 'doc-editor-pane';
    pane.className = 'doc-editor-pane';
    // ── Mobile: make toolbar/footer buttons work on the FIRST tap with the
    // keyboard up ──
    // Normally a tap while the keyboard is open is eaten by the OS keyboard
    // dismissal and the button's click never fires ("nothing triggers"). Keep
    // the field focused through the press so the tap isn't consumed, then
    // re-dispatch the click on release so the action fires on the first tap.
    // The action handler itself decides whether to then drop the keyboard
    // (Undo/Export/Close do; Format/Copy keep it). Touch only — desktop is
    // untouched.
    {
      let _kbBtn = null;
      let forwarded = false;
      const finishTouch = e => {
        if (forwarded && e.cancelable) e.preventDefault();
        forwarded = false;
      };
      pane.addEventListener('pointerdown', (e) => {
        _kbBtn = null;
        forwarded = false;
        if (e.pointerType !== 'touch') return;
        const btn = e.target.closest && e.target.closest('button');
        if (!btn) return;
        const ae = document.activeElement;
        if (!(ae && (ae.tagName === 'INPUT' || ae.tagName === 'TEXTAREA'))) return;
        e.preventDefault();   // retain the caret through pointerup
        _kbBtn = btn;
        // A forwarded action can rebuild its own tab or menu. Its original
        // touchend then travels through a detached target, missing the pane.
        e.target.addEventListener('touchend', finishTouch, { capture: true, once: true, passive: false });
      }, true);
      pane.addEventListener('pointerup', (e) => {
        const btn = _kbBtn; _kbBtn = null;
        if (!btn) return;
        if (!btn.disabled && e.target.closest && e.target.closest('button') === btn) {
          forwarded = true;
          btn.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
        }
      }, true);
      // Cancel only the gesture we already delivered. A native click after
      // pointerup can hit the newly opened menu or confirmation backdrop.
      pane.addEventListener('touchend', finishTouch, { capture: true, passive: false });
      pane.addEventListener('pointercancel', () => { _kbBtn = null; forwarded = false; }, true);
    }
    pane.innerHTML = `
      <input type="hidden" id="doc-title-input" value="" />
      <div class="doc-mobile-grabber" id="doc-mobile-grabber" aria-hidden="true"></div>
      <div class="doc-editor-header" id="doc-editor-actions">
        <button id="doc-undo-btn" class="doc-action-icon-btn" title="Undo (Ctrl+Z)" style="gap:4px;"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="1 4 1 10 7 10"/><path d="M3.51 15a9 9 0 1 0 2.13-9.36L1 10"/></svg><span style="font-size:11px;">Undo</span></button>
        <button id="doc-header-preview-btn" class="doc-action-icon-btn" title="Run / Preview" style="display:none;opacity:0.85;gap:4px;"></button>
        <span id="doc-stream-indicator" class="doc-stream-indicator" style="display:none"><span class="doc-stream-dot"></span> editing</span>
        <span id="doc-version-badge" class="doc-version-badge" title="Version history" style="display:none">v1</span>
        <!-- H20. The find bar below has match counts, prev/next and highlight
             rectangles, and its only caller was a Ctrl+F handler on the editor
             pane. doc-find appeared zero times in index.html: no button, no
             registry entry, no mention in the Shortcuts panel or /shortcuts.
             A feature nobody can discover is a feature nobody has.
             (No backticks in here: this comment lives inside a template
             literal, and one backtick ends the string.) -->
        <button id="doc-find-btn" class="doc-action-icon-btn" title="Find in this document" style="opacity:0.7;gap:4px;"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="7"/><line x1="21" y1="21" x2="16.65" y2="16.65"/></svg><span style="font-size:11px;">Find</span></button>
        <span id="doc-shared-badge" class="doc-shared-badge" hidden></span>
        <span style="flex:1"></span>
        <button id="doc-share-btn" class="doc-action-icon-btn" title="Share this document" style="display:none;opacity:0.85;gap:4px;"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="18" cy="5" r="3"/><circle cx="6" cy="12" r="3"/><circle cx="18" cy="19" r="3"/><line x1="8.59" y1="13.51" x2="15.42" y2="17.49"/><line x1="15.41" y1="6.51" x2="8.59" y2="10.49"/></svg><span style="font-size:11px;">Share</span></button>
        <button id="doc-export-pdf-btn" class="doc-action-icon-btn" title="Export PDF" style="display:none;opacity:0.7;gap:4px;"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="12" y1="18" x2="12" y2="12"/><polyline points="9 15 12 18 15 15"/></svg> <span style="font-size:11px;">Export PDF</span></button>
        <button id="doc-pdf-view-btn" class="doc-action-icon-btn" title="Toggle PDF view" style="display:none;opacity:0.7;gap:4px;"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg> <span style="font-size:11px;">PDF</span></button>
        <select id="doc-language-select" class="doc-language-select">
          <option value="python">python</option>
          <option value="javascript">javascript</option>
          <option value="typescript">typescript</option>
          <option value="html">html</option>
          <option value="css">css</option>
          <option value="markdown">markdown</option>
          <option value="text">text</option>
          <option value="json">json</option>
          <option value="yaml">yaml</option>
          <option value="bash">bash</option>
          <option value="sql">sql</option>
          <option value="rust">rust</option>
          <option value="go">go</option>
          <option value="java">java</option>
          <option value="c">c</option>
          <option value="cpp">c++</option>
          <option value="csharp">c#</option>
          <option value="xml">xml</option>
          <option value="svg">svg</option>
          <option value="toml">toml</option>
          <option value="ini">ini</option>
          <option value="ruby">ruby</option>
          <option value="php">php</option>
          <option value="csv">csv</option>
          <option value="email">email</option>
          <option value="pdf">pdf</option>
        </select>
        <!-- Close + Copy/Export moved to the bottom action footer (#doc-actions-footer)
             so regular docs match the email footer layout. -->
      </div>
      <div class="doc-tab-bar" id="doc-tab-bar"></div>
      <div id="doc-save-row" hidden>
        <span id="doc-save-state" role="status" aria-live="polite" aria-atomic="true"></span>
        <button id="doc-save-retry" type="button" hidden>Retry save</button>
      </div>
      <div id="doc-email-header" class="doc-email-header" style="display:none">
        <button type="button" id="doc-email-collapse-btn" class="doc-email-collapse-btn" title="Hide email fields" aria-expanded="true">
          ${chevronIcon({ direction: 'up', size: 13 })}
          <span id="doc-email-collapse-summary" class="doc-email-collapse-summary">No recipient · No subject</span>
        </button>
        <div id="doc-email-fields" class="doc-email-fields">
          <div class="email-field" style="position:relative">
            <span class="email-field-prefix">To</span>
            <input type="text" id="doc-email-to" placeholder="recipient@example.com" autocomplete="off" />
            <div id="doc-email-to-suggestions" class="email-autocomplete" style="display:none"></div>
            <button type="button" id="doc-email-show-cc" class="email-cc-toggle" title="Show Cc/Bcc">Cc</button>
          </div>
          <div class="email-field" id="doc-email-cc-row" style="display:none;position:relative">
            <span class="email-field-prefix">Cc</span>
            <input type="text" id="doc-email-cc" placeholder="cc@example.com, example2" autocomplete="off" />
            <div id="doc-email-cc-suggestions" class="email-autocomplete" style="display:none"></div>
            <button type="button" class="email-cc-close" data-cc-close title="Hide Cc/Bcc" aria-label="Hide Cc/Bcc"><svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg></button>
          </div>
          <div class="email-field" id="doc-email-bcc-row" style="display:none;position:relative">
            <span class="email-field-prefix">Bcc</span>
            <input type="text" id="doc-email-bcc" placeholder="bcc@example.com" autocomplete="off" />
            <div id="doc-email-bcc-suggestions" class="email-autocomplete" style="display:none"></div>
            <button type="button" class="email-cc-close" data-cc-close title="Hide Cc/Bcc" aria-label="Hide Cc/Bcc"><svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg></button>
          </div>
          <div class="email-field" style="position:relative"><span class="email-field-prefix">Subject</span><input type="text" id="doc-email-subject" placeholder="" /></div>
          <div id="doc-email-attachments" class="email-attachments" style="display:none"></div>
          <div id="doc-email-compose-atts" class="email-compose-atts" style="display:none"></div>
        </div>
        <input type="hidden" id="doc-email-in-reply-to" />
        <input type="hidden" id="doc-email-references" />
        <input type="hidden" id="doc-email-source-uid" />
        <input type="hidden" id="doc-email-source-folder" />
        <input type="file" id="doc-email-file-input" multiple style="display:none" />
      </div>
      <input type="file" id="doc-md-image-input" accept="image/*" multiple style="display:none" />
      <div class="doc-md-toolbar" id="doc-md-toolbar" style="display:none">
        <div class="md-toolbar-items" id="md-toolbar-items">
          <span class="md-view-toggle" id="doc-md-view-toggle" style="display:none" role="group" aria-label="Visual, source or preview">
            <button type="button" class="md-view-opt" data-mdview="visual" title="Visual: edit the text with its markup tucked away (Ctrl+Alt+M toggles Preview)"><span class="md-view-label">Visual</span><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7V4h16v3"/><path d="M9 20h6"/><path d="M12 4v16"/></svg></button>
            <button type="button" class="md-view-opt" data-mdview="edit" title="Source: edit the markdown as written (Ctrl+Alt+M toggles Preview)"><span class="md-view-label">Source</span><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/><path d="M18.5 2.5a2.12 2.12 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"/></svg></button>
            <button type="button" class="md-view-opt" data-mdview="preview" title="Preview (Ctrl+Alt+M to toggle)"><span class="md-view-label">Preview</span><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg></button>
          </span>
          <span class="md-view-toggle" id="doc-render-view-toggle" style="display:none" role="group" aria-label="Code or run">
            <button type="button" class="md-view-opt" data-renderview="code" title="Edit code"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/></svg></button>
            <button type="button" class="md-view-opt" data-renderview="run" title="Run / Preview">${playIcon({ size: 13 })}</button>
          </span>
          <button id="doc-email-ai-reply-btn" class="doc-action-icon-btn md-toolbar-email-only" type="button" title="Draft a reply with AI (fast + optional context)" style="display:none;align-items:center;gap:4px;"><svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor" style="color:var(--accent, var(--red));flex-shrink:0;position:relative;top:-1px;"><path d="M12 0L14.59 8.41L23 12L14.59 15.59L12 24L9.41 15.59L1 12L9.41 8.41Z"/></svg><span style="font-size:11px;">Reply</span></button>
          <button id="doc-fontsize-btn" class="doc-action-icon-btn" title="Font size" style="position:relative;width:28px;height:26px;"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="opacity:0.7;"><path d="M4 7V4h16v3"/><path d="M12 4v16"/><path d="M8 20h8"/></svg><span class="doc-fontsize-levels"><i data-sz="s">S</i><i data-sz="m">M</i><i data-sz="l">L</i></span></button>
          <button id="doc-diff-toggle-btn" class="doc-action-icon-btn" title="Compare changes" style="opacity:0.7;display:none;"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v18"/><path d="M5 12H2l5-5 5 5H9"/><path d="M19 12h3l-5 5-5-5h3"/></svg></button>
          <!-- \`B2481\`: on a written document the ribbon below carries these, so
               the ones marked md-ribbon-moves step aside while it shows. -->
          <span class="md-toolbar-sep md-toolbar-edit-only md-ribbon-moves"></span>
          <button type="button" class="md-toolbar-edit-only md-ribbon-moves" data-md="bold" title="Bold (Ctrl+B)"><b>B</b></button>
          <button type="button" class="md-toolbar-edit-only md-ribbon-moves" data-md="italic" title="Italic (Ctrl+I)"><i>I</i></button>
          <button type="button" class="md-toolbar-edit-only md-ribbon-moves" data-md="strike" title="Strikethrough"><s>S</s></button>
          <span class="md-toolbar-sep md-toolbar-edit-only md-ribbon-moves"></span>
          <button type="button" class="md-dd-toggle md-toolbar-edit-only md-ribbon-moves" data-dd="heading" title="Heading"><b>H</b>${chevronIcon({ size: 8, strokeWidth: 3.5 })}</button>
          <button type="button" class="md-dd-toggle md-toolbar-edit-only md-ribbon-moves" data-dd="list" title="List"><span style="font-variant-numeric:tabular-nums;">1.</span>${chevronIcon({ size: 8, strokeWidth: 3.5 })}</button>
          <span class="md-toolbar-sep md-toolbar-edit-only md-ribbon-moves"></span>
          <button type="button" class="md-toolbar-edit-only md-ribbon-moves" data-md="link" title="Link"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg></button>
          <button type="button" id="md-toolbar-attach-btn" class="md-toolbar-attach-btn md-toolbar-edit-only md-ribbon-moves" title="Insert image"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 17.93 8.8l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48"/></svg></button>
          <button type="button" class="md-dd-toggle md-toolbar-email-hide md-toolbar-edit-only md-ribbon-moves" data-dd="code" title="Code">\`${chevronIcon({ size: 8, strokeWidth: 3.5 })}</button>
          <span class="md-toolbar-sep md-toolbar-edit-only"></span>
          <span id="md-toolbar-emoji-slot" class="md-toolbar-edit-only"></span>
          <span class="md-toolbar-sep md-toolbar-pdf-only" style="display:none"></span>
          <button type="button" id="doc-pdf-add-text-btn" class="md-toolbar-pdf-only" title="Add text box (then click on PDF)" style="display:none"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 7 4 4 20 4 20 7"/><line x1="9" y1="20" x2="15" y2="20"/><line x1="12" y1="4" x2="12" y2="20"/></svg></button>
          <button type="button" id="doc-pdf-add-check-btn" class="md-toolbar-pdf-only" title="Add checkmark (then click on PDF)" style="display:none"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg></button>
          <button type="button" id="doc-pdf-add-sign-btn" class="md-toolbar-pdf-only" title="Add signature (then click on PDF)" style="display:none"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 3l6 6-9 9-3-3z"/><path d="M9 15l-3 1 1-3"/><path d="M4 18l3-3"/><path d="M3 20l3-3"/><path d="M5 22l3-3"/></svg><span class="doc-pdf-sign-label">sign</span></button>
          <button type="button" id="doc-pdf-refresh-btn" class="md-toolbar-pdf-only" title="Reload PDF view" style="display:none"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg></button>
          <!-- Text-only on purpose: _aiFillAnnotations() swaps this button's
               textContent to "Thinking…" and back to "AI fill", which would
               wipe an icon child. -->
          <button type="button" id="doc-pdf-ai-fill-btn" class="md-toolbar-pdf-only" title="Fill this form with AI — describe what to enter, then review each box" style="display:none">AI fill</button>
        </div>
        <div class="md-toolbar-overflow-wrapper" id="md-toolbar-overflow-wrapper" style="display:none">
          <button class="md-toolbar-overflow-toggle" id="md-toolbar-overflow-toggle" title="More formatting"><svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><circle cx="12" cy="5" r="2"/><circle cx="12" cy="12" r="2"/><circle cx="12" cy="19" r="2"/></svg></button>
          <div class="md-toolbar-overflow-menu" id="md-toolbar-overflow-menu"></div>
        </div>
        <button type="button" class="md-scroll-arrow md-scroll-left" id="md-scroll-left" title="Scroll left" style="display:none">${chevronIcon({ direction: 'left', size: 16 })}</button>
        <button type="button" class="md-scroll-arrow md-scroll-right" id="md-scroll-right" title="Scroll right" style="display:none">${chevronIcon({ direction: 'right', size: 16 })}</button>
      </div>
      <!-- \`B2481\`: the writing ribbon, shown on a markdown document while it
           is being written (Visual or Source). Built from mdRibbon.js. -->
      <div class="doc-md-ribbon" id="doc-md-ribbon" role="toolbar" aria-label="Writing tools" style="display:none">
        <div class="md-ribbon-groups">${mdRibbon.ribbonHtml(chevronIcon({ size: 8, strokeWidth: 3.5 }))}</div>
        <button type="button" class="md-ribbon-btn md-ribbon-stop" id="doc-md-ribbon-stop" data-ribbon="stop" title="Stop the assistant" style="display:none">Writing… Stop</button>
        <span class="md-ribbon-count" id="doc-md-ribbon-count"></span>
      </div>
      <div id="doc-find-bar" class="doc-find-bar" style="display:none">
        <input id="doc-find-input" class="doc-find-input" type="text" placeholder="Find..." />
        <span id="doc-find-count" class="doc-find-count"></span>
        <button id="doc-find-prev" class="doc-find-nav" title="Previous">&uarr;</button>
        <button id="doc-find-next" class="doc-find-nav" title="Next">&darr;</button>
        <button id="doc-find-close" class="doc-find-close" title="Close">&times;</button>
      </div>
      <div id="doc-editor-wrap" class="doc-editor-wrap">
        <div id="doc-line-numbers" class="doc-line-numbers">1</div>
        <pre id="doc-editor-highlight" class="doc-editor-highlight"><code id="doc-editor-code"></code></pre>
        <textarea id="doc-editor-textarea" class="doc-editor-textarea" placeholder="Document content..." spellcheck="false"></textarea>
        <!-- B2479: the Visual view of a markdown document, over the source editor. -->
        <div id="doc-md-live" class="doc-md-live" data-no-swipe-dismiss></div>
      </div>
      <!-- WYSIWYG email body. In email mode this replaces the source editor:
           B/I/S act on the live text (execCommand), and on send its HTML becomes
           the email's HTML part. Its plain text is mirrored into the textarea so
           the existing send/draft/change-detection paths keep working. -->
      <div id="doc-email-richbody" class="doc-email-richbody" contenteditable="true" spellcheck="true" style="display:none" data-no-swipe-dismiss></div>
      <div id="doc-email-actions" class="doc-email-actions" style="display:none">
        <button id="doc-email-discard-btn" class="email-discard-btn" title="Close email" style="display:inline-flex;align-items:center;gap:5px;"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg><span>Close</span></button>
        <span style="flex:1"></span>
        <div class="email-send-split">
          <button type="button" id="doc-email-send-btn" class="email-send-btn email-send-main" title="Send email (Ctrl+Enter)" onpointerdown="window.pantheonEmailSendIntent&&window.pantheonEmailSendIntent(event)" onmousedown="window.pantheonEmailSendIntent&&window.pantheonEmailSendIntent(event)" onclick="window.pantheonEmailSendIntent&&window.pantheonEmailSendIntent(event)"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="22" y1="2" x2="11" y2="13"/><polygon points="22 2 15 22 11 13 2 9 22 2"/></svg>Send</button>
          <button type="button" id="doc-email-send-caret" class="email-send-btn email-send-caret" title="More send options" aria-haspopup="true" aria-expanded="false" onpointerdown="window.pantheonEmailCaretIntent&&window.pantheonEmailCaretIntent(event)" onmousedown="window.pantheonEmailCaretIntent&&window.pantheonEmailCaretIntent(event)">${chevronIcon({ size: 12, strokeWidth: 2.6, ariaHidden: true })}</button>
          <div id="doc-email-more-menu" class="email-more-menu" style="display:none">
            <div class="dropdown-item-compact" id="doc-email-draft-btn"><span class="dropdown-icon"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/><polyline points="17 21 17 13 7 13 7 21"/><polyline points="7 3 7 8 15 8"/></svg></span>Save Draft</div>
            <div class="dropdown-item-compact" id="doc-email-schedule-btn"><span class="dropdown-icon"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg></span>Schedule Send...</div>
            <div class="dropdown-item-compact" id="doc-email-unread-btn"><span class="dropdown-icon"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="3" fill="currentColor"/></svg></span>Mark Unread</div>
          </div>
        </div>
      </div>
      <div id="doc-md-preview" class="doc-md-preview" style="display:none"></div>
      <div id="doc-csv-preview" class="doc-csv-preview" style="display:none"></div>
      <iframe id="doc-html-preview" class="doc-html-preview" sandbox="allow-scripts allow-modals" style="display:none"></iframe>
      <div id="doc-pdf-view" style="display:none;width:100%;flex:1;min-height:0;overflow:auto;background:#525659;padding:20px 0;position:relative;">
        <div id="doc-pdf-save-pill" style="display:none;position:absolute;top:8px;right:14px;padding:4px 10px;border-radius:12px;font-size:11px;z-index:5;pointer-events:none;background:transparent;color:transparent;"></div>
      </div>
      <!-- Action footer sits AFTER all the content/preview panes so it stays
           pinned to the bottom no matter which pane (editor / md-preview /
           csv / html / pdf) is the one growing to fill. -->
      <div id="doc-actions-footer" class="doc-email-actions">
        <span class="email-send-split" id="doc-copy-export-split">
          <button type="button" id="doc-footer-copy-btn" class="email-send-btn email-send-main" title="Save new version" data-mode="save"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/><polyline points="17 21 17 13 7 13 7 21"/><polyline points="7 3 7 8 15 8"/></svg>Save</button>
          <button type="button" id="doc-footer-export-btn" class="email-send-btn email-send-caret" title="More…" aria-label="More">${chevronIcon({ direction: 'up', size: 12, ariaHidden: true })}</button>
        </span>
      </div>
      <div id="doc-version-panel" class="doc-version-panel hidden" role="region" aria-label="Version history">
        <div class="doc-version-header">
          <span>Version History</span>
          <button id="doc-version-close" class="doc-action-icon-btn" aria-label="Close version history" title="Close"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg></button>
        </div>
        <div id="doc-version-list" class="doc-version-list"></div>
      </div>
      <div id="doc-mobile-footer" class="doc-mobile-footer">
        <button id="doc-mobile-close" class="doc-mobile-footer-btn" type="button">Unlink</button>
        <span style="flex:1"></span>
        <button id="doc-mobile-copy" class="doc-mobile-footer-btn" type="button">Copy</button>
      </div>
    `;

    // Consolidate into a SINGLE action bar: move Undo + the type picker out of
    // the top header into the bottom footer (left side, next to Close) so a
    // regular doc shows one bar, not two. The rest of the header (run/preview,
    // fullscreen, version, PDF) stays put; the header hides itself when nothing
    // in it is visible — see _syncHeaderBarVisibility().
    // Note: `#doc-render-view-toggle` (code↔run for SVG/HTML) intentionally
    // stays in the top header so it matches `#doc-md-view-toggle` (markdown
    // edit↔preview) — both view toggles live in the same place.
    {
      const _footer = pane.querySelector('#doc-actions-footer');
      const _split = _footer && _footer.querySelector('#doc-copy-export-split');
      const _undo = pane.querySelector('#doc-undo-btn');
      const _lang = pane.querySelector('#doc-language-select');
      const _preview = pane.querySelector('#doc-header-preview-btn');  // single Run ▶ for python/bash/js/csv
      const _exportPdf = pane.querySelector('#doc-export-pdf-btn');
      const _pdfView = pane.querySelector('#doc-pdf-view-btn');
      if (_footer && _split) {
        // Footer order (left → right): Undo, Run/Preview, Lang, …, Copy/Export.
        // The X close was here too but is now redundant with the per-tab close
        // button in the title strip — removed.
        if (_undo) _footer.insertBefore(_undo, _footer.firstChild);
        const _anchor = _undo;
        if (_preview && _anchor) _anchor.after(_preview);
        if (_lang) _split.before(_lang);
        // Pull every remaining header-only control into the footer so we
        // only ever render ONE bottom action row. The standalone top header
        // was leaving a duplicate row above (with fullscreen + version badge
        // + stream indicator). Each item keeps its own display: toggling.
        const _streamInd = pane.querySelector('#doc-stream-indicator');
        const _versionBadge = pane.querySelector('#doc-version-badge');
        if (_split) {
          if (_pdfView)      _split.before(_pdfView);
          if (_exportPdf)    _split.before(_exportPdf);
          if (_versionBadge) _split.before(_versionBadge);
          if (_streamInd)    _split.before(_streamInd);
        }
      }
      // iOS keeps the soft keyboard up when you tap a <button> (it doesn't blur
      // the focused textarea), so it lingers after you've typed. Dismiss it on
      // any footer control tap.
      if (_footer) _footer.addEventListener('pointerdown', (e) => {
        if (!e.target.closest('button, select')) return;
        const _ta = document.getElementById('doc-editor-textarea');
        if (_ta && document.activeElement === _ta) _ta.blur();
      });
    }

    // Insert after chat-container (appears on right by default)
    // If sidebar is on the right, insert before chat-container instead
    const sidebar = document.getElementById('sidebar');
    const isRight = sidebar && sidebar.classList.contains('right-side');
    if (isRight) {
      pane.classList.add('doc-left');
      container.parentNode.insertBefore(pane, container);
      container.parentNode.insertBefore(divider, container);
    } else {
      pane.classList.remove('doc-left');
      container.after(divider);
      divider.after(pane);
    }

    // Slide-in animation from the correct side
    const fromLeft = pane.classList.contains('doc-left');
    pane.style.transform = fromLeft ? 'translateX(-40px)' : 'translateX(40px)';
    pane.style.opacity = '0';
    requestAnimationFrame(() => {
      pane.style.transition = 'transform 0.15s cubic-bezier(0.22,1,0.36,1), opacity 0.12s ease-out';
      pane.style.transform = 'translateX(0)';
      pane.style.opacity = '1';
      pane.addEventListener('transitionend', () => {
        pane.style.transition = '';
        pane.style.transform = '';
        pane.style.opacity = '';
      }, { once: true });
    });

    // Wire up divider drag to resize
    initDividerDrag(divider, pane, isRight);
    // Divider chevron — single button with three modes (the glyph is the
     // same `›` in markup; CSS rotates 180° for the left-pointing variant).
     //   • cursor INSIDE the doc pane  →  collapse  (›, slide back, closes panel)
     //   • cursor OUTSIDE the doc pane →  fullscreen (‹, slide outward, expands)
     //   • already fullscreen          →  unfullscreen (›, points back in)
     // The user can also drag the chevron vertically along the divider to
     // reposition it.
    const _divCollapse = divider.querySelector('.doc-divider-collapse');
    if (_divCollapse) {
      _divCollapse.addEventListener('mousedown', (e) => e.stopPropagation());
      let _dragging = false;
      _divCollapse.addEventListener('click', (e) => {
        e.stopPropagation();
        if (_dragging) { _dragging = false; return; }  // suppress click after drag
        const mode = _divCollapse.dataset.mode;
        if (mode === 'fullscreen' || mode === 'unfullscreen') toggleFullscreen();
        else closePanel('down');
      });
      const HYSTERESIS = 24;
      const _applyMode = (ev) => {
        // Fullscreen state takes precedence — once the pane is fullscreen the
        // chevron always offers the "exit fullscreen" affordance regardless
        // of cursor position.
        const isFull = pane.classList.contains('doc-fullscreen');
        if (isFull) {
          if (_divCollapse.dataset.mode !== 'unfullscreen') {
            _divCollapse.dataset.mode = 'unfullscreen';
            _divCollapse.title = 'Exit fullscreen';
          }
          return;
        }
        if (!ev) return;
        const rect = divider.getBoundingClientRect();
        const midX = (rect.left + rect.right) / 2;
        const cur = _divCollapse.dataset.mode;
        if (ev.clientX > midX + HYSTERESIS && cur !== 'collapse') {
          _divCollapse.dataset.mode = 'collapse';
          _divCollapse.title = 'Collapse panel';
        } else if (ev.clientX < midX - HYSTERESIS && cur !== 'fullscreen') {
          _divCollapse.dataset.mode = 'fullscreen';
          _divCollapse.title = 'Fullscreen';
        }
      };
      const _onMove = (ev) => _applyMode(ev);
      document.addEventListener('pointermove', _onMove, { passive: true });
      // Reflect the fullscreen state immediately on toggle (no cursor move).
      const _classObs = new MutationObserver(() => _applyMode());
      _classObs.observe(pane, { attributes: true, attributeFilter: ['class'] });

      // Drag-to-reposition: hold + drag vertically moves the chevron along
      // the divider. Stored as a percent so resizing the pane keeps it
      // proportional. Only kicks in after a small movement so a normal tap
      // still registers as a click.
      const DRAG_THRESHOLD = 4;
      let _startY = 0, _moved = false, _pid = null;
      _divCollapse.addEventListener('pointerdown', (ev) => {
        if (ev.button !== 0 && ev.pointerType === 'mouse') return;
        _startY = ev.clientY;
        _moved = false;
        _pid = ev.pointerId;
        _divCollapse.setPointerCapture?.(_pid);
        ev.preventDefault();
      });
      _divCollapse.addEventListener('pointermove', (ev) => {
        if (_pid === null) return;
        const dy = ev.clientY - _startY;
        if (!_moved && Math.abs(dy) < DRAG_THRESHOLD) return;
        _moved = true;
        _dragging = true;
        const rect = divider.getBoundingClientRect();
        if (!rect.height) return;
        const pct = Math.max(6, Math.min(94, ((ev.clientY - rect.top) / rect.height) * 100));
        _divCollapse.style.top = pct + '%';
      });
      const _endDrag = () => {
        if (_pid !== null) {
          try { _divCollapse.releasePointerCapture?.(_pid); } catch {}
          _pid = null;
        }
      };
      _divCollapse.addEventListener('pointerup', _endDrag);
      _divCollapse.addEventListener('pointercancel', _endDrag);

      const _obs = new MutationObserver(() => {
        if (!document.body.contains(divider)) {
          document.removeEventListener('pointermove', _onMove);
          _classObs.disconnect();
          _obs.disconnect();
        }
      });
      _obs.observe(document.body, { childList: true, subtree: true });
    }

    // Mobile grab handle — swipe down to dismiss (like the other sheet windows).
    _wireSwipeDismiss(document.getElementById('doc-mobile-grabber'));
    document.getElementById('doc-mobile-grabber')?.addEventListener('click', () => closePanel('down'));

    document.getElementById('doc-save-retry')?.addEventListener('click', async () => {
      if (_leavingEditor) return;
      const editor = document.getElementById('doc-editor-textarea');
      _saveNotice('Saving changes…');
      const ok = _createFailed ? await _autoCreateFromInput(editor.value) : await saveDocument({ silent: true });
      if (ok && editor === document.getElementById('doc-editor-textarea') && !_pendingEdits()) {
        _saveNotice('');
        if (document.activeElement === document.body) editor.focus({ preventScroll: true });
      }
    });

    // Wire up events
    // The header X (#doc-close-btn), the footer X (#doc-footer-close-btn) and
    // the dedicated import icon (#doc-import-btn) are gone — the pane template
    // above says so in two places ("Close + Copy/Export moved to the bottom
    // action footer", "The X close … is now redundant with the per-tab close
    // button in the title strip — removed") and the export menu now carries
    // "Import from library". Close-the-panel lives on .doc-divider-hide and
    // #doc-mobile-grabber; close-the-tab lives on .doc-tab-close, the per-tab
    // menu's `close` action and #doc-mobile-close.
    document.getElementById('doc-footer-copy-btn')?.addEventListener('click', (e) => {
      if (e.currentTarget.dataset.mode === 'reply') { if (activeDocId) _sendSignedReply(activeDocId); }
      else saveDocument({ silent: false, forceVersion: true });
    });
    document.getElementById('doc-footer-export-btn')?.addEventListener('click', (e) => showExportMenu(null, e.currentTarget.getBoundingClientRect()));
    // Mobile footer: Close the current doc + Copy its content (replaces the
    // per-tab × on small screens, mirroring the email reader's Close footer).
    document.getElementById('doc-mobile-close')?.addEventListener('click', () => { if (activeDocId) closeTab(activeDocId); });
    document.getElementById('doc-mobile-copy')?.addEventListener('click', () => copyDocument());
    // Save, copy, run, export, delete, preview toggles are now in per-tab context menu
    document.getElementById('doc-version-badge').addEventListener('click', toggleVersionHistory);
    document.getElementById('doc-version-close').addEventListener('click', _closeVersionPanel);
    // The current language reads as an icon on #doc-langpicker-trigger, built
    // by _initLangPicker() below. The older standalone #doc-language-icon span
    // it replaced is gone (the picker used to delete it on sight), so the
    // sync helper that painted it is gone with it — _syncLangPicker() is the
    // single writer now.
    // Intercept programmatic `langSelect.value = …` so the picker updates
    // without having to instrument every set-site in this file.
    (function _interceptLangSelectValue() {
      const ls = document.getElementById('doc-language-select');
      if (!ls) return;
      const desc = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value');
      if (!desc || !desc.set) return;
      Object.defineProperty(ls, 'value', {
        configurable: true,
        get() { return desc.get.call(this); },
        set(v) {
          // `B1513`: a language the list lacks gets its option first.
          if (ensureLanguageOption(this, v)) _rebuildLangMenu();
          desc.set.call(this, v);
          _syncLangPicker();
        },
      });
    })();

    // ── Custom language picker ────────────────────────────────────────────
    // Native <option> can't render SVG. So we build a custom dropdown that
    // shows each language's icon + label, while keeping the underlying
    // <select> in place as the source of truth (all existing code that
    // reads/writes langSelect.value keeps working). The native select is
    // visually-hidden but still focusable for accessibility / keyboard.
    let _syncLangPicker = () => {};
    let _rebuildLangMenu = () => {};   // `B1513`: the menu, after an option is added
    (function _initLangPicker() {
      const ls = document.getElementById('doc-language-select');
      if (!ls || ls.dataset.pickerWired === '1') return;
      ls.dataset.pickerWired = '1';

      const trigger = document.createElement('button');
      trigger.type = 'button';
      trigger.id = 'doc-langpicker-trigger';
      trigger.className = 'doc-langpicker-trigger';
      trigger.setAttribute('aria-haspopup', 'listbox');
      trigger.setAttribute('aria-expanded', 'false');

      const menu = document.createElement('div');
      menu.id = 'doc-langpicker-menu';
      menu.className = 'doc-langpicker-menu';
      menu.setAttribute('role', 'listbox');
      menu.style.display = 'none';

      // Build the menu rows from the <select>'s real <option>s — single
      // source of truth, future additions to the select auto-propagate.
      const _buildMenu = () => {
        menu.innerHTML = '';
        for (const opt of ls.options) {
          const row = document.createElement('button');
          row.type = 'button';
          row.className = 'doc-langpicker-item';
          row.dataset.value = opt.value;
          row.setAttribute('role', 'option');
          const ic = opt.value
            ? langIcon(opt.value, 14, { style: 'opacity:0.85;' })
            // Empty value = the "type" placeholder option — small dot so the
            // row still aligns with the others (and the picker shows _some_
            // mark when no type is set yet).
            : '<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" style="opacity:0.5;"><circle cx="12" cy="12" r="3"/></svg>';
          row.innerHTML = ic +
                          `<span class="doc-langpicker-label">${uiModule.esc(opt.textContent || opt.value)}</span>`;
          row.addEventListener('click', (e) => {
            e.stopPropagation();
            if (ls.value !== opt.value) {
              ls.value = opt.value;
              ls.dispatchEvent(new Event('change', { bubbles: true }));
            }
            _close();
          });
          menu.appendChild(row);
        }
      };
      _buildMenu();
      _rebuildLangMenu = _buildMenu;

      _syncLangPicker = () => {
        const v = ls.value || '';
        const sel = Array.from(ls.options).find(o => o.value === v) || ls.options[0];
        const ic = v
          ? langIcon(v, 14, { style: 'opacity:0.85;flex-shrink:0;' })
          // No language picked yet → small dot mark so the trigger isn't bare.
          : '<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" style="opacity:0.5;flex-shrink:0;"><circle cx="12" cy="12" r="3"/></svg>';
        trigger.innerHTML = ic +
          `<span class="doc-langpicker-label">${uiModule.esc(sel?.textContent || 'type')}</span>` +
          chevronIcon({ style: 'margin-left:4px;opacity:0.6;' });
        // Highlight the current row in the open menu.
        menu.querySelectorAll('.doc-langpicker-item').forEach(r => {
          r.classList.toggle('is-selected', r.dataset.value === v);
        });
      };

      const _close = () => {
        menu.style.display = 'none';
        trigger.setAttribute('aria-expanded', 'false');
        document.removeEventListener('click', _outsideClick, true);
        document.removeEventListener('keydown', _escKey, true);
      };
      const _outsideClick = (e) => {
        if (!menu.contains(e.target) && e.target !== trigger) _close();
      };
      const _escKey = (e) => {
        if (e.key !== 'Escape' || menu.style.display === 'none') return;
        e.preventDefault();
        e.stopPropagation();
        e.stopImmediatePropagation?.();
        _close();
      };

      trigger.addEventListener('click', (e) => {
        e.stopPropagation();
        const open = menu.style.display !== 'none';
        if (open) { _close(); return; }
        // Position the menu under the trigger (fixed so it escapes any
        // overflow-clipped ancestor like the footer).
        const r = trigger.getBoundingClientRect();
        menu.style.display = 'block';
        menu.style.position = 'fixed';
        menu.style.left = r.left + 'px';
        menu.style.top = (r.bottom + 4) + 'px';
        menu.style.minWidth = r.width + 'px';
        // If it would overflow the bottom of the viewport, flip above.
        requestAnimationFrame(() => {
          const mr = menu.getBoundingClientRect();
          if (mr.bottom > window.innerHeight - 8) {
            menu.style.top = Math.max(8, r.top - mr.height - 4) + 'px';
          }
        });
        trigger.setAttribute('aria-expanded', 'true');
        document.addEventListener('click', _outsideClick, true);
        document.addEventListener('keydown', _escKey, true);
      });

      // Hide the native select but keep it in the layout for screen readers
      // / programmatic value sets / focus management. The trigger carries the
      // current icon, so there is no separate icon span to tear down.
      ls.classList.add('doc-langpicker-native-hidden');
      ls.parentNode.insertBefore(trigger, ls);
      // Menu is body-mounted so position:fixed coords work cleanly.
      document.body.appendChild(menu);

      _syncLangPicker();
    })();
    document.getElementById('doc-language-select').addEventListener('change', () => {
      _syncLangPicker();
      const val = document.getElementById('doc-language-select').value;
      // For form-backed docs, the select toggles between PDF view and the
      // markdown source instead of changing the underlying language.
      const live = document.getElementById('doc-editor-textarea')?.value
        || docs.get(activeDocId)?.content || '';
      if (_isFormBackedDoc(live) && (val === 'pdf' || val === 'markdown')) {
        _setPdfViewActive(val === 'pdf');
        return;
      }
      // Mark user explicitly chose a language — stop auto-detection
      if (activeDocId && docs.has(activeDocId)) {
        docs.get(activeDocId).userSetLanguage = (val !== '');
      }
      updateLanguage();
      syncHighlighting();
      // Show/hide markdown toolbar
      const lang = document.getElementById('doc-language-select').value;
      const mdToolbar = document.getElementById('doc-md-toolbar');
      if (mdToolbar) {
        // Toolbar stays visible for every type now; only the items inside
        // gate themselves on language.
        mdToolbar.style.display = '';
        if (mdToolbar._syncOverflow) requestAnimationFrame(mdToolbar._syncOverflow);
      }
      // If switching away from markdown, exit preview
      if (lang !== 'markdown') {
        _setMarkdownPreviewActive(false);
      }
      // If switching away from CSV, exit table preview
      if (lang !== 'csv') {
        const csvPreview = document.getElementById('doc-csv-preview');
        const wrap2 = document.getElementById('doc-editor-wrap');
        if (csvPreview) csvPreview.style.display = 'none';
        if (wrap2) wrap2.style.display = '';
      }
      // If switching away from html, exit HTML preview
      if (!_isRenderLang(lang)) exitHtmlPreview();
      // Show/hide email fields
      if (lang === 'email') {
        const doc = activeDocId && docs.get(activeDocId);
        if (doc) _showEmailFields(doc);
      } else {
        _hideEmailFields();
      }
      // Sync header action buttons for new language
      _syncHeaderActions();
    });

    // Email send/draft buttons
    // Inject emoji picker button into markdown toolbar
    const emojiSlot = document.getElementById('md-toolbar-emoji-slot');
    if (emojiSlot && !emojiSlot.querySelector('.emoji-picker-btn')) {
      // Resolve the live target on click: the WYSIWYG email contenteditable
      // when active, otherwise the plain markdown textarea.
      emojiSlot.appendChild(emojiPicker.createEmojiButton(
        () => _emailRichbodyActive() || document.getElementById('doc-editor-textarea')
      ));
    }

    const _eventInsideElement = (e, el) => {
      if (!e || !el || typeof e.clientX !== 'number' || typeof e.clientY !== 'number') return false;
      const rect = el.getBoundingClientRect();
      // `B400`. Nothing is inside an element with no area. A hidden Send
      // button's rect is 0×0 at (0, 0), and a click made by `element.click()`
      // arrives at (0, 0) — so while the Documents panel showed anything but
      // an email, every programmatic click in the page "landed on" the hidden
      // button: the two capture-phase handlers below cancelled it and ran
      // `_sendEmail()`. Measured in Chromium: *Import from device*, the
      // Library's Import and the composer's *Attach files* opened no file
      // picker with the panel open, and the page said "To and body are
      // required".
      if (!(rect.width > 0 && rect.height > 0)) return false;
      return e.clientX >= rect.left && e.clientX <= rect.right && e.clientY >= rect.top && e.clientY <= rect.bottom;
    };

    const handleSendIntent = (e) => {
      if (e && e.__pantheonEmailSendHandled) return;
      const rawTarget = e && e.target;
      const target = rawTarget && rawTarget.nodeType === Node.TEXT_NODE ? rawTarget.parentElement : rawTarget;
      const sendButtons = Array.from(document.querySelectorAll('#doc-email-send-btn'));
      const targetBtn = target && target.closest ? target.closest('#doc-email-send-btn') : null;
      const rectBtn = sendButtons.find((candidate) => _eventInsideElement(e, candidate));
      const btn = targetBtn || rectBtn || null;
      if (!btn || btn.disabled) return;
      if (e) {
        e.preventDefault();
        e.stopPropagation();
        e.__pantheonEmailSendHandled = true;
      }
      const _m = document.getElementById('doc-email-more-menu');
      if (_m) _m.style.display = 'none';
      document.getElementById('doc-email-send-caret')?.setAttribute('aria-expanded', 'false');
      _sendEmail();
    };
    window.pantheonEmailSendIntent = handleSendIntent;
    if (!window._emailSendDelegatedBoundV3) {
      window._emailSendDelegatedBoundV3 = true;
      ['pointerdown', 'mousedown', 'pointerup', 'click'].forEach((type) => {
        window.addEventListener(type, handleSendIntent, true);
        document.addEventListener(type, handleSendIntent, true);
      });
    }

    let lastCaretToggleAt = 0;
    const toggleSendMenu = (caret) => {
      const menu = document.getElementById('doc-email-more-menu');
      if (!menu) return;
      const opening = menu.style.display === 'none';
      menu.style.display = opening ? '' : 'none';
      if (caret) caret.setAttribute('aria-expanded', String(opening));
    };
    const handleCaretIntent = (e) => {
      if (e && e.__pantheonEmailCaretHandled) return;
      const now = Date.now();
      const rawTarget = e && e.target;
      const target = rawTarget && rawTarget.nodeType === Node.TEXT_NODE ? rawTarget.parentElement : rawTarget;
      const carets = Array.from(document.querySelectorAll('#doc-email-send-caret'));
      const targetCaret = target && target.closest ? target.closest('#doc-email-send-caret') : null;
      const rectCaret = carets.find((candidate) => _eventInsideElement(e, candidate));
      const caret = targetCaret || rectCaret || null;
      // `B1159` (f-import: the caret cancelled any click for 350 ms). The
      // window below swallows the caret's OWN trailing `click` — `pointerdown`
      // already toggled the menu, and a cancelled `pointerdown` suppresses
      // `mousedown` but not `click`. It used to run before this question, by
      // time alone, so a click anywhere in the page within 350 ms of a toggle
      // — the menu item just opened, among others — was cancelled too
      // (driven under node with the shipped handler: a click at (10, 10)
      // came back cancelled). A click that is not on the caret is not this
      // handler's.
      if (!caret) return;
      if (e && e.type === 'click' && now - lastCaretToggleAt < 350) {
        e.preventDefault();
        e.stopPropagation();
        e.__pantheonEmailCaretHandled = true;
        return;
      }
      if (e) {
        e.preventDefault();
        e.stopPropagation();
        e.__pantheonEmailCaretHandled = true;
      }
      lastCaretToggleAt = now;
      toggleSendMenu(caret);
    };
    window.pantheonEmailCaretIntent = handleCaretIntent;
    if (!window._emailCaretDelegatedBoundV1) {
      window._emailCaretDelegatedBoundV1 = true;
      ['pointerdown', 'mousedown', 'click'].forEach((type) => {
        window.addEventListener(type, handleCaretIntent, true);
        document.addEventListener(type, handleCaretIntent, true);
      });
    }

    // Ctrl+Enter / Cmd+Enter sends the email when an email doc is active
    // Bind once at module level via a guard to avoid duplicate listeners on re-open
    if (!window._emailCtrlEnterBound) {
      window._emailCtrlEnterBound = true;
      document.addEventListener('keydown', (e) => {
        if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
          const doc = activeDocId && docs.get(activeDocId);
          if (doc && doc.language === 'email' && isOpen) {
            e.preventDefault();
            _sendEmail();
          }
        }
      });
    }
    // Ctrl+Alt+M (and Cmd+Opt+M on mac) flips Edit ↔ Preview on a markdown
    // doc. Bound once globally; gated on the doc panel being open and the
    // active doc being markdown so it doesn't fire while the user is typing
    // in a non-markdown context.
    if (!window._docMdToggleBound) {
      window._docMdToggleBound = true;
      document.addEventListener('keydown', (e) => {
        if ((e.ctrlKey || e.metaKey) && e.altKey && !e.shiftKey && (e.key === 'm' || e.key === 'M' || e.code === 'KeyM')) {
          if (!isOpen) return;
          const doc = activeDocId && docs.get(activeDocId);
          const lang = (doc?.language || 'markdown').toLowerCase();
          if (lang !== 'markdown') return;
          e.preventDefault();
          toggleMarkdownPreview();
          _syncHeaderActions();
        }
      });
    }
    document.getElementById('doc-email-draft-btn')?.addEventListener('click', () => {
      document.getElementById('doc-email-more-menu').style.display = 'none';
      _saveDraft();
    });
    document.getElementById('doc-email-discard-btn')?.addEventListener('click', _discardEmail);
    document.getElementById('doc-email-unread-btn')?.addEventListener('click', () => {
      document.getElementById('doc-email-more-menu').style.display = 'none';
      _markUnreadAndClose();
    });
    document.getElementById('doc-email-schedule-btn')?.addEventListener('click', (e) => {
      const anchor = document.getElementById('doc-email-send-caret') || e.currentTarget;
      document.getElementById('doc-email-more-menu').style.display = 'none';
      _scheduleSend(anchor);
    });
    document.getElementById('doc-email-ai-reply-btn')?.addEventListener('click', (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      _showDocAiReplyChoice(ev.currentTarget);
    });

    const collapseBtn = document.getElementById('doc-email-collapse-btn');
    if (collapseBtn && !collapseBtn._emailCollapseWired) {
      collapseBtn._emailCollapseWired = true;
      collapseBtn.addEventListener('pointerdown', (e) => {
        e.preventDefault();
        e.stopPropagation();
        const focusState = _captureEmailBodyFocusState();
        const header = document.getElementById('doc-email-header');
        const nextCollapsed = !header?.classList.contains('doc-email-header-collapsed');
        _setEmailHeaderCollapsed(nextCollapsed);
        if (!nextCollapsed) _restoreEmailBodyFocusState(focusState);
      });
      collapseBtn.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
      });
    }
    ['doc-email-to', 'doc-email-cc', 'doc-email-bcc', 'doc-email-subject'].forEach(id => {
      document.getElementById(id)?.addEventListener('input', () => {
        _syncEmailHeaderSummary();
        saveCurrentToMap();
        _persistEmailLocalDraftSoon();
        clearTimeout(_autoSaveDebounce);
        _autoSaveDebounce = setTimeout(() => { saveDocument({ silent: true }); }, 800);
      });
      document.getElementById(id)?.addEventListener('focus', () => _setEmailHeaderCollapsed(false, { manual: false }));
    });
    document.getElementById('doc-email-richbody')?.addEventListener('focus', _maybeAutoCollapseEmailHeader);
    if (window.visualViewport && !window._docEmailViewportCollapseBound) {
      window._docEmailViewportCollapseBound = true;
      window.visualViewport.addEventListener('resize', _maybeAutoCollapseEmailHeader);
    }

    // Split-button caret toggles the send-options menu.
    document.getElementById('doc-email-send-caret')?.addEventListener('click', handleCaretIntent);
    document.addEventListener('click', (e) => {
      const menu = document.getElementById('doc-email-more-menu');
      // Keep the menu open ONLY while interacting with the caret itself or the
      // menu. Any other click — including the Send button (which sits in the
      // same .email-send-split) — closes it, so the popup is tied to the arrow.
      if (menu && !e.target.closest('#doc-email-send-caret, #doc-email-more-menu')) {
        menu.style.display = 'none';
        document.getElementById('doc-email-send-caret')?.setAttribute('aria-expanded', 'false');
      }
    });
    document.addEventListener('keydown', (e) => {
      if (e.key !== 'Escape') return;
      const menu = document.getElementById('doc-email-more-menu');
      if (!menu || menu.style.display === 'none') return;
      e.preventDefault();
      e.stopPropagation();
      e.stopImmediatePropagation?.();
      menu.style.display = 'none';
      document.getElementById('doc-email-send-caret')?.setAttribute('aria-expanded', 'false');
    }, true);

    // Attachments — one paperclip, #md-toolbar-attach-btn, which stays visible
    // in email mode (it carries no .md-toolbar-email-hide) and branches on the
    // doc's language. The separate #doc-email-attach-btn it replaced is gone.
    document.getElementById('md-toolbar-attach-btn')?.addEventListener('click', (e) => {
      if (_activeDocLanguage() === 'email') {
        _showComposeAttachMenu(e.currentTarget);
      } else {
        document.getElementById('doc-md-image-input')?.click();
      }
    });
    document.getElementById('doc-email-file-input')?.addEventListener('change', _handleAttachUpload);
    document.getElementById('doc-md-image-input')?.addEventListener('change', _handleMarkdownImageUpload);

    // Cc/Bcc toggle
    document.getElementById('doc-email-show-cc')?.addEventListener('click', () => {
      _setEmailHeaderCollapsed(false, { manual: false });
      const ccRow = document.getElementById('doc-email-cc-row');
      const bccRow = document.getElementById('doc-email-bcc-row');
      if (ccRow) ccRow.style.display = '';
      if (bccRow) bccRow.style.display = '';
      document.getElementById('doc-email-show-cc').style.display = 'none';
      _syncEmailHeaderSummary();
    });

    // Cc/Bcc close — X buttons inside the Cc and Bcc fields hide both
    // rows + clear their inputs + restore the Cc opener on the To row.
    document.querySelectorAll('[data-cc-close]').forEach(closeBtn => {
      closeBtn.addEventListener('click', (ev) => {
        ev.stopPropagation();
        const ccRow = document.getElementById('doc-email-cc-row');
        const bccRow = document.getElementById('doc-email-bcc-row');
        const ccInput = document.getElementById('doc-email-cc');
        const bccInput = document.getElementById('doc-email-bcc');
        if (ccRow) ccRow.style.display = 'none';
        if (bccRow) bccRow.style.display = 'none';
        if (ccInput) ccInput.value = '';
        if (bccInput) bccInput.value = '';
        const ccToggle = document.getElementById('doc-email-show-cc');
        if (ccToggle) ccToggle.style.display = '';
        _syncEmailHeaderSummary();
        saveCurrentToMap();
        clearTimeout(_autoSaveDebounce);
        _autoSaveDebounce = setTimeout(() => { saveDocument({ silent: true }); }, 800);
      });
    });

    // Autocomplete for To / Cc / Bcc — typed fragment after the last
    // comma triggers contact search; Enter / Tab / click on a suggestion
    // appends "<email>, " so the user can keep typing more recipients.
    _wireRecipientAutocomplete('doc-email-to',  'doc-email-to-suggestions');
    _wireRecipientAutocomplete('doc-email-cc',  'doc-email-cc-suggestions');
    _wireRecipientAutocomplete('doc-email-bcc', 'doc-email-bcc-suggestions');

    // Header unified action button (preview or run depending on language)
    document.getElementById('doc-header-preview-btn').addEventListener('click', () => {
      const lang = (document.getElementById('doc-language-select')?.value || '').toLowerCase();
      if (lang === 'markdown') toggleMarkdownPreview();
      else if (lang === 'csv') toggleCsvPreview();
      else if (_isRenderLang(lang)) toggleHtmlPreview();
      else {
        // Runnable language — toggle output
        const outputPanel = document.getElementById('doc-run-output');
        if (outputPanel && outputPanel.style.display !== 'none') {
          outputPanel.style.display = 'none';
        } else {
          runDocument();
        }
      }
      _syncHeaderActions();
    });

    // Markdown Edit/Preview two-icon switch — click a side to go to that view.
    document.getElementById('doc-md-view-toggle')?.addEventListener('click', (e) => {
      const opt = e.target.closest('.md-view-opt');
      if (!opt) return;
      const wantPreview = opt.dataset.mdview === 'preview';
      // `B2479`: Visual and Source are the two ways to edit; Preview leaves
      // whichever was in use to come back to.
      if (!wantPreview) _chooseMdVisual(opt.dataset.mdview === 'visual');
      const mdPrev = document.getElementById('doc-md-preview');
      const isPreview = mdPrev && mdPrev.style.display !== 'none';
      if (wantPreview !== isPreview) toggleMarkdownPreview();
      _syncHeaderActions();
      if (!wantPreview && _mdVisualWanted('markdown')) _mdLive?.focus();
    });
    document.getElementById('doc-md-preview')?.addEventListener('click', _handleMarkdownPreviewClickHint);
    // `B2487`: a footnote number in the Preview goes to its note; Enter does
    // the same from the keyboard. Chat markdown's renderer draws both
    // (`markdown/extras.js:extractFootnotes`), for chat and documents alike.
    document.getElementById('doc-md-preview')?.addEventListener('click', _followFootnote, true);
    document.getElementById('doc-md-preview')?.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') _followFootnote(e);
    });

    // Unified Code / Run-or-View two-icon switch — language-aware: CSV flips
    // between code and the table view, Python/JS/etc. between code and run
    // output, HTML/SVG/XML between code and the iframe preview.
    document.getElementById('doc-render-view-toggle')?.addEventListener('click', (e) => {
      const opt = e.target.closest('.md-view-opt');
      if (!opt) return;
      const wantRun = opt.dataset.renderview === 'run';
      const lang = (document.getElementById('doc-language-select')?.value || '').toLowerCase();
      if (lang === 'csv') {
        const csv = document.getElementById('doc-csv-preview');
        const isOn = csv && csv.style.display !== 'none';
        if (wantRun !== isOn) toggleCsvPreview();
      } else if (_isRenderLang(lang)) {
        const htmlPrev = document.getElementById('doc-html-preview');
        const isOn = htmlPrev && htmlPrev.style.display !== 'none';
        if (wantRun !== isOn) toggleHtmlPreview();
      } else {
        // Runnable language (python / js / ts / bash …) — clicking Run is
        // a one-shot execute; clicking Code dismisses the output pane.
        if (wantRun) {
          document.getElementById('doc-header-preview-btn')?.click();
        } else {
          const out = document.getElementById('doc-run-output');
          if (out) out.style.display = 'none';
        }
      }
      _syncHeaderActions();
    });

    // Font size toggle (S → M → L)
    const fontBtn = document.getElementById('doc-fontsize-btn');
    const editorWrap = document.getElementById('doc-editor-wrap');
    const _fontSizes = ['s', 'm', 'l'];
    const _iconSizes = [12, 14, 16];
    let _fontIdx = parseInt(localStorage.getItem('pantheon-doc-fontsize') || '0', 10);
    if (!(_fontIdx >= 0 && _fontIdx < 3)) _fontIdx = 0;
    function _applyDocFont() {
      const richEmailBody = document.getElementById('doc-email-richbody');
      [editorWrap, richEmailBody].filter(Boolean).forEach(el => {
        el.classList.remove('doc-font-s', 'doc-font-m', 'doc-font-l');
        if (_fontSizes[_fontIdx] !== 's') el.classList.add('doc-font-' + _fontSizes[_fontIdx]);
      });
      if (fontBtn) {
        fontBtn.dataset.size = _fontSizes[_fontIdx];
        // Keep the original behaviour: the icon itself grows with the size.
        const svg = fontBtn.querySelector('svg');
        if (svg) { const sz = _iconSizes[_fontIdx]; svg.setAttribute('width', sz); svg.setAttribute('height', sz); }
        // Show only the active size letter (just S, or just M, or just L).
        fontBtn.querySelectorAll('.doc-fontsize-levels [data-sz]').forEach(el => {
          const active = el.dataset.sz === _fontSizes[_fontIdx];
          el.classList.toggle('active', active);
          el.style.display = active ? '' : 'none';
        });
      }
      localStorage.setItem('pantheon-doc-fontsize', _fontIdx);
    }
    _applyDocFont();
    // Click cycles through the sizes (S → M → L → S).
    if (fontBtn) fontBtn.addEventListener('click', () => {
      _fontIdx = (_fontIdx + 1) % 3;
      _applyDocFont();
      syncHighlighting();
      _scheduleSelRerender();
    });

    // Undo button in header
    const docUndoBtn = document.getElementById('doc-undo-btn');
    if (docUndoBtn) docUndoBtn.addEventListener('click', async () => {
      const pdfPane = document.getElementById('doc-pdf-view');
      const pdfVisible = pdfPane && pdfPane.style.display !== 'none';
      if (pdfVisible && await _undoPdfPaneAction()) return;
      const ta = document.getElementById('doc-editor-textarea');
      if (ta) {
        ta.focus();   // execCommand('undo') needs the textarea focused
        document.execCommand('undo');
        _dismissDocKb();   // then force the keyboard back down on touch
      }
    });

    // Diff toggle button — compare current content against previous version
    const diffToggleBtn = document.getElementById('doc-diff-toggle-btn');
    if (diffToggleBtn) diffToggleBtn.addEventListener('click', async () => {
      if (_diffModeActive) {
        exitDiffMode(true);
        return;
      }
      if (!activeDocId) return;
      const ta = document.getElementById('doc-editor-textarea');
      if (!ta) return;
      const current = ta.value;

      // Fetch version history and compare against previous version
      try {
        const res = await fetch(`${API_BASE}/api/document/${activeDocId}/versions`);
        if (!res.ok) throw new Error('Failed');
        const versions = await res.json();
        if (versions.length < 2) {
          if (uiModule) uiModule.showToast('No previous version to compare');
          return;
        }
        // versions are sorted desc — [0] is latest, [1] is previous
        const prevContent = versions[1].content || '';
        if (prevContent === current) {
          if (uiModule) uiModule.showToast('No changes from previous version');
          return;
        }
        enterDiffMode(prevContent, current);
      } catch {
        if (uiModule) uiModule.showError('Failed to load version history');
      }
    });

    // Export PDF (form-backed markdown docs)
    document.getElementById('doc-export-pdf-btn')?.addEventListener('click', _downloadFilledPdf);

    // Toggle inline PDF view (form-backed markdown docs). Default for a
    // form-backed doc is "active" — the toggle reads back the visible state.
    document.getElementById('doc-pdf-view-btn')?.addEventListener('click', () => {
      const pane = document.getElementById('doc-pdf-view');
      const visible = pane && pane.style.display !== 'none';
      _setPdfViewActive(!visible);
    });

    // Toolbar buttons toggle: clicking the active mode clears it. Otherwise
    // the mode stays armed across multiple placements until the user turns
    // it off explicitly.
    document.getElementById('doc-pdf-add-text-btn')?.addEventListener('click', () => _setPdfDropMode(_pdfDropMode === 'text' ? null : 'text'));
    document.getElementById('doc-pdf-add-check-btn')?.addEventListener('click', () => _setPdfDropMode(_pdfDropMode === 'check' ? null : 'check'));
    document.getElementById('doc-pdf-add-sign-btn')?.addEventListener('click', () => _setPdfDropMode(_pdfDropMode === 'signature' ? null : 'signature'));
    document.getElementById('doc-pdf-refresh-btn')?.addEventListener('click', () => _renderPdfPane());
    // AI fill — asks the backend's vision pipeline to propose a value for every
    // blank on the form, then drops them in as ordinary annotations the user
    // can edit, drag or delete. Route: POST /api/document/{id}/ai-fill-annotations.
    document.getElementById('doc-pdf-ai-fill-btn')?.addEventListener('click', () => _aiFillAnnotations());

    // Markdown formatting toolbar
    initMdToolbar();
    initMdRibbon();   // `B2481`

    // Wire highlighting sync
    const ta = document.getElementById('doc-editor-textarea');
    const pre = document.getElementById('doc-editor-highlight');
    if (ta && pre) {
      ta.addEventListener('input', () => {
        // Typing invalidates any pinned selection highlight
        if (_selections.length) clearSelection();
        // Auto-create a document if user types/pastes with no active doc.
        // Skip while a createDocument POST is in flight — otherwise typing
        // during the round-trip spawns a duplicate untitled doc.
        if (!activeDocId && !_creatingDoc && ta.value.trim()) {
          if (!_createFailed) _autoCreateFromInput(ta.value);
          return;
        }
        // Sync text content immediately (prevents visual duplication from scroll desync)
        const codeEl = document.getElementById('doc-editor-code');
        if (codeEl && !codeEl.dataset.hasDiff) {
          codeEl.textContent = ta.value + '\n';
          codeEl.style.minHeight = ta.scrollHeight + 'px';
        }
        if (pre) {
          pre.scrollTop = ta.scrollTop;
          pre.scrollLeft = ta.scrollLeft;
        }
        updateLineNumbers(ta.value);
        // Debounce expensive operations (syntax highlighting, auto-detect, auto-save)
        clearTimeout(_hlDebounce);
        _hlDebounce = setTimeout(syncHighlighting, 80);
        clearTimeout(_autoDetectDebounce);
        _autoDetectDebounce = setTimeout(attemptAutoDetect, AUTO_DETECT_DELAY);
        clearTimeout(_autoTitleDebounce);
        _autoTitleDebounce = setTimeout(() => autoTitleFromContent(ta.value), 600);
        _queueTextSave(2000);
        const doc = activeDocId && docs.get(activeDocId);
        if (doc && doc.language === 'email') _persistEmailLocalDraftSoon();
      });
      ta.addEventListener('paste', (e) => {
        if (_activeDocLanguage() !== 'markdown') return;
        const files = Array.from(e.clipboardData?.files || []).filter(_isMarkdownImageFile);
        if (!files.length) return;
        e.preventDefault();
        _uploadMarkdownImages(files);
      });
      ta.addEventListener('dragover', (e) => {
        if (_activeDocLanguage() !== 'markdown') return;
        const items = Array.from(e.dataTransfer?.items || []);
        if (!items.some(item => item.kind === 'file' && /^image\//i.test(item.type || ''))) return;
        e.preventDefault();
      });
      ta.addEventListener('drop', (e) => {
        if (_activeDocLanguage() !== 'markdown') return;
        const files = Array.from(e.dataTransfer?.files || []).filter(_isMarkdownImageFile);
        if (!files.length) return;
        e.preventDefault();
        _uploadMarkdownImages(files);
      });
      ta.addEventListener('scroll', () => {
        const code = document.getElementById('doc-editor-code');
        if (code) code.style.minHeight = ta.scrollHeight + 'px';
        pre.scrollTop = ta.scrollTop;
        pre.scrollLeft = ta.scrollLeft;
        syncGutterScroll();
        syncSelectionOverlay();
        // Re-position find rects so they track the textarea on scroll.
        if (_findMatches && _findMatches.length) {
          const _q = document.getElementById('doc-find-input')?.value || '';
          if (_q) renderFindRects(_findMatches.map(s => [s, s + _q.length]), _findIdx);
        }
      });
      // Tab key inserts a real tab; Escape clears selection
      ta.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') {
          if (_diffModeActive) { exitDiffMode(true); return; }
          // First Esc clears any pinned selection without closing the
          // panel. Second Esc (no selection left) minimises the panel
          // to a dock chip. The previous all-in-one path made one Esc
          // press both clear and close, which was annoying because the
          // user lost their working doc by hitting Esc to dismiss a
          // mistaken highlight.
          if (_selections.length > 0) {
            clearSelection();
            e.preventDefault();
            e.stopPropagation();
            return;
          }
          // No pinned selection — Esc MINIMIZES the panel (tabs it
          // down to a dock chip) — same as the chevron button.
          e.preventDefault();
          e.stopPropagation();
          closePanel('down');
          return;
        }
        if (e.key === 'Tab') {
          e.preventDefault();
          document.execCommand('insertText', false, '\t');
        }
        // Markdown shortcuts (only when language is markdown)
        const lang = document.getElementById('doc-language-select')?.value;
        if (lang === 'markdown' && (e.ctrlKey || e.metaKey)) {
          if (e.key === 'b') { e.preventDefault(); applyMdFormat('bold'); }
          else if (e.key === 'i') { e.preventDefault(); applyMdFormat('italic'); }
          else if (e.key === 'k') { e.preventDefault(); applyMdFormat('link'); }
          else if (e.key === 'j' && _openAssistMenu()) { e.preventDefault(); }   // `B2482`
        }
      });

      // ── In-document find (Ctrl+F) ──
      let _findMatches = [];
      let _findIdx = -1;

      function _openFindBar() {
        const bar = document.getElementById('doc-find-bar');
        if (!bar) return;
        bar.style.display = 'flex';
        // The highlight overlay is normally display:none (single-layer
        // rendering — textarea owns the visible text). Find marks live
        // inside that overlay, so we have to re-show it while find is
        // active. The body class lets a CSS rule un-hide it without
        // touching every per-language stylesheet path.
        document.body.classList.add('doc-find-active');
        const inp = document.getElementById('doc-find-input');
        if (inp) { inp.focus(); inp.select(); }
      }
      function _closeFindBar() {
        const bar = document.getElementById('doc-find-bar');
        if (bar) bar.style.display = 'none';
        document.body.classList.remove('doc-find-active');
        _findMatches = [];
        _findIdx = -1;
        const cnt = document.getElementById('doc-find-count');
        if (cnt) cnt.textContent = '';
        const codeEl = document.getElementById('doc-editor-code');
        if (codeEl) {
          delete codeEl.dataset.findQuery;
          delete codeEl.dataset.findCurrent;
          applyFindMarks(codeEl);
        }
        renderFindRects([], -1);
        ta.focus();
      }
      function _doFind(dir, focusTextarea) {
        const inp = document.getElementById('doc-find-input');
        const cnt = document.getElementById('doc-find-count');
        if (!inp) return;
        const q = inp.value;
        const codeEl = document.getElementById('doc-editor-code');
        if (!q) {
          _findMatches = []; _findIdx = -1;
          if (cnt) cnt.textContent = '';
          if (codeEl) { delete codeEl.dataset.findQuery; delete codeEl.dataset.findCurrent; applyFindMarks(codeEl); }
          return;
        }
        const text = ta.value;
        const lq = q.toLowerCase();
        const lt = text.toLowerCase();
        _findMatches = [];
        let pos = 0;
        while (true) {
          const i = lt.indexOf(lq, pos);
          if (i < 0) break;
          _findMatches.push(i);
          pos = i + 1;
        }
        if (_findMatches.length === 0) {
          _findIdx = -1;
          if (cnt) cnt.textContent = '0 results';
          if (codeEl) { codeEl.dataset.findQuery = q; delete codeEl.dataset.findCurrent; applyFindMarks(codeEl); }
          renderFindRects([], -1);
          return;
        }
        if (dir === 'next') {
          _findIdx = _findIdx < _findMatches.length - 1 ? _findIdx + 1 : 0;
        } else if (dir === 'prev') {
          _findIdx = _findIdx > 0 ? _findIdx - 1 : _findMatches.length - 1;
        } else {
          _findIdx = 0;
        }
        if (cnt) cnt.textContent = `${_findIdx + 1} / ${_findMatches.length}`;
        const matchPos = _findMatches[_findIdx];
        // Highlight the match in the textarea without stealing focus from the input
        ta.setSelectionRange(matchPos, matchPos + q.length);
        const linesBefore = text.slice(0, matchPos).split('\n').length;
        const lineH = parseFloat(getComputedStyle(ta).lineHeight) || 18;
        ta.scrollTop = Math.max(0, (linesBefore - 3) * lineH);
        if (codeEl) {
          codeEl.dataset.findQuery = q;
          codeEl.dataset.findCurrent = String(_findIdx);
          applyFindMarks(codeEl);
        }
        // Dedicated overlay rects on top of the textarea — bulletproof
        // visibility across markdown / email / code modes.
        renderFindRects(_findMatches.map(s => [s, s + q.length]), _findIdx);
        if (focusTextarea) ta.focus();
      }

      document.getElementById('doc-find-close')?.addEventListener('click', _closeFindBar);
      document.getElementById('doc-find-next')?.addEventListener('click', () => _doFind('next', true));
      document.getElementById('doc-find-prev')?.addEventListener('click', () => _doFind('prev', true));
      document.getElementById('doc-find-input')?.addEventListener('input', () => _doFind('first', false));
      document.getElementById('doc-find-input')?.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') { e.preventDefault(); _closeFindBar(); }
        else if (e.key === 'Enter') { e.preventDefault(); _doFind(e.shiftKey ? 'prev' : 'next', false); }
      });

      // H20. The button. Same entry point as the key, so there is one way in
      // and both reach it.
      pane.querySelector('#doc-find-btn')?.addEventListener('click', (e) => {
        e.preventDefault();
        _openFindBar();
      });
      pane.querySelector('#doc-share-btn')?.addEventListener('click', (e) => {
        e.preventDefault();
        _openDocShare();
      });

      // Find, on the editor pane only. `H20`.
      //
      // The combo comes from the keybind registry now rather than being
      // hardcoded, so the Shortcuts panel can list it AND rebinding it works.
      // A registry entry the editor ignored would be worse than no entry: the
      // panel would offer to change a key and nothing would change.
      //
      // It stays scoped to this pane. Ctrl+F everywhere else is the browser's
      // find, and the global dispatcher deliberately does not bind `doc_find`.
      pane.addEventListener('keydown', (e) => {
        const combo = (window._pantheonKeybinds && window._pantheonKeybinds.doc_find) || 'ctrl+f';
        if (!_matchesCombo(e, combo)) return;
        e.preventDefault();
        e.stopPropagation();
        _openFindBar();
      });

      // Delete (or Backspace) over the doc PANEL itself (not while typing in
      // a field) deletes the active document. Matches the email-reader Delete
      // behavior so the keyboard shortcut is consistent across surfaces.
      document.addEventListener('keydown', (e) => {
        if (e.key !== 'Delete' && e.key !== 'Backspace') return;
        if (!isPanelOpen()) return;
        const t = e.target;
        if (t && (t.tagName === 'INPUT' || t.tagName === 'TEXTAREA' || t.tagName === 'SELECT' || t.isContentEditable)) return;
        e.preventDefault();
        deleteActiveDocument();
      });

      // Drag-and-drop file attachment for email compose docs. The whole pane
      // is the drop target; visual highlight while a drag is hovering. Files
      // dropped get uploaded via the same compose-upload endpoint as the
      // file picker.
      let _dragDepth = 0;
      const _isEmailDrag = (e) => {
        const doc = docs.get(activeDocId);
        if (!doc || doc.language !== 'email') return false;
        const dt = e.dataTransfer;
        if (!dt) return false;
        // Files-only — don't trigger on text drags etc.
        return dt.types && Array.from(dt.types).includes('Files');
      };
      pane.addEventListener('dragenter', (e) => {
        if (!_isEmailDrag(e)) return;
        e.preventDefault();
        _dragDepth++;
        pane.classList.add('email-dragover');
      });
      pane.addEventListener('dragover', (e) => {
        if (!_isEmailDrag(e)) return;
        e.preventDefault();
        e.dataTransfer.dropEffect = 'copy';
      });
      pane.addEventListener('dragleave', (e) => {
        if (!_isEmailDrag(e)) return;
        _dragDepth = Math.max(0, _dragDepth - 1);
        if (_dragDepth === 0) pane.classList.remove('email-dragover');
      });
      pane.addEventListener('drop', async (e) => {
        if (!_isEmailDrag(e)) return;
        e.preventDefault();
        _dragDepth = 0;
        pane.classList.remove('email-dragover');
        const files = e.dataTransfer.files;
        if (files && files.length) await _uploadComposeFiles(files);
      });

      // Track selection for AI-assisted editing
      ta.addEventListener('mouseup', () => {
        setTimeout(updateSelectionState, 50);
      });
      ta.addEventListener('keyup', (e) => {
        if (e.shiftKey) updateSelectionState();
      });
      // ESC clears any pinned selections — matches the badge's clear
      // button so users have a keyboard shortcut for the same action.
      ta.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && _selections.length > 0) {
          e.preventDefault();
          e.stopPropagation();
          clearSelection();
        }
      });
    }

    renderTabs();

    // `B1935`. The editor built above is empty, so it shows the empty state and
    // is bound to no document, whatever activeDocId named (a chip's document,
    // a close this open interrupted, a pane torn down under a stale isOpen).
    // Left bound, the next switchToDoc saved the empty editor into that
    // document: untitled, empty, python, then saved or deleted as such. Every
    // caller draws the document it opens.
    showEmptyState();
  }

  /** Apply markdown formatting to the textarea selection */
  let _lastMdFormat = { action: null, t: 0 };
  // Styled two-field link dialog (display text + URL). Resolves {url, text}
  // or null on cancel. Reuses the styled-prompt CSS. Text is optional — left
  // empty it falls back to the selected text, then the URL itself.
  function _promptLink(defaultText = '') {
    return new Promise(resolve => {
      const overlay = document.createElement('div');
      overlay.id = 'doc-link-prompt-overlay';
      overlay.className = 'modal';
      overlay.innerHTML =
        '<div class="modal-content styled-confirm-box styled-prompt-box">' +
          '<div class="modal-header"><h4>Insert link</h4></div>' +
          '<div class="modal-body">' +
            '<input type="text" id="doc-link-text" class="styled-prompt-input" placeholder="Link text (optional)" maxlength="500" />' +
            '<input type="url" id="doc-link-url" class="styled-prompt-input" placeholder="https://example.com" maxlength="2048" style="margin-top:8px;" />' +
          '</div>' +
          '<div class="modal-footer">' +
            '<button id="doc-link-cancel" class="confirm-btn confirm-btn-secondary">Cancel</button>' +
            '<button id="doc-link-ok" class="confirm-btn confirm-btn-primary">Insert</button>' +
          '</div>' +
        '</div>';
      document.body.appendChild(overlay);
      const textEl = overlay.querySelector('#doc-link-text');
      const urlEl = overlay.querySelector('#doc-link-url');
      textEl.value = defaultText || '';
      function done(result) {
        overlay.remove();
        document.removeEventListener('keydown', onKey, true);
        resolve(result);
      }
      function submit() {
        const url = (urlEl.value || '').trim();
        if (!url) { urlEl.focus(); return; }
        done({ url, text: (textEl.value || '').trim() });
      }
      function onKey(e) {
        if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); done(null); }
      }
      overlay.querySelector('#doc-link-ok').addEventListener('click', submit);
      overlay.querySelector('#doc-link-cancel').addEventListener('click', () => done(null));
      overlay.addEventListener('click', (e) => { if (e.target === overlay) done(null); });
      urlEl.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); submit(); } });
      textEl.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); urlEl.focus(); } });
      document.addEventListener('keydown', onKey, true);
      // Focus the URL field when the text is prefilled; otherwise start at text.
      requestAnimationFrame(() => { (defaultText ? urlEl : textEl).focus(); });
    });
  }

  // Email WYSIWYG link insertion. We snapshot the Range first (the dialog steals
  // focus and would otherwise collapse it) and insert via direct DOM ops, since
  // execCommand is unreliable once focus has moved to the modal.
  async function _wysiwygInsertLink(rich) {
    const selObj = window.getSelection();
    let savedRange = null;
    if (selObj && selObj.rangeCount) {
      const r = selObj.getRangeAt(0);
      if (rich.contains(r.commonAncestorContainer)) savedRange = r.cloneRange();
    }
    const selText = savedRange ? savedRange.toString() : '';
    let res;
    try { res = await _promptLink(selText); } catch (_) { res = null; }
    if (!res) { rich.focus(); return; }
    let url = (res.url || '').trim();
    if (!url) { rich.focus(); return; }
    if (!/^[a-z][a-z0-9+.-]*:/i.test(url) && !url.startsWith('//')) url = 'https://' + url;
    const linkText = (res.text || '').trim() || selText || url;

    if (!savedRange) {
      savedRange = document.createRange();
      savedRange.selectNodeContents(rich);
      savedRange.collapse(false);
    }
    const a = document.createElement('a');
    a.href = url;
    if (selText && linkText === selText) {
      // Unchanged selection — wrap it to keep any inline formatting.
      a.appendChild(savedRange.extractContents());
    } else {
      savedRange.deleteContents();
      a.textContent = linkText;
    }
    savedRange.insertNode(a);
    // Place the caret right after the inserted link.
    const after = document.createRange();
    after.setStartAfter(a);
    after.collapse(true);
    rich.focus();
    const s = window.getSelection();
    s.removeAllRanges();
    s.addRange(after);
    _syncEmailRichbody(rich);
  }

  function applyMdFormat(action) {
    // Guard against a duplicate/"ghost" click firing the same toggle twice in
    // quick succession — that would wrap then immediately unwrap, so the
    // markers appear for a split second and vanish.
    const _now = Date.now();
    if (_lastMdFormat.action === action && _now - _lastMdFormat.t < 350) return;
    _lastMdFormat = { action, t: _now };
    // Email WYSIWYG: format the live rich text via execCommand instead of
    // inserting markdown markers into the (hidden) source textarea.
    const _rich = _emailRichbodyActive();
    if (_rich) {
      _rich.focus();
      // Link needs an async styled URL prompt — handle it separately so we can
      // save/restore the selection (opening the modal collapses it otherwise).
      if (action === 'link') { _wysiwygInsertLink(_rich); return; }
      const _cmd = { bold: 'bold', italic: 'italic', strike: 'strikeThrough',
                     ul: 'insertUnorderedList', ol: 'insertOrderedList', hr: 'insertHorizontalRule' };
      try {
        if (_cmd[action]) document.execCommand(_cmd[action]);
        else if (action === 'h1' || action === 'h2' || action === 'h3') {
          // Toggle: if the block is already this heading, revert to a normal
          // paragraph; otherwise apply (or switch to) the heading.
          const cur = _currentBlockTag(_rich);
          document.execCommand('formatBlock', false, (cur === action) ? 'div' : action);
        } else if (action === 'code') {
          const cur = _currentBlockTag(_rich);
          document.execCommand('formatBlock', false, (cur === 'pre') ? 'div' : 'pre');
        }
        // quote/check/codeblock have no clean execCommand — skipped in WYSIWYG v1.
      } catch (_) {}
      _syncEmailRichbody(_rich);
      if (_rich._syncActive) _rich._syncActive();
      return;
    }
    const ta = document.getElementById('doc-editor-textarea');
    if (!ta) return;
    const start = ta.selectionStart;
    const end = ta.selectionEnd;
    const val = ta.value;
    const sel = val.substring(start, end);
    const before = val.substring(0, start);
    const after = val.substring(end);

    // `B2481`: the ribbon's own actions, each one plain-text edit.
    const ribbonEdit = _ribbonEdit(action, val, start, end, sel);
    if (ribbonEdit !== undefined) {
      if (ribbonEdit) _applyTextEdit(ta, ribbonEdit);
      return;
    }

    // Inline wrap toggles: bold, italic, strike, code
    const wrapMarks = { bold: '**', italic: '*', strike: '~~', code: '`' };
    if (wrapMarks[action]) {
      const m = wrapMarks[action];
      _applyWrapToggle(ta, before, sel, after, start, end, m, action);
      return;
    }

    // Numbered list — special handling for incrementing numbers
    if (action === 'ol') {
      _applyOrderedList(ta, start, end);
      return;
    }

    // Headings get their own toggle so applying the same level removes it and
    // a different level switches cleanly (rather than stacking # markers).
    if (action === 'h1' || action === 'h2' || action === 'h3') {
      _applyHeadingToggle(ta, start, { h1: '# ', h2: '## ', h3: '### ' }[action]);
      return;
    }

    // Line prefix toggles: quote, lists, checkbox
    const prefixMap = { quote: '> ', ul: '- ', check: '- [ ] ' };
    if (prefixMap[action]) {
      _applyLinePrefixToggle(ta, start, end, prefixMap[action]);
      return;
    }

    // Non-toggle actions
    let insert = '';
    let sS = start, sE = start;
    switch (action) {
      case 'link':
        if (sel) {
          insert = `[${sel}](url)`;
          sS = start + 1; sE = start + 1 + sel.length;
        } else {
          insert = '[text](url)';
          sS = start + 1; sE = start + 5;
        }
        break;
      case 'codeblock': {
        // Toggle: find if current line/selection is inside a ``` block
        const linesBefore = val.substring(0, start).split('\n');
        const linesAfter = val.substring(end).split('\n');
        // Look backward for opening ```
        let openIdx = -1;
        for (let i = linesBefore.length - 1; i >= 0; i--) {
          if (/^```/.test(linesBefore[i].trimEnd())) { openIdx = i; break; }
        }
        // Look forward for closing ```
        let closeIdx = -1;
        for (let i = 0; i < linesAfter.length; i++) {
          if (/^```\s*$/.test(linesAfter[i].trimEnd())) { closeIdx = i; break; }
        }
        if (openIdx >= 0 && closeIdx >= 0) {
          // Unwrap: remove the opening and closing fence lines
          const openLineStart = linesBefore.slice(0, openIdx).join('\n').length + (openIdx > 0 ? 1 : 0);
          const openLineEnd = openLineStart + linesBefore[openIdx].length + 1; // +1 for \n
          const closeLineStart = end + linesAfter.slice(0, closeIdx).join('\n').length + (closeIdx > 0 ? 1 : 0);
          const closeLineEnd = closeLineStart + linesAfter[closeIdx].length + (closeIdx < linesAfter.length - 1 ? 1 : 0);
          // Remove closing first (so indices stay valid), then opening
          _replaceRange(ta, closeLineStart, closeLineEnd, '');
          _replaceRange(ta, openLineStart, openLineEnd, '');
          const inner = val.substring(openLineEnd, closeLineStart);
          ta.selectionStart = openLineStart;
          ta.selectionEnd = openLineStart + inner.length;
          return;
        }
        // Wrap in code block
        const nl = before.length > 0 && !before.endsWith('\n') ? '\n' : '';
        insert = nl + '```\n' + (sel || '') + '\n```\n';
        sS = start + nl.length + 4;
        sE = sS + (sel ? sel.length : 0);
        break;
      }
      case 'hr': {
        const nl = before.length > 0 && !before.endsWith('\n') ? '\n' : '';
        insert = `${nl}---\n`;
        sE = sS = start + insert.length;
        break;
      }
      default: return;
    }
    _replaceRange(ta, start, end, insert);
    ta.selectionStart = sS;
    ta.selectionEnd = sE;
  }

  /** Replace a range in the textarea using execCommand to preserve undo stack */
  function _replaceRange(ta, from, to, text) {
    // `B2480`: in the Visual view the edit is the editor's own, so it is one
    // step its undo takes back, and the textarea hears it as typing.
    if (_mdLive && _mdLiveIsOn()) {
      _mdLive.replaceRange(from, to, text);
      _mdLive.focus();
      return;
    }
    ta.focus();
    ta.selectionStart = from;
    ta.selectionEnd = to;
    const before = ta.value;
    let ok = false;
    try { ok = document.execCommand('insertText', false, text); } catch (_) { ok = false; }
    // execCommand('insertText') keeps native undo working. It silently no-ops on
    // some mobile browsers though — so ONLY when it changed nothing do we splice
    // the value directly (using the pre-edit value + original range, so we never
    // double-insert). execCommand fires its own input event; the splice path
    // dispatches one manually.
    if (!ok && ta.value === before) {
      ta.value = before.slice(0, from) + text + before.slice(to);
      ta.selectionStart = ta.selectionEnd = from + text.length;
      ta.dispatchEvent(new Event('input', { bubbles: true }));
    }
  }

  /** Toggle inline wrap markers (**, *, ~~, `) */
  function _applyWrapToggle(ta, before, sel, after, start, end, mark, action) {
    const mLen = mark.length;

    // Case 1: selection is wrapped inside — e.g. selected "**bold**" → unwrap to "bold"
    if (sel.startsWith(mark) && sel.endsWith(mark) && sel.length > mLen * 2) {
      const inner = sel.slice(mLen, -mLen);
      _replaceRange(ta, start, end, inner);
      ta.selectionStart = start;
      ta.selectionEnd = start + inner.length;
      return;
    }

    // Case 2: markers are outside selection — e.g. **|bold|** → unwrap
    if (before.endsWith(mark) && after.startsWith(mark)) {
      _replaceRange(ta, start - mLen, end + mLen, sel);
      ta.selectionStart = start - mLen;
      ta.selectionEnd = end - mLen;
      return;
    }

    // Case 3: wrap — add markers. With no selection, insert empty markers and
    // drop the cursor between them (don't inject the action name as text).
    const inner = sel;
    const wrapped = mark + inner + mark;
    _replaceRange(ta, start, end, wrapped);
    ta.selectionStart = start + mLen;
    ta.selectionEnd = start + mLen + inner.length;
  }

  /** Toggle line prefix (headings, quotes, lists) */
  // The block-level tag (h1/h2/h3/pre/p/…) containing the current selection in
  // a contenteditable root — used to decide whether a heading toggle should
  // apply or revert.
  function _currentBlockTag(root) {
    const sel = window.getSelection();
    if (!sel || !sel.rangeCount) return '';
    let node = sel.getRangeAt(0).startContainer;
    if (node.nodeType === 3) node = node.parentNode;
    while (node && node !== root) {
      const tag = node.tagName && node.tagName.toLowerCase();
      if (tag && /^(h1|h2|h3|h4|h5|h6|p|div|pre|blockquote|li)$/.test(tag)) return tag;
      node = node.parentNode;
    }
    return '';
  }

  // Heading toggle for the markdown textarea: strips any existing leading
  // `#{1,6} `, then removes it (toggle off) if it was the same level, or applies
  // the new level otherwise.
  function _applyHeadingToggle(ta, caret, prefix) {
    const val = ta.value;
    const lineStart = val.lastIndexOf('\n', caret - 1) + 1;
    const nlIdx = val.indexOf('\n', caret);
    const lineEnd = nlIdx === -1 ? val.length : nlIdx;
    const line = val.substring(lineStart, lineEnd);
    const m = line.match(/^(#{1,6}) /);
    let newLine;
    if (m && m[1].length === prefix.trim().length) {
      newLine = line.slice(m[0].length);            // same level → toggle off
    } else if (m) {
      newLine = prefix + line.slice(m[0].length);   // different level → switch
    } else {
      newLine = prefix + line;                       // none → add
    }
    _replaceRange(ta, lineStart, lineEnd, newLine);
    const delta = newLine.length - line.length;
    const pos = Math.max(lineStart, caret + delta);
    ta.selectionStart = ta.selectionEnd = pos;
    ta.focus();
  }

  function _applyLinePrefixToggle(ta, start, end, prefix) {
    const val = ta.value;
    const sel = val.substring(start, end);
    const lineStart = val.lastIndexOf('\n', start - 1) + 1;

    if (sel) {
      // Multi-line: toggle prefix on each line
      const lines = sel.split('\n');
      const nonEmpty = lines.filter(l => l.trim());
      const allPrefixed = nonEmpty.length > 0 && nonEmpty.every(l => l.startsWith(prefix));
      const result = allPrefixed
        ? lines.map(l => l.startsWith(prefix) ? l.slice(prefix.length) : l).join('\n')
        : lines.map(l => l.trim() ? prefix + l : l).join('\n');
      _replaceRange(ta, start, end, result);
      ta.selectionStart = start;
      ta.selectionEnd = start + result.length;
    } else {
      // No selection: toggle prefix on the current line
      const lineBefore = val.substring(lineStart, start);

      if (lineBefore.startsWith(prefix)) {
        // Remove prefix
        _replaceRange(ta, lineStart, lineStart + prefix.length, '');
      } else {
        // Add prefix at line start
        _replaceRange(ta, lineStart, lineStart, prefix);
      }
    }
  }

  /** Toggle ordered list with incrementing numbers */
  function _applyOrderedList(ta, start, end) {
    const val = ta.value;
    const sel = val.substring(start, end);
    const lineStart = val.lastIndexOf('\n', start - 1) + 1;

    if (sel) {
      const lines = sel.split('\n');
      const nonEmpty = lines.filter(l => l.trim());
      const allNumbered = nonEmpty.length > 0 && nonEmpty.every(l => /^\d+\.\s/.test(l));
      const result = allNumbered
        ? lines.map(l => l.replace(/^\d+\.\s/, '')).join('\n')
        : (() => { let n = 0; return lines.map(l => l.trim() ? `${++n}. ${l}` : l).join('\n'); })();
      _replaceRange(ta, start, end, result);
      ta.selectionStart = start;
      ta.selectionEnd = start + result.length;
    } else {
      const lineBefore = val.substring(lineStart, start);
      if (/^\d+\.\s/.test(lineBefore)) {
        const prefixLen = lineBefore.match(/^\d+\.\s/)[0].length;
        _replaceRange(ta, lineStart, lineStart + prefixLen, '');
      } else {
        // Find the previous numbered line to continue the sequence
        const prevText = val.substring(0, lineStart);
        const prevMatch = prevText.match(/(\d+)\.\s[^\n]*\n$/);
        const num = prevMatch ? parseInt(prevMatch[1]) + 1 : 1;
        _replaceRange(ta, lineStart, lineStart, `${num}. `);
      }
    }
  }


  // ── `B2481`: the writing ribbon ──

  /**
   * The edit a ribbon action makes, worked out by `mdRibbon.js` from the text
   * and the selection. `undefined` means the action is not the ribbon's;
   * `null` means there is nothing to change.
   */
  function _ribbonEdit(action, val, start, end, sel) {
    if (action.startsWith('style:')) return mdRibbon.setBlockStyle(val, start, end, action.slice(6));
    if (action.startsWith('table:')) {
      const m = /^table:(\d+)x(\d+)$/.exec(action);
      return m ? mdRibbon.insertTable(val, end, Number(m[1]), Number(m[2])) : null;
    }
    switch (action) {
      case 'indent': return mdRibbon.shiftIndent(val, start, end, 1);
      case 'outdent': return mdRibbon.shiftIndent(val, start, end, -1);
      case 'clear': {
        if (!sel) return null;
        const insert = mdRibbon.clearInline(sel);
        return insert === sel ? null : { from: start, to: end, insert, selFrom: start, selTo: start + insert.length };
      }
      case 'math': {
        // A selected formula goes inside the new block, in place of itself.
        const ed = mdRibbon.insertMath(val.slice(0, start) + val.slice(end), start, sel);
        return { ...ed, to: end };
      }
      case 'diagram': return mdRibbon.insertDiagram(val, end);
      case 'footnote': return mdRibbon.insertFootnote(val, end);
      default: return undefined;
    }
  }

  /** Apply a ribbon edit through the toolbar's one undoable path. */
  function _applyTextEdit(ta, ed) {
    _replaceRange(ta, ed.from, ed.to, ed.insert);
    ta.selectionStart = ed.selFrom;
    ta.selectionEnd = ed.selTo;
    _syncRibbonState();
  }

  function _ribbonShown() {
    const r = document.getElementById('doc-md-ribbon');
    return !!(r && r.style.display !== 'none');
  }

  /** The paragraph kind at the cursor, as the Style menu names it. */
  function _ribbonBlockKind() {
    const ta = document.getElementById('doc-editor-textarea');
    return ta ? mdRibbon.blockStyleAt(ta.value, ta.selectionStart) : 'p';
  }

  /** Show the ribbon on a markdown document being written, and hide it otherwise. */
  function _syncMdRibbon(on) {
    const ribbon = document.getElementById('doc-md-ribbon');
    const toolbar = document.getElementById('doc-md-toolbar');
    if (!ribbon) return;
    const was = ribbon.style.display !== 'none';
    ribbon.style.display = on ? '' : 'none';
    if (toolbar) toolbar.classList.toggle('has-ribbon', !!on);
    if (!on) { _hideSelBar(); _closeSlash(); }   // `B2484`: nothing floats over Preview
    if (on) _syncRibbonState();
    if (was !== !!on && toolbar && toolbar._syncOverflow) requestAnimationFrame(toolbar._syncOverflow);
  }

  // Light the buttons that match the text at the cursor, name its paragraph
  // style, and count the words: once a frame at most.
  let _ribbonFrame = 0;
  function _syncRibbonState() {
    if (_ribbonFrame) return;
    _ribbonFrame = requestAnimationFrame(() => {
      _ribbonFrame = 0;
      if (!_ribbonShown()) return;
      const ribbon = document.getElementById('doc-md-ribbon');
      const ta = document.getElementById('doc-editor-textarea');
      if (!ribbon || !ta) return;
      const text = ta.value;
      const a = ta.selectionStart;
      const b = ta.selectionEnd;
      const kind = mdRibbon.blockStyleAt(text, a);
      const marks = mdRibbon.inlineMarksAt(text, a);
      const name = ribbon.querySelector('.md-ribbon-style-name');
      if (name) name.textContent = mdRibbon.styleName(kind);
      for (const btn of ribbon.querySelectorAll('[data-md]')) {
        const md = btn.dataset.md;
        const on = marks.has(md) || (md === kind && ['ul', 'ol', 'check', 'quote'].includes(md));
        btn.classList.toggle('is-active', on);
        btn.setAttribute('aria-pressed', on ? 'true' : 'false');
      }
      const count = document.getElementById('doc-md-ribbon-count');
      if (count) {
        const all = mdRibbon.countWords(text);
        const words = (n) => `${n.toLocaleString()} ${n === 1 ? 'word' : 'words'}`;
        if (b > a) {
          const part = mdRibbon.countWords(text.slice(a, b));
          count.textContent = `${part.words.toLocaleString()} of ${words(all.words)}`;
        } else {
          count.textContent = all.words ? `${words(all.words)} \u00b7 ${all.minutes} min read` : '';
        }
        count.title = `${all.chars.toLocaleString()} characters`;
      }
    });
  }

  /** The Table button's size grid: hover to size it, click to insert. */
  function _fillTablePicker(menu) {
    const ROWS = 6;
    const COLS = 6;
    menu.classList.add('md-table-picker');
    const label = document.createElement('div');
    label.className = 'md-table-picker-label';
    label.textContent = 'Table size';
    const grid = document.createElement('div');
    grid.className = 'md-table-picker-grid';
    grid.style.gridTemplateColumns = `repeat(${COLS}, 18px)`;
    const mark = (r, c) => {
      for (const cell of grid.children) {
        cell.classList.toggle('on', Number(cell.dataset.r) <= r && Number(cell.dataset.c) <= c);
      }
      label.textContent = r ? `${c} \u00d7 ${r} table` : 'Table size';
    };
    for (let r = 1; r <= ROWS; r++) {
      for (let c = 1; c <= COLS; c++) {
        const cell = document.createElement('button');
        cell.type = 'button';
        cell.className = 'md-table-picker-cell';
        cell.dataset.r = String(r);
        cell.dataset.c = String(c);
        // Rows counted with the header, as the grid shows them.
        cell.setAttribute('aria-label', `${c} columns by ${r} rows`);
        cell.addEventListener('mouseenter', () => mark(r, c));
        cell.addEventListener('focus', () => mark(r, c));
        cell.addEventListener('mousedown', (ev) => ev.preventDefault());
        cell.addEventListener('click', (ev) => {
          ev.stopPropagation();
          menu.remove();
          applyMdFormat(`table:${Math.max(1, r - 1)}x${c}`);
        });
        grid.appendChild(cell);
      }
    }
    grid.addEventListener('mouseleave', () => mark(0, 0));
    menu.append(label, grid);
  }


  // ── `B2482`: the writing assistant ──

  let _assistBusy = null;   // { controller, docId } while a request runs

  /** The assistant's menu: a field for any instruction, then the usual asks. */
  /**
   * `B2487`. The outline: every heading, indented by level, the one the caret
   * is in marked. A row jumps there; its arrows move the whole section (its
   * subsections with it) past the neighbour at the same level, as one undoable
   * edit, and the menu stays open so a section can be moved more than once.
   */
  function _fillOutlineMenu(menu) {
    menu.classList.add('md-outline-menu');
    const ta = document.getElementById('doc-editor-textarea');
    const draw = () => {
      menu.replaceChildren();
      const text = ta ? ta.value : '';
      const outline = mdOutline.outlineOf(text);
      if (!outline.length) {
        // The outline is a list of headings, so its empty state is the shared one.
        uiModule.renderEmptyState(menu, {
          kind: 'empty', icon: null, title: 'No headings yet',
          message: 'Choose a heading from the Paragraph style menu and it will show here.',
        });
        return;
      }
      const cur = mdOutline.currentHeading(outline, ta.selectionStart);
      const top = Math.min(...outline.map((h) => h.level));
      outline.forEach((h, i) => {
        const row = document.createElement('div');
        row.className = 'md-outline-row';
        row.style.setProperty('--md-outline-depth', String(h.level - top));
        if (i === cur) row.classList.add('is-current');
        const go = document.createElement('button');
        go.type = 'button';
        go.className = 'doc-overflow-item md-outline-go';
        go.textContent = h.text;
        go.title = 'Go to ' + h.text;
        go.addEventListener('mousedown', (ev) => ev.preventDefault());
        go.addEventListener('click', (ev) => {
          ev.stopPropagation();
          menu.remove();
          _outlineJump(ta, h.from);
        });
        row.appendChild(go);
        [['up', -1, 'Move this section up', '\u2191'], ['down', 1, 'Move this section down', '\u2193']].forEach(([name, dir, label, face]) => {
          const b = document.createElement('button');
          b.type = 'button';
          b.className = 'md-outline-move md-outline-' + name;
          b.textContent = face;
          b.title = label;
          b.setAttribute('aria-label', label + ': ' + h.text);
          const move = mdOutline.moveSection(text, outline, i, dir);
          b.disabled = !move;
          b.addEventListener('mousedown', (ev) => ev.preventDefault());
          b.addEventListener('click', (ev) => {
            ev.stopPropagation();
            if (!move) return;
            _replaceRange(ta, move.from, move.to, move.insert);
            ta.setSelectionRange(move.selFrom, move.selFrom);
            requestAnimationFrame(draw);
          });
          row.appendChild(b);
        });
        menu.appendChild(row);
      });
    };
    draw();
  }

  /**
   * `B2488`. The Comments menu: a box to comment on the selected words, then
   * the document's comments, open ones first in the order their words come.
   * A comment's words go to them; Resolve keeps it out of the way without
   * losing it. Comments live beside the document, so they never reach its
   * text, an export or the assistant.
   */
  function _fillCommentsMenu(menu) {
    menu.classList.add('md-comments-menu');
    const ta = document.getElementById('doc-editor-textarea');
    const note = (text, cls = 'md-comments-empty') => {
      const d = document.createElement('div');
      d.className = cls;
      d.textContent = text;
      return d;
    };
    const docId = activeDocId;
    if (!ta || !docId) {
      menu.appendChild(note('Open a saved document to comment on it.'));
      return;
    }
    const api = mdComments.commentsApi(API_BASE, docId);
    const toast = (msg) => uiModule?.showToast?.(msg);
    const a = ta.selectionStart;
    const b = ta.selectionEnd;
    // `B2557`: on a shared document, a viewer reads the comments only.
    const role = docs.get(docId)?.shared?.role || 'owner';
    const mayComment = role !== 'viewer';
    const list = document.createElement('div');
    list.className = 'md-comments-list';
    let showResolved = false;

    if (!mayComment) {
      menu.appendChild(note('You can read the comments. Ask the owner if you need to add one.', 'md-comments-hint'));
    } else if (b > a && ta.value.slice(a, b).trim()) {
      const anchor = mdComments.anchorOf(ta.value, a, b);
      const form = document.createElement('form');
      form.className = 'md-comment-new';
      const quote = note('“' + mdComments.snippet(anchor.quote, 90) + '”', 'md-comment-quote');
      const field = document.createElement('textarea');
      field.className = 'md-comment-input';
      field.rows = 3;
      field.maxLength = 4000;
      field.placeholder = 'Write a comment on these words';
      field.setAttribute('aria-label', field.placeholder);
      const save = document.createElement('button');
      save.type = 'submit';
      save.className = 'md-comment-save';
      save.textContent = 'Comment';
      form.append(quote, field, save);
      offerMentions(field);   // `B2557`: "@name" tells that person
      form.addEventListener('submit', (ev) => {
        ev.preventDefault();
        const body = field.value.trim();
        if (!body || save.disabled) return;
        save.disabled = true;
        api.create(anchor, body)
          .then(() => { form.remove(); load(); })
          .catch((err) => toast(err.message))
          .finally(() => { save.disabled = false; });
      });
      field.addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey)) { ev.preventDefault(); form.requestSubmit(); }
      });
      menu.appendChild(form);
      setTimeout(() => field.focus({ preventScroll: true }), 0);
    } else {
      menu.appendChild(note('Select words in the document to comment on them.', 'md-comments-hint'));
    }
    menu.appendChild(list);

    const button = (label, cls, onClick) => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = cls;
      btn.textContent = label;
      btn.addEventListener('mousedown', (ev) => ev.preventDefault());
      btn.addEventListener('click', (ev) => { ev.stopPropagation(); onClick(btn); });
      return btn;
    };
    // `B2557`: one line saying who wrote it, grayed once they can no longer
    // open the document (they left, or it was taken back from them).
    const byline = (c) => {
      const by = note(c.author || 'Someone', 'md-comment-by' + (c.author_left ? ' is-left' : ''));
      if (c.author_left) by.title = 'No longer has this document';
      return by;
    };
    const drawOne = (c, isReply) => {
      const row = document.createElement('div');
      row.className = 'md-comment' + (c.resolved ? ' is-resolved' : '') + (isReply ? ' is-reply' : '');
      if (!isReply && c.quote) {
        const go = button('“' + mdComments.snippet(c.quote) + '”', 'md-comment-go', () => {
          const at = mdComments.locate(ta.value, c);
          if (!at) {
            go.title = 'The words this comment was on have changed.';
            row.classList.add('is-detached');
            toast('The words this comment was on are no longer in the document.');
            return;
          }
          menu.remove();
          _selectAndShow(ta, at.from, at.to);
          if (at.moved && mayComment) {
            const fresh = mdComments.anchorOf(ta.value, at.from, at.to);
            api.update(c.id, fresh).catch(() => { /* a stale position still finds its words */ });
          }
        });
        go.title = 'Go to these words';
        row.appendChild(go);
      }
      const body = note(c.body, 'md-comment-body');
      row.append(byline(c), body);
      const acts = document.createElement('div');
      acts.className = 'md-comment-actions';
      if (c.may_reply) {
        acts.appendChild(button('Reply', 'md-comment-act', () => {
          if (row.querySelector('.md-comment-reply')) return;
          const form = document.createElement('form');
          form.className = 'md-comment-new md-comment-reply';
          const field = document.createElement('textarea');
          field.className = 'md-comment-input';
          field.rows = 2;
          field.maxLength = 4000;
          field.placeholder = 'Reply';
          field.setAttribute('aria-label', 'Reply to this comment');
          const send = document.createElement('button');
          send.type = 'submit';
          send.className = 'md-comment-save';
          send.textContent = 'Reply';
          form.append(field, send);
          form.addEventListener('submit', (ev) => {
            ev.preventDefault();
            const text = field.value.trim();
            if (!text || send.disabled) return;
            send.disabled = true;
            api.reply(c.id, text).then(load).catch((err) => { send.disabled = false; toast(err.message); });
          });
          field.addEventListener('keydown', (ev) => {
            if (ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey)) { ev.preventDefault(); form.requestSubmit(); }
          });
          offerMentions(field);
          row.appendChild(form);
          field.focus({ preventScroll: true });
        }));
      }
      if (c.may_edit) {
        // Its words are its author's: Edit turns them into a box, Save keeps it.
        let field = null;
        acts.appendChild(button('Edit', 'md-comment-act', (btn) => {
          if (!field) {
            field = document.createElement('textarea');
            field.className = 'md-comment-input';
            field.rows = 3;
            field.maxLength = 4000;
            field.value = c.body;
            field.setAttribute('aria-label', 'Edit the comment');
            offerMentions(field);
            body.replaceWith(field);
            btn.textContent = 'Save';
            field.focus({ preventScroll: true });
            return;
          }
          const text = field.value.trim();
          if (!text || btn.disabled) return;
          btn.disabled = true;
          api.update(c.id, { body: text }).then(load).catch((err) => { btn.disabled = false; toast(err.message); });
        }));
      }
      if (c.may_resolve) {
        acts.appendChild(button(c.resolved ? 'Reopen' : 'Resolve', 'md-comment-act', (btn) => {
          btn.disabled = true;
          api.update(c.id, { resolved: !c.resolved }).then(load).catch((err) => { btn.disabled = false; toast(err.message); });
        }));
      }
      if (c.may_delete) {
        acts.appendChild(button('Delete', 'md-comment-act md-comment-delete', (btn) => {
          btn.disabled = true;
          api.remove(c.id).then(load).catch((err) => { btn.disabled = false; toast(err.message); });
        }));
      }
      if (acts.childElementCount) row.appendChild(acts);
      return row;
    };
    const draw = (comments) => {
      list.replaceChildren();
      // Each thread: its first comment, then the replies under it.
      const threads = [];
      for (const c of comments) {
        if (!c.reply_to) threads.push({ root: c, replies: [] });
        else if (threads.length && threads[threads.length - 1].root.id === c.reply_to) threads[threads.length - 1].replies.push(c);
      }
      const open = threads.filter((t) => !t.root.resolved);
      const done = threads.filter((t) => t.root.resolved);
      if (!threads.length) list.appendChild(note('No comments yet.'));
      else if (!open.length && !showResolved) list.appendChild(note('Every comment is resolved.'));
      for (const t of showResolved ? threads : open) {
        const thread = document.createElement('div');
        thread.className = 'md-comment-thread';
        thread.appendChild(drawOne(t.root, false));
        for (const r of t.replies) thread.appendChild(drawOne(r, true));
        list.appendChild(thread);
      }
      if (done.length) {
        list.appendChild(button(showResolved ? 'Hide resolved' : `Show resolved (${done.length})`, 'md-comments-toggle', () => {
          showResolved = !showResolved;
          draw(comments);
        }));
      }
    };
    const load = () => api.list().then(draw).catch((err) => {
      list.replaceChildren(note('Could not load the comments: ' + err.message));
    });
    load();
  }

  /** Select `from`..`to` in the editor and bring it into view. */
  function _selectAndShow(ta, from, to) {
    ta.focus({ preventScroll: true });
    ta.setSelectionRange(from, to);
    const linesBefore = ta.value.slice(0, from).split('\n').length;
    const lineH = parseFloat(getComputedStyle(ta).lineHeight) || 18;
    ta.scrollTop = Math.max(0, (linesBefore - 3) * lineH);
  }

  /** Put the caret on a heading and bring it into view. */
  function _outlineJump(ta, at) {
    if (ta) _selectAndShow(ta, at, at);
  }


  function _fillAssistMenu(menu) {
    menu.classList.add('md-assist-menu');
    const ta = document.getElementById('doc-editor-textarea');
    const hasSel = !!(ta && ta.selectionEnd > ta.selectionStart);
    const run = (action, opts = {}) => { menu.remove(); _runAssist(action, opts); };

    const form = document.createElement('form');
    form.className = 'md-assist-ask';
    const field = document.createElement('input');
    field.type = 'text';
    field.className = 'md-assist-input';
    field.placeholder = hasSel ? 'Tell the assistant what to do with the selection' : 'Tell the assistant what to write here';
    field.setAttribute('aria-label', field.placeholder);
    field.maxLength = 1000;
    form.appendChild(field);
    form.addEventListener('submit', (ev) => {
      ev.preventDefault();
      const instruction = field.value.trim();
      if (instruction) run('custom', { instruction });
    });
    menu.appendChild(form);
    setTimeout(() => field.focus({ preventScroll: true }), 0);

    const item = (label, onPick, disabled = false) => {
      const it = document.createElement('button');
      it.type = 'button';
      it.className = 'doc-overflow-item';
      it.textContent = label;
      it.disabled = disabled;
      it.addEventListener('mousedown', (ev) => ev.preventDefault());
      it.addEventListener('click', (ev) => { ev.stopPropagation(); if (!it.disabled) onPick(); });
      return it;
    };
    if (!hasSel) {
      const hint = document.createElement('div');
      hint.className = 'md-assist-hint';
      hint.textContent = 'Select text to rewrite it, or continue from the cursor.';
      menu.appendChild(hint);
    }
    for (const a of mdRibbon.ASSIST_ACTIONS) {
      menu.appendChild(item(a.label, () => run(a.action), a.needs && !hasSel));
    }
    const label = (t) => { const d = document.createElement('div'); d.className = 'md-assist-label'; d.textContent = t; return d; };
    menu.appendChild(label('Change tone'));
    const tones = document.createElement('div');
    tones.className = 'md-assist-chips';
    for (const tone of mdRibbon.ASSIST_TONES) {
      const chip = item(tone[0].toUpperCase() + tone.slice(1), () => run('tone', { tone }), !hasSel);
      chip.className = 'md-assist-chip';
      tones.appendChild(chip);
    }
    menu.appendChild(tones);
    menu.appendChild(label('Translate to'));
    const tr = document.createElement('select');
    tr.className = 'md-assist-select';
    tr.disabled = !hasSel;
    tr.setAttribute('aria-label', 'Translate the selection to');
    tr.innerHTML = '<option value="">Choose a language</option>';
    for (const lang of mdRibbon.ASSIST_LANGUAGES) {
      const o = document.createElement('option');
      o.value = lang;
      o.textContent = lang;
      tr.appendChild(o);
    }
    tr.addEventListener('change', () => { if (tr.value) run('translate', { language: tr.value }); });
    menu.appendChild(tr);
  }

  /** Show the assistant's state on the ribbon: busy, with a way to stop. */
  function _setAssistBusy(busy) {
    const btn = document.querySelector('#doc-md-ribbon [data-dd="assist"]');
    if (btn) {
      btn.classList.toggle('is-busy', !!busy);
      btn.setAttribute('aria-busy', busy ? 'true' : 'false');
    }
    const stop = document.getElementById('doc-md-ribbon-stop');
    if (stop) stop.style.display = busy ? '' : 'none';
  }

  /**
   * Ask the assistant, then show its answer in the diff review: nothing in
   * the document changes until the writer accepts it there.
   */
  async function _runAssist(action, opts = {}) {
    const ta = document.getElementById('doc-editor-textarea');
    const docId = activeDocId;
    if (!ta || !docId || _assistBusy) return;
    if (_diffModeActive) {
      uiModule?.showToast?.('Finish reviewing the changes on screen first.');
      return;
    }
    const text = ta.value;
    // `B2483`: a section command names its own span; otherwise the selection.
    const { span, ...ask } = opts;
    const start = span ? span[0] : ta.selectionStart;
    const end = span ? span[1] : ta.selectionEnd;
    const controller = new AbortController();
    _hideSelBar();
    _assistBusy = { controller, docId };
    _setAssistBusy(true);
    try {
      const r = await fetch(`${API_BASE}/api/document/${encodeURIComponent(docId)}/assist`, {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action, text, start, end, ...ask }),
        signal: controller.signal,
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) {
        uiModule?.showToast?.(j.detail || `The assistant could not do that (${r.status}).`);
        return;
      }
      // The writer may have moved on while the model wrote: the answer is
      // for the text that was sent, and only that text.
      if (activeDocId !== docId || ta.value !== text) {
        uiModule?.showToast?.('The document changed while the assistant was writing, so nothing was changed. Try again.');
        return;
      }
      if (typeof j.proposed !== 'string' || j.proposed === text) {
        uiModule?.showToast?.('The assistant suggested no change.');
        return;
      }
      enterDiffMode(text, j.proposed);
    } catch (e) {
      if (e && e.name === 'AbortError') uiModule?.showToast?.('Stopped.');
      else uiModule?.showToast?.('The assistant could not be reached. Check your connection and try again.');
    } finally {
      _assistBusy = null;
      _setAssistBusy(false);
    }
  }

  function _stopAssist() {
    if (_assistBusy) _assistBusy.controller.abort();
  }

  /** Open the assistant's menu from the keyboard (Ctrl+J). */
  function _openAssistMenu() {
    if (!_ribbonShown()) return false;
    const btn = document.querySelector('#doc-md-ribbon [data-dd="assist"]');
    if (!btn) return false;
    _showMdDropdown(btn);
    return true;
  }


  // ── `B2483`: the slash menu ──

  let _slash = null;        // { from, to, items, index, el } while the menu shows
  let _slashPrevLen = -1;   // the text's length at the last look, to tell typing from a paste
  let _slashRaf = 0;

  /** Where the caret at `pos` is on screen, in either editor. */
  function _caretRect(ta, pos) {
    if (_mdLive && _mdLiveIsOn()) {
      const c = _mdLive.view.coordsAtPos(pos);
      if (c) return { left: c.left, top: c.top, bottom: c.bottom };
    }
    // Source: measure in a copy of the textarea that wraps the same way.
    const cs = getComputedStyle(ta);
    const m = document.createElement('div');
    for (const k of ['boxSizing', 'width', 'paddingTop', 'paddingRight', 'paddingBottom', 'paddingLeft',
      'borderTopWidth', 'borderRightWidth', 'borderBottomWidth', 'borderLeftWidth', 'fontFamily',
      'fontSize', 'fontWeight', 'fontStyle', 'letterSpacing', 'lineHeight', 'tabSize', 'textIndent',
      'wordSpacing', 'textTransform']) m.style[k] = cs[k];
    Object.assign(m.style, { position: 'absolute', visibility: 'hidden', whiteSpace: 'pre-wrap',
      overflowWrap: 'break-word', top: '0', left: '-9999px' });
    m.textContent = ta.value.slice(0, pos);
    const mark = document.createElement('span');
    mark.textContent = '​';
    m.appendChild(mark);
    document.body.appendChild(m);
    const r = ta.getBoundingClientRect();
    const top = r.top + mark.offsetTop - ta.scrollTop;
    const left = r.left + mark.offsetLeft - ta.scrollLeft;
    const h = mark.offsetHeight || parseFloat(cs.lineHeight) || 18;
    m.remove();
    return { left, top, bottom: top + h };
  }

  function _closeSlash() {
    if (!_slash) return;
    _slash.el.remove();
    _slash = null;
    document.removeEventListener('keydown', _slashKeys, true);
    document.removeEventListener('mousedown', _slashOutside, true);
  }

  function _slashOutside(e) {
    if (_slash && !_slash.el.contains(e.target)) _closeSlash();
  }

  /** Look at the text before the cursor: open, narrow or close the menu. */
  function _slashCheck() {
    cancelAnimationFrame(_slashRaf);
    _slashRaf = requestAnimationFrame(() => {
      const ta = document.getElementById('doc-editor-textarea');
      if (!ta) return _closeSlash();
      const len = ta.value.length;
      const grewByOne = len === _slashPrevLen + 1;
      _slashPrevLen = len;
      if (!_ribbonShown() || _diffModeActive || ta.selectionStart !== ta.selectionEnd) return _closeSlash();
      const q = mdSlash.slashQuery(ta.value, ta.selectionStart);
      // The menu opens on a slash just typed, never on one pasted in or
      // reached with the arrow keys; once open, it follows the typing.
      if (!q || (!_slash && (q.query !== '' || !grewByOne))) return _closeSlash();
      const items = mdSlash.filterSlash(q.query);
      if (!items.length) return _closeSlash();
      _showSlash(ta, q, items);
    });
  }

  function _showSlash(ta, q, items) {
    let el = _slash?.el;
    if (!el) {
      el = document.createElement('div');
      el.id = 'doc-slash-menu';
      el.className = 'doc-overflow-menu open md-slash-menu';
      el.setAttribute('role', 'listbox');
      el.setAttribute('aria-label', 'Insert');
      el.style.position = 'fixed';
      el.style.zIndex = String(topPortalZ());
      el.addEventListener('mousedown', (ev) => ev.preventDefault());
      document.body.appendChild(el);
      document.addEventListener('keydown', _slashKeys, true);
      document.addEventListener('mousedown', _slashOutside, true);
    }
    const prevId = _slash?.items[_slash.index]?.id;
    let index = Math.max(0, items.findIndex((c) => c.id === prevId));
    _slash = { from: q.from, to: q.to, items, index, el };
    el.textContent = '';
    items.forEach((c, i) => {
      const it = document.createElement('button');
      it.type = 'button';
      it.className = 'doc-overflow-item md-slash-item' + (i === index ? ' is-current' : '');
      it.setAttribute('role', 'option');
      it.setAttribute('aria-selected', i === index ? 'true' : 'false');
      const name = document.createElement('span');
      name.className = 'md-slash-name';
      name.textContent = c.label;
      const hint = document.createElement('span');
      hint.className = 'md-slash-hint';
      hint.textContent = c.hint;
      it.append(name, hint);
      it.addEventListener('click', (ev) => { ev.stopPropagation(); _slashPick(c); });
      el.appendChild(it);
    });
    const at = _caretRect(ta, q.from);
    const h = el.offsetHeight;
    const below = at.bottom + 4 + h <= window.innerHeight;
    el.style.top = Math.max(4, below ? at.bottom + 4 : at.top - 4 - h) + 'px';
    el.style.left = Math.max(4, Math.min(at.left, window.innerWidth - el.offsetWidth - 4)) + 'px';
    el.children[index]?.scrollIntoView({ block: 'nearest' });
  }

  function _slashKeys(e) {
    if (!_slash) return;
    const n = _slash.items.length;
    let move = 0;
    if (e.key === 'ArrowDown') move = 1;
    else if (e.key === 'ArrowUp') move = -1;
    else if (e.key === 'Enter' || e.key === 'Tab') {
      e.preventDefault();
      e.stopPropagation();
      _slashPick(_slash.items[_slash.index]);
      return;
    } else if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      _closeSlash();
      return;
    } else return;
    e.preventDefault();
    e.stopPropagation();
    _slash.index = (_slash.index + move + n) % n;
    _slash.el.querySelectorAll('.md-slash-item').forEach((it, i) => {
      it.classList.toggle('is-current', i === _slash.index);
      it.setAttribute('aria-selected', i === _slash.index ? 'true' : 'false');
    });
    _slash.el.children[_slash.index]?.scrollIntoView({ block: 'nearest' });
  }

  /** Take the typed `/word` out, then do what was picked, where it was typed. */
  function _slashPick(cmd) {
    const ta = document.getElementById('doc-editor-textarea');
    if (!_slash || !ta || !cmd) return _closeSlash();
    const { from, to } = _slash;
    _closeSlash();
    _replaceRange(ta, from, to, '');
    ta.selectionStart = ta.selectionEnd = from;
    _slashPrevLen = ta.value.length;
    if (cmd.md) {
      applyMdFormat(cmd.md);
    } else if (cmd.open === 'assist') {
      _openAssistMenu();
    } else if (cmd.assist && cmd.section) {
      const sec = mdSlash.sectionAt(ta.value, from);
      if (sec.to <= sec.from) { uiModule?.showToast?.('This section has nothing in it yet.'); return; }
      _runAssist(cmd.assist, { span: [sec.from, sec.to] });
    } else if (cmd.assist) {
      _runAssist(cmd.assist);
    } else if (cmd.insert === 'field') {
      _insertTemplateField(ta, from);
    } else if (cmd.insert) {
      _insertTemplateSnippet(ta, from, cmd.insert);   // `B2560`
    }
  }

  // ── `B2485`: templates ──

  /** The template each open document was opened to edit, by document id, so
   *  Save as template offers that name back: `{id, name, own}`. One that
   *  isn't the writer's own (`B2559`, a group's or everyone's they may
   *  change) is saved as its new version. */
  const _templateOf = new Map();

  /** Put a `{{Field}}` at `at`, with its name selected to type over. */
  function _insertTemplateField(ta, at) {
    _replaceRange(ta, at, at, '{{Field}}');
    try { ta.setSelectionRange(at + 2, at + 7); } catch (_) {}
  }

  /** `B2560`. An invoice number, line items with totals, or a signature
   *  line (`mdSlash.TEMPLATE_SNIPPETS`); a block starts on its own line. */
  function _insertTemplateSnippet(ta, at, which) {
    const snip = mdSlash.TEMPLATE_SNIPPETS[which];
    if (!snip) return;
    const lead = snip.block && at > 0 && ta.value[at - 1] !== '\n' ? '\n\n' : '';
    _replaceRange(ta, at, at, lead + snip.text);
    const start = at + lead.length;
    try {
      if (snip.select) ta.setSelectionRange(start + snip.select[0], start + snip.select[1]);
      else ta.setSelectionRange(start + snip.text.length, start + snip.text.length);
    } catch (_) {}
  }

  function _saveAsTemplate() {
    const ta = document.getElementById('doc-editor-textarea');
    const d = docs.get(activeDocId);
    return docTemplates.saveAsTemplate({
      apiBase: API_BASE,
      ui: uiModule,
      content: ta ? ta.value : (d?.content || ''),
      language: document.getElementById('doc-language-select')?.value || d?.language || 'markdown',
      title: d?.title || '',
      template: _templateOf.get(activeDocId) || null,
      layout: d?.layout || null,   // `B2558`
    });
  }

  /** Store `{title, content, language, layout}` as a new document and open it.
   *  `template_id` (`B2559`) names the template a copy was made from, whose
   *  locked parts the document then keeps. */
  async function _openAsNewDocument({ title, content, language, layout = null, template_id = null }, template = null) {
    const sid = sessionModule?.getCurrentSessionId?.() || null;
    try {
      const res = await fetch(`${API_BASE}/api/document`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({ session_id: sid, title: title || '', content: content || '', language: language || 'markdown', provenance: 'authored_here', layout, template_id }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const created = await res.json();
      if (!created || !created.id) throw new Error('missing id');
      if (template) _templateOf.set(created.id, template);
      addDocToTabs(created, sid);
      if (!isOpen) openPanel();
      switchToDoc(created.id);
    } catch (e) {
      console.error('Failed to open the template as a document:', e);
      uiModule?.showError?.('Could not create the document from that template.');
    }
  }

  function _openTemplates() {
    docTemplates.openTemplates({
      apiBase: API_BASE,
      ui: uiModule,
      zIndex: topPortalZ(),
      onCreate: (made) => _openAsNewDocument(made),
      onEdit: ({ id, own, name, content, language, layout }) => _openAsNewDocument({ title: name, content, language, layout }, { id, own, name }),
    });
  }

  // ── `B2484`: the bar over a selection ──

  let _selBar = null;
  let _selBarRaf = 0;

  function _hideSelBar() {
    if (_selBar) { _selBar.remove(); _selBar = null; }
  }

  /**
   * Once a selection settles (the mouse is up, or Shift and an arrow key are
   * let go), float the assistant's commonest asks just above it. Not on a
   * touch screen, where the system's own selection menu sits in that spot.
   */
  function _selBarCheck() {
    cancelAnimationFrame(_selBarRaf);
    _selBarRaf = requestAnimationFrame(() => {
      const ta = document.getElementById('doc-editor-textarea');
      const coarse = window.matchMedia?.('(pointer: coarse)').matches;
      if (!ta || coarse || !_ribbonShown() || _diffModeActive || _slash || _assistBusy
          || document.getElementById('doc-md-dd-menu')) return _hideSelBar();
      const { selectionStart: a, selectionEnd: b } = ta;
      if (b <= a || !ta.value.slice(a, b).trim()) return _hideSelBar();
      if (!_selBar) {
        _selBar = document.createElement('div');
        _selBar.id = 'doc-sel-bar';
        _selBar.className = 'md-sel-bar';
        _selBar.setAttribute('role', 'toolbar');
        _selBar.setAttribute('aria-label', 'Writing assistant');
        _selBar.style.position = 'fixed';
        _selBar.style.zIndex = String(topPortalZ());
        _selBar.addEventListener('mousedown', (ev) => ev.preventDefault());
        for (const it of mdRibbon.SELECTION_BAR) {
          const btn = document.createElement('button');
          btn.type = 'button';
          btn.className = 'md-sel-bar-btn';
          btn.textContent = it.label;
          btn.addEventListener('click', () => { _hideSelBar(); _runAssist(it.action); });
          _selBar.appendChild(btn);
        }
        const more = document.createElement('button');
        more.type = 'button';
        more.className = 'md-sel-bar-btn md-dd-toggle';
        more.dataset.dd = 'assist';
        more.title = 'More from the writing assistant (Ctrl+J)';
        more.textContent = 'Ask AI…';
        more.addEventListener('click', (ev) => { ev.stopPropagation(); _showMdDropdown(more); });
        _selBar.appendChild(more);
        // `B2488`: a remark on the selected words, kept beside the document.
        const note = document.createElement('button');
        note.type = 'button';
        note.className = 'md-sel-bar-btn md-dd-toggle';
        note.dataset.dd = 'comments';
        note.title = 'Comment on the selected words';
        note.textContent = 'Comment';
        note.addEventListener('click', (ev) => { ev.stopPropagation(); _showMdDropdown(note); });
        _selBar.appendChild(note);
        document.body.appendChild(_selBar);
      }
      const top = _caretRect(ta, a);
      const h = _selBar.offsetHeight;
      const above = top.top - h - 6 >= 4;
      const y = above ? top.top - h - 6 : _caretRect(ta, b).bottom + 6;
      _selBar.style.top = y + 'px';
      _selBar.style.left = Math.max(4, Math.min(top.left, window.innerWidth - _selBar.offsetWidth - 4)) + 'px';
    });
  }

  function initMdRibbon() {
    const ribbon = document.getElementById('doc-md-ribbon');
    if (!ribbon || ribbon._wired) return;
    ribbon._wired = true;
    // Keep the editor's focus and selection when a ribbon button is pressed.
    ribbon.addEventListener('mousedown', (e) => {
      if (e.target.closest('button')) e.preventDefault();
    });
    ribbon.addEventListener('click', (e) => {
      const dd = e.target.closest('.md-dd-toggle');
      if (dd) { e.preventDefault(); _showMdDropdown(dd); return; }
      const md = e.target.closest('[data-md]');
      if (md) { e.preventDefault(); applyMdFormat(md.dataset.md); return; }
      const act = e.target.closest('[data-ribbon]')?.dataset.ribbon;
      if (act === 'image') document.getElementById('md-toolbar-attach-btn')?.click();
      else if (act === 'find') document.getElementById('doc-find-btn')?.click();
      else if (act === 'stop') _stopAssist();
    });
    const ta = document.getElementById('doc-editor-textarea');
    if (ta) {
      for (const ev of ['input', 'keyup', 'mouseup', 'select', 'focus']) ta.addEventListener(ev, _syncRibbonState);
      // `B2483`: the slash menu follows the text in both editors (the Visual
      // view's typing reaches the textarea as input), and closes on a click.
      for (const ev of ['input', 'keyup', 'mouseup']) ta.addEventListener(ev, _slashCheck);
      // `B2484`: the selection bar shows once a selection settles and goes
      // the moment the writer types, clicks elsewhere or scrolls.
      for (const ev of ['keyup', 'mouseup']) ta.addEventListener(ev, _selBarCheck);
      ta.addEventListener('input', _hideSelBar);
      ta.addEventListener('scroll', _hideSelBar);
    }
    const live = document.getElementById('doc-md-live');
    if (live) {
      for (const ev of ['keyup', 'mouseup']) live.addEventListener(ev, _selBarCheck);
      live.addEventListener('scroll', _hideSelBar, true);
    }
    document.addEventListener('mousedown', (e) => {
      if (_selBar && !_selBar.contains(e.target)) _hideSelBar();
    }, true);
  }

  /** Wire up the markdown formatting toolbar */
  // Grouped formatting dropdown (headings / code / lists). Menu is appended to
  // <body> so the draggable panel's transform can't clip its fixed position.
  let _mdDdOpenedAt = 0;
  function _showMdDropdown(toggleBtn) {
    const kind = toggleBtn.dataset.dd;
    const now = Date.now();
    const existing = document.getElementById('doc-md-dd-menu');
    // Mobile fires a duplicate/ghost click right after the real one. If it lands
    // on the same toggle it would re-toggle the menu shut the instant it opened.
    // Ignore a same-kind re-invocation within 400ms so the menu stays up.
    if (existing && existing.dataset.dd === kind && (now - _mdDdOpenedAt) < 400) return;
    const prevKind = existing && existing.dataset.dd;
    if (existing) existing.remove();
    if (existing && prevKind === kind) return; // same toggle clicked → just close
    _mdDdOpenedAt = now;

    const groups = {
      heading: [['h1', 'Heading 1', 'H1'], ['h2', 'Heading 2', 'H2'], ['h3', 'Heading 3', 'H3']],
      code: [['code', 'Inline code', '`'], ['codeblock', 'Code block', '```']],
      list: [['ul', 'Bullet list', '•'], ['ol', 'Numbered list', '1.']],
      // `B2481`: the ribbon's paragraph styles, and its table-size grid.
      style: mdRibbon.STYLES.map(([md, label, ico]) => [md, label, ico]),
      table: [],
      assist: [],   // `B2482`: filled by _fillAssistMenu
      outline: [],  // `B2487`: filled by _fillOutlineMenu
      comments: [], // `B2488`: filled by _fillCommentsMenu
    };
    const items = groups[kind];
    if (!items) return;

    const rect = toggleBtn.getBoundingClientRect();
    const menu = document.createElement('div');
    menu.id = 'doc-md-dd-menu';
    menu.dataset.dd = kind;
    menu.className = 'doc-overflow-menu open';
    menu.style.position = 'fixed';
    menu.style.top = (rect.bottom + 4) + 'px';
    menu.style.left = rect.left + 'px';
    // `P3-18`: below the dock-chip floor (10030), so a long-pressed dock chip
    // covered this menu; and below a tool window raised past it.
    menu.style.zIndex = String(topPortalZ());
    if (kind === 'table') _fillTablePicker(menu);
    if (kind === 'assist') _fillAssistMenu(menu);
    if (kind === 'outline') _fillOutlineMenu(menu);
    if (kind === 'comments') _fillCommentsMenu(menu);
    const _curStyle = kind === 'style' ? _ribbonBlockKind() : '';
    items.forEach(([md, label, ico]) => {
      const it = document.createElement('button');
      it.className = 'doc-overflow-item';
      const icoSpan = document.createElement('span');
      icoSpan.className = 'md-dd-ico';
      icoSpan.textContent = ico;
      const lbl = document.createElement('span');
      lbl.textContent = label;
      it.append(icoSpan, lbl);
      if (_curStyle && md === 'style:' + _curStyle) it.classList.add('is-current');
      // Don't let the menu item steal focus from the editor (preserve selection).
      it.addEventListener('mousedown', (ev) => ev.preventDefault());
      it.addEventListener('click', (ev) => { ev.stopPropagation(); menu.remove(); applyMdFormat(md); });
      menu.appendChild(it);
    });
    document.body.appendChild(menu);

    const close = (ev) => {
      if (ev && ev.type === 'keydown') {
        if (ev.key !== 'Escape') return;
        ev.preventDefault();
        ev.stopPropagation();
        ev.stopImmediatePropagation?.();
      }
      if (ev && ev.type === 'click') {
        // Ignore the ghost/duplicate click mobile fires right after opening.
        if (Date.now() - _mdDdOpenedAt < 400) return;
        if (menu.contains(ev.target) || toggleBtn.contains(ev.target)) return;
      }
      // `B2482`: typing in the assistant's field raises a phone's keyboard,
      // which resizes the page; that is not a reason to close the menu.
      if (ev && (ev.type === 'resize' || ev.type === 'scroll') && menu.contains(document.activeElement)) return;
      menu.remove();
      document.removeEventListener('click', close, true);
      document.removeEventListener('keydown', close, true);
      window.removeEventListener('scroll', close, true);
      window.removeEventListener('resize', close, true);
    };
    setTimeout(() => {
      document.addEventListener('click', close, true);
      document.addEventListener('keydown', close, true);
      window.addEventListener('scroll', close, true);
      window.addEventListener('resize', close, true);
    }, 0);
  }

  function initMdToolbar() {
    const toolbar = document.getElementById('doc-md-toolbar');
    if (!toolbar) return;

    const itemsWrap = document.getElementById('md-toolbar-items');
    const overflowWrapper = document.getElementById('md-toolbar-overflow-wrapper');
    const overflowToggle = document.getElementById('md-toolbar-overflow-toggle');
    const overflowMenu = document.getElementById('md-toolbar-overflow-menu');

    // Click handler for format buttons + the grouped dropdown toggles. The menu
    // is appended to <body> (not nested in the toolbar) so the draggable panel's
    // CSS transform doesn't reparent its fixed positioning or clip it.
    // Keep the editor's focus + selection when a format button / dropdown
    // toggle is pressed. Without this the button steals focus on press, which
    // collapses the textarea selection (so B/I/S apply to nothing) and, on
    // mobile, drops the keyboard — whose viewport resize then instantly closes
    // any dropdown that just opened. Preventing the default mousedown keeps the
    // textarea focused, so formatting hits the live selection and menus stay up.
    toolbar.addEventListener('mousedown', (e) => {
      if (e.target.closest('[data-md], .md-dd-toggle, .emoji-picker-btn, .md-toolbar-attach-btn')) e.preventDefault();
    });

    toolbar.addEventListener('click', (e) => {
      const dd = e.target.closest('.md-dd-toggle');
      if (dd) { e.preventDefault(); _showMdDropdown(dd); return; }
      const btn = e.target.closest('[data-md]');
      if (!btn) return;
      e.preventDefault();
      applyMdFormat(btn.dataset.md);
    });

    // Undo is #doc-undo-btn — one button, moved into the action footer by the
    // pane builder. It already does everything this toolbar's own undo did,
    // plus the PDF-annotation undo and the mobile keyboard dismiss, so there
    // is no second undo control here.

    // Overflow collapse logic
    let _mdMenuOpen = false;
    // Horizontal-scroll affordance: the toolbar scrolls its icons; edge arrows
    // appear when there's more off either side and smoothly scroll to that edge.
    const scrollLeftBtn = document.getElementById('md-scroll-left');
    const scrollRightBtn = document.getElementById('md-scroll-right');
    function updateScrollArrows() {
      if (!itemsWrap || !scrollLeftBtn || !scrollRightBtn) return;
      const maxScroll = itemsWrap.scrollWidth - itemsWrap.clientWidth;
      const overflowing = maxScroll > 2;
      scrollLeftBtn.style.display = (overflowing && itemsWrap.scrollLeft > 1) ? 'flex' : 'none';
      scrollRightBtn.style.display = (overflowing && itemsWrap.scrollLeft < maxScroll - 1) ? 'flex' : 'none';
    }
    scrollLeftBtn?.addEventListener('click', () => itemsWrap.scrollTo({ left: 0, behavior: scrollBehavior() }));
    scrollRightBtn?.addEventListener('click', () => itemsWrap.scrollTo({ left: itemsWrap.scrollWidth, behavior: scrollBehavior() }));
    itemsWrap?.addEventListener('scroll', updateScrollArrows, { passive: true });
    if (itemsWrap) {
      let swipeStartX = 0;
      let swipeStartY = 0;
      let swipeStartScroll = 0;
      itemsWrap.addEventListener('touchstart', (e) => {
        const t = e.touches && e.touches[0];
        if (!t) return;
        swipeStartX = t.clientX;
        swipeStartY = t.clientY;
        swipeStartScroll = itemsWrap.scrollLeft;
      }, { passive: true });
      itemsWrap.addEventListener('touchend', (e) => {
        const t = e.changedTouches && e.changedTouches[0];
        if (!t) return;
        const dx = t.clientX - swipeStartX;
        const dy = t.clientY - swipeStartY;
        if (Math.abs(dx) < 42 || Math.abs(dx) < Math.abs(dy) * 1.4) return;
        const maxScroll = Math.max(0, itemsWrap.scrollWidth - itemsWrap.clientWidth);
        const page = Math.max(90, Math.round(itemsWrap.clientWidth * 0.75));
        const nextLeft = Math.max(0, Math.min(maxScroll, swipeStartScroll - Math.sign(dx) * page));
        itemsWrap.scrollTo({ left: nextLeft, behavior: scrollBehavior() });
      }, { passive: true });
    }
    if (window.ResizeObserver && itemsWrap) {
      new ResizeObserver(updateScrollArrows).observe(itemsWrap);
    }

    function syncMdOverflow() {
      if (overflowWrapper) overflowWrapper.style.display = 'none';
      updateScrollArrows();
    }

    function closeMdMenu() {
      _mdMenuOpen = false;
      if (overflowMenu) overflowMenu.classList.remove('open');
    }

    if (overflowToggle) {
      overflowToggle.addEventListener('click', (e) => {
        e.stopPropagation();
        _mdMenuOpen = !_mdMenuOpen;
        if (_mdMenuOpen) {
          document.body.appendChild(overflowMenu);
          const rect = overflowToggle.getBoundingClientRect();
          overflowMenu.style.position = 'fixed';
          overflowMenu.style.top = (rect.bottom + 2) + 'px';
          overflowMenu.style.right = (window.innerWidth - rect.right) + 'px';
          overflowMenu.style.left = 'auto';
        } else {
          overflowWrapper.appendChild(overflowMenu);
        }
        overflowMenu.classList.toggle('open', _mdMenuOpen);
      });
    }
    document.addEventListener('click', () => {
      if (_mdMenuOpen) { closeMdMenu(); overflowWrapper.appendChild(overflowMenu); }
    });

    // Re-check overflow on resize
    let _mdResizeTimer;
    window.addEventListener('resize', () => {
      clearTimeout(_mdResizeTimer);
      _mdResizeTimer = setTimeout(syncMdOverflow, 100);
    });

    // Show toolbar if language is already markdown
    const lang = document.getElementById('doc-language-select')?.value;
    if (lang === 'markdown') toolbar.style.display = '';

    // Initial sync after layout
    requestAnimationFrame(syncMdOverflow);
    // Expose for external calls (e.g. after fullscreen toggle)
    toolbar._syncOverflow = syncMdOverflow;
  }

  // The per-tab context menu (showDocTabMenu) and the footer Save/Export
  // split are the action surface now: the collapse-into-"…" overflow that
  // used to live in #doc-editor-actions had no markup left to collapse
  // (#doc-copy-btn / #doc-export-btn / #doc-save-btn / #doc-md-btn and the
  // .doc-collapsible-btn class are gone), no caller, and an undeclared
  // assignment that would have thrown under a module's strict mode. Removed.

  /** Divider drag to resize the editor pane */
  function initDividerDrag(divider, pane, isRight) {
    let dragging = false;
    divider.addEventListener('mousedown', (e) => {
      dragging = true;
      document.body.style.cursor = 'col-resize';
      document.body.style.userSelect = 'none';
      e.preventDefault();
    });
    document.addEventListener('mousemove', (e) => {
      if (!dragging) return;
      const width = isRight
        ? e.clientX
        : window.innerWidth - e.clientX;
      pane.style.width = Math.max(250, Math.min(width, window.innerWidth * 0.7)) + 'px';
      pane.style.flex = 'none';
    });
    document.addEventListener('mouseup', () => {
      if (dragging) {
        dragging = false;
        document.body.style.cursor = '';
        document.body.style.userSelect = '';
        // Re-sync highlighting and line numbers after resize
        syncHighlighting();
        const ta = document.getElementById('doc-editor-textarea');
        if (ta) updateLineNumbers(ta.value);
      }
    });
  }

  /** Close the editor panel */
  // When the doc panel is "tab/chevron down" minimized, it lives as a chip
  // in the bottom dock instead of a red toolbar indicator. We remember which
  // doc was active so the chip can restore it.
  let _minimizedDocId = null;

  function _ensureDocChipRegistered() {
    if (Modals.isRegistered('doc-panel')) return;
    Modals.register('doc-panel', {
      // The ✕ / drag-to-trash on the minimized chip is a real close — detach
      // the doc from the chat session so it doesn't reappear in that chat.
      closeFn: () => {
        // Content was already saved to the map when the panel was minimized,
        // so just detach (don't re-read the now-removed editor).
        const id = _minimizedDocId;
        _minimizedDocId = null;
        if (id) _detachDocFromSession(id);
      },
      restoreFn: () => {
        const id = _minimizedDocId;
        _minimizedDocId = null;
        // openPanel builds the pane shell; switchToDoc re-renders the
        // saved doc content into it (including PDF render-pages, syntax
        // highlighting, etc.). Without switchToDoc, the pane is empty.
        openPanel();
        if (id && docs.has(id)) {
          try { switchToDoc(id); } catch (e) { console.error('Restore doc failed:', e); }
        }
      },
    });
  }

  export function closePanel(direction) {
    if (isOpen && _pendingEdits()) {
      return _settleEdits().then(ok => ok && closePanel(direction));
    }
    _leaveDocumentOverlays();
    _viewTurn += 1;
    clearTimeout(_autoTitleDebounce);
    clearTimeout(_autoDetectDebounce);
    if (!isOpen) {
      if (direction !== 'down' && Modals.isRegistered('doc-panel')) {
        _minimizedDocId = null;
        _markDocVisibleState(_lastSessionId, 'closed');
        Modals.unregister('doc-panel');
      }
      return;
    }
    isOpen = false;
    _blankDoc = null;   // `P23-08`: an untyped blank editor leaves nothing behind
    // On touch, closing the doc should leave the keyboard DOWN. The tap blurs
    // the textarea (keyboard starts down), but a stray refocus during teardown
    // (the view behind regaining focus, etc.) was bouncing it back up. Blur any
    // focused field now and again after the close settles to keep it down.
    if (direction !== 'down' && (('ontouchstart' in window) || (navigator.maxTouchPoints || 0) > 0)) {
      const _dropKb = () => {
        const ae = document.activeElement;
        if (ae && (ae.tagName === 'INPUT' || ae.tagName === 'TEXTAREA')) { try { ae.blur(); } catch (_) {} }
      };
      _dropKb();
      requestAnimationFrame(_dropKb);
      setTimeout(_dropKb, 80);
    }
    // Save current state
    saveCurrentToMap();

    // A "down" close means minimize, not close. Register the chip and flip
    // the dock state to minimized so a chip appears at the bottom. Any
    // other direction is a real close — make sure any leftover chip from a
    // prior minimize cycle is cleared too.
    if (direction === 'down') {
      _minimizedDocId = activeDocId;
      _markDocVisibleState(_lastSessionId, 'minimized');
      _ensureDocChipRegistered();
      Modals.minimize('doc-panel');
    } else if (Modals.isRegistered('doc-panel')) {
      _minimizedDocId = null;
      _markDocVisibleState(_lastSessionId, 'closed');
      Modals.unregister('doc-panel');
    } else {
      _markDocVisibleState(_lastSessionId, 'closed');
    }

    const pane = document.getElementById('doc-editor-pane');
    const divider = document.getElementById('doc-divider');

    let finished = false;
    const _finishClose = () => {
      if (finished) return;
      finished = true;
      // If the panel was reopened during the slide-out animation (close →
      // reopen fast, e.g. close a draft then immediately compose a new one),
      // bail — otherwise this stale close strips doc-view after the new open
      // re-added it, and the fresh pane drops into the desktop split layout
      // (renders as a narrow "sidebar" on mobile).
      if (isOpen) { if (pane) pane.remove(); if (divider) divider.remove(); return; }
      document.body.classList.remove('doc-view');
      const container = document.getElementById('chat-container');
      if (container) container.style.display = '';
      if (pane) pane.remove();
      if (divider) divider.remove();
      activeDocId = null;
      const btn = document.getElementById('overflow-doc-btn');
      if (btn) btn.classList.remove('active');
      const docInd = document.getElementById('doc-indicator-btn');
      if (docInd) docInd.classList.remove('active');
      requestAnimationFrame(() => {
        const active = document.activeElement;
        if (isOpen || (active !== document.body && !active?.closest('.ck-pane[data-pane="doc"]'))
            || document.querySelector('dialog[open]')) return;
        const doors = ['.minimized-dock-chip[data-modal-id="doc-panel"] .minimized-dock-restore',
          '.minimized-dock-chip[data-modal-id="doclib-modal"] .minimized-dock-restore',
          '.ck-surf[data-surf="doc"]', '#rail-documents', '#tool-library-btn', '#hamburger-btn'];
        for (const selector of doors) {
          const door = document.querySelector(selector);
          const r = door?.getBoundingClientRect();
          if (!r?.width || !door.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2))) continue;
          door.focus({ preventScroll: true });
          break;
        }
      });
    };

    if (pane && scrollBehavior() !== 'auto') {
      // Determine slide direction
      let transform;
      if (direction === 'down') {
        // Full slide off-screen on mobile (sheet dismiss); small nudge on desktop.
        transform = window.innerWidth <= 768 ? 'translateY(100%)' : 'translateY(30px)';
      } else {
        const fromLeft = pane.classList.contains('doc-left');
        transform = fromLeft ? 'translateX(-40px)' : 'translateX(40px)';
      }
      pane.style.transition = 'transform 0.15s ease-in, opacity 0.1s ease-in';
      pane.style.transform = transform;
      pane.style.opacity = '0';
      if (divider) { divider.style.transition = 'opacity 0.1s ease-in'; divider.style.opacity = '0'; }
      pane.addEventListener('transitionend', _finishClose, { once: true });
      // Safety fallback
      setTimeout(_finishClose, 200);
    } else {
      _finishClose();
    }
  }

  /** Swap doc panel side (called when sidebar side changes) */
  export function swapSide() {
    if (!isOpen) return;
    const pane = document.getElementById('doc-editor-pane');
    const divider = document.getElementById('doc-divider');
    const container = document.getElementById('chat-container');
    if (!pane || !divider || !container) return;

    const sidebar = document.getElementById('sidebar');
    const isRight = sidebar && sidebar.classList.contains('right-side');

    if (isRight) {
      // Sidebar moved right → doc goes left (before chat)
      pane.classList.add('doc-left');
      container.parentNode.insertBefore(pane, container);
      container.parentNode.insertBefore(divider, container);
    } else {
      // Sidebar moved left → doc goes right (after chat)
      pane.classList.remove('doc-left');
      container.after(divider);
      divider.after(pane);
    }

    // Re-init divider drag for the new side
    initDividerDrag(divider, pane, isRight);
  }

  // ---- Document CRUD ----

  /** Create a new document for the current session */
  // Create a new blank document, reusing the current/last session or
  // auto-creating one. Same flow as the tab-bar "+" — the single entry point
  // the sidebar Library "+" should use too.
  //
  // `P23-08` (DOCS-M-2): no longer stores anything — it opens the blank editor
  // and the first keystroke stores the document (and, from the welcome
  // screen, the chat it needs). `createDocument` stays for a caller that has
  // content to store at once.
  export async function newDocument() {
    await _openBlankDocument();
  }

  export async function createDocument(sessionId) {
    if (_creatingDoc) return;
    _creatingDoc = true;
    // If the panel was in empty-state, the user may type into the editor
    // during the create round-trip — preserve that text into the new doc
    // instead of letting switchToDoc blank it.
    const wasEmpty = !activeDocId;
    try {
      const res = await fetch(`${API_BASE}/api/document`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({
          session_id: sessionId,
          title: '',
          content: '',
          language: 'markdown',
          provenance: 'authored_here',   // `B1325`: a blank page the person types into
        }),
      });
      if (!res.ok) throw new Error(`Document create failed: HTTP ${res.status}`);
      const doc = await res.json();
      if (!doc || !doc.id) throw new Error('Document create failed: missing id');
      addDocToTabs(doc, sessionId);
      if (!isOpen) openPanel();
      // Re-enable editor if it was in empty state
      let textarea = document.getElementById('doc-editor-textarea');
      if (textarea) {
        textarea.disabled = false;
        textarea.placeholder = 'Document content...';
      }
      // Capture text typed during the round-trip (only when starting from the
      // empty editor — don't steal another doc's content).
      const typed = (wasEmpty && textarea && textarea.value.trim()) ? textarea.value : '';
      switchToDoc(doc.id);
      if (typed) {
        textarea = document.getElementById('doc-editor-textarea');
        if (textarea) textarea.value = typed;
        const d = docs.get(doc.id);
        if (d) d.content = typed;
        syncHighlighting();
        clearTimeout(_autoSaveDebounce);
        _autoSaveDebounce = setTimeout(() => { saveDocument({ silent: true }); }, 800);
      }
      textarea = document.getElementById('doc-editor-textarea');
      if (textarea) textarea.focus();
    } catch (e) {
      console.error('Failed to create document:', e);
      if (uiModule) uiModule.showError('Failed to create document');
    } finally {
      _creatingDoc = false;
    }
  }

  /** Load an existing document into a tab */
  /** Inject a freshly-created doc dict (from a POST response) directly into
   * the tabs without re-fetching it via GET. Fixes a race where GET
   * /api/document/{id} can 404 right after a successful POST — we already
   * have the full doc payload from the create response, no need to round-trip.
   */
  export function injectFreshDoc(doc) {
    if (!doc || !doc.id) return;
    const sessionId = doc.session_id || _lastSessionId || null;
    if (doc.language === 'email') {
      doc._skipLocalDraftOnce = true;
      try {
        const fields = _parseEmailHeader(doc.current_content || doc.content || '');
        _clearEmailLocalDraft(fields.sourceUid, fields.sourceFolder, fields.inReplyTo);
      } catch (_) {}
    }
    addDocToTabs(doc, sessionId);
    // Use _ensureDocPaneMounted (not `if (!isOpen) openPanel()`): when a draft
    // is composed from the email modal, `isOpen` can be stale-true while the
    // actual pane was torn down — a bare openPanel() early-returns and the doc
    // mounts into a wrong/half-built pane (rendered as a narrow sidebar on
    // mobile instead of its own full-screen window). This remounts it cleanly.
    _ensureDocPaneMounted();
    // Defer to the next frame so the panel DOM exists before switchToDoc
    // populates it. Do not call switchToDoc synchronously here: it saves the
    // previously active doc and can re-enter the email draft path while a reply
    // document is still being injected.
    requestAnimationFrame(() => {
      if (docs.has(doc.id)) switchToDoc(doc.id);
    });
  }

  export async function replaceEmailReplyBody(docId, replyText, { force = false } = {}) {
    const doc = docs.get(docId);
    if (!doc) return;
    const fields = _parseEmailHeader(doc.content || '');
    const oldSplit = _splitEmailReplyQuote(fields.body || '');
    const quote = oldSplit.quote;
    const ownText = _emailReplyOwnText(fields.body || '');
    if (!force && ownText && !/^(\[AI reply draft will appear here\]|Drafting AI reply)/i.test(ownText)) {
      if (uiModule) uiModule.showToast('AI reply ready, but draft was edited');
      return;
    }
    const body = String(replyText || '').trim() + (quote ? `\n\n${quote}` : '');
    doc.content = _buildEmailContent(
      fields.to,
      fields.subject,
      fields.inReplyTo,
      fields.references,
      body,
      fields.sourceUid,
      fields.sourceFolder,
      fields.cc,
      fields.bcc,
    );
    if (activeDocId === docId) {
      const textarea = document.getElementById('doc-editor-textarea');
      if (textarea) await _streamEmailBodyText(textarea, body);
    }
    clearTimeout(_autoSaveDebounce);
    _autoSaveDebounce = setTimeout(() => { saveDocument({ silent: true }); }, 800);
  }

  function _buildEmailContentFromFields(fields, body) {
    const f = fields || {};
    let header = `To: ${f.to || ''}`;
    if (f.cc) header += `\nCc: ${f.cc}`;
    if (f.bcc) header += `\nBcc: ${f.bcc}`;
    header += `\nSubject: ${f.subject || ''}`;
    if (f.inReplyTo) header += `\nIn-Reply-To: ${f.inReplyTo}`;
    if (f.references) header += `\nReferences: ${f.references}`;
    if (f.sourceUid) header += `\nX-Source-UID: ${f.sourceUid}`;
    if (f.sourceFolder) header += `\nX-Source-Folder: ${f.sourceFolder}`;
    if (f.forwardAttachments) header += `\nX-Forward-Attachments: 1`;
    if (Array.isArray(f.attachments) && f.attachments.length) {
      const attStr = f.attachments
        .map(a => `${a.index}:${a.filename}:${a.size}`)
        .join('|');
      header += `\nX-Attachments: ${attStr}`;
    }
    return header + '\n---\n' + (body || '');
  }

  export async function ensureEmailDraftEnvelope(docId, freshContent) {
    const doc = docs.get(docId);
    if (!doc || doc.language !== 'email') return false;
    const current = _parseEmailHeader(doc.content || '');
    const fresh = _parseEmailHeader(freshContent || '');
    if (!fresh.to && !fresh.subject && !fresh.sourceUid) return false;

    const needsEnvelope = (
      (!current.to && !!fresh.to) ||
      (!current.subject && !!fresh.subject) ||
      (!current.inReplyTo && !!fresh.inReplyTo) ||
      (!current.references && !!fresh.references) ||
      (!current.sourceUid && !!fresh.sourceUid) ||
      (!current.sourceFolder && !!fresh.sourceFolder)
    );

    const currentSplit = _splitEmailReplyQuote(current.body || '');
    const freshSplit = _splitEmailReplyQuote(fresh.body || '');
    const currentOwnText = String(currentSplit.body || '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
    const freshOwnText = String(freshSplit.body || '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
    const currentBodyText = String(current.body || '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
    const freshBodyText = String(fresh.body || '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
    const needsBodyRepair = (
      !!freshBodyText &&
      (
        !currentBodyText ||
        (!currentOwnText && !!freshOwnText) ||
        (!currentSplit.quote && !!freshSplit.quote)
      )
    );
    if (!needsEnvelope && !needsBodyRepair) return false;

    let body = current.body || '';
    if (needsBodyRepair && (!currentBodyText || (!currentOwnText && !!freshOwnText))) {
      body = fresh.body || '';
    } else if (!String(body).trim()) {
      body = fresh.body || '';
    } else if (currentSplit.body && freshSplit.quote && !currentSplit.quote) {
      body = `${currentSplit.body}\n\n${freshSplit.quote}`;
    }

    const merged = {
      ...fresh,
      to: current.to || fresh.to || '',
      cc: current.cc || fresh.cc || '',
      bcc: current.bcc || fresh.bcc || '',
      subject: current.subject || fresh.subject || '',
      inReplyTo: current.inReplyTo || fresh.inReplyTo || '',
      references: current.references || fresh.references || '',
      sourceUid: current.sourceUid || fresh.sourceUid || '',
      sourceFolder: current.sourceFolder || fresh.sourceFolder || '',
      forwardAttachments: current.forwardAttachments || fresh.forwardAttachments || false,
      attachments: (current.attachments && current.attachments.length) ? current.attachments : (fresh.attachments || []),
    };

    doc.content = _buildEmailContentFromFields(merged, body);
    if (activeDocId === docId) {
      _showEmailFields(doc, { applyLocalDraft: false });
    }
    clearTimeout(_autoSaveDebounce);
    _autoSaveDebounce = setTimeout(() => { saveDocument({ silent: true }); }, 800);
    return true;
  }

  // Force the panel into a genuinely-open state. `isOpen` can be true while the
  // pane was torn down by another full-screen view (e.g. opening a doc from the
  // email modal): in that case openPanel() early-returns and nothing mounts, so
  // the doc silently never appears. Reset the stale flag and re-open for real.
  function _ensureDocPaneMounted() {
    if (!isOpen || !document.getElementById('doc-editor-pane')) {
      isOpen = false;
      openPanel();
    }
  }

  export async function loadDocument(docId) {
    if (_pendingEdits() && !await _settleEdits()) return;
    const turn = ++_viewTurn;
    _closeNotesForDocumentOpen();
    // If already in tabs, just switch
    if (docs.has(docId)) {
      _ensureDocPaneMounted();
      switchToDoc(docId);
      return;
    }
    try {
      const res = await fetch(`${API_BASE}/api/document/${docId}`);
      if (!res.ok) throw new Error(res.status === 404 ? 'Not found' : `HTTP ${res.status}`);
      const doc = await res.json();
      if (turn !== _viewTurn || (_pendingEdits() && !await _settleEdits())) return;
      addDocToTabs(doc, doc.session_id);
      _ensureDocPaneMounted();
      switchToDoc(doc.id);
    } catch (e) {
      console.error('Failed to load document:', e);
      if (uiModule) {
        const msg = e.message === 'Not found'
          ? 'Document not found — try opening it from the Library.'
          : 'Could not open document.';
        uiModule.showError(msg);
      }
    }
  }

  // Deep-link: #document-<id> opens that document on load / URL-bar nav.
  // Clicks on in-chat document anchors are handled separately (they call
  // preventDefault, so they don't change the hash); this covers refresh
  // and pasted/typed document URLs, which previously did nothing.
  function _maybeOpenDocFromHash() {
    const h = window.location.hash || '';
    const m = h.match(/^#document-(.+)$/) || h.match(/^#\/documents\/([^/?#]+)$/);   // `B2557`: the inbox's link
    if (m) loadDocument(decodeURIComponent(m[1]));
  }

  /** Open panel and ensure a document exists, creating a session if needed */
  export async function ensureDocPanel() {
    // `P23-08` (DOCS-M-1/2): the chat on screen, not `_lastSessionId` — on a
    // new chat that is the one the person left. No chat on screen: the blank
    // editor, and a chat only once there is something to keep.
    const sessionId = sessionModule && sessionModule.getCurrentSessionId();
    if (!sessionId) {
      await _openBlankDocument();
      return;
    }
    await loadSessionDocs(sessionId);
  }

  /** Create a session and sync it with the sessions module */
  //
  // `P23-08` (DOCS-M-1): the chat made here exists for the document — the
  // audit's "scripted-demo 3:37:01 AM" — so it is a helper chat: let go of
  // when the document closes, if nobody wrote in it.
  async function _autoCreateSession() {
    // Materialize pending chat first if one exists
    if (sessionModule && sessionModule.hasPendingChat && sessionModule.hasPendingChat()) {
      await sessionModule.materializePendingSession();
      const id = sessionModule.getCurrentSessionId();
      if (id) { _lastSessionId = id; noteHelperChat(id); return id; }
    }
    // Preserve the current model when creating a doc session
    const curModel = sessionModule?.getCurrentModel ? sessionModule.getCurrentModel() : null;
    const sessions = sessionModule ? sessionModule.getSessions() : [];
    const match = curModel && sessions.find(s => s.model === curModel && s.endpoint_url);
    const fd = new FormData();
    fd.append('name', `Notes ${new Date().toLocaleTimeString()}`);
    fd.append('skip_validation', 'true');
    if (match) {
      fd.append('endpoint_url', match.endpoint_url);
      fd.append('model', match.model);
      if (match.endpoint_id) fd.append('endpoint_id', match.endpoint_id);
    }
    const res = await fetch(`${API_BASE}/api/session`, { method: 'POST', body: fd });
    if (!res.ok) throw new Error('Session create failed');
    const payload = await res.json();
    const sessionId = payload.id;
    _lastSessionId = sessionId;
    noteHelperChat(sessionId);   // `P23-08` (DOCS-M-1)
    // Tell sessions module so chat uses the same session
    if (sessionModule && sessionModule.setCurrentSessionId) {
      sessionModule.setCurrentSessionId(sessionId);
    }
    if (sessionModule && sessionModule.loadSessions) sessionModule.loadSessions();
    return sessionId;
  }

  /** Load all documents for a session into tabs */
  export async function loadSessionDocs(sessionId, opts = {}) {
    if (_pendingEdits() && !await _settleEdits()) return;
    _leaveDocumentOverlays();
    const turn = ++_viewTurn;
    _lastSessionId = sessionId;
    _blankDoc = null;
    const restoreMode = !!opts.restoreMode;
    const shouldRestoreOpen = localStorage.getItem(_docOpenKey(sessionId)) === '1';
    const shouldRestoreMinimized = localStorage.getItem(_docMinimizedKey(sessionId)) === '1';
    // Clear docs from other sessions so tabs are per-session,
    // but keep session-less docs (e.g. email compose) — they're independent
    for (const [id, doc] of [...docs]) {
      if (doc.sessionId && doc.sessionId !== sessionId) docs.delete(id);
    }
    activeDocId = null;

    // Show loading state while fetching
    if (isOpen) _showLoadingOverlay();

    try {
      const res = await fetch(`${API_BASE}/api/documents/${sessionId}`);
      const allDocs = await res.json();
      if (turn !== _viewTurn || _pendingEdits()) return;
      _hideLoadingOverlay();
      // Only load active docs
      const activeDocs = allDocs.filter(d => d.is_active);
      if (activeDocs.length === 0) {
        // No docs yet — show empty editor, doc will be created when user types
        if (!restoreMode || shouldRestoreOpen) {
          if (!isOpen) openPanel();
          showEmptyState();
          renderTabs();
        }
        return;
      }
      for (const doc of activeDocs) {
        if (!docs.has(doc.id)) {
          addDocToTabs(doc, sessionId);
        }
      }
      _syncDocIndicator();
      // Switch to the most recently active one (or first)
      const target = activeDocs[0];
      if (restoreMode && !shouldRestoreOpen) {
        // Coming back to a chat with documents should advertise the doc without
        // stealing half the screen. Default to a docked chip; only reopen the
        // full editor when this session explicitly persisted an open state.
        _minimizedDocId = target.id;
        _markDocVisibleState(sessionId, 'minimized');
        _ensureDocChipRegistered();
        if (isOpen) {
          // `B1935`: switchToDoc binds it. Bound first, the switch saved the
          // editor still showing the chat being left into this document.
          try { switchToDoc(target.id); } catch (e) { console.error('Minimize restored doc failed:', e); }
          closePanel('down');
        } else {
          // No editor on screen: the chip names its document (a chat message
          // still carries it as active_doc_id).
          activeDocId = target.id;
          Modals.minimize('doc-panel');
        }
        return;
      }
      _markDocVisibleState(sessionId, 'open');
      if (!isOpen) openPanel();
      switchToDoc(target.id);
    } catch (e) {
      if (turn !== _viewTurn) return;
      _hideLoadingOverlay();
      console.error('Failed to load session documents:', e);
      // Open empty panel on error too
      if (!isOpen) openPanel();
      showEmptyState();
    }
  }

  /** Add a document to the tabs map */
  function addDocToTabs(doc, sessionId) {
    const existing = docs.get(doc.id);
    docs.set(doc.id, {
      id: doc.id,
      title: doc.title || '',
      language: doc.language || '',
      content: doc.current_content || doc.content || '',
      version: doc.version_count || 1,
      sessionId: sessionId || doc.session_id,
      userSetLanguage: !!doc.language,
      _composeAtts: existing?._composeAtts,
      _skipLocalDraftOnce: !!doc._skipLocalDraftOnce,
      // Provenance for the "Send signed reply" flow
      sourceEmailUid:       doc.source_email_uid || null,
      sourceEmailFolder:    doc.source_email_folder || null,
      sourceEmailAccountId: doc.source_email_account_id || null,
      sourceEmailMessageId: doc.source_email_message_id || null,
      // `P23-08` (DOCS-M-6): false = this server cannot draw the PDF's pages;
      // undefined = not a PDF, or an answer that does not say.
      canRenderPages: (typeof doc.can_render_pages === 'boolean') ? doc.can_render_pages : existing?.canRenderPages,
      // `B2557`: a document someone shared (`{owner, role}`), how many people
      // the owner's own document is shared with, and the text the server last
      // had, which a save names so two people's edits never overwrite.
      shared: doc.shared || null,
      shareCount: doc.share_count || 0,
      base: doc.current_content ?? doc.content ?? '',
      // `B2558`: the page setup both exports read.
      layout: doc.layout || null,
      // `B2559`: the parts of it the template it was made from keeps.
      lockedParts: doc.locked_parts || existing?.lockedParts || [],
    });
  }

  // ── `B2557`: sharing ───────────────────────────────────────────────────
  const _SHARE_ROLE_WORDS = { viewer: 'can view', commenter: 'can comment', editor: 'can edit' };

  /** Who else may open the active document: the owner's dialog. */
  function _openDocShare() {
    const doc = docs.get(activeDocId);
    if (!doc || doc.shared) return;
    openShareDialog({
      url: `${API_BASE}/api/document/${encodeURIComponent(doc.id)}/shares`,
      oneUrl: (id) => `${API_BASE}/api/document/${encodeURIComponent(doc.id)}/shares/${encodeURIComponent(id)}`,
      title: `Share “${doc.title || 'Untitled'}”`,
      lead: 'They find it under Shared with you in their Library. Editors change the text; the pictures and the PDF it came from stay yours.',
      roles: ['viewer', 'commenter', 'editor'],
      onChange: (shares) => { doc.shareCount = shares.length; },
    });
  }

  /** `B2558`. Page setup for the active document: the owner and its editors
   *  set the paper, margins, header, footer and page numbers. */
  function _openPageSetup() {
    const doc = docs.get(activeDocId);
    if (!doc || String(doc.id).startsWith('_')) return;
    openPageSetup({
      layout: doc.layout,
      locked: doc.lockedParts || [],
      title: `Page setup for “${doc.title || 'Untitled'}”`,
      save: async (layout) => {
        const res = await fetch(`${API_BASE}/api/document/${encodeURIComponent(doc.id)}/layout`, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ layout }),
        });
        const j = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(typeof j.detail === 'string' ? j.detail : `That didn't work (${res.status}).`);
        doc.layout = j.layout || null;
        if (uiModule) uiModule.showToast(doc.layout ? 'Page setup saved' : 'Page setup back to the defaults');
      },
    });
  }

  /** A shared document reads as whose it is, and a viewer's or commenter's
   *  editor is read-only. The owner gets the Share button. */
  function _applySharedMode(doc) {
    const shared = doc && doc.shared;
    const readOnly = !!shared && shared.role !== 'editor';
    const ta = document.getElementById('doc-editor-textarea');
    if (ta) ta.readOnly = readOnly;
    document.getElementById('doc-editor-actions')?.classList.toggle('is-read-only', readOnly);
    const btn = document.getElementById('doc-share-btn');
    if (btn) btn.style.display = doc && !shared ? '' : 'none';
    const badge = document.getElementById('doc-shared-badge');
    if (badge) {
      badge.hidden = !shared;
      badge.textContent = shared
        ? `Shared by ${shared.owner || 'its owner'} · you ${_SHARE_ROLE_WORDS[shared.role] || shared.role}`
        : '';
    }
  }

  /** `B2557`: the save was refused because someone saved first. Theirs stays
   *  as a version either way; the person picks which text goes on. */
  async function _resolveDocConflict(docId, localDoc, current) {
    if (!localDoc || localDoc._conflictOpen) return false;
    localDoc._conflictOpen = true;
    try {
      const keepMine = uiModule?.styledConfirm
        ? await uiModule.styledConfirm(
          `Someone else saved “${localDoc.title || 'this document'}” while you were editing. Keep your text, or show theirs? Theirs stays in the version history if you keep yours.`,
          { title: 'Edited by someone else', confirmText: 'Keep mine', cancelText: 'Show theirs' })
        : false;
      if (current) {
        localDoc.base = current.current_content ?? '';
        localDoc.version = current.version_count || localDoc.version;
      }
      if (keepMine) return true;
      // Theirs: your text goes to the clipboard first, so nothing typed is lost.
      try { await uiModule?.copyText?.(localDoc.content || ''); } catch (_) { /* the dialog said what happens */ }
      localDoc.content = localDoc.base;
      localDoc._dirty = 0;
      if (activeDocId === docId) {
        const ta = document.getElementById('doc-editor-textarea');
        if (ta) { ta.value = localDoc.base; syncHighlighting(); }
      }
      uiModule?.showToast?.('Showing their version. Your text is on the clipboard.');
      return false;
    } finally {
      localDoc._conflictOpen = false;
    }
  }

  /** Populate the editor with document data (used internally) */
  function populateEditor(doc) {
    const titleInput = document.getElementById('doc-title-input');
    const textarea = document.getElementById('doc-editor-textarea');
    const langSelect = document.getElementById('doc-language-select');
    const badge = document.getElementById('doc-version-badge');

    if (titleInput) titleInput.value = doc.title || '';
    if (textarea) textarea.value = doc.current_content || doc.content || '';
    if (langSelect) langSelect.value = doc.language || 'markdown';
    if (badge) { const _v = doc.version_count || doc.version || 1; badge.textContent = `v${_v}`; badge.style.display = _v > 1 ? '' : 'none'; }
    { const _v = doc.version_count || doc.version || 1; const _dbtn = document.getElementById('doc-diff-toggle-btn'); if (_dbtn) _dbtn.style.display = _v > 1 ? '' : 'none'; }
    syncHighlighting();
  }

  /** Post-process hljs markdown output: colorize [brackets] and heading # markers */
  function _postProcessMarkdown(codeEl) {
    const walker = document.createTreeWalker(codeEl, NodeFilter.SHOW_TEXT);
    const textNodes = [];
    while (walker.nextNode()) textNodes.push(walker.currentNode);
    for (const node of textNodes) {
      const text = node.textContent;
      // Skip nodes already inside hljs spans (like [link text] which is .hljs-string)
      if (node.parentElement !== codeEl && node.parentElement.className &&
          /hljs-(string|link|code|section)/.test(node.parentElement.className)) continue;
      // Match standalone [bracketed text] not followed by (url)
      if (/\[[^\]]+\](?!\()/.test(text)) {
        const frag = document.createDocumentFragment();
        let last = 0;
        const re = /\[([^\]]+)\](?!\()/g;
        let m;
        while ((m = re.exec(text)) !== null) {
          if (m.index > last) frag.appendChild(document.createTextNode(text.slice(last, m.index)));
          const span = document.createElement('span');
          span.className = 'md-bracket';
          span.textContent = m[0];
          frag.appendChild(span);
          last = re.lastIndex;
        }
        if (last < text.length) frag.appendChild(document.createTextNode(text.slice(last)));
        if (last > 0) node.parentNode.replaceChild(frag, node);
      }
    }
    // Colorize heading # markers inside .hljs-section spans
    codeEl.querySelectorAll('.hljs-section').forEach(span => {
      const text = span.textContent;
      const hashMatch = text.match(/^(#{1,6})\s/);
      if (hashMatch) {
        const marker = document.createElement('span');
        marker.className = 'md-heading-marker';
        marker.textContent = hashMatch[1] + ' ';
        span.textContent = text.slice(hashMatch[0].length);
        span.prepend(marker);
      }
    });
  }

  // Find-result rectangles drawn ON TOP of the textarea — bypasses
  // the syntax-highlight overlay entirely so visibility works in
  // markdown, email, and any other mode regardless of single-layer-
  // rendering quirks. Same mirror-measurement approach as pinned
  // selections so wrap matches the textarea exactly.
  //
  // `matches` is an array of [start, end] offsets; `currentIdx` is
  // the focused one (gets brighter accent). Pass empty matches to
  // clear all rects.
  function renderFindRects(matches, currentIdx) {
    const wrap = document.getElementById('doc-editor-wrap');
    if (!wrap) return;
    wrap.querySelectorAll('.doc-find-rect').forEach(el => el.remove());
    if (!matches || matches.length === 0) return;
    const textarea = document.getElementById('doc-editor-textarea');
    if (!textarea) return;
    const text = textarea.value;
    const style = getComputedStyle(textarea);
    const paddingTop = parseFloat(style.paddingTop) || 10;
    const paddingLeft = parseFloat(style.paddingLeft) || 48;
    const lineHeight = parseFloat(style.lineHeight) || (parseFloat(style.fontSize) * 1.45);

    let mirror = document.getElementById('doc-find-rect-mirror');
    if (!mirror) {
      mirror = document.createElement('div');
      mirror.id = 'doc-find-rect-mirror';
      mirror.style.cssText = 'position:absolute;top:0;left:0;right:0;visibility:hidden;pointer-events:none;' +
        'white-space:pre-wrap;word-wrap:break-word;overflow-wrap:break-word;overflow:hidden;box-sizing:border-box;';
      wrap.appendChild(mirror);
    }
    mirror.style.font = style.font;
    mirror.style.padding = style.padding;
    mirror.style.borderWidth = style.borderWidth;
    mirror.style.borderStyle = 'solid';
    mirror.style.borderColor = 'transparent';
    mirror.style.width = textarea.clientWidth + 'px';
    mirror.style.tabSize = style.tabSize;
    mirror.style.letterSpacing = style.letterSpacing;
    mirror.style.wordSpacing = style.wordSpacing;
    mirror.style.textIndent = style.textIndent;

    const scrollTop = textarea.scrollTop;
    for (let i = 0; i < matches.length; i++) {
      const [s, e] = matches[i];
      // Line-band style: highlight the FULL visual row containing the
      // match. Cheap, always-visible, doesn't need character-precise
      // mirror measurement that varies across email/markdown/code modes.
      mirror.textContent = text.substring(0, s);
      const startTop = mirror.scrollHeight - paddingTop;
      // Find the wrap-row's end by measuring with one extra char beyond
      // the match end and stepping back to the last whitespace boundary.
      mirror.textContent = text.substring(0, e);
      const endHeight = mirror.scrollHeight - paddingTop;
      mirror.textContent = '';

      const top = paddingTop + startTop - scrollTop;
      const height = Math.max(endHeight - startTop, lineHeight);
      const rect = document.createElement('div');
      rect.className = 'doc-find-rect' + (i === currentIdx ? ' current' : '');
      rect.style.cssText =
        `position:absolute;left:${paddingLeft}px;right:8px;` +
        `top:${top}px;height:${height}px;` +
        `pointer-events:none;z-index:6;border-radius:2px;`;
      wrap.appendChild(rect);
    }
  }

  /** Wrap find-matches in the syntax-highlighted overlay with <mark> spans.
   * Walks text nodes so existing hljs spans are preserved. Matches that cross
   * syntax tokens are skipped (rare for user searches). */
  function applyFindMarks(codeEl) {
    if (!codeEl) return;
    // Remove prior find marks (unwrap)
    codeEl.querySelectorAll('mark.doc-find-mark').forEach(m => {
      const parent = m.parentNode;
      while (m.firstChild) parent.insertBefore(m.firstChild, m);
      parent.removeChild(m);
      parent.normalize();
    });
    const q = codeEl.dataset.findQuery || '';
    if (!q) return;
    const currentIdx = parseInt(codeEl.dataset.findCurrent || '-1', 10);
    const lq = q.toLowerCase();
    let occurrence = 0;
    const walker = document.createTreeWalker(codeEl, NodeFilter.SHOW_TEXT, null);
    const nodes = [];
    let n;
    while ((n = walker.nextNode())) nodes.push(n);
    for (const node of nodes) {
      const val = node.nodeValue || '';
      const lv = val.toLowerCase();
      if (!lv.includes(lq)) continue;
      const frag = document.createDocumentFragment();
      let i = 0;
      while (i < val.length) {
        const hit = lv.indexOf(lq, i);
        if (hit < 0) { frag.appendChild(document.createTextNode(val.slice(i))); break; }
        if (hit > i) frag.appendChild(document.createTextNode(val.slice(i, hit)));
        const mark = document.createElement('mark');
        mark.className = 'doc-find-mark' + (occurrence === currentIdx ? ' current' : '');
        mark.textContent = val.slice(hit, hit + q.length);
        frag.appendChild(mark);
        occurrence++;
        i = hit + q.length;
      }
      node.parentNode.replaceChild(frag, node);
    }
  }

  /** Sync highlighted overlay with textarea content */
  function syncHighlighting() {
    const textarea = document.getElementById('doc-editor-textarea');
    const codeEl = document.getElementById('doc-editor-code');
    const pre = document.getElementById('doc-editor-highlight');
    if (!textarea || !codeEl) return;

    // Don't overwrite inline diff markers
    if (codeEl.dataset.hasDiff) return;

    const text = textarea.value;
    // Trailing newline prevents scroll mismatch on last line
    codeEl.textContent = text + '\n';

    const lang = document.getElementById('doc-language-select')?.value;
    // hljs has no 'svg' grammar — highlight it as xml (the dropdown value stays
    // 'svg' so the preview/run routing still treats it as renderable markup).
    const _hlLang = lang === 'svg' ? 'xml' : lang;
    codeEl.className = _hlLang ? `language-${_hlLang}` : '';
    if (window.hljs && _hlLang) {
      codeEl.removeAttribute('data-highlighted');
      window.hljs.highlightElement(codeEl);
    }
    // Markdown post-processing: colorize standalone [brackets] and heading markers
    if (lang === 'markdown') {
      _postProcessMarkdown(codeEl);
    }

    // Reapply find highlights after hljs rewrote the DOM
    if (codeEl.dataset.findQuery) applyFindMarks(codeEl);

    // Keep scroll in sync
    if (pre) {
      codeEl.style.minHeight = textarea.scrollHeight + 'px';
      pre.scrollTop = textarea.scrollTop;
      pre.scrollLeft = textarea.scrollLeft;
    }

    // Update line numbers
    updateLineNumbers(text);
  }

  /** Update the line number gutter */
  let _lineNumberResizeObserver = null;
  let _lineNumberObservedTextarea = null;
  let _lineNumberResizeRaf = null;

  function _lineNumberContentEl(gutter) {
    let inner = gutter.querySelector('.doc-line-number-content');
    if (!inner) {
      inner = document.createElement('div');
      inner.className = 'doc-line-number-content';
      gutter.textContent = '';
      gutter.appendChild(inner);
    }
    return inner;
  }

  function _lineNumberStyleSignature(style) {
    return [
      style.fontFamily,
      style.fontSize,
      style.fontWeight,
      style.fontStyle,
      style.lineHeight,
      style.letterSpacing,
      style.tabSize,
      style.fontFeatureSettings,
      style.fontVariantLigatures,
      style.fontKerning,
    ].join('|');
  }

  function _textareaTextWidth(textarea, style) {
    const paddingLeft = parseFloat(style.paddingLeft) || 0;
    const paddingRight = parseFloat(style.paddingRight) || 0;
    return Math.max(0, textarea.clientWidth - paddingLeft - paddingRight);
  }

  function _lineHeightPx(style) {
    const parsed = parseFloat(style.lineHeight);
    if (Number.isFinite(parsed) && parsed > 0) return parsed;
    const fontSize = parseFloat(style.fontSize) || 11;
    return fontSize * 1.45;
  }

  function _lineNumberMeasureEl(textarea) {
    const wrap = document.getElementById('doc-editor-wrap') || textarea.parentElement || document.body;
    let probe = wrap.querySelector('.doc-line-number-measure');
    if (!probe) {
      probe = document.createElement('textarea');
      probe.className = 'doc-line-number-measure';
      probe.setAttribute('aria-hidden', 'true');
      probe.tabIndex = -1;
      probe.readOnly = true;
      probe.wrap = 'soft';
      wrap.appendChild(probe);
    }
    return probe;
  }

  // `B925`. The probe's style is copied from the textarea's computed style, and
  // the copy used to interleave reads of that live object with writes to the
  // probe — each read after a write is a forced style recalculation, fifteen a
  // call, measured at 138 ms self time in the task that opens a 44,000-character
  // document. Read everything first, and write only when something changed.
  const _MEASURE_PROPS = ['fontFamily', 'fontSize', 'fontWeight', 'fontStyle', 'lineHeight',
    'letterSpacing', 'tabSize', 'fontFeatureSettings', 'fontVariantLigatures', 'fontKerning',
    'textRendering', 'whiteSpace', 'wordWrap', 'overflowWrap'];

  function _syncLineNumberMeasureStyle(probe, style, textWidth) {
    const values = _MEASURE_PROPS.map(p => style[p]);
    const key = textWidth + '|' + values.join('|');
    if (probe._measureKey === key) return;
    probe._measureKey = key;
    probe.style.width = textWidth + 'px';
    _MEASURE_PROPS.forEach((p, i) => { probe.style[p] = values[i]; });
  }

  // `B925`. A line that is plainly narrower than the text column takes one row,
  // and asking the probe says so at the price of a layout per line — 1,347 of
  // them, 336 ms, when that document landed. The text's own width, from a
  // canvas in the textarea's font (no layout), answers for those lines; a line
  // within 15% of the column, or wider, still goes to the probe, which knows
  // where the browser wraps. Tabs count as their tab stop; letter spacing is
  // added per character.
  let _lineNumberCanvas = null;
  function _fitsOnOneRow(line, style, textWidth) {
    if (!line) return true;
    if (!_lineNumberCanvas && typeof document !== 'undefined') {
      try { _lineNumberCanvas = document.createElement('canvas').getContext('2d'); } catch (_) { _lineNumberCanvas = null; }
    }
    const ctx = _lineNumberCanvas;
    if (!ctx || typeof ctx.measureText !== 'function') return false;
    const font = `${style.fontStyle} ${style.fontWeight} ${style.fontSize} ${style.fontFamily}`;
    if (ctx.font !== font) ctx.font = font;
    const tabSize = parseInt(style.tabSize, 10) || 8;
    const text = line.indexOf('\t') >= 0 ? line.replace(/\t/g, ' '.repeat(tabSize)) : line;
    const spacing = parseFloat(style.letterSpacing) || 0;
    const width = ctx.measureText(text).width + spacing * text.length;
    return width > 0 && width <= textWidth * 0.85;
  }

  function _measureLineNumberHeights(textarea, lines, textWidth, style) {
    const probe = _lineNumberMeasureEl(textarea);
    _syncLineNumberMeasureStyle(probe, style, textWidth);
    const lineHeight = _lineHeightPx(style);
    return lines.map(line => {
      if (_fitsOnOneRow(line, style, textWidth)) return lineHeight;
      probe.value = line || ' ';
      const visualRows = Math.max(1, Math.round(probe.scrollHeight / lineHeight));
      return visualRows * lineHeight;
    });
  }

  function _renderLineNumberRows(inner, heights) {
    const frag = document.createDocumentFragment();
    for (let i = 0; i < heights.length; i++) {
      const row = document.createElement('div');
      row.className = 'doc-line-number-row';
      row.style.height = `${heights[i]}px`;

      const label = document.createElement('span');
      label.className = 'doc-line-number-label';
      label.textContent = String(i + 1);
      row.appendChild(label);
      frag.appendChild(row);
    }
    inner.textContent = '';
    inner.appendChild(frag);
  }

  function _scheduleLineNumberRerender() {
    if (_lineNumberResizeRaf) return;
    const run = () => {
      _lineNumberResizeRaf = null;
      const textarea = document.getElementById('doc-editor-textarea');
      if (textarea) updateLineNumbers(textarea.value, true);
    };
    if (typeof requestAnimationFrame === 'function') {
      _lineNumberResizeRaf = requestAnimationFrame(run);
    } else {
      run();
    }
  }

  function _ensureLineNumberResizeObserver(textarea) {
    if (typeof ResizeObserver === 'undefined') return;
    if (!_lineNumberResizeObserver) {
      _lineNumberResizeObserver = new ResizeObserver(_scheduleLineNumberRerender);
    }
    if (_lineNumberObservedTextarea === textarea) return;
    if (_lineNumberObservedTextarea) {
      _lineNumberResizeObserver.unobserve(_lineNumberObservedTextarea);
    }
    _lineNumberObservedTextarea = textarea;
    _lineNumberResizeObserver.observe(textarea);
  }

  if (typeof window !== 'undefined') {
    window.addEventListener('resize', _scheduleLineNumberRerender);
  }

  function updateLineNumbers(text, force = false) {
    const textarea = document.getElementById('doc-editor-textarea');
    const gutter = document.getElementById('doc-line-numbers');
    if (!textarea || !gutter) return;

    const value = text || '';
    const lines = value.split('\n');
    const inner = _lineNumberContentEl(gutter);
    const style = getComputedStyle(textarea);
    const textWidth = _textareaTextWidth(textarea, style);
    const styleSig = _lineNumberStyleSignature(style);

    _ensureLineNumberResizeObserver(textarea);
    if (
      !force &&
      inner._lineNumberText === value &&
      inner._lineNumberWidth === textWidth &&
      inner._lineNumberStyleSig === styleSig
    ) {
      syncGutterScroll();
      return;
    }

    const heights = _measureLineNumberHeights(textarea, lines, textWidth, style);
    _renderLineNumberRows(inner, heights);
    inner._lineNumberText = value;
    inner._lineNumberWidth = textWidth;
    inner._lineNumberStyleSig = styleSig;
    syncGutterScroll();
  }

  /** Sync line number gutter scroll with textarea */
  function syncGutterScroll() {
    const textarea = document.getElementById('doc-editor-textarea');
    const gutter = document.getElementById('doc-line-numbers');
    if (textarea && gutter) {
      _lineNumberContentEl(gutter).style.transform = `translateY(${-textarea.scrollTop}px)`;
    }
  }

  /** Attempt language auto-detection using hljs.highlightAuto() */
  /** Quick heuristic check for markdown before falling back to hljs */
  function _looksLikeMarkdown(text) {
    const lines = text.slice(0, 2000).split('\n');
    let score = 0;
    for (const line of lines) {
      if (/^#{1,6}\s/.test(line)) score += 3;         // headings
      else if (/^\s*[-*+]\s/.test(line)) score += 1;  // list items
      else if (/^\s*\d+\.\s/.test(line)) score += 1;  // ordered list
      else if (/^\s*>/.test(line)) score += 1;         // blockquote
      else if (/\[.+\]\(.+\)/.test(line)) score += 2; // links
      else if (/^```/.test(line)) score += 2;          // fenced code
      else if (/\*\*.+\*\*/.test(line)) score += 1;   // bold
      else if (/^---\s*$/.test(line)) score += 1;      // horizontal rule
    }
    return score >= 3;
  }

  function attemptAutoDetect() {
    if (!window.hljs || !activeDocId) return;
    const doc = docs.get(activeDocId);
    if (!doc || doc.userSetLanguage) return;

    const textarea = document.getElementById('doc-editor-textarea');
    if (!textarea) return;

    const text = textarea.value;
    if (text.length < AUTO_DETECT_MIN_CHARS) return;

    // SVG heuristic — a standalone <svg> root (optionally after an XML decl /
    // doctype). hljs would tag this generic "xml"; we want it labeled svg so it
    // routes to the preview iframe with a correct type.
    if (/^\s*(<\?xml[^>]*>\s*)?(<!doctype[^>]*>\s*)?<svg[\s>]/i.test(text)) {
      const langSelect = document.getElementById('doc-language-select');
      if (langSelect && langSelect.value !== 'svg') {
        langSelect.value = 'svg';
        doc.language = 'svg';
        updateLanguage();
        syncHighlighting();
        _syncHeaderActions();
      }
      return;
    }

    // Markdown heuristic first — hljs often fails to detect it
    if (_looksLikeMarkdown(text)) {
      const langSelect = document.getElementById('doc-language-select');
      if (langSelect && langSelect.value !== 'markdown') {
        langSelect.value = 'markdown';
        doc.language = 'markdown';
        updateLanguage();
        syncHighlighting();
        _syncHeaderActions();
        const mdToolbar = document.getElementById('doc-md-toolbar');
        if (mdToolbar) { mdToolbar.style.display = ''; if (mdToolbar._syncOverflow) requestAnimationFrame(mdToolbar._syncOverflow); }
      }
      return;
    }

    const sample = text.slice(0, AUTO_DETECT_SAMPLE_SIZE);
    const result = window.hljs.highlightAuto(sample);

    if (!result.language || result.relevance < AUTO_DETECT_MIN_RELEVANCE) return;

    const mapped = HLJS_TO_DROPDOWN[result.language];
    if (!mapped) return;

    const langSelect = document.getElementById('doc-language-select');
    if (!langSelect || langSelect.value === mapped) return;

    langSelect.value = mapped;
    doc.language = mapped;
    updateLanguage();
    syncHighlighting();
    _syncHeaderActions();

    const mdToolbar2 = document.getElementById('doc-md-toolbar');
    if (mdToolbar2) mdToolbar2.style.display = (mapped === 'markdown') ? '' : 'none';
  }

  // ---- Selection-based AI editing ----

  // Tracked selection state — when set, the next chat message auto-includes this context
  let _selections = [];  // [{ text, startLine, endLine, start, end }, ...]

  // Pinned-selection overlays are positioned in pixel coords measured
  // against the textarea's current size. When the window shrinks (or
  // the sidebar collapses, or the panel resizes), the text wraps to
  // more rows but the overlay rectangles stay where they were —
  // visibly drifting off the real highlighted text. Re-render on any
  // size change so the overlays follow the new wrap. Debounced via
  // rAF to coalesce the rapid-fire ResizeObserver pulses during a
  // drag-resize.
  let _selResizeScheduled = false;
  function _scheduleSelRerender() {
    if (_selResizeScheduled || _selections.length === 0) return;
    _selResizeScheduled = true;
    requestAnimationFrame(() => {
      _selResizeScheduled = false;
      try { renderAllSelectionHighlights(); } catch (_) {}
    });
  }
  if (typeof window !== 'undefined') {
    window.addEventListener('resize', _scheduleSelRerender);
  }
  // Observe the textarea itself so internal layout changes (sidebar
  // collapse, panel snap, mobile keyboard show/hide) also trigger a
  // re-render. The observer attaches lazily on first selection so we
  // don't churn before the editor mounts.
  let _selResizeObserver = null;
  function _ensureSelResizeObserver() {
    if (_selResizeObserver || typeof ResizeObserver === 'undefined') return;
    const ta = document.getElementById('doc-editor-textarea');
    if (!ta) return;
    _selResizeObserver = new ResizeObserver(_scheduleSelRerender);
    _selResizeObserver.observe(ta);
  }

  /** Update selection tracking, show badge + persistent highlight.
   *  Each new selection is added (pinned). Click without selecting to clear all. */
  function updateSelectionState() {
    // The mirror measurement below uses the textarea's live computed metrics,
    // so pinned selections remain valid with wrapped lines, larger font sizes,
    // mobile widths, and non-fullscreen panes. Older code disabled selection
    // whenever wrapping was detected; increasing the document font made that
    // path fire constantly, so selecting text appeared to stop working.
    _ensureSelResizeObserver();
    const textarea = document.getElementById('doc-editor-textarea');
    if (!textarea) return;

    const start = textarea.selectionStart;
    const end = textarea.selectionEnd;

    if (start === end) {
      // Simple click — don't clear, user might be clicking into chat
      return;
    }

    const text = textarea.value;
    const selectedText = text.substring(start, end);
    const startLine = text.substring(0, start).split('\n').length;
    const endLine = text.substring(0, end).split('\n').length;

    // Check for overlap with existing selection — replace if overlapping
    const overlapIdx = _selections.findIndex(s =>
      (start >= s.start && start <= s.end) || (end >= s.start && end <= s.end) ||
      (start <= s.start && end >= s.end)
    );
    const entry = { text: selectedText, startLine, endLine, start, end };
    if (overlapIdx >= 0) {
      _selections[overlapIdx] = entry;
    } else {
      _selections.push(entry);
    }

    showSelectionBadge();
    renderAllSelectionHighlights();
  }

  /** Show a selection indicator badge with count + clear button */
  function showSelectionBadge() {
    let badge = document.getElementById('doc-selection-badge');
    if (!badge) {
      badge = document.createElement('span');
      badge.id = 'doc-selection-badge';
      badge.className = 'doc-selection-badge';
      badge.title = 'Selected regions — type in chat to edit';
      // Sits directly under the formatting toolbar so it reads as part
      // of the toolbar row, not buried in the page header. Falls back
      // to the editor header if the toolbar isn't on screen.
      const toolbar = document.getElementById('doc-md-toolbar');
      if (toolbar && toolbar.parentNode) {
        toolbar.insertAdjacentElement('afterend', badge);
      } else {
        const header = document.querySelector('.doc-editor-header');
        if (header) header.insertBefore(badge, header.firstChild);
      }
    }
    if (_selections.length === 0) {
      badge.style.display = 'none';
      return;
    }
    const labels = _selections.map(s =>
      s.startLine === s.endLine ? `L${s.startLine}` : `L${s.startLine}-${s.endLine}`
    );
    const label = _selections.length === 1
      ? `${labels[0]} selected`
      : `${_selections.length} selections (${labels.join(', ')})`;
    badge.innerHTML = `${label}<button class="doc-selection-clear" title="Clear all selections">&times;</button>`;
    badge.style.display = '';
    badge.querySelector('.doc-selection-clear').addEventListener('click', (e) => {
      e.stopPropagation();
      clearSelection();
    });
  }

  /** Markdown / prose docs get character-precise highlights (like a
   *  normal browser selection but persistent). Code docs get line-based
   *  highlights — when working in code you usually operate on whole
   *  lines, and the character-based version reads as jittery against
   *  monospace alignment. */
  function _isCodeDoc() {
    const lang = (document.getElementById('doc-language-select')?.value || '').toLowerCase();
    if (!lang) return false;
    // Prose / preview types that should get character-precise highlights.
    const prose = new Set(['markdown', 'md', 'text', 'txt', 'email', 'html', 'csv']);
    return !prose.has(lang);
  }

  /** Measure the visual x,y position of a character index inside the
   *  mirror element by inserting a zero-width marker span there and
   *  reading its bounding rect. Returns {x, y} relative to the mirror's
   *  content-box origin. */
  function _measurePos(mirror, text, pos) {
    mirror.innerHTML = '';
    if (pos > 0) mirror.appendChild(document.createTextNode(text.substring(0, pos)));
    const marker = document.createElement('span');
    marker.textContent = '​';
    mirror.appendChild(marker);
    const r = marker.getBoundingClientRect();
    const m = mirror.getBoundingClientRect();
    return { x: r.left - m.left, y: r.top - m.top };
  }

  /** Render persistent highlight overlays for all selections */
  // Re-anchor pinned selections against the live textarea content. After
  // an undo or any other path that shrinks/shifts the text, captured
  // {start, end} positions can point at unrelated content (or past the
  // end of the buffer). We:
  //   1. Verify the captured text still sits at [start, end].
  //   2. If not, look for the captured text elsewhere in the doc and
  //      re-anchor. Prefers the nearest occurrence to the old position.
  //   3. If the captured text is gone entirely, drop the selection.
  //   4. Refresh derived fields (startLine/endLine) when re-anchored.
  // Cheap O(N) per selection; only runs when _selections is non-empty.
  function _validateSelections(text) {
    if (_selections.length === 0) return;
    const survivors = [];
    for (const s of _selections) {
      const captured = s.text || '';
      if (!captured) continue;
      // Fast path: still at the same offsets.
      if (text.substring(s.start, s.end) === captured) {
        survivors.push(s);
        continue;
      }
      // Re-anchor: find the captured text and pick the occurrence
      // nearest to the old start so multi-match docs don't snap to the
      // wrong one. indexOf scans are cheap for typical doc sizes.
      let best = -1, bestDist = Infinity;
      let from = 0;
      while (true) {
        const idx = text.indexOf(captured, from);
        if (idx === -1) break;
        const dist = Math.abs(idx - s.start);
        if (dist < bestDist) { best = idx; bestDist = dist; }
        from = idx + 1;
      }
      if (best === -1) continue;  // text gone entirely → drop
      const newStart = best;
      const newEnd = best + captured.length;
      survivors.push({
        ...s,
        start: newStart,
        end: newEnd,
        startLine: text.substring(0, newStart).split('\n').length,
        endLine: text.substring(0, newEnd).split('\n').length,
      });
    }
    _selections = survivors;
  }

  function renderAllSelectionHighlights() {
    const wrap = document.getElementById('doc-editor-wrap');
    if (!wrap) return;
    // Remove old overlays
    wrap.querySelectorAll('.doc-selection-overlay').forEach(el => el.remove());

    const textarea = document.getElementById('doc-editor-textarea');
    if (!textarea || _selections.length === 0) return;

    const text = textarea.value;
    // Pre-render guard: re-anchor or drop selections whose text has
    // shifted (undo, programmatic edits, etc.) so the overlays never
    // draw on the wrong region.
    _validateSelections(text);
    if (_selections.length === 0) return;
    const style = getComputedStyle(textarea);
    const paddingTop = parseFloat(style.paddingTop) || 10;
    const paddingLeft = parseFloat(style.paddingLeft) || 48;
    const lineHeight = parseFloat(style.lineHeight) || (parseFloat(style.fontSize) * 1.45);

    // Shared mirror for measurement — same box model as the textarea
    // so any measurement we take lines up 1:1 with the rendered text.
    let mirror = document.getElementById('doc-selection-mirror');
    if (!mirror) {
      mirror = document.createElement('div');
      mirror.id = 'doc-selection-mirror';
      // box-sizing:border-box is critical — without it the mirror's
      // actual box width = (width prop) + horizontal padding, which is
      // wider than the textarea's text-render area. Text wraps at a
      // different column inside the mirror, so every measured y-offset
      // drifts from where the real text sits. border-box makes
      // mirror.box = textarea.clientWidth exactly.
      mirror.style.cssText = 'position:absolute;top:0;left:0;right:0;visibility:hidden;pointer-events:none;' +
        'white-space:pre-wrap;word-wrap:break-word;overflow-wrap:break-word;overflow:hidden;box-sizing:border-box;';
      wrap.appendChild(mirror);
    }
    mirror.style.font = style.font;
    mirror.style.padding = style.padding;
    mirror.style.borderWidth = style.borderWidth;
    mirror.style.borderStyle = 'solid';
    mirror.style.borderColor = 'transparent';
    mirror.style.width = textarea.clientWidth + 'px';
    mirror.style.tabSize = style.tabSize;
    mirror.style.letterSpacing = style.letterSpacing;
    mirror.style.wordSpacing = style.wordSpacing;
    mirror.style.textIndent = style.textIndent;

    const codeDoc = _isCodeDoc();
    const scrollTop = textarea.scrollTop;

    for (const sel of _selections) {
      if (codeDoc) {
        // Line-based: span every line that contains any selected char.
        const beforeStart = text.substring(0, sel.start);
        const lastNewline = beforeStart.lastIndexOf('\n');
        const startLineBegin = lastNewline + 1;
        mirror.textContent = text.substring(0, startLineBegin);
        const startTop = mirror.scrollHeight - paddingTop;

        const afterEnd = text.indexOf('\n', sel.end);
        const endLineEnd = afterEnd === -1 ? text.length : afterEnd;
        mirror.textContent = text.substring(0, endLineEnd);
        const endBottom = mirror.scrollHeight - paddingTop;

        mirror.textContent = '';

        const top = paddingTop + startTop - scrollTop;
        const height = endBottom - startTop || lineHeight;
        const overlay = document.createElement('div');
        overlay.className = 'doc-selection-overlay';
        overlay.style.top = top + 'px';
        overlay.style.left = paddingLeft + 'px';
        overlay.style.right = '0';
        overlay.style.height = height + 'px';
        wrap.appendChild(overlay);
      } else {
        // Character-precise: measure the actual selection start/end via
        // a marker span. Render one rect for single-line selections, or
        // three rects (first partial, middle full, last partial) for
        // multi-line selections.
        const startPos = _measurePos(mirror, text, sel.start);
        const endPos = _measurePos(mirror, text, sel.end);
        mirror.innerHTML = '';

        const addRect = (top, left, width, height) => {
          const overlay = document.createElement('div');
          overlay.className = 'doc-selection-overlay';
          overlay.style.top = (paddingTop + top - scrollTop) + 'px';
          overlay.style.left = (paddingLeft + left) + 'px';
          if (width != null) overlay.style.width = width + 'px';
          else overlay.style.right = '0';
          overlay.style.height = height + 'px';
          wrap.appendChild(overlay);
        };

        if (Math.abs(endPos.y - startPos.y) < 1) {
          // Single visual line.
          addRect(startPos.y, startPos.x, endPos.x - startPos.x, lineHeight);
        } else {
          // First line: from selection start to right edge.
          addRect(startPos.y, startPos.x, null, lineHeight);
          // Middle lines (if any): full-width band between the two.
          const middleTop = startPos.y + lineHeight;
          const middleHeight = endPos.y - middleTop;
          if (middleHeight > 0) addRect(middleTop, 0, null, middleHeight);
          // Last line: from left edge to selection end.
          addRect(endPos.y, 0, endPos.x, lineHeight);
        }
      }
    }
  }

  /** Sync all selection highlight positions on scroll */
  function syncSelectionOverlay() {
    if (_selections.length === 0) return;
    renderAllSelectionHighlights();
  }

  /** Clear all selections, badge, and highlights */
  function clearSelection() {
    _selections = [];
    const badge = document.getElementById('doc-selection-badge');
    if (badge) badge.style.display = 'none';
    const wrap = document.getElementById('doc-editor-wrap');
    if (wrap) wrap.querySelectorAll('.doc-selection-overlay').forEach(el => el.remove());
  }

  /**
   * Get all selection contexts for chat injection.
   * Called by chat module before sending a message.
   * Returns null if no selections, or array of { text, startLine, endLine }.
   */
  export function getSelectionContext() {
    if (_selections.length === 0) return null;
    // Re-anchor / drop stale selections before handing them to chat —
    // shipping text from a stale offset would mean the AI sees content
    // from a different region than what the user thinks they highlighted.
    const _ta = document.getElementById('doc-editor-textarea');
    if (_ta) _validateSelections(_ta.value);
    if (_selections.length === 0) return null;
    if (_selections.length === 1) {
      const ctx = _selections[0];
      clearSelection();
      return ctx;
    }
    // Multiple selections — return array
    const ctx = [..._selections];
    clearSelection();
    return ctx;
  }

  // ── Inline Suggestion Comments (Google Docs style) ──

  let _activeSuggestions = []; // [{ id, find, replace, reason, highlightEl, bubbleEl }]

  /** Persist suggestions to localStorage for the active doc */
  function _saveSuggestionsToStorage(docId = activeDocId, suggestions = _activeSuggestions) {
    if (!docId) return;
    const data = suggestions.map(s => ({ id: s.id, find: s.find, replace: s.replace, reason: s.reason }));
    if (data.length) {
      localStorage.setItem('pantheon-suggestions-' + docId, JSON.stringify(data));
    } else {
      localStorage.removeItem('pantheon-suggestions-' + docId);
    }
  }

  /** Restore suggestions from localStorage for a doc */
  function _restoreSuggestionsFromStorage(docId) {
    try {
      const raw = localStorage.getItem('pantheon-suggestions-' + docId);
      if (!raw) return;
      const data = JSON.parse(raw);
      if (!Array.isArray(data) || !data.length) return;
      _activeSuggestions = data.map(s => ({ id: s.id, find: s.find, replace: s.replace, reason: s.reason, cardEl: null }));
      _suggestionTotal = _activeSuggestions.length;
      _suggestionIndex = 0;
      _showCurrentSuggestion();
    } catch {}
  }

  /** Handle doc_suggestions SSE event — show one suggestion at a time.
   *
   *  If a previous batch is already pending approval, NEW suggestions are
   *  appended to the live queue rather than replacing it. The agent (or a
   *  follow-up batch) can keep adding edits while the user reviews; the count
   *  and "n of m" header update on the fly. */
  export function handleDocSuggestions(data) {
    if (_diffModeActive) exitDiffMode(true);
    if (!data.suggestions || !data.suggestions.length) return;

    if (!isOpen) openPanel();
    if (data.doc_id && data.doc_id !== activeDocId) {
      // A delayed or refused save can keep the current document open.
      // Stage the batch with its own document, using the same queue that
      // switchToDoc restores. Never paint it over the current draft.
      if (!docs.has(data.doc_id)) return;
      let pending = [];
      try {
        const stored = JSON.parse(localStorage.getItem('pantheon-suggestions-' + data.doc_id));
        if (Array.isArray(stored)) pending = stored;
      } catch {}
      const ids = new Set(pending.map(s => s.id));
      _saveSuggestionsToStorage(data.doc_id, pending.concat(data.suggestions.filter(s => !ids.has(s.id))));
      return switchToDoc(data.doc_id);
    }

    const hadPending = _activeSuggestions.length > 0;
    const existingIds = new Set(_activeSuggestions.map(s => s.id));

    // Append new suggestions, skipping any IDs already in the queue so a
    // re-sent batch doesn't duplicate.
    let added = 0;
    for (const sugg of data.suggestions) {
      if (existingIds.has(sugg.id)) continue;
      _activeSuggestions.push({
        id: sugg.id,
        find: sugg.find,
        replace: sugg.replace,
        reason: sugg.reason,
        cardEl: null,
      });
      added++;
    }
    _suggestionTotal = (_suggestionTotal || 0) + added;

    _saveSuggestionsToStorage();

    // If nothing was pending before, kick off the visual flow. Otherwise the
    // currently-shown suggestion stays on screen and the queue size update is
    // reflected in the next card's header.
    if (!hadPending) {
      _suggestionIndex = 0;
      _showCurrentSuggestion();
    } else {
      // Refresh just the counter in the active card so the user sees the
      // queue grew while they were deliberating.
      const active = document.getElementById('doc-suggestion-active');
      if (active) {
        const counter = active.querySelector('.doc-suggestion-counter');
        if (counter) {
          const num = _suggestionTotal - _activeSuggestions.length + 1;
          counter.textContent = `${num} / ${_suggestionTotal}`;
        }
      }
    }
  }

  /** Render the current suggestion card (one at a time) + inline diff in document */
  function _showCurrentSuggestion() {
    const wrap = document.getElementById('doc-editor-wrap');
    const pane = document.querySelector('.doc-editor-pane');
    if (!wrap || !pane) return;

    // Remove previous card and inline diff
    const old = document.getElementById('doc-suggestion-active');
    if (old) { if (old._cleanup) old._cleanup(); old.remove(); }
    _clearSuggestionHighlight();
    _clearInlineDiff();

    if (_activeSuggestions.length === 0) {
      return;
    }

    const sugg = _activeSuggestions[0];
    const remaining = _activeSuggestions.length;
    const num = _suggestionTotal - remaining + 1;

    // Show inline diff in the document
    _showInlineDiff(sugg.find, sugg.replace);

    const textarea = document.getElementById('doc-editor-textarea');

    // Scroll to the change text
    if (textarea) {
      const text = textarea.value;
      const idx = text.indexOf(sugg.find);
      if (idx >= 0) {
        const lineNum = text.substring(0, idx).split('\n').length - 1;
        const lineH = parseFloat(getComputedStyle(textarea).lineHeight) || 20;
        const target = Math.max(0, lineNum * lineH - (textarea.clientHeight / 3));
        textarea.scrollTop = target;
      }
    }

    // Position card next to the highlighted text
    function _positionCard(card) {
      if (!textarea) return;
      const text = textarea.value;
      const idx = text.indexOf(sugg.find);
      if (idx < 0) return;

      const linesBefore = text.substring(0, idx).split('\n').length - 1;
      const lineH = parseFloat(getComputedStyle(textarea).lineHeight) || 20;
      const textareaRect = textarea.getBoundingClientRect();
      const paddingTop = parseFloat(getComputedStyle(textarea).paddingTop) || 10;
      const rawTop = textareaRect.top + paddingTop + (linesBefore * lineH) - textarea.scrollTop;
      const clampedTop = Math.max(60, Math.min(rawTop, window.innerHeight - 220));
      card.style.position = 'fixed';
      card.style.top = clampedTop + 'px';

      const paneRect = pane.getBoundingClientRect();
      const isMobile = window.innerWidth <= 768;
      if (!isMobile) {
        if (paneRect.right + 270 < window.innerWidth) {
          card.style.left = (paneRect.right + 16) + 'px';
          card.style.right = '';
        } else {
          card.style.left = '';
          card.style.right = (window.innerWidth - paneRect.left + 16) + 'px';
        }
      }

      // Also position the highlight overlay
      _clearSuggestionHighlight();
      _highlightSuggestionText(sugg.find);
    }

    // Build the card
    const card = document.createElement('div');
    card.id = 'doc-suggestion-active';
    card.className = 'doc-suggestion-card';

    card.innerHTML = `
      <div class="doc-suggestion-header">
        <div class="doc-suggestion-nav">
          <button class="doc-suggestion-nav-btn doc-suggestion-prev" title="Previous">&lsaquo;</button>
          <span class="doc-suggestion-counter">${num} / ${_suggestionTotal}</span>
          <button class="doc-suggestion-nav-btn doc-suggestion-next" title="Next">&rsaquo;</button>
        </div>
        <button class="doc-suggestion-close" title="Close all suggestions">&times;</button>
      </div>
      <div class="doc-suggestion-reason">${_esc(sugg.reason)}</div>
      <div class="doc-suggestion-actions">
        <button class="doc-suggestion-accept">Accept</button>
        <button class="doc-suggestion-dismiss">Skip</button>
        ${remaining > 1 ? '<button class="doc-suggestion-accept-all">Accept All</button>' : ''}
      </div>
    `;

    // Wire buttons
    card.querySelector('.doc-suggestion-close').addEventListener('click', () => clearAllSuggestions());
    card.querySelector('.doc-suggestion-prev').addEventListener('click', () => {
      const current = _activeSuggestions.shift();
      _activeSuggestions.push(current);
      const prev = _activeSuggestions.pop();
      _activeSuggestions.unshift(prev);
      _suggestionIndex = (_suggestionIndex - 1 + _suggestionTotal) % _suggestionTotal;
      _showCurrentSuggestion();
    });
    card.querySelector('.doc-suggestion-next').addEventListener('click', () => {
      const current = _activeSuggestions.shift();
      _activeSuggestions.push(current);
      _suggestionIndex = (_suggestionIndex + 1) % _suggestionTotal;
      _showCurrentSuggestion();
    });
    card.querySelector('.doc-suggestion-accept').addEventListener('click', () => {
      _applySuggestion(sugg);
      _activeSuggestions.shift();
      _animateNext();
    });
    card.querySelector('.doc-suggestion-dismiss').addEventListener('click', () => {
      _activeSuggestions.shift();
      _animateNext();
    });
    const acceptAllBtn = card.querySelector('.doc-suggestion-accept-all');
    if (acceptAllBtn) {
      acceptAllBtn.addEventListener('click', () => {
        for (const s of _activeSuggestions) _applySuggestion(s);
        _activeSuggestions = [];
        _animateNext();
      });
    }

    sugg.cardEl = card;
    document.body.appendChild(card);
    card.style.zIndex = String(topPortalZ());   // `P3-24`

    // Position after a tick so scroll has taken effect
    requestAnimationFrame(() => _positionCard(card));

    // Reposition on scroll/resize so the card stays anchored
    const _reposition = () => { if (card.isConnected) _positionCard(card); };
    if (textarea) textarea.addEventListener('scroll', _reposition);
    window.addEventListener('resize', _reposition);
    // Store cleanup refs on the card
    card._cleanup = () => {
      if (textarea) textarea.removeEventListener('scroll', _reposition);
      window.removeEventListener('resize', _reposition);
    };
  }

  /** Show inline diff by modifying the code highlight element directly */
  function _showInlineDiff(findText, replaceText) {
    const codeEl = document.getElementById('doc-editor-code');
    const textarea = document.getElementById('doc-editor-textarea');
    if (!codeEl || !textarea) return;

    const text = textarea.value;
    const idx = text.indexOf(findText);
    if (idx === -1) return;

    const before = text.substring(0, idx);
    const after = text.substring(idx + findText.length);

    // Character-level diff
    let cPre = 0;
    while (cPre < findText.length && cPre < replaceText.length && findText[cPre] === replaceText[cPre]) cPre++;
    let cSuf = 0;
    while (cSuf < (findText.length - cPre) && cSuf < (replaceText.length - cPre) &&
           findText[findText.length - 1 - cSuf] === replaceText[replaceText.length - 1 - cSuf]) cSuf++;

    const commonBefore = findText.substring(0, cPre);
    const commonAfter = findText.substring(findText.length - cSuf);
    const delPart = findText.substring(cPre, findText.length - cSuf);
    const addPart = replaceText.substring(cPre, replaceText.length - cSuf);

    // Replace codeEl content with diff-marked version
    codeEl.innerHTML = '';
    codeEl.appendChild(document.createTextNode(before));
    if (commonBefore) codeEl.appendChild(document.createTextNode(commonBefore));

    if (delPart) {
      const del = document.createElement('span');
      del.className = 'sugg-inline-del';
      del.textContent = delPart;
      codeEl.appendChild(del);
    }
    if (addPart) {
      const add = document.createElement('span');
      add.className = 'sugg-inline-add';
      add.textContent = addPart;
      codeEl.appendChild(add);
    }

    if (commonAfter) codeEl.appendChild(document.createTextNode(commonAfter));
    codeEl.appendChild(document.createTextNode(after + '\n'));

    // Mark that we have an active diff so syncHighlighting doesn't overwrite it
    codeEl.dataset.hasDiff = '1';
  }

  /** Clear inline diff — restore normal highlighting */
  function _clearInlineDiff() {
    const codeEl = document.getElementById('doc-editor-code');
    if (codeEl && codeEl.dataset.hasDiff) {
      delete codeEl.dataset.hasDiff;
      syncHighlighting();
    }
  }

  // ---- Diff mode (line-level review) ----

  const DIFF_MODE_THRESHOLD = 3; // min changed lines to trigger diff mode

  /** Line-level LCS diff algorithm */
  function _computeLineDiff(oldText, newText) {
    const oldLines = oldText.split('\n');
    const newLines = newText.split('\n');
    const m = oldLines.length, n = newLines.length;

    // Build LCS table
    const dp = Array.from({ length: m + 1 }, () => new Uint16Array(n + 1));
    for (let i = 1; i <= m; i++) {
      for (let j = 1; j <= n; j++) {
        dp[i][j] = oldLines[i - 1] === newLines[j - 1]
          ? dp[i - 1][j - 1] + 1
          : Math.max(dp[i - 1][j], dp[i][j - 1]);
      }
    }

    // Backtrack to produce diff entries
    const entries = [];
    let i = m, j = n;
    while (i > 0 || j > 0) {
      if (i > 0 && j > 0 && oldLines[i - 1] === newLines[j - 1]) {
        entries.push({ type: 'equal', line: oldLines[i - 1] });
        i--; j--;
      } else if (j > 0 && (i === 0 || dp[i][j - 1] >= dp[i - 1][j])) {
        entries.push({ type: 'insert', line: newLines[j - 1] });
        j--;
      } else {
        entries.push({ type: 'delete', line: oldLines[i - 1] });
        i--;
      }
    }
    entries.reverse();
    return entries;
  }

  /** Group diff entries into chunks (contiguous change blocks) */
  function _buildDiffChunks(entries) {
    const chunks = [];
    let chunkId = 0;
    let lineIdx = 0;
    let i = 0;
    while (i < entries.length) {
      const e = entries[i];
      if (e.type === 'equal') {
        lineIdx++;
        i++;
      } else {
        // Gather contiguous non-equal entries into a chunk
        const startLine = lineIdx;
        const oldLines = [], newLines = [];
        while (i < entries.length && entries[i].type !== 'equal') {
          if (entries[i].type === 'delete') oldLines.push(entries[i].line);
          else newLines.push(entries[i].line);
          i++;
        }
        chunks.push({
          id: chunkId++,
          oldLines,
          newLines,
          startLine,
          resolved: false,
          accepted: false,
        });
        lineIdx += oldLines.length + newLines.length;
      }
    }
    return chunks;
  }

  /** Enter diff mode — show line-level diff for review */
  function enterDiffMode(oldContent, newContent) {
    if (_diffModeActive) exitDiffMode(true);

    _diffModeActive = true;
    _diffOldContent = oldContent;
    _diffNewContent = newContent;

    const entries = _computeLineDiff(oldContent, newContent);
    _diffChunks = _buildDiffChunks(entries);
    _diffUnresolvedCount = _diffChunks.length;

    if (_diffChunks.length === 0) {
      _diffModeActive = false;
      if (uiModule) uiModule.showToast('No changes');
      return;
    }

    const textarea = document.getElementById('doc-editor-textarea');
    if (textarea) textarea.readOnly = true;
    const wrap = document.getElementById('doc-editor-wrap');
    if (wrap) wrap.classList.add('diff-mode');

    _renderDiffOverlay(entries);
    _renderDiffToolbar();
    _renderDiffGutter();
    requestAnimationFrame(() => _scrollToDiffChunk(_diffChunks[0]?.id));

    // Update header button
    const diffBtn = document.getElementById('doc-diff-toggle-btn');
    if (diffBtn) diffBtn.classList.add('active');
  }

  /** Render the line-level diff into the code highlight element */
  function _renderDiffOverlay(entries) {
    const codeEl = document.getElementById('doc-editor-code');
    const gutter = document.getElementById('doc-line-numbers');
    if (!codeEl) return;

    codeEl.innerHTML = '';
    let gutterHtml = '';
    let oldNum = 0, newNum = 0;

    // Pre-assign chunk IDs to entries by walking chunks and entries together
    let chunkIdx = 0;
    let entryIdx = 0;
    const entryChunkMap = new Array(entries.length).fill(-1);
    while (entryIdx < entries.length) {
      if (entries[entryIdx].type === 'equal') {
        entryIdx++;
      } else {
        // This is the start of a change block — assign all contiguous non-equal entries to the current chunk
        const cid = chunkIdx < _diffChunks.length ? _diffChunks[chunkIdx].id : -1;
        while (entryIdx < entries.length && entries[entryIdx].type !== 'equal') {
          entryChunkMap[entryIdx] = cid;
          entryIdx++;
        }
        chunkIdx++;
      }
    }

    for (let i = 0; i < entries.length; i++) {
      const e = entries[i];
      if (e.type === 'equal') {
        oldNum++; newNum++;
        const el = document.createElement('span');
        el.className = 'diff-line-equal';
        el.textContent = e.line + '\n';
        codeEl.appendChild(el);
        gutterHtml += newNum + '\n';
      } else if (e.type === 'delete') {
        oldNum++;
        const el = document.createElement('span');
        el.className = 'diff-line-del';
        if (entryChunkMap[i] >= 0) el.dataset.chunkId = entryChunkMap[i];
        el.textContent = e.line + '\n';
        codeEl.appendChild(el);
        gutterHtml += '−\n';
      } else {
        newNum++;
        const el = document.createElement('span');
        el.className = 'diff-line-add';
        if (entryChunkMap[i] >= 0) el.dataset.chunkId = entryChunkMap[i];
        el.textContent = e.line + '\n';
        codeEl.appendChild(el);
        gutterHtml += '+\n';
      }
    }

    if (gutter) gutter.textContent = gutterHtml;
    codeEl.dataset.hasDiff = '1';

    // Sync textarea to show the combined view (old + new interleaved) for scroll sizing
    const textarea = document.getElementById('doc-editor-textarea');
    if (textarea) {
      const allLines = entries.map(e => e.line);
      textarea.value = allLines.join('\n') + '\n';
    }
  }

  /** Render the diff toolbar above the editor */
  function _renderDiffToolbar() {
    let toolbar = document.getElementById('doc-diff-toolbar');
    if (toolbar) toolbar.remove();

    toolbar = document.createElement('div');
    toolbar.id = 'doc-diff-toolbar';
    toolbar.className = 'diff-toolbar';

    const status = document.createElement('span');
    status.className = 'diff-toolbar-status';
    status.id = 'diff-toolbar-status';
    _updateDiffStatus(status);

    const acceptAll = document.createElement('button');
    acceptAll.className = 'diff-toolbar-btn diff-toolbar-btn-accept';
    acceptAll.textContent = 'Accept All';
    acceptAll.addEventListener('click', () => _resolveAllChunks(true));

    const rejectAll = document.createElement('button');
    rejectAll.className = 'diff-toolbar-btn diff-toolbar-btn-reject';
    rejectAll.textContent = 'Reject All';
    rejectAll.addEventListener('click', () => _resolveAllChunks(false));

    toolbar.appendChild(status);
    toolbar.appendChild(acceptAll);
    toolbar.appendChild(rejectAll);

    const wrap = document.getElementById('doc-editor-wrap');
    if (wrap) wrap.parentNode.insertBefore(toolbar, wrap);
  }

  /** Render per-chunk accept/reject buttons in a gutter overlay */
  function _renderDiffGutter() {
    let gutterEl = document.getElementById('doc-diff-gutter');
    if (gutterEl) gutterEl.remove();

    gutterEl = document.createElement('div');
    gutterEl.id = 'doc-diff-gutter';
    gutterEl.className = 'diff-gutter';

    const codeEl = document.getElementById('doc-editor-code');
    if (!codeEl) return;

    // Insert chunk action buttons directly next to the first changed line of each chunk
    // This way they scroll naturally with the content
    requestAnimationFrame(() => {
      for (const chunk of _diffChunks) {
        if (chunk.resolved) continue;
        const firstEl = codeEl.querySelector(`[data-chunk-id="${chunk.id}"]`);
        if (!firstEl) continue;

        const actions = document.createElement('span');
        actions.className = 'diff-chunk-actions';
        actions.dataset.chunkId = chunk.id;

        const acceptBtn = document.createElement('button');
        acceptBtn.className = 'diff-chunk-btn diff-chunk-btn-accept';
        acceptBtn.title = 'Accept change';
        acceptBtn.innerHTML = '✓';
        acceptBtn.addEventListener('click', (e) => { e.stopPropagation(); _resolveChunk(chunk.id, true); });

        const rejectBtn = document.createElement('button');
        rejectBtn.className = 'diff-chunk-btn diff-chunk-btn-reject';
        rejectBtn.title = 'Reject change';
        rejectBtn.innerHTML = '✗';
        rejectBtn.addEventListener('click', (e) => { e.stopPropagation(); _resolveChunk(chunk.id, false); });

        actions.appendChild(acceptBtn);
        actions.appendChild(rejectBtn);

        // Insert at the start of the first line span
        firstEl.style.position = 'relative';
        firstEl.appendChild(actions);
      }
    });
  }

  /** Update the toolbar status text */
  function _updateDiffStatus(statusEl) {
    const el = statusEl || document.getElementById('diff-toolbar-status');
    if (!el) return;
    const resolved = _diffChunks.length - _diffUnresolvedCount;
    el.textContent = `${resolved} / ${_diffChunks.length} changes resolved`;
  }

  function _scrollToDiffChunk(chunkId) {
    if (chunkId == null) return;
    const firstEl = document.querySelector(`[data-chunk-id="${chunkId}"]`);
    const highlight = document.getElementById('doc-editor-highlight');
    const textarea = document.getElementById('doc-editor-textarea');
    if (!firstEl || !highlight) return;
    const target = Math.max(0, firstEl.offsetTop - 80);
    highlight.scrollTop = target;
    if (textarea) textarea.scrollTop = target;
    const gutter = document.getElementById('doc-line-numbers');
    const lineNums = gutter && _lineNumberContentEl(gutter);
    if (lineNums) lineNums.style.transform = `translateY(${-target}px)`;
  }

  /** Resolve a single chunk */
  function _resolveChunk(chunkId, accept) {
    const chunk = _diffChunks.find(c => c.id === chunkId);
    if (!chunk || chunk.resolved) return;

    chunk.resolved = true;
    chunk.accepted = accept;
    _diffUnresolvedCount--;

    // Fade resolved lines in the overlay
    const codeEl = document.getElementById('doc-editor-code');
    if (codeEl) {
      codeEl.querySelectorAll(`[data-chunk-id="${chunkId}"]`).forEach(el => {
        el.classList.add('diff-chunk-resolved');
      });
    }

    // Remove the gutter buttons for this chunk
    const gutterActions = document.querySelector(`.diff-chunk-actions[data-chunk-id="${chunkId}"]`);
    if (gutterActions) gutterActions.remove();

    _updateDiffStatus();

    // Persist partial progress so refresh doesn't lose individually-resolved chunks
    _applyResolvedChunksToTextarea();
    _queueTextSave(0);

    if (_diffUnresolvedCount === 0) {
      setTimeout(() => exitDiffMode(false), 300);
    } else {
      const nextChunk = _diffChunks.find(c => !c.resolved);
      requestAnimationFrame(() => _scrollToDiffChunk(nextChunk?.id));
    }
  }

  /** Compute current content from old + resolved chunk decisions; unresolved chunks
   *  default to the original (rejected) until the user decides. Updates textarea. */
  function _applyResolvedChunksToTextarea() {
    const textarea = document.getElementById('doc-editor-textarea');
    if (!textarea) return;
    const entries = _computeLineDiff(_diffOldContent || '', _diffNewContent || '');
    const result = [];
    let chunkIdx = 0;
    let i = 0;
    while (i < entries.length) {
      if (entries[i].type === 'equal') {
        result.push(entries[i].line);
        i++;
      } else {
        const chunk = _diffChunks[chunkIdx++];
        const chunkOld = [], chunkNew = [];
        while (i < entries.length && entries[i].type !== 'equal') {
          if (entries[i].type === 'delete') chunkOld.push(entries[i].line);
          else chunkNew.push(entries[i].line);
          i++;
        }
        // Resolved+accepted → use new; resolved+rejected OR unresolved → keep old
        if (chunk && chunk.resolved && chunk.accepted) {
          result.push(...chunkNew);
        } else {
          result.push(...chunkOld);
        }
      }
    }
    textarea.value = result.join('\n');
  }

  /** Resolve all chunks at once */
  function _resolveAllChunks(accept) {
    for (const chunk of _diffChunks) {
      if (!chunk.resolved) {
        chunk.resolved = true;
        chunk.accepted = accept;
      }
    }
    _diffUnresolvedCount = 0;
    exitDiffMode(false);
  }

  /** Exit diff mode and apply resolved changes */
  function exitDiffMode(discard) {
    if (!_diffModeActive) return;
    _diffModeActive = false;
    const acceptedAnyDiffChunk = !discard && _diffChunks.some(chunk => chunk && chunk.resolved && chunk.accepted);

    const textarea = document.getElementById('doc-editor-textarea');
    const codeEl = document.getElementById('doc-editor-code');
    const wrap = document.getElementById('doc-editor-wrap');
    if (wrap) wrap.classList.remove('diff-mode');

    if (discard) {
      // Reject all — restore original content
      if (textarea) textarea.value = _diffOldContent || '';
    } else {
      // Build final content from resolved chunks
      const oldLines = (_diffOldContent || '').split('\n');
      const newLines = (_diffNewContent || '').split('\n');
      const entries = _computeLineDiff(_diffOldContent || '', _diffNewContent || '');

      const result = [];
      let chunkIdx = 0;
      let i = 0;
      while (i < entries.length) {
        if (entries[i].type === 'equal') {
          result.push(entries[i].line);
          i++;
        } else {
          // Find the matching chunk
          const chunk = _diffChunks[chunkIdx++];
          // Skip all entries belonging to this chunk
          const chunkOld = [], chunkNew = [];
          while (i < entries.length && entries[i].type !== 'equal') {
            if (entries[i].type === 'delete') chunkOld.push(entries[i].line);
            else chunkNew.push(entries[i].line);
            i++;
          }
          if (chunk && chunk.accepted) {
            result.push(...chunkNew);
          } else {
            result.push(...chunkOld);
          }
        }
      }
      if (textarea) textarea.value = result.join('\n');
    }

    // Restore editor state
    if (textarea) textarea.readOnly = false;
    if (codeEl) delete codeEl.dataset.hasDiff;

    // Clean up toolbar and any remaining chunk action buttons
    const toolbar = document.getElementById('doc-diff-toolbar');
    if (toolbar) toolbar.remove();
    document.querySelectorAll('.diff-chunk-actions').forEach(el => el.remove());

    // Reset state
    _diffOldContent = null;
    _diffNewContent = null;
    _diffChunks = [];
    _diffUnresolvedCount = 0;

    const diffBtn = document.getElementById('doc-diff-toggle-btn');
    if (diffBtn) diffBtn.classList.remove('active');

    syncHighlighting();
    updateLineNumbers(textarea ? textarea.value : '');
    if (discard) saveDocument({ silent: true });
    else _queueTextSave(0);
    if (acceptedAnyDiffChunk) {
      const lang = ((docs.get(activeDocId)?.language) || document.getElementById('doc-language-select')?.value || '').toLowerCase();
      if (lang === 'markdown') {
        requestAnimationFrame(() => _setMarkdownPreviewActive(true, { remember: true }));
      }
    }
  }

  let _suggestionTotal = 0;
  let _suggestionIndex = 0;

  // Override handleDocSuggestions to track total
  const _origHandleDocSuggestions = handleDocSuggestions;
  // (total is set inside handleDocSuggestions before _showCurrentSuggestion)

  /** Apply a single suggestion edit without removing from queue */
  function _applySuggestion(sugg) {
    const textarea = document.getElementById('doc-editor-textarea');
    if (textarea && sugg.find && textarea.value.includes(sugg.find)) {
      textarea.value = textarea.value.replace(sugg.find, sugg.replace);
      syncHighlighting();
      // Programmatic replacements do not fire input. Accept All changes
      // the same textarea several times in a single event.
      _queueTextSave(0);
    }
  }

  /** Animate transition to next suggestion */
  function _animateNext() {
    _saveSuggestionsToStorage();
    const old = document.getElementById('doc-suggestion-active');
    if (old) {
      if (old._cleanup) old._cleanup();
      old.style.transition = 'opacity 0.15s, transform 0.15s';
      old.style.opacity = '0';
      old.style.transform = 'translateY(-10px)';
      setTimeout(() => {
        old.remove();
        _showCurrentSuggestion();
      }, 150);
    } else {
      _showCurrentSuggestion();
    }
  }

  // `B866`'s sweep: escaped four characters, not five. Also handed to
  // `documentLibrary.js` as `config.esc` (in `init`), so it was two files' escaper.
  function _esc(s) {
    return uiModule.esc(s || '');
  }

  /** Accept a suggestion — apply the edit */
  function acceptSuggestion(id) {
    const sugg = _activeSuggestions.find(s => s.id === id);
    if (!sugg) return;

    _applySuggestion(sugg);

    // Animate card out
    sugg.cardEl.style.transition = 'opacity 0.2s, transform 0.2s';
    sugg.cardEl.style.opacity = '0';
    sugg.cardEl.style.transform = 'translateX(10px)';
    setTimeout(() => sugg.cardEl.remove(), 200);

    _activeSuggestions = _activeSuggestions.filter(s => s.id !== id);
    _clearSuggestionHighlight();
  }

  /** Dismiss a suggestion — just remove the card */
  function dismissSuggestion(id) {
    const sugg = _activeSuggestions.find(s => s.id === id);
    if (!sugg) return;

    sugg.cardEl.style.transition = 'opacity 0.15s';
    sugg.cardEl.style.opacity = '0';
    setTimeout(() => sugg.cardEl.remove(), 150);

    _activeSuggestions = _activeSuggestions.filter(s => s.id !== id);
    _clearSuggestionHighlight();
  }

  /** Clear all suggestion cards */
  // One suggestion is on screen at a time: #doc-suggestion-active, built by
  // _showCurrentSuggestion() and appended to <body> with position:fixed. The
  // multi-card #doc-suggestions-container it replaced is gone — nothing
  // creates it, nothing appends into it and it has no CSS — so removing the
  // active card is the whole teardown.
  function clearAllSuggestions(keepStored = false) {
    _activeSuggestions = [];
    _suggestionTotal = 0;
    if (!keepStored) _saveSuggestionsToStorage();
    _clearSuggestionHighlight();
    _clearInlineDiff();
    const old = document.getElementById('doc-suggestion-active');
    if (old) { if (old._cleanup) old._cleanup(); old.remove(); }
    // Restore line numbers
    const ta = document.getElementById('doc-editor-textarea');
    if (ta) updateLineNumbers(ta.value);
  }

  /** Highlight the referenced text in the editor when hovering a suggestion */
  function _highlightSuggestionText(findText) {
    _clearSuggestionHighlight();
    const textarea = document.getElementById('doc-editor-textarea');
    const wrap = document.getElementById('doc-editor-wrap');
    if (!textarea || !wrap) return;

    const text = textarea.value;
    const idx = text.indexOf(findText);
    if (idx === -1) return;

    const style = getComputedStyle(textarea);
    const paddingTop = parseFloat(style.paddingTop) || 10;
    const paddingLeft = parseFloat(style.paddingLeft) || 48;
    const lineHeight = parseFloat(style.lineHeight) || 20;

    let mirror = document.getElementById('doc-selection-mirror');
    if (!mirror) return;

    const beforeStart = text.substring(0, idx);
    const lastNewline = beforeStart.lastIndexOf('\n');
    const startLineBegin = lastNewline + 1;
    mirror.textContent = text.substring(0, startLineBegin);
    const startTop = mirror.scrollHeight - paddingTop;

    const endIdx = idx + findText.length;
    const afterEnd = text.indexOf('\n', endIdx);
    const endLineEnd = afterEnd === -1 ? text.length : afterEnd;
    mirror.textContent = text.substring(0, endLineEnd);
    const endBottom = mirror.scrollHeight - paddingTop;
    mirror.textContent = '';

    const top = paddingTop + startTop - textarea.scrollTop;
    const height = Math.max(endBottom - startTop, lineHeight);

    const highlight = document.createElement('div');
    highlight.className = 'doc-suggestion-highlight';
    highlight.id = 'doc-suggestion-hover-hl';
    highlight.style.top = top + 'px';
    highlight.style.left = paddingLeft + 'px';
    highlight.style.right = '0';
    highlight.style.height = height + 'px';
    wrap.appendChild(highlight);

    // Don't auto-scroll here — caller handles scrolling
  }

  /** Remove hover highlight */
  function _clearSuggestionHighlight() {
    const hl = document.getElementById('doc-suggestion-hover-hl');
    if (hl) hl.remove();
  }

  /** Run the document's code using the in-browser code runner */
  function runDocument() {
    const textarea = document.getElementById('doc-editor-textarea');
    if (!textarea || !textarea.value.trim()) return;

    const code = textarea.value;
    const langSelect = document.getElementById('doc-language-select');
    const lang = (langSelect ? langSelect.value : '').toLowerCase();

    // Get or create the output panel below the editor
    let outputPanel = document.getElementById('doc-run-output');
    if (!outputPanel) {
      outputPanel = document.createElement('div');
      outputPanel.id = 'doc-run-output';
      outputPanel.className = 'doc-run-output';
      const editorWrap = document.getElementById('doc-editor-wrap');
      if (editorWrap) editorWrap.after(outputPanel);
    }
    outputPanel.style.display = 'block';
    outputPanel.innerHTML = '';

    if (_isRenderLang(lang)) {
      // HTML / SVG / XML — render inline in the sandboxed preview iframe.
      outputPanel.style.display = 'none';
      toggleHtmlPreview();
      return;
    }

    if (!codeRunnerModule) {
      outputPanel.innerHTML = '<pre class="doc-run-error">Code runner not loaded</pre>';
      setTimeout(() => { if (outputPanel) outputPanel.style.display = 'none'; }, 5000);
      return;
    }

    if (lang === 'bash' || lang === 'sh' || lang === 'shell' || lang === 'zsh') {
      codeRunnerModule.runServer(code, outputPanel, 'bash');
      return;
    }

    if (lang === 'python' || lang === 'py') {
      // `B1474`: on the server for an admin, in the browser for everyone else.
      codeRunnerModule.runPythonBlock(code, outputPanel);
      return;
    }

    if (lang === 'javascript' || lang === 'js') {
      codeRunnerModule.runJavaScript(code, outputPanel);
      return;
    }

    outputPanel.innerHTML = '<pre class="doc-run-error">Unsupported language. Supported: bash, python, javascript, html</pre>';
    setTimeout(() => { if (outputPanel) outputPanel.style.display = 'none'; }, 5000);
  }

  /** Copy document content to clipboard */
  async function copyDocument() {
    const textarea = document.getElementById('doc-editor-textarea');
    if (!textarea || !textarea.value) return;
    if (uiModule && uiModule.copyToClipboard) {
      await uiModule.copyToClipboard(textarea.value);
    } else {
      try {
        await navigator.clipboard.writeText(textarea.value);
      } catch (e) { /* ignore */ }
    }
    if (uiModule) uiModule.showToast('Copied to clipboard');
  }

  /* ---- Per-tab context menu ---- */

  let _docTabMenu = null; // singleton dropdown element

  function _closeDocTabMenu() {
    if (_docTabMenu) { _docTabMenu.style.display = 'none'; }
  }

  async function showDocTabMenu(btnEl, docId) {
    // Toggle off if already open for this doc
    if (_docTabMenu && _docTabMenu.style.display === 'block' && _docTabMenu._docId === docId) {
      _closeDocTabMenu();
      return;
    }

    // Capture button position before any DOM changes
    const _menuAnchorRect = btnEl.getBoundingClientRect();

    // Switch to this doc if not already active
    if (docId !== activeDocId) await switchToDoc(docId);
    if (!isOpen || docId !== activeDocId) return;

    const doc = docs.get(docId);
    if (!doc) return;

    // Create singleton menu container once
    if (!_docTabMenu) {
      _docTabMenu = document.createElement('div');
      _docTabMenu.className = 'doc-tab-dropdown';
      // `P3-18`: the per-open value below is the one that matters; this
      // initial one is `display:none` and is kept in step so the two do not
      // drift into disagreeing about the same element.
      _docTabMenu.style.cssText = 'position:fixed;z-index:' + topPortalZ() + ';min-width:0;width:max-content;padding:4px;background:var(--panel);border:1px solid var(--border);border-radius:8px;box-shadow:0 8px 24px rgba(0,0,0,0.3);backdrop-filter:blur(12px);font-size:12px;display:none;';
      document.body.appendChild(_docTabMenu);
      // Close on outside click
      document.addEventListener('click', (e) => {
        if (_docTabMenu && !_docTabMenu.contains(e.target) && !e.target.closest('.doc-tab-menu-btn')) {
          _closeDocTabMenu();
        }
      });
      document.addEventListener('keydown', (e) => {
        if (e.key !== 'Escape' || !_docTabMenu || _docTabMenu.style.display !== 'block') return;
        e.preventDefault();
        e.stopPropagation();
        e.stopImmediatePropagation?.();
        _closeDocTabMenu();
      }, true);
    }

    const lang = (doc.language || '').toLowerCase();
    const canRun = _isRenderLang(lang) || ['javascript', 'js', 'python', 'py', 'bash', 'sh', 'shell', 'zsh'].includes(lang);

    let previewIcon = '', previewLabel = '';
    const _mdPreview = document.getElementById('doc-md-preview');
    const _csvPreview = document.getElementById('doc-csv-preview');
    const _htmlPreview = document.getElementById('doc-html-preview');
    const _mdActive = _mdPreview && _mdPreview.style.display !== 'none';
    const _csvActive = _csvPreview && _csvPreview.style.display !== 'none';
    const _htmlActive = _htmlPreview && _htmlPreview.style.display !== 'none';
    if (lang === 'markdown') { previewIcon = 'MD'; previewLabel = _mdActive ? 'Edit' : 'Preview'; }
    else if (lang === 'csv') { previewIcon = '⊞'; previewLabel = _csvActive ? 'Edit' : 'Table View'; }
    else if (_isRenderLang(lang)) { previewIcon = '▶'; previewLabel = _htmlActive ? 'Edit' : 'Run / Preview'; }

    const _di = (svg) => `<span class="dropdown-icon">${svg}</span>`;
    const _saveIco = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z"/><polyline points="17 21 17 13 7 13 7 21"/><polyline points="7 3 7 8 15 8"/></svg>';
    const _copyIco = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>';
    const _runIco = playIcon({ size: 14 });
    const _previewIco = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg>';
    const _deleteIco = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/></svg>';

    let items = '';
    items += `<div class="dropdown-item-compact doc-tab-action" data-action="save">${_di(_saveIco)}<span>Save</span></div>`;
    items += `<div class="dropdown-item-compact doc-tab-action" data-action="copy">${_di(_copyIco)}<span>Copy</span></div>`;
    if (canRun) {
      items += `<div class="dropdown-item-compact doc-tab-action" data-action="run">${_di(_runIco)}<span>Run</span></div>`;
    }
    if (previewLabel) {
      items += `<div class="dropdown-item-compact doc-tab-action" data-action="preview"><span class="dropdown-icon">${previewIcon}</span><span>${previewLabel}</span></div>`;
    }
    const _downloadIco = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>';
    items += `<div class="dropdown-item-compact doc-tab-action" data-action="download">${_di(_downloadIco)}<span>Download</span></div>`;
    // "Send signed reply" — only if this doc was opened from an email attachment
    if (doc.sourceEmailUid && doc.sourceEmailFolder) {
      const _sendBackIco = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="9 17 4 12 9 7"/><path d="M20 18v-2a4 4 0 0 0-4-4H4"/></svg>';
      items += `<div class="dropdown-item-compact doc-tab-action" data-action="signed-reply">${_di(_sendBackIco)}<span>Send signed reply</span></div>`;
    }
    const _closeIco = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';
    items += `<div class="dropdown-item-compact doc-tab-action" data-action="close">${_di(_closeIco)}<span>Close</span></div>`;
    items += `<div class="dropdown-divider"></div>`;
    items += `<div class="dropdown-item-compact doc-tab-action doc-tab-action-delete" data-action="delete">${_di(_deleteIco)}<span>Delete</span></div>`;

    _docTabMenu.innerHTML = items;
    _docTabMenu.style.display = 'block';
    _docTabMenu._docId = docId;

    // Position: anchor to the tab bar bottom, aligned to button horizontally
    const rect = _menuAnchorRect;
    const tabBar = document.getElementById('doc-tab-bar');
    const barBottom = tabBar ? tabBar.getBoundingClientRect().bottom : rect.bottom;
    _docTabMenu.style.position = 'fixed';
    _docTabMenu.style.zIndex = String(topPortalZ());   // `P3-18`
    _docTabMenu.style.left = rect.left + 'px';
    _docTabMenu.style.top = (barBottom + 2) + 'px';

    // Clamp to viewport edges
    requestAnimationFrame(() => {
      const menuRect = _docTabMenu.getBoundingClientRect();
      if (menuRect.right > window.innerWidth - 8) {
        _docTabMenu.style.left = (window.innerWidth - menuRect.width - 8) + 'px';
      }
      if (menuRect.left < 8) {
        _docTabMenu.style.left = '8px';
      }
      if (menuRect.bottom > window.innerHeight - 8) {
        _docTabMenu.style.top = (barBottom - menuRect.height - 4) + 'px';
      }
    });

    // Wire action clicks
    _docTabMenu.querySelectorAll('.doc-tab-action').forEach(item => {
      item.addEventListener('click', (e) => {
        e.stopPropagation();
        const action = item.dataset.action;
        _closeDocTabMenu();
        switch (action) {
          case 'save': saveDocument(); break;
          case 'copy': copyDocument(); break;
          case 'run': runDocument(); break;
          case 'preview':
            if (lang === 'markdown') toggleMarkdownPreview();
            else if (lang === 'csv') toggleCsvPreview();
            else if (_isRenderLang(lang)) toggleHtmlPreview();
            break;
          case 'download': {
            const btn = document.getElementById('doc-fontsize-btn') || document.getElementById('doc-language-select');
            showExportMenu(null, btn?.getBoundingClientRect());
            break;
          }
          case 'signed-reply': _sendSignedReply(docId); break;
          case 'close': closeTab(docId); break;
          case 'delete': deleteActiveDocument(); break;
        }
      });
    });
  }

  /**
   * "Send signed reply" — flatten the current PDF (form fields + signature
   * stamps + freeform annotations), drop it into the compose-uploads dir,
   * then either:
   *   1. add the attachment to an existing open email draft for the same
   *      source thread (so multiple signed docs accumulate into one reply), or
   *   2. create a fresh email-language draft document pre-filled with To /
   *      Subject / In-Reply-To / References and the first attachment.
   * Switches the doc panel to that draft so the user can review + send.
   */
  async function _sendSignedReply(docId) {
    const doc = docs.get(docId);
    if (!doc || !doc.sourceEmailUid) return;
    if (uiModule) uiModule.showToast('Preparing signed reply…');
    let result;
    try {
      const res = await fetch(`${API_BASE}/api/document/${encodeURIComponent(docId)}/prepare-signed-reply`, {
        method: 'POST',
        credentials: 'same-origin',
      });
      result = await res.json().catch(() => ({}));
      if (!res.ok || !result.ok) {
        const msg = (result && result.error) || `HTTP ${res.status}`;
        if (uiModule) uiModule.showError(`Couldn't prepare signed reply: ${msg}`);
        return;
      }
    } catch (e) {
      console.error('prepare-signed-reply failed:', e);
      if (uiModule) uiModule.showError("Couldn't prepare signed reply");
      return;
    }

    const att = result.attachment;
    const reply = result.reply || {};
    const mid = reply.source_message_id || doc.sourceEmailMessageId || '';

    // 1) Already have a draft tab open for this source thread? Append.
    for (const [, d] of docs) {
      if (d.language === 'email' && d._draftForMessageId === mid && mid) {
        d._composeAtts = (d._composeAtts || []).concat([att]);
        await loadDocument(d.id);
        _renderComposeAttachments();
        if (uiModule) uiModule.showToast(`Added "${att.filename}" to the reply draft`);
        return;
      }
    }

    // 2) Otherwise create a fresh email draft.
    const headerLines = [
      `To: ${reply.to || ''}`,
      `Subject: ${reply.subject || ''}`,
      reply.in_reply_to ? `In-Reply-To: ${reply.in_reply_to}` : null,
      reply.references ? `References: ${reply.references}` : null,
      reply.source_uid ? `X-Source-UID: ${reply.source_uid}` : null,
      reply.source_folder ? `X-Source-Folder: ${reply.source_folder}` : null,
    ].filter(Boolean);
    const content = headerLines.join('\n') + '\n---\n\nHi' + (reply.to_name ? ' ' + reply.to_name.split(/\s+/)[0] : '') + ',\n\nPlease find the signed copy attached.\n\nBest,\n';

    let draftId = null;
    try {
      // Use the source PDF's session if available; else fall back to current.
      let sessionId = doc.sessionId
        || _lastSessionId
        || (sessionModule && sessionModule.getCurrentSessionId());
      if (!sessionId) {
        try { sessionId = await _autoCreateSession(); } catch (_) {}
      }
      const cRes = await fetch(`${API_BASE}/api/document`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({
          session_id: sessionId,
          title: reply.subject || 'Signed reply',
          language: 'email',
          content,
        }),
      });
      const created = await cRes.json();
      draftId = created && (created.id || created.doc_id);
      if (!draftId) throw new Error('No draft id returned');
    } catch (e) {
      console.error('Failed to create draft doc:', e);
      if (uiModule) uiModule.showError("Couldn't create reply draft");
      return;
    }

    // Tag the draft (in-memory only) with the thread message-id so future
    // signed PDFs from the same email get appended to this same draft.
    addDocToTabs({
      id: draftId,
      title: reply.subject || 'Signed reply',
      language: 'email',
      current_content: content,
      version_count: 1,
    }, doc.sessionId);
    const draft = docs.get(draftId);
    if (draft) {
      draft._composeAtts = [att];
      draft._draftForMessageId = mid;
      if (reply.account_id) draft._draftAccountId = reply.account_id;
    }

    await loadDocument(draftId);
    _renderComposeAttachments();
    if (uiModule) uiModule.showToast(`Reply draft ready — "${att.filename}" attached`);
  }

  // Preserve the existing backend, permissions and conflict decision. Only
  // locally edited text may hold the pane open; a preview or a streamed
  // update must never become a write just because someone pressed Close.
  function _queueTextSave(ms) {
    const id = activeDocId;
    const doc = docs.get(id);
    if (doc && doc.language !== 'email' && (!doc.shared || doc.shared.role === 'editor')) {
      doc._dirty = (doc._dirty || 0) + 1;
    }
    clearTimeout(_autoSaveDebounce);
    _autoSaveDebounce = setTimeout(() => {
      _autoSaveDebounce = null;
      if (id && activeDocId === id) saveDocument({ silent: true });
    }, ms);
  }

  function _pendingEdits() {
    const doc = docs.get(activeDocId);
    return !!(_creatingFromInput || _createFailed || doc?._dirty || doc?._writing);
  }

  function _saveNotice(message, failed = false) {
    const row = document.getElementById('doc-save-row');
    if (!row) return;
    row.hidden = !message;
    document.getElementById('doc-save-state').textContent = message;
    document.getElementById('doc-save-retry').hidden = !failed;
  }

  async function _settleEdits() {
    if (_leavingEditor) return false;
    const editor = document.getElementById('doc-editor-textarea');
    if (!editor) return false;
    _leavingEditor = true;
    try {
      const failed = document.getElementById('doc-save-retry')?.hidden === false;
      if (failed && uiModule?.askBeforeLeaving) {
        const choice = await uiModule.askBeforeLeaving('Document');
        if (choice === 'keep' || editor !== document.getElementById('doc-editor-textarea')) return false;
        if (choice === 'discard') {
          const doc = docs.get(activeDocId);
          if (doc) {
            editor.value = doc.content = doc.base ?? '';
            doc._dirty = 0;
            syncHighlighting();
          } else editor.value = '';
          _createFailed = false;
          clearTimeout(_autoSaveDebounce);
          _autoSaveDebounce = null;
          _saveNotice('');
          return true;
        }
      }
      _saveNotice('Saving changes…');
      if (_creatingFromInput || _createFailed) {
        if (!await (_creatingFromInput || _autoCreateFromInput(editor.value))) return false;
      }
      if (editor !== document.getElementById('doc-editor-textarea')) return false;
      const id = activeDocId;
      const doc = docs.get(id);
      // A second edit during a slow save gets its own snapshot. A failed
      // write never closes the pane or retries itself indefinitely.
      while (doc && (doc._writing || doc._dirty)) {
        clearTimeout(_autoSaveDebounce);
        _autoSaveDebounce = null;
        const ok = await (doc._writing || saveDocument({ silent: true }));
        if (!ok || editor !== document.getElementById('doc-editor-textarea') || id !== activeDocId || docs.get(id) !== doc) return false;
      }
      _saveNotice('');
      return true;
    } finally {
      _leavingEditor = false;
    }
  }

  /** Serialize saves of the same text document, including explicit versions. */
  export async function saveDocument({ silent = false, forceVersion = false } = {}) {
    const id = activeDocId;
    const doc = docs.get(id);
    if (!doc || doc.language === 'email') return _writeDocument({ silent, forceVersion });
    if (doc._writing) {
      const ok = await doc._writing;
      if (!ok || activeDocId !== id || docs.get(id) !== doc) return false;
      if (!forceVersion && !doc._dirty) return true;
      return saveDocument({ silent, forceVersion });
    }
    const edit = doc._dirty;
    const write = _writeDocument({ silent, forceVersion });
    doc._writing = write;
    try {
      const ok = await write;
      if (ok && doc._dirty === edit) doc._dirty = 0;
      if (id === activeDocId && docs.get(id) === doc) {
        if (!ok && doc._dirty) _saveNotice('Could not save. Your changes are still here.', true);
        else if (!doc._dirty) _saveNotice('');
      }
      return ok;
    } finally {
      if (doc._writing === write) doc._writing = null;
    }
  }

  async function _writeDocument({ silent, forceVersion }) {
    if (!activeDocId) return false;
    const textarea = document.getElementById('doc-editor-textarea');
    if (!textarea) return false;
    const savingDocId = activeDocId;
    saveCurrentToMap();
    const localDoc = docs.get(savingDocId);
    const contentToSave = localDoc?.content ?? textarea.value;
    // `B2557`: a viewer or commenter has nothing to save, and a document
    // more than one person can edit names the text this edit started from.
    if (localDoc?.shared && localDoc.shared.role !== 'editor') return false;
    if (localDoc?._conflictOpen) return false;
    const base = localDoc && (localDoc.shared || localDoc.shareCount) ? localDoc.base : undefined;

    try {
      const res = await fetch(`${API_BASE}/api/document/${savingDocId}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({
          content: contentToSave,
          force_version: !!forceVersion,
          summary: forceVersion ? 'Saved version' : undefined,
          base,
        }),
      });
      if (res.status === 409) {
        const detail = (await res.json().catch(() => ({})))?.detail || {};
        if (await _resolveDocConflict(savingDocId, localDoc, detail.document)) {
          if (activeDocId !== savingDocId || docs.get(savingDocId) !== localDoc) return false;
          return _writeDocument({ silent, forceVersion });
        }
        return false;
      }
      if (res.status === 404 && localDoc?._dirty) return false;
      if (res.status === 404) {
        if (silent && localDoc?.language === 'email') {
          return false;
        }
        // Streaming/empty email drafts can leave a local tab pointing at a temp
        // or already-deleted document. Do not keep surfacing autosave errors for
        // a document the backend no longer knows about.
        if (docs.has(savingDocId)) docs.delete(savingDocId);
        if (activeDocId === savingDocId) {
          activeDocId = null;
          renderTabs();
        }
        _syncDocIndicator();
        if (!silent && uiModule) uiModule.showError('Document no longer exists');
        return false;
      }
      if (!res.ok) throw new Error(`Document save failed: HTTP ${res.status}`);
      const doc = await res.json();
      const badge = activeDocId === savingDocId && document.getElementById('doc-version-badge');
      if (badge) { const _v = doc.version_count || 1; badge.textContent = `v${_v}`; badge.style.display = _v > 1 ? '' : 'none'; }
      // Update map
      if (localDoc && docs.get(savingDocId) === localDoc) {
        const next = doc.version_count || 1;
        const changed = localDoc.version !== next;
        localDoc.version = next;
        if (changed) renderTabs();
        localDoc.base = doc.current_content ?? contentToSave;   // `B2557`
      }
      _syncDocIndicator();
      if (!silent && uiModule) uiModule.showToast(forceVersion ? 'New version saved' : 'Document saved');
      return true;
    } catch (e) {
      console.error('Failed to save document:', e);
      const now = Date.now();
      // The persistent inline recovery already says this. A second toast
      // would cover Close on a phone.
      if (uiModule && (!silent || (!localDoc?._dirty && now - _lastAutoSaveErrorAt > 10000))) {
        uiModule.showError(silent ? 'Autosave failed' : 'Failed to save document');
        _lastAutoSaveErrorAt = now;
      }
      return false;
    }
  }

  /** Export/download the active document */
  let _docxReady = null;
  function ensureDocx() {
    if (_docxReady) return _docxReady;
    if (window.docx) return (_docxReady = Promise.resolve());
    _docxReady = new Promise((resolve, reject) => {
      const s = document.createElement('script');
      s.src = '/static/lib/docx.umd.min.js';
      s.onload = resolve;
      s.onerror = () => reject(new Error('Failed to load DOCX library'));
      document.head.appendChild(s);
    });
    return _docxReady;
  }

  /**
   * `B421`. The raster PDF's three libraries, each upstream's own published
   * file and each bumpable on its own (`D-2026-10-29-02` §2). This loaded one
   * `html2pdf.bundle.min.js`, which carried jsPDF 4.0.0 and DOMPurify 3.3.1
   * inside it — twenty-seven open advisories between them — and could move
   * only when html2pdf.js published a rebuild. jsPDF's own `html()` replaces
   * it, and looks html2canvas and DOMPurify up on `window` when it runs
   * (`globalObject["html2canvas"]`, `globalObject["DOMPurify"]`), so all three
   * are on the page before it is called. In order, and one at a time: a
   * script that did not load is named in the refusal, and the next attempt
   * fetches only what is still missing.
   */
  const PDF_LIBS = [
    { src: '/static/lib/purify.min.js', global: 'DOMPurify' },
    { src: '/static/lib/html2canvas.min.js', global: 'html2canvas' },
    { src: '/static/lib/jspdf.umd.min.js', global: 'jspdf' },
  ];
  let _pdfLibsReady = null;
  function ensurePdfLibs() {
    if (_pdfLibsReady) return _pdfLibsReady;
    _pdfLibsReady = PDF_LIBS.reduce((ready, lib) => ready.then(() => (window[lib.global]
      ? null
      : new Promise((resolve, reject) => {
        const s = document.createElement('script');
        s.src = lib.src;
        s.onload = resolve;
        s.onerror = () => reject(new Error(`${lib.src.split('/').pop()} did not load`));
        document.head.appendChild(s);
      }))), Promise.resolve()).catch((e) => {
      _pdfLibsReady = null;   // let the next export try again
      throw e;
    });
    return _pdfLibsReady;
  }

  function _getExportBaseName() {
    const doc = docs.get(activeDocId);
    const title = (doc && doc.title) || 'document';
    const safeName = title.replace(/[^a-zA-Z0-9_\-. ]/g, '_').trim() || 'document';
    const ver = doc && doc.version ? `_v${doc.version}` : '';
    return safeName + ver;
  }

  function exportDocument() {
    if (!activeDocId) return;
    const textarea = document.getElementById('doc-editor-textarea');
    if (!textarea) return;
    const doc = docs.get(activeDocId);
    const title = (doc && doc.title) || 'document';
    const lang = document.getElementById('doc-language-select')?.value || '';
    const extMap = {
      javascript: '.js', python: '.py', html: '.html', css: '.css',
      markdown: '.md', json: '.json', yaml: '.yml', bash: '.sh',
      sql: '.sql', rust: '.rs', go: '.go', java: '.java', c: '.c', cpp: '.cpp', csharp: '.cs',
      typescript: '.ts', ruby: '.rb', php: '.php', text: '.txt',
      xml: '.xml', toml: '.toml', ini: '.ini', csv: '.csv',
    };
    const ext = extMap[lang] || '.txt';
    const safeName = title.replace(/[^a-zA-Z0-9_\-. ]/g, '_').trim() || 'document';
    const ver = doc && doc.version ? `_v${doc.version}` : '';
    const mime = lang === 'csv' ? 'text/csv' : lang === 'json' ? 'application/json' : 'text/plain';
    const blob = new Blob([textarea.value], { type: mime });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = safeName + ver + ext;
    a.click();
    URL.revokeObjectURL(a.href);
  }

  // "Import from device" — open a file picker, upload, and immediately open
  // the resulting doc in THIS panel (vs. dumping it in the library and
  // making the user click through).
  function _importFromDevice() {
    const fi = document.createElement('input');
    fi.type = 'file';
    fi.style.display = 'none';
    fi.addEventListener('change', async () => {
      const file = fi.files?.[0];
      try {
        if (file) await _importDeviceFile(file);
      } finally {
        fi.value = '';
        fi.remove();
      }
    });
    document.body.appendChild(fi);
    fi.click();
  }

  /**
   * `B400`. The file *Import from device* was given, imported and opened here.
   *
   * This was the third import path and it converted nothing: it held its own
   * copy of the Library's branches — `.pdf` to `import-pdf`, spreadsheets
   * deferred to the Library (which opened and asked for the file a second
   * time), and everything else through `FileReader.readAsText`. Its comment
   * said it *"mirrors the library's extension logic"*; it mirrored the half
   * without the converters, so a `.docx`, `.pptx`, `.doc` or `.odt` was stored
   * as its own zip or OLE2 bytes (measured in Chromium: `PK\u0003\u0004…`
   * under language `docx`) three clicks away from a Library that gives
   * markdown. Now it is the Library's own per-file function
   * (`importFileAsDocuments`), so the two doors cannot disagree about a file:
   * same converter, same route, same title (`P21-03`), same refusal.
   *
   * Kept from before (`Law 1`): the document is attached to the chat that is
   * open, and opens here as a tab. A workbook opens one tab per sheet, the
   * first in front. No folder is chosen at this door, so it lands Unfiled
   * (`importFileAsDocuments` files into one when the Library passes it).
   * What it could not import is said in words — the server's own reason when
   * it gave one — and nothing is opened.
   */
  async function _importDeviceFile(file) {
    const sid = (sessionModule && sessionModule.getCurrentSessionId && sessionModule.getCurrentSessionId()) || _lastSessionId || '';
    let made;
    try {
      made = await importFileAsDocuments(file, { sessionId: sid || null });
    } catch (err) {
      if (uiModule && uiModule.showError) {
        uiModule.showError(`Couldn't import ${file.name} — ${(err && err.message) || err}`);
      }
      return [];
    }
    const opened = [];
    for (const one of made) {
      const docId = one && (one.id || one.doc_id);
      if (!docId) continue;
      try {
        // Fetch the full doc so addDocToTabs has the proper content +
        // language fields (it's used downstream by switchToDoc).
        const dr = await fetch(`${API_BASE}/api/document/${docId}`, { credentials: 'same-origin' });
        const full = dr.ok ? await dr.json() : { id: docId, title: one.title };
        addDocToTabs(full, full.session_id || sid);
      } catch (_) {
        // Fallback — at least try to show it (may fail silently if not loaded).
        addDocToTabs({ id: docId, title: one.title }, _lastSessionId || '');
      }
      opened.push(docId);
    }
    if (opened.length) switchToDoc(opened[0]);
    return opened;
  }

  function showExportMenu(e, anchorRect) {
    if (e) e.stopPropagation();
    // Remove existing menu if any (toggle off) — tear it down through its
    // registered dismiss so the outside-click listener + Escape-stack entry go.
    const existing = document.getElementById('doc-export-menu');
    if (existing) { dismissOrRemove(existing); return; }

    // Position from provided rect, clicked element, or fallback to language select
    const rect = anchorRect
      || (e && e.target && e.target.closest('button')?.getBoundingClientRect())
      || document.getElementById('doc-language-select')?.getBoundingClientRect();
    if (!rect) return;

    const lang = document.getElementById('doc-language-select')?.value || '';
    const extMap = {
      javascript: '.js', python: '.py', html: '.html', css: '.css',
      markdown: '.md', json: '.json', yaml: '.yml', bash: '.sh',
      sql: '.sql', rust: '.rs', go: '.go', java: '.java', c: '.c', cpp: '.cpp', csharp: '.cs',
      typescript: '.ts', ruby: '.rb', php: '.php', text: '.txt',
      xml: '.xml', toml: '.toml', ini: '.ini', csv: '.csv',
    };
    const ext = extMap[lang] || '.txt';

    const menu = document.createElement('div');
    menu.id = 'doc-export-menu';
    menu.className = 'doc-overflow-menu open';
    menu.style.position = 'fixed';
    menu.style.top = (rect.bottom + 2) + 'px';
    menu.style.right = (window.innerWidth - rect.right) + 'px';
    menu.style.left = 'auto';
    menu.style.zIndex = String(topPortalZ());   // `P3-18`

    const langLabel = lang ? lang.toUpperCase() : 'TXT';
    // Form-backed markdown doc → primary export is the filled PDF, not the
    // markdown source. Promote it to the top of the menu.
    const liveContent = document.getElementById('doc-editor-textarea')?.value
      || docs.get(activeDocId)?.content || '';
    const isForm = _isFormBackedDoc(liveContent);
    const options = [];
    // Import lives at the top of the same dropdown — it's a sibling action
    // ("bring something IN" vs "send something OUT"), and the footer was
    // getting too cramped for dedicated icons.
    options.push({ label: 'Import from library', fn: () => openLibrary() });
    options.push({ label: 'Import from device', fn: () => _importFromDevice(), _divider: true });
    if (isForm) options.push({ label: 'Filled PDF (.pdf)', fn: _downloadFilledPdf });
    // `B2558`: a viewer or commenter of a shared document reads its setup
    // through the exports but does not change it.
    const canSetUp = !docs.get(activeDocId)?.shared || docs.get(activeDocId).shared.role === 'editor';
    if (canSetUp) options.push({ label: 'Page setup\u2026', fn: _openPageSetup });
    options.push(
      { label: 'Export Markdown', fn: exportDocument },
      { label: 'Print as PDF', fn: exportAsPdf },
      { label: 'Export as Word', fn: exportAsDocx, _divider: true },
      { label: 'Save as template\u2026', fn: _saveAsTemplate },   // `B2485`
      { label: 'New from template\u2026', fn: _openTemplates },
    );

    options.forEach(opt => {
      const item = document.createElement('button');
      item.className = 'doc-overflow-item';
      item.textContent = opt.label;
      item.addEventListener('click', (ev) => { ev.stopPropagation(); close(); opt.fn(); });
      menu.appendChild(item);
      if (opt._divider) {
        const sep = document.createElement('div');
        sep.className = 'doc-overflow-divider';
        sep.style.cssText = 'height:1px;margin:3px 6px;background:color-mix(in srgb,var(--border) 60%,transparent);';
        menu.appendChild(sep);
      }
    });

    document.body.appendChild(menu);
    // Flip above the anchor when there's no room below — the Export button now
    // lives in the bottom footer, so the menu would otherwise drop off-screen.
    const mh = menu.offsetHeight;
    if (rect.bottom + mh > window.innerHeight - 8) {
      menu.style.top = 'auto';
      menu.style.bottom = (window.innerHeight - rect.top + 2) + 'px';
    }
    // Outside-click AND Escape both route through the central esc-stack via
    // bindMenuDismiss; onClose owns the actual node removal.
    const close = bindMenuDismiss(menu, () => { menu.remove(); });
  }

  /** The body a document exports as: markdown rendered, anything else as
   *  preformatted text. `B1333`: the HTML item and the PDF item read this. */
  function _exportBodyHtml() {
    const textarea = document.getElementById('doc-editor-textarea');
    const lang = document.getElementById('doc-language-select')?.value || '';
    const text = (textarea && textarea.value) || '';
    if (lang === 'markdown' && markdownModule?.mdToHtml) {
      return markdownModule.mdToHtml(text, { shortcodes: false }); // export: keep :shortcodes: literal
    }
    return '<pre style="white-space:pre-wrap;font-size:12px;font-family:monospace;">' +
      text.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;') + '</pre>';
  }

  /** `B1333`. The one standalone HTML document a document exports as — *Export
   *  HTML* saves it, *Print as PDF* prints it (`Law 7`). `head` is extra markup
   *  for the print (KaTeX's sheet when a formula was typeset). */
  function _exportHtmlDocument(body, { head = '' } = {}) {
    const title = docs.get(activeDocId)?.title || 'document';
    return `<!DOCTYPE html>\n<html><head><meta charset="utf-8"><title>${title.replace(/</g,'&lt;')}</title>${head}</head><body style="max-width:800px;margin:40px auto;font-family:sans-serif;line-height:1.6;padding:0 20px;">\n${body}\n</body></html>`;
  }

  function exportAsHtml() {
    if (!activeDocId) return;
    const textarea = document.getElementById('doc-editor-textarea');
    if (!textarea) return;
    const html = _exportHtmlDocument(_exportBodyHtml());
    const blob = new Blob([html], { type: 'text/html' });
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = _getExportBaseName() + '.html';
    a.click();
    URL.revokeObjectURL(a.href);
    if (uiModule) uiModule.showToast('Exported as HTML');
  }

  /**
   * `B1333`. *Print as PDF* prints the document, not a picture of it.
   *
   * Measured in Chromium (fx6-export, after `B1322`): this rendered through
   * html2canvas at `scale: 2` and embedded JPEG tiles, so the text could not be
   * selected, searched or read by a screen reader, and the file was large —
   * 2.0 MB for 120 lines, 6.8 MB for 400, 6-8 s each. The chat's PDF item has
   * printed a self-contained HTML document in a frame since `B1320`; this is
   * the same frame (`printFrame.js`) printing the standalone HTML *Export HTML*
   * builds (`_exportHtmlDocument`, one builder), with math typeset first as the
   * raster path did. A picture prints in the frame like the text (it is waited
   * for), so nothing needs flattening; the raster is kept for a browser where
   * the frame cannot print (`_rasterisePdf`), which still hands over a file.
   */
  async function exportAsPdf() {
    if (!activeDocId) return;
    const textarea = document.getElementById('doc-editor-textarea');
    if (!textarea) return;
    const container = document.createElement('div');
    container.innerHTML = _exportBodyHtml();
    // `renderMath` typesets the formulas `mdToHtml` left pending; the frame
    // needs KaTeX's sheet for them, and only then.
    await markdownModule.renderMath(container);
    const head = container.querySelector('.katex')
      ? `<link rel="stylesheet" href="${markdownModule.KATEX_CSS}">` : '';
    // `B2558`: the document's page setup, or the old 14 mm page.
    const layout = docs.get(activeDocId)?.layout || null;
    const page = _exportHtmlDocument(container.innerHTML, {
      head: head + '<style>' + pageLayout.printCss(layout, { locale: navigator.language || '' })
        + '@media print{body{margin:0 auto!important' + (layout ? ';max-width:none!important;padding:0!important' : '') + '}'
        + '.code-block-header button,.copy-btn{display:none!important}}</style>',
    });
    if (await printHtmlInFrame(page, { id: 'doc-print-frame', title: _getExportBaseName() })) return;
    await _rasterisePdf();
  }

  /** The fallback PDF, for a browser whose frame cannot print (`B1333`). It
   *  was the only PDF path until then.
   *
   *  `B421` (`D-2026-10-29-02` §2): drawn by jsPDF's own `html()` rather than
   *  html2pdf.js. html2pdf rasterised the page into JPEG tiles; `html()` hands
   *  html2canvas a canvas whose 2D context writes PDF operators, so the text
   *  is text — selectable and searchable, as the printed frame's is. Of
   *  html2pdf's two plugins, what Pantheon used is rebuilt below
   *  (`_pdfLinkBoxes`: a link is a link in the file); the page-break plugin
   *  had nothing to act on — it reads `break-before/after/inside` and the
   *  `html2pdf__page-break` class, and the only such rule in
   *  `static/style.css` is inside `@media print`, which this path never
   *  renders under (measured in Chromium: zero elements of an export's
   *  container carry one). */
  async function _rasterisePdf() {
    const textarea = document.getElementById('doc-editor-textarea');
    if (!textarea) return;
    try {
      await ensurePdfLibs();
    } catch (e) {
      const why = (e && e.message) ? e.message : String(e);
      if (uiModule) uiModule.showError(`Couldn't load the PDF library (${why}) — Export Markdown or Word instead.`);
      return;
    }
    const lang = document.getElementById('doc-language-select')?.value || '';
    const text = textarea.value || '';
    // Render content as HTML for PDF
    let html;
    if (lang === 'markdown' && markdownModule?.mdToHtml) {
      html = markdownModule.mdToHtml(text, { shortcodes: false }); // export: keep :shortcodes: literal
    } else {
      html = '<pre style="white-space:pre-wrap;font-size:11px;font-family:monospace;color:#000;background:#fff;">' +
        text.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;') + '</pre>';
    }
    const container = document.createElement('div');
    container.style.cssText = 'padding:20px;font-family:sans-serif;font-size:12px;color:#000;background:#fff;line-height:1.6;';
    container.innerHTML = html;
    // This container is detached, so the document-scoped flush mdToHtml
    // schedules never sees it. Typeset the deferred math before jsPDF
    // draws it, or the PDF gets raw formula source. renderMath() returns
    // immediately, without loading KaTeX, when there is nothing pending.
    await markdownModule.renderMath(container);
    const baseName = _getExportBaseName();
    if (uiModule) uiModule.showToast('Exporting PDF...');
    // `B1322`: awaited, and a failure says so in one sentence. This was
    // fire-and-forget, so the one failure it had — a colour the rasteriser
    // cannot read — reached nobody but the console.
    try {
      // `B1674`. The fonts this document needs beyond the built-in ones,
      // fetched only now and only those (`_pdfFontsNeeded`). An emoji in
      // prose is `markdown.js`'s icon, a `span.emoji` with no text that the
      // clone's plain styles draw as nothing, so its own character is read
      // from its label: it is named with the rest rather than lost unsaid.
      // `B1687`: and a font that draws it is fetched for it, and draws it —
      // the clone gives such an icon back its character (`_pdfFontRuns`).
      const text = (container.textContent || '') + [...container.querySelectorAll('.emoji[aria-label]')]
        .map((el) => el.getAttribute('aria-label')).join('');
      const needs = _pdfFontsNeeded(text);
      // With faces to embed, only those the file draws with are written
      // into it (jsPDF writes every registered font otherwise, ~85 KB for
      // each face nothing used). Every file's streams are deflated
      // (`PDF_PAGE`, `B1686`): each face jsPDF writes is ~90 KB
      // uncompressed, however few glyphs it holds, and a page of text is
      // its operators written out in full.
      // `B1691`: any face — the symbols face may be the only one.
      const pdf = new window.jspdf.jsPDF(Object.values(needs).some(Boolean)
        ? { ...PDF_PAGE, putOnlyUsedFonts: true } : PDF_PAGE);
      const { fonts, trouble } = await _pdfRegisterFonts(pdf, needs);
      if (fonts.sans) container.style.fontFamily = `${fonts.sans.family}, sans-serif`;
      // `B421`. A string, not the node: `html()` sanitises a string with the
      // DOMPurify shipped beside it before anything is put into this page,
      // and keeps a node as it is. The container is ours and already
      // markdown.js's output; the string branch is what makes the third
      // file do something, and it costs one serialisation.
      await _pdfFromHtml(pdf, container.outerHTML, fonts);
      pdf.save(baseName + '.pdf');
      // Said, not left for the reader of the file to find (`Law 15`).
      // `B1685`: what is said is what happened — the clone hides each of
      // them (`_pdfFontRuns`), so the file has a blank where it was.
      const lost = _undrawableInPdf(text, fonts);
      if (lost.length && uiModule) {
        const shown = lost.slice(0, 8).join(' ') + (lost.length > 8 ? ' …' : '');
        const why = trouble.length ? ` (the font that draws them did not load: ${trouble.join('; ')})` : '';
        uiModule.showError(`Saved — but this PDF can't draw ${shown}${why}, so `
          + `${lost.length === 1 ? 'it is' : 'they are'} left out of the file. `
          + 'Export as Word keeps every character.');
      }
    } catch (e) {
      const why = (e && e.message) ? e.message : String(e);
      if (uiModule) uiModule.showError('PDF export failed: ' + why + ' — Export Markdown or Word instead.');
      else alert('PDF export failed: ' + why);
    }
  }

  /**
   * `B421`. The characters of `text` that jsPDF's `html()` cannot draw.
   *
   * It writes text with the PDF's built-in fonts, whose encoding is WinAnsi
   * (Windows-1252). Measured in Chromium: `Привет мир` came out as
   * `@825B <8@`, `你好世界` as seven Latin-1 letters, an emoji as nothing,
   * and `™` — which the table has — as a space. html2pdf drew pixels and had
   * no such limit. `B1674` gives `html()` TrueType fonts for the rest
   * (`PDF_FONTS`); what none of the document's `fonts` draws either — emoji,
   * scripts neither covers, anything past U+FFFF — is what this names.
   * Whitespace and the invisible format characters (KaTeX's zero-width
   * spaces) are not counted: nobody can be told about a character they
   * cannot see. `B1685`: each one named is left out of the file — hidden in
   * the clone by `_pdfFontRuns`, by the same test of every font — not
   * written into it as noise.
   */
  const _PDF_DRAWABLE = (() => {
    try {
      const dec = new TextDecoder('windows-1252');
      const set = new Set();
      for (let b = 0x20; b < 0x100; b++) set.add(dec.decode(new Uint8Array([b])));
      set.delete('\u2122');
      return set;
    } catch (_) {
      return null;   // no table to check against: say nothing rather than guess
    }
  })();
  // What nobody can be told about, so what is never named nor fetched for:
  // whitespace and the control and invisible format characters. `B1687`: and
  // the variation selectors, which only choose how the character before them
  // is drawn. `❤️` as an emoji keyboard types it carries U+FE0F, which no face
  // draws; with the heart drawn in Inter, the sentence named the selector on
  // its own — and before that the selector alone (`Script=Inherited`) was
  // what fetched Inter.
  const _PDF_UNSEEN = /[\s\p{Cc}\p{Cf}\p{Variation_Selector}]/u;
  function _undrawableInPdf(text, fonts = {}) {
    if (!_PDF_DRAWABLE) return [];
    const out = new Set();
    for (const ch of text) {
      if (_PDF_UNSEEN.test(ch) || _PDF_DRAWABLE.has(ch)) continue;
      if (Object.values(fonts).some((font) => font.draws(ch))) continue;
      out.add(ch);
    }
    return [...out];
  }

  /**
   * `B1674` (`D-2026-10-29-03` §3, "Inter + a CJK font"). The TrueType faces
   * the fallback PDF embeds for what the built-in fonts cannot draw: Inter,
   * the UI's own typeface, for Latin, Greek and Cyrillic, and Noto Sans CJK
   * for Chinese, Japanese and Korean. Both are in `static/lib/pdf-fonts/`,
   * versioned and hashed with the other vendored files (the CJK face is a
   * subset, built by `scripts/build-pdf-cjk-font.py`, of the characters
   * GB 2312, Big5, JIS X 0208 and KS X 1001 encode; CREDITS.md). TrueType
   * because jsPDF embeds `glyf` outlines and not CFF; jsPDF writes only the
   * glyphs a file uses into it.
   *
   * jsPDF draws each run of text in one font, the first of its CSS
   * `font-family` it has, with no fallback from glyph to glyph — and a glyph
   * its font lacks ends the run there (`pdfEscape16` stops at glyph 0). So
   * the document is drawn in Inter when Inter is loaded, and each stretch
   * of text its own font cannot draw is given, in html2canvas's clone, the
   * font that can (`_pdfFontRuns`).
   *
   * The family names are letters only: jsPDF's `font` parser takes nothing
   * else in a family name.
   *
   * `B1691`. And a third, between them: Noto Sans CJK SC's box drawing,
   * blocks, maths, enclosed numbers and dingbats (`├── └──`, `█`, `∀ ∈ ≡`,
   * `⑴ ❶`, `☎ ♠`), cut from the same source as the CJK face by the same
   * script into a 73 KB face of its own — every character of that font
   * outside `_PDF_CJK`'s blocks that neither the built-in fonts nor Inter
   * draws. A Latin document with a pasted `tree` listing lost every
   * connector of it: none was in Inter or in `_PDF_CJK`'s blocks, and the
   * 6.4 MB CJK face that draws them is not worth fetching for a `─`. It is
   * decided by its own table, like Inter (`_pdfFaceDraws`), and comes before
   * the CJK face, so a `─` is drawn from the same face whether or not the
   * document has Chinese in it too.
   */
  const PDF_FONT_DIR = '/static/lib/pdf-fonts/';
  const PDF_FONTS = {
    sans: { family: 'pantheonpdfsans', faces: { normal: 'Inter-Regular.ttf', bold: 'Inter-Bold.ttf',
      italic: 'Inter-Italic.ttf', bolditalic: 'Inter-BoldItalic.ttf' } },
    symbols: { family: 'pantheonpdfsymbols', faces: { normal: 'NotoSansCJKsc-Symbols.subset.ttf' } },
    cjk: { family: 'pantheonpdfcjk', faces: { normal: 'NotoSansCJKsc-Regular.subset.ttf' } },
  };

  // `B1674`. Chinese, Japanese and Korean, by block: Hangul Jamo, the CJK
  // radicals and symbols, kana, Bopomofo, Hangul compatibility jamo, the
  // enclosed and compatibility CJK blocks, Extension A, the unified
  // ideographs, Hangul syllables, compatibility ideographs, the CJK
  // compatibility forms, and halfwidth and fullwidth forms.
  const _PDF_CJK = /[\u1100-\u11ff\u2e80-\u2fdf\u3000-\u33ff\u3400-\u4dbf\u4e00-\u9fff\ua960-\ua97f\uac00-\ud7ff\uf900-\ufaff\ufe30-\ufe4f\uff00-\uffef]/u;

  /** `B1674`. Which of `PDF_FONTS` the text needs, decided before any is
   *  fetched ("loaded only when a document needs it"): Inter for a
   *  character the built-in fonts cannot draw that Inter does, and the CJK
   *  face for a Chinese, Japanese or Korean one.
   *
   *  `B1687`. Inter was decided by script — Latin, Greek, Cyrillic, common
   *  punctuation and symbols — less every `\p{Extended_Pictographic}`
   *  character, as an emoji neither face draws. That property covers ™, ↔,
   *  ▶, ❤, ‼ and seventeen more that Inter draws, so a Latin document's
   *  `Brand™` fetched nothing and its `™` was left out (measured in
   *  Chromium); and Inter was fetched for 3,342 characters it lacks, `─` and
   *  U+FE0F among them. Now it is the font's own answer (`_pdfFaceDraws`).
   *
   *  `B1691`. And the symbols face for what Inter lacks and it draws — a
   *  `tree` listing's `├── └──` fetches 73 KB, not the CJK face's 6.4 MB,
   *  and nothing at all was fetched for it before. */
  function _pdfFontsNeeded(text) {
    const needs = { sans: false, symbols: false, cjk: false };
    if (!_PDF_DRAWABLE) return needs;
    for (const ch of text) {
      if (_PDF_UNSEEN.test(ch) || _PDF_DRAWABLE.has(ch)) continue;
      if (_PDF_CJK.test(ch)) needs.cjk = true;
      else if (_pdfFaceDraws(PDF_FONTS.sans.faces.normal, ch)) needs.sans = true;
      else if (_pdfFaceDraws(PDF_FONTS.symbols.faces.normal, ch)) needs.symbols = true;
    }
    return needs;
  }

  /** `B1687`. Whether the face in `file` draws `ch`, asked before it is
   *  fetched: `pdfFontCoverage.js`, the table
   *  `scripts/build-pdf-font-coverage.mjs` reads out of the vendored file
   *  with the vendored jsPDF — the answer `draws` gets from the loaded face
   *  (`_pdfRegisterFonts`), written down ahead of time rather than a list of
   *  code points kept here (`Law 7`). A face with no table draws nothing by
   *  this measure. Read once, the first time it is asked.
   *
   *  A private-use code point (`_PDF_PRIVATE`) is drawn by no face, here or
   *  once loaded: it means what the font its author used says it means — a
   *  Powerline arrow pasted from a terminal, an icon font's glyph — and
   *  Inter's 745 glyphs there are its own. The table records them, because
   *  it records the font; asking it, they are not the author's character,
   *  and a Latin document holding one fetched no face before this row and
   *  fetches none now. */
  const _PDF_PRIVATE = /\p{Co}/u;
  const _pdfFaceTables = new Map();
  function _pdfFaceDraws(file, ch) {
    if (!_pdfFaceTables.has(file)) {
      const table = new Set();
      for (const range of PDF_FONT_COVERAGE[file] || []) {
        const [first, last = first] = range.split('-').map((hex) => parseInt(hex, 16));
        for (let cp = first; cp <= last; cp++) table.add(cp);
      }
      _pdfFaceTables.set(file, table);
    }
    return ch.length === 1 && !_PDF_PRIVATE.test(ch) && _pdfFaceTables.get(file).has(ch.charCodeAt(0));
  }

  /** `B1674`. A face's bytes as the binary string jsPDF's virtual file
   *  system takes, fetched once per page and kept for the next export. A
   *  failure is forgotten, so the next export asks again. */
  const _pdfFontFiles = new Map();
  function _pdfFontFile(file) {
    if (!_pdfFontFiles.has(file)) {
      const loading = fetch(PDF_FONT_DIR + file).then((res) => {
        if (!res.ok) throw new Error(`${file} answered HTTP ${res.status}`);
        return res.arrayBuffer();
      }).then((buf) => {
        const bytes = new Uint8Array(buf);
        const parts = [];
        for (let i = 0; i < bytes.length; i += 0x8000) {
          parts.push(String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000)));
        }
        return parts.join('');
      }).catch((e) => {
        _pdfFontFiles.delete(file);
        throw e;
      });
      _pdfFontFiles.set(file, loading);
    }
    return _pdfFontFiles.get(file);
  }

  /** `B1674`. Fetch and register with `pdf` each font `needs` names.
   *  Resolves to `{ fonts, trouble }`: `fonts[key]` is `{ family, faces,
   *  draws(ch) }` for each face set that loaded — `draws` asks the font
   *  itself whether it has the character (jsPDF writes one UTF-16 unit per
   *  glyph, so nothing past U+FFFF; `B1687`: and no private-use code point,
   *  `_PDF_PRIVATE`) — and `trouble` is one sentence per set
   *  that did not, so the export still makes a file with the built-in fonts
   *  and says why those characters came out wrong. */
  async function _pdfRegisterFonts(pdf, needs) {
    const fonts = {};
    const trouble = [];
    for (const key of Object.keys(PDF_FONTS)) {
      if (!needs[key]) continue;
      const { family, faces } = PDF_FONTS[key];
      try {
        const styles = Object.keys(faces);
        const bytes = await Promise.all(styles.map((style) => _pdfFontFile(faces[style])));
        styles.forEach((style, i) => {
          if (!pdf.existsFileInVFS(faces[style])) pdf.addFileToVFS(faces[style], bytes[i]);
          pdf.addFont(faces[style], family, style);
        });
        const cmap = pdf.getFont(family, 'normal').metadata;
        fonts[key] = { family, faces,
          draws: (ch) => ch.length === 1 && !_PDF_PRIVATE.test(ch) && cmap.characterToGlyph(ch.charCodeAt(0)) !== 0 };
      } catch (e) {
        trouble.push((e && e.message) ? e.message : String(e));
      }
    }
    return { fonts, trouble };
  }

  // `B1674`. The names jsPDF resolves to its built-in fonts: their own, and
  // the generic families it maps onto them.
  const _PDF_BUILT_IN_FAMILIES = new Set(['helvetica', 'courier', 'times', 'symbol', 'zapfdingbats',
    'sans-serif', 'serif', 'monospace', 'fixed', 'terminal', 'cursive', 'fantasy']);

  /** `B1674`. Which font jsPDF will draw an element in, from its computed
   *  `font-family`, the way jsPDF picks: the first family it has. A key of
   *  `fonts`, or `'std'` for a built-in one. */
  function _pdfFontOf(fontFamily, fonts) {
    for (const raw of String(fontFamily || '').split(',')) {
      const name = raw.trim().replace(/^["']|["']$/g, '').toLowerCase();
      const key = Object.keys(fonts).find((k) => fonts[k].family === name);
      if (key) return key;
      if (_PDF_BUILT_IN_FAMILIES.has(name)) return 'std';
    }
    return 'std';
  }

  /** `B1674`. The font a character is drawn in, where its own (`base`) is
   *  given: its own if that draws it, else the first of `fonts` that does,
   *  else a built-in one if that does — and `null` when none does (`B1685`).
   *  Whitespace stays with its run: html2canvas never draws it inside one
   *  (measured for `B1685`: `10 000` in a built-in font is drawn as
   *  `10` and `000`, the thin space in neither).
   *
   *  `B1685`. That last answer was `'std'`, on the belief that a built-in
   *  font leaves out what it cannot draw. It does not: jsPDF writes a string
   *  holding anything past U+00FF as UTF-16 bytes, and a built-in font draws
   *  those bytes as Windows-1252 letters — `# CODEPROBE 🎉` came out as
   *  `# CODEPROBE Ø<ß‰`, a Hebrew word as `\x05é\x05Ü…`, and every other
   *  letter of the same stretch after a NUL. Measured in Chromium, in a
   *  Latin-only document (no face embedded, so every run is a built-in
   *  font's) as much as beside Inter. */
  function _pdfFontFor(ch, base, fonts) {
    if (/[\s\p{Cc}]/u.test(ch)) return base;
    const draws = (key) => (key === 'std' ? _PDF_DRAWABLE.has(ch) : !!(fonts[key] && fonts[key].draws(ch)));
    if (draws(base)) return base;
    return Object.keys(fonts).find((key) => key !== base && draws(key))
      || (draws('std') ? 'std' : null);
  }

  /** `B1674`. In html2canvas's clone, give every stretch of text the font
   *  that draws it (`_pdfFontFor`), as a `<span data-pdf-font>` naming that
   *  family — so the browser lays it out in the font jsPDF will draw it in.
   *
   *  `B1685`. A stretch no font draws is laid out but not drawn: its span is
   *  `visibility: hidden`, which html2canvas does not paint and the browser
   *  still lays out — so the words around it keep their places, a
   *  zero-width character keeps whatever part it had in the layout (KaTeX
   *  puts one in every stacked formula), and the file has a blank where the
   *  character was rather than noise.
   *  `_undrawableInPdf` names the visible ones in the export's sentence.
   *  Runs for every fallback PDF, a Latin-only one too (`fonts` empty: every
   *  run is a built-in font's, and only what Windows-1252 lacks is hidden).
   *
   *  `B1687`. First, an emoji icon whose character a font of the file draws
   *  is that character again. `markdown.js` draws every
   *  `\p{Extended_Pictographic}` character in prose as a monochrome icon, a
   *  `span.emoji` with no text, which the clone's plain styles draw as
   *  nothing — and that property holds `©` and `®`, which the built-in fonts
   *  draw, and ™, ↔, ▶, ❤ and ‼, which Inter does. Measured in Chromium
   *  before this: `Copyright ©` in prose came out as `Copyright` in every
   *  fallback PDF, said to nobody, and `I ❤️ it` as `I it` with Inter
   *  embedded.
   *  The label is put back whole and laid out like any other text, so a
   *  character of it no font draws — the selector in `❤️`, the flame in
   *  `❤️‍🔥` — is hidden below like any other; an icon none of whose
   *  characters is drawn stays the blank it was, and is named
   *  (`_rasterisePdf` reads the labels).
   *  Returns how many stretches it wrapped. */
  function _pdfFontRuns(root, fonts, win) {
    if (!_PDF_DRAWABLE) return 0;   // no table to check against: change nothing
    const doc = root.ownerDocument;
    root.querySelectorAll('.emoji[aria-label]').forEach((icon) => {
      const label = icon.getAttribute('aria-label') || '';
      if ([...label].some((ch) => !_PDF_UNSEEN.test(ch) && _pdfFontFor(ch, 'std', fonts) !== null)) {
        icon.replaceWith(doc.createTextNode(label));
      }
    });
    const walker = doc.createTreeWalker(root, win.NodeFilter.SHOW_TEXT);
    const nodes = [];
    for (let n = walker.nextNode(); n; n = walker.nextNode()) if (n.parentElement && /\S/.test(n.data)) nodes.push(n);
    let wrapped = 0;
    for (const node of nodes) {
      const base = _pdfFontOf(win.getComputedStyle(node.parentElement).fontFamily, fonts);
      const runs = [];
      for (const ch of node.data) {
        const font = _pdfFontFor(ch, base, fonts);
        const last = runs[runs.length - 1];
        if (last && last.font === font) last.text += ch;
        else runs.push({ font, text: ch });
      }
      if (runs.every((run) => run.font === base)) continue;
      const frag = doc.createDocumentFragment();
      for (const run of runs) {
        if (run.font === base) {
          frag.appendChild(doc.createTextNode(run.text));
          continue;
        }
        const span = doc.createElement('span');
        span.setAttribute('data-pdf-font', '');
        if (run.font === null) span.style.visibility = 'hidden';
        else span.style.fontFamily = run.font === 'std' ? 'sans-serif' : fonts[run.font].family;
        span.textContent = run.text;
        frag.appendChild(span);
        wrapped++;
      }
      node.parentNode.replaceChild(frag, node);
    }
    return wrapped;
  }

  /** `B1674`. The clone's side of the fonts: `@font-face` rules for each
   *  loaded face, at the URL it was fetched from (so the browser's layout
   *  and jsPDF's drawing use the same glyphs and widths), each stretch of
   *  text in the font that draws it, and every face loaded before anything
   *  is measured. html2canvas waits for this (`onclone`'s promise). */
  async function _pdfFontsInClone(clonedDoc, root, fonts) {
    const win = clonedDoc.defaultView;
    const rules = [];
    const loads = [];
    for (const { family, faces } of Object.values(fonts)) {
      for (const [style, file] of Object.entries(faces)) {
        const weight = style.includes('bold') ? 700 : 400;
        const slant = style.includes('italic') ? 'italic' : 'normal';
        rules.push(`@font-face{font-family:${family};src:url("${PDF_FONT_DIR}${file}") format("truetype");`
          + `font-weight:${weight};font-style:${slant}}`);
        loads.push(`${slant} ${weight} 16px ${family}`);
      }
    }
    const sheet = clonedDoc.createElement('style');
    sheet.textContent = rules.join('');
    clonedDoc.head.appendChild(sheet);
    _pdfFontRuns(root, fonts, win);
    await Promise.all(loads.map((font) => clonedDoc.fonts.load(font)));
    await clonedDoc.fonts.ready;
  }

  /** `B421`. A4 portrait in millimetres with a 10 mm margin — the page
   *  html2pdf was asked for (`margin: 10`, `jsPDF: {unit, format,
   *  orientation}`), kept.
   *
   *  `B1686`. And every stream deflated. jsPDF's `compress` is off by
   *  default, and `B1674` turned it on only where a face is embedded, so a
   *  Latin-only file — most of them — went out with its page content as
   *  plain operators: `B1676`'s probe, five pages of text, a table and two
   *  formulas, measured in Chromium at 510,195 B as written and 53,427 B
   *  deflated. */
  const PDF_PAGE = { unit: 'mm', format: 'a4', orientation: 'portrait', compress: true };
  const PDF_MARGIN_MM = 10;
  const MM_PER_CSS_PX = 25.4 / 96;

  /**
   * `B421`. Draw `html` into `pdf` with jsPDF's `html()`, then put its links
   * back.
   *
   * The scale is html2pdf's: the content is laid out as wide as the page's
   * inner width in CSS pixels at 96 per inch (`windowWidth`) and drawn at that
   * width in millimetres (`width`), so 12px type is 9pt on the page, as it was.
   * `html2canvas.scale` is left alone — `html()` derives it from those two,
   * and the `scale: 2` html2pdf took for sharper tiles would draw everything
   * twice the size here. `allowTaint: false` keeps html2canvas's own default,
   * which html2pdf ran with: a picture from another origin is left out rather
   * than poisoning the page's canvas with a `SecurityError` (`html()`
   * defaults it to `true`). `autoPaging: true` cuts at the page edge exactly
   * as html2pdf's tiles did, which is also what lets a link's place be worked
   * out from where it sat on the page (`'text'` moves later lines down by
   * however much it pushed earlier ones, and nothing reports by how much).
   * `B1676`: so the cut is never through a line — the clone is laid out with
   * every line clear of the page edges first (`_keepLinesOffPageEdges`), and
   * the links are measured in that layout, so they move with their words.
   *
   * Resolves to the link boxes it added.
   */
  async function _pdfFromHtml(pdf, html, fonts = {}) {
    const inner = pdf.internal.pageSize.getWidth() - 2 * PDF_MARGIN_MM;
    const windowWidth = inner / MM_PER_CSS_PX;
    const pageHeight = pdf.internal.pageSize.getHeight() - 2 * PDF_MARGIN_MM;
    const embedded = Object.keys(fonts).length > 0;
    let links = [];
    const layout = (clonedEl) => {
      try {
        if (clonedEl) _keepLinesOffPageEdges(clonedEl, pageHeight / (inner / windowWidth));
      } catch (e) {
        // A layout this could not walk still makes a file — with a line
        // cut at an edge, as before `B1676` — rather than none at all.
        console.warn('Could not keep the PDF\'s lines clear of its page edges:', e);
      }
      // Measured in the clone, after its styles changed and its lines
      // moved: that is the layout html2canvas draws, and the page's own
      // sheet is not.
      if (clonedEl) links = _pdfLinkBoxes(clonedEl, inner / windowWidth);
    };
    await pdf.html(html, {
      worker: true,
      margin: PDF_MARGIN_MM,
      width: inner,
      windowWidth,
      autoPaging: true,
      // `B1674`. A list (empty: the faces are registered with `pdf` already,
      // `_pdfRegisterFonts`) is what makes jsPDF's canvas pick a font by
      // family among everything `pdf` has, rather than map each family onto
      // a built-in one. Only when fonts were loaded: a document that needs
      // none is drawn exactly as before.
      ...(embedded ? { fontFaces: [] } : {}),
      html2canvas: {
        allowTaint: false,
        onclone: (clonedDoc, clonedEl) => {
          _plainStylesForPdfClone(clonedDoc);
          // `B1674`: the fonts are in place and loaded before the layout is
          // walked and measured — they change where every line falls.
          if (embedded && clonedEl) return _pdfFontsInClone(clonedDoc, clonedEl, fonts).then(() => layout(clonedEl));
          // `B1685`: with no face embedded, what the built-in fonts cannot
          // draw is still hidden rather than written as noise.
          if (clonedEl) _pdfFontRuns(clonedEl, fonts, clonedDoc.defaultView);
          return layout(clonedEl);
        },
      },
    }).from(html).toPdf();
    const pages = pdf.getNumberOfPages();
    const added = [];
    for (const box of links) {
      const page = Math.floor(box.y / pageHeight) + 1;
      if (page > pages) continue;
      pdf.setPage(page);
      const at = { page, x: PDF_MARGIN_MM + box.x, y: PDF_MARGIN_MM + box.y - (page - 1) * pageHeight,
        w: box.w, h: box.h, url: box.url };
      pdf.link(at.x, at.y, at.w, at.h, { url: at.url });
      added.push(at);
    }
    pdf.setPage(pages);
    return added;
  }

  /**
   * `B421`. html2pdf's link plugin, which Pantheon had on by default
   * (`enableLinks: true`) and jsPDF's `html()` does not have: every `<a>` the
   * export draws is a clickable area over the same text in the PDF. One box
   * per line box (`getClientRects`), so a link that wraps is clickable on
   * both lines, in millimetres from the drawn element's top-left corner.
   *
   * Only `http:`, `https:` and `mailto:` — narrower than html2pdf, which
   * linked every `href`: `markdown.js` emits `http(s)` links and in-page
   * `#anchors`, and an anchor in a file someone saves is a link back into
   * this app's address, which is somewhere the reader of the PDF has no
   * business being sent.
   */
  function _pdfLinkBoxes(root, mmPerPx) {
    const origin = root.getBoundingClientRect();
    const out = [];
    root.querySelectorAll('a[href]').forEach((a) => {
      const href = (a.getAttribute('href') || '').trim();
      if (!href || href.startsWith('#')) return;
      let url;
      try { url = new URL(href, window.location.href); } catch (_) { return; }
      if (!['http:', 'https:', 'mailto:'].includes(url.protocol)) return;
      for (const r of a.getClientRects()) {
        if (!r.width || !r.height) continue;
        out.push({ x: (r.left - origin.left) * mmPerPx, y: (r.top - origin.top) * mmPerPx,
          w: r.width * mmPerPx, h: r.height * mmPerPx, url: url.href });
      }
    });
    return out;
  }

  // `B421`. The colour syntaxes html2canvas 1.4.1's parser throws on — it
  // reads hex, `rgb[a]`, `hsl[a]` and names, and nothing else.
  const _PDF_UNREADABLE_COLOUR = /\b(?:color|color-mix|oklab|oklch|lab|lch|hwb|light-dark)\(/i;

  /**
   * `B1322`. What html2canvas is allowed to see of this page.
   *
   * The owner, 2026-10-09: *"exporting it from the docs as a pdf doesnt work,
   * only markdown and docx works."* Measured on `99134cf` in Chromium, driving
   * this menu item on the owner's own exported transcript: html2canvas threw
   * `Attempting to parse an unsupported color function "color"` and no file was
   * ever produced. The colour is `color(srgb 0.611765 0.870588 0.94902 / 0.05)`
   * — Chromium's computed form of one of `static/style.css`'s 1,802
   * `color-mix(in srgb, …)` declarations — on `.code-block-header`, the strip
   * `markdown.js` puts on every fenced code block. The vendored rasteriser
   * knows `rgb`/`rgba`/`hsl`/`hsla` and named colours and throws on anything
   * else, `static/lib/**` is byte-identical by `FORBIDDEN.md` Part 1, and the
   * throw escaped (nothing awaited `save()`), so the person got the
   * "Exporting PDF…" toast and nothing else. Markdown and Word never
   * rasterise, which is exactly why they worked.
   *
   * html2canvas clones the document before it parses it. Dropping the page's
   * stylesheets from that clone and giving it the export's own plain rules
   * means no element can carry a colour it cannot read. Measured after:
   * the same document exports in 5.8 s.
   *
   * It lives **between** `exportAsPdf` and `exportAsDocx` on purpose:
   * `tests/harness/jspdf_export_chain.js` lifts exactly that span out of
   * this file and evaluates it against the real vendored jsPDF, so a name the
   * options reach for has to be inside the span or the harness drives a
   * `ReferenceError` instead of the export. Declarations hoist, so after the
   * function that names it is fine. (`B421`: html2canvas is still the one
   * that reads the clone, under jsPDF's `html()` — the same 1.4.1, the same
   * colour parser — so this is still what keeps it reading.)
   */
  function _plainStylesForPdfClone(clonedDoc) {
    try {
      clonedDoc.querySelectorAll('link[rel="stylesheet"], style').forEach((n) => {
        if (!_isKatexSheet(n)) n.remove();
      });
      const s = clonedDoc.createElement('style');
      s.textContent = [
        'body{background:#fff;color:#000;font-family:sans-serif}',
        'h1,h2,h3,h4{color:#000;margin:0.6em 0 0.3em}',
        'p,li,td,th{color:#000}',
        'a{color:#0b5bd3}',
        'pre,code{font-family:monospace;color:#000}',
        'pre{background:#f4f4f4;border:1px solid #ddd;border-radius:4px;padding:8px;'
          + 'white-space:pre-wrap;word-break:break-word}',
        'blockquote{border-left:3px solid #ccc;margin:0.5em 0;padding-left:10px;color:#333}',
        'table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:3px 6px}',
        'img{max-width:100%}',
        // What the printed frame hides too (`B1333`'s `@media print` rule).
        '.code-block-header button,.copy-btn{display:none}',
        // `B1675`. KaTeX's MathML copy, which its sheet clips to a pixel for
        // screen readers. html2canvas does not read `clip-path`, so with the
        // sheet kept the copy was still written into the file — invisible,
        // but a second `a 2 + b 2 = c 2` in its text, and a run that can sit
        // across a page edge. The formula drawn beside it is the one shown.
        '.katex .katex-mathml{display:none}',
      ].join('');
      clonedDoc.head.appendChild(s);
      // `B421`, measured in Chromium on the tree before this row, with
      // html2pdf: a document with a fenced code block exported nothing again —
      // `Attempting to parse an unsupported color function "oklab"`. Dropping
      // the sheets is not enough, because html2canvas copies the live page's
      // *computed* style inline onto every SVG it clones (and onto its
      // stand-ins for `::before`/`::after`), and the code block's icons
      // compute to `oklab(…)` under today's palettes. So any colour that came
      // across that way, in a form the parser does not read, is dropped too,
      // and the element takes the export's colours like everything else.
      // Every declaration, not a list of colour properties: the copy carries
      // the logical longhands too (`border-block-start-color` is what the
      // top border reads back from), so naming `border-top-color` missed it.
      clonedDoc.querySelectorAll('[style]').forEach((el) => {
        const unreadable = [];
        for (let i = 0; i < el.style.length; i++) {
          const prop = el.style.item(i);
          if (_PDF_UNREADABLE_COLOUR.test(el.style.getPropertyValue(prop))) unreadable.push(prop);
        }
        unreadable.forEach((prop) => el.style.removeProperty(prop));
      });
    } catch (e) {
      // A clone we could not reach is still worth rasterising; the colour
      // throw below is what this guards, and it reports itself.
      console.warn('Could not plain-style the PDF clone:', e);
    }
  }

  /**
   * `B1675`. Whether `node` is KaTeX's own stylesheet, the one sheet the
   * clone keeps.
   *
   * KaTeX lays a formula out with its sheet: an exponent is a `.vlist` row
   * lifted by `position: relative` and a `top` in ems, at `.sizing`'s smaller
   * size, and the MathML copy beside it is clipped to a pixel for screen
   * readers. With every sheet gone (`B1322`), measured in Chromium on the
   * fallback PDF, `$x^2$` came out as *x2* — the `2` at full size on x's
   * baseline — after a gap where the browser had laid out the unclipped
   * MathML, and `$$a^2+b^2=c^2$$` was drawn twice, once flat and once by the
   * browser's own MathML in Times. `B1322`'s reason does not reach this sheet:
   * what html2canvas cannot parse is the colour syntax `static/style.css`'s
   * `color-mix()` computes to, and KaTeX's sheet names no colour but
   * `currentColor`, which computes to the export's black
   * (`tests/test_the_fallback_pdf_never_cuts_a_line_and_draws_formulas_in_a_browser.py`
   * holds the vendored file to that). It is the page's own `<link>`, which
   * `ensureKatex` put there and the clone already loaded, so keeping it costs
   * no request.
   */
  function _isKatexSheet(node) {
    const href = node && node.tagName === 'LINK' && node.getAttribute && node.getAttribute('href');
    if (!href || !markdownModule.KATEX_CSS) return false;
    try {
      return new URL(href, 'http://pantheon.invalid/').pathname === markdownModule.KATEX_CSS;
    } catch (_) {
      return false;
    }
  }

  /**
   * `B1676`. Move every line of text the page edge would cut down to the
   * next page, in the clone html2canvas is about to draw.
   *
   * `autoPaging: true` slices the drawing at each page edge; a line of text
   * lying across one was drawn on both pages, clipped, so its top half closed
   * one page and its bottom half opened the next (html2pdf's tiles did the
   * same), and the clipped-off copy stayed in the file's text. Measured in
   * Chromium before this, on the export the test below drives: a code line,
   * a list item and a paragraph line, each drawn on two pages. jsPDF's other
   * mode, `autoPaging: 'text'`, moves
   * such a line down instead, but it moves everything drawn after it by a
   * running offset it keeps to itself, and it draws in html2canvas's painting
   * order, not top to bottom — a `position: relative` box is painted after
   * the flow around it, and every KaTeX exponent is one — so neither the
   * links nor the exponents could be put back where they belong.
   *
   * So the layout itself leaves the edges clear, and everything measured
   * from it afterwards (`_pdfLinkBoxes`) is measured where it will be drawn.
   * A line is "across an edge" when the box jsPDF reserves for its text
   * would be: that reaches a quarter of the font size above the glyphs the
   * browser reports (jsPDF puts it one font size above the baseline). Where
   * the line opens its block — a heading, a list item, a code block — the
   * block moves, so its marker, border and background go with it; a later
   * line is moved by a zero-width spacer at its start, kept on that line by
   * `nowrap` with the line's first word. A line taller than a page, or one
   * that already opens its page, is left as it is: no move can help it.
   * Driven in
   * `tests/test_the_fallback_pdf_never_cuts_a_line_and_draws_formulas_in_a_browser.py`.
   *
   * `B1678`: a picture is part of its line too. Only text was looked at, so
   * an `<img>` alone in its paragraph, or one taller than the words beside
   * it, was drawn in two clipped halves across an edge — measured in
   * Chromium: two of fourteen pictures alone in a paragraph and two of ten
   * inline ones. A picture (`_PDF_ATOMIC_TAGS`) is now "across an edge" when
   * its own box is, and moves with its line the way a line of text does. One
   * taller than a page cannot be drawn whole; it is moved only when that
   * makes it cross fewer edges — to the top of a page — so a picture under
   * two pages tall is cut once, not twice (it was drawn on three pages).
   * Driven in `tests/test_the_fallback_pdf_never_cuts_a_picture_in_a_browser.py`.
   *
   * Returns how many lines it moved.
   */
  function _keepLinesOffPageEdges(root, pagePx) {
    const doc = root.ownerDocument;
    const win = doc.defaultView;
    const range = doc.createRange();
    const stuck = new Set();
    let moved = 0;
    for (let edge = pagePx; edge < root.getBoundingClientRect().height; edge += pagePx) {
      for (let tries = 0; tries < 400; tries++) {
        const cut = _lineAcrossEdge(root, edge, pagePx, win, range, stuck);
        if (!cut) break;
        if (_moveLineDown(root, cut, edge - cut.top + 0.5, win, range)) moved++;
        else stuck.add(cut.node);
      }
    }
    return moved;
  }

  // What a line is made of, for `B1676`: an element of one of these kinds is
  // drawn as one box on its line, as an inline-block is.
  const _PDF_ATOMIC_TAGS = new Set(['img', 'svg', 'canvas', 'video', 'iframe', 'input', 'select',
    'textarea', 'object', 'embed']);

  /** `B1676`. The first text run or picture (DOM order) that the edge
   *  `edge`, in CSS px from `root`'s top, would cut: `{ node, rect, top }`,
   *  `top` being where jsPDF's box for it starts. */
  function _lineAcrossEdge(root, edge, pagePx, win, range, stuck) {
    const top0 = root.getBoundingClientRect().top;
    const walker = root.ownerDocument.createTreeWalker(root,
      win.NodeFilter.SHOW_TEXT | win.NodeFilter.SHOW_ELEMENT);
    let picture = null;
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      // `B1678`. A picture is one box; what is inside it (an SVG's own
      // text) is drawn with it.
      if (picture && picture.contains(node)) continue;
      picture = null;
      if (node.nodeType === 1) {
        if (!_PDF_ATOMIC_TAGS.has(node.localName)) continue;
        picture = node;
        if (stuck.has(node)) continue;
        const cut = _pictureAcrossEdge(node, edge, pagePx, top0);
        if (cut === 'stuck') stuck.add(node);
        else if (cut) return cut;
        continue;
      }
      if (stuck.has(node) || !/\S/.test(node.data) || !node.parentElement) continue;
      range.selectNodeContents(node);
      for (const r of range.getClientRects()) {
        // A run a line's height or more from the edge cannot reach it.
        if (!r.height || r.top - top0 - r.height > edge || r.bottom - top0 + r.height < edge) continue;
        const fs = parseFloat(win.getComputedStyle(node.parentElement).fontSize) || 12;
        const top = r.top - top0 - 0.25 * fs;
        const bottom = r.bottom - top0 + 0.05 * fs;
        if (top >= edge || bottom <= edge) continue;
        if (bottom - top >= pagePx || top <= edge - pagePx + 1) {
          stuck.add(node);
          break;
        }
        return { node, rect: r, top };
      }
    }
    return null;
  }

  /** `B1678`. Whether the edge `edge` cuts the picture `el`: its cut, as
   *  `_lineAcrossEdge` returns one; `'stuck'` when no move can make it cross
   *  fewer edges (taller than a page and already crossing as few as it can,
   *  or already opening its page); or `null`. */
  function _pictureAcrossEdge(el, edge, pagePx, top0) {
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height) return null;
    const top = r.top - top0;
    const bottom = r.bottom - top0;
    if (top >= edge - 0.5 || bottom <= edge + 0.5) return null;
    const fewest = Math.ceil((bottom - top) / pagePx - 0.001) - 1;
    const crossed = Math.ceil((bottom - 0.5) / pagePx) - Math.floor((top + 0.5) / pagePx) - 1;
    if (crossed <= fewest || top <= edge - pagePx + 1) return 'stuck';
    return { node: el, rect: r, top };
  }

  /** `B1676`. The box of the character at `i` in text node `node`. */
  function _pdfCharBox(node, i, range) {
    const code = node.data.charCodeAt(i);
    range.setStart(node, i);
    range.setEnd(node, Math.min(node.data.length, i + (code >= 0xd800 && code <= 0xdbff ? 2 : 1)));
    return range.getBoundingClientRect();
  }

  /** `B1676`. The first visible character of `node` on the line whose top is
   *  `lineTop` (or below it): characters are in line order within one text
   *  node, so a binary search finds it. */
  function _pdfFirstCharOnLine(node, lineTop, range) {
    const ink = [];
    for (let i = 0; i < node.data.length; i++) if (!/\s/.test(node.data[i])) ink.push(i);
    let lo = 0;
    let hi = ink.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (_pdfCharBox(node, ink[mid], range).top >= lineTop - 1) hi = mid;
      else lo = mid + 1;
    }
    return { offset: lo < ink.length ? ink[lo] : ink[ink.length - 1], first: lo === 0 };
  }

  /** `B1676`. Push the line `cut` is on down by `shift` px. */
  function _moveLineDown(root, cut, shift, win, range) {
    const display = (el) => win.getComputedStyle(el).display;
    const inlineLevel = (d) => d.startsWith('inline') || d === 'contents';
    // The block the line is in, and the inline-block the run sits inside, if
    // it does (KaTeX's `.base`): that box is what is on the line.
    // `B1678`: a picture's cut names the picture itself.
    const chain = [];
    const from = cut.node.nodeType === 1 ? cut.node : cut.node.parentElement;
    for (let el = from; el && el !== root; el = el.parentElement) chain.unshift(el);
    let block = root;
    let atom = null;
    for (const el of chain) {
      const d = display(el);
      if (d.startsWith('inline-') || _PDF_ATOMIC_TAGS.has(el.localName)) { atom = el; break; }
      if (!inlineLevel(d)) block = el;
    }
    // `B1678`. A picture laid out as a block is a line of its own, and the
    // block it opens is itself.
    if (atom && !inlineLevel(display(atom))) {
      const atomTop = () => atom.getBoundingClientRect().top;
      return _pdfMoveBlockDown(root, atom, atomTop() + shift, atomTop, win);
    }
    // The block's line content in order: text, boxes, and what ends a line.
    const items = [];
    const walk = (el) => {
      for (let c = el.firstChild; c; c = c.nextSibling) {
        if (c.nodeType === 3) {
          if (/\S/.test(c.data)) items.push({ text: c });
          continue;
        }
        if (c.nodeType !== 1 || c.hasAttribute('data-pdf-gap')) continue;
        const cs = win.getComputedStyle(c);
        if (cs.display === 'none' || cs.position === 'absolute' || cs.position === 'fixed') continue;
        if (c.localName === 'br' || cs.float !== 'none' || !inlineLevel(cs.display)) items.push({ stop: true });
        else if (cs.display.startsWith('inline-') || _PDF_ATOMIC_TAGS.has(c.localName)) items.push({ atom: c });
        else walk(c);
      }
    };
    walk(block);
    let at = items.findIndex((it) => (atom ? it.atom === atom : it.text === cut.node));
    if (at < 0) return false;
    // Back along the line to its first item.
    const band = atom ? atom.getBoundingClientRect() : cut.rect;
    let start;
    let left;
    if (atom) {
      start = { atom };
      left = band.left;
    } else {
      const found = _pdfFirstCharOnLine(cut.node, cut.rect.top, range);
      start = { node: cut.node, offset: found.offset };
      left = _pdfCharBox(cut.node, found.offset, range).left;
      if (!found.first) at = -1;          // the line starts inside this run
    }
    for (let i = at - 1; at >= 0 && i >= 0; i--) {
      const it = items[i];
      if (it.stop) break;
      let r;
      if (it.atom) {
        r = it.atom.getBoundingClientRect();
      } else {
        range.selectNodeContents(it.text);
        const rs = range.getClientRects();
        r = rs[rs.length - 1];
      }
      if (!r || !r.height || r.bottom <= band.top || r.top >= band.bottom || r.right > left + 1) break;
      at = i;
      if (it.atom) {
        start = { atom: it.atom };
        left = r.left;
        continue;
      }
      const found = _pdfFirstCharOnLine(it.text, r.top, range);
      start = { node: it.text, offset: found.offset };
      left = _pdfCharBox(it.text, found.offset, range).left;
      if (!found.first) break;
    }
    const opensBlock = at === 0;
    // What is measured: the line's first item.
    let anchor = start.atom;
    if (!anchor) {
      let { node } = start;
      const { offset } = start;
      const lineTop = _pdfCharBox(node, offset, range).top;
      let end = offset;
      while (end < node.data.length && !/\s/.test(node.data[end])) end++;
      // A word broken at this line's end (`overflow-wrap`) keeps its break.
      let lo = offset + 1;
      let hi = end;
      while (lo < hi) {
        const mid = (lo + hi) >> 1;
        if (_pdfCharBox(node, mid, range).top > lineTop + 1) hi = mid;
        else lo = mid + 1;
      }
      end = Math.min(end, lo);
      if (offset > 0) node = node.splitText(offset);
      if (end - offset < node.data.length) node.splitText(end - offset);
      anchor = node;
    }
    const topOf = () => {
      if (anchor.nodeType !== 3) return anchor.getBoundingClientRect().top;
      range.selectNodeContents(anchor);
      return range.getBoundingClientRect().top;
    };
    const want = topOf() + shift;
    // The line opens its block: move the block, and the blocks it opens.
    if (opensBlock && block !== root && !display(block).startsWith('table')
      && _pdfMoveBlockDown(root, block, want, topOf, win)) return true;
    // A later line: a spacer on the line's baseline as tall as the line's
    // ascent plus the move, kept on the line by `nowrap` with its first word.
    let spacer = anchor.parentNode && anchor.parentNode.hasAttribute
      && anchor.parentNode.hasAttribute('data-pdf-keep')
      ? anchor.parentNode.querySelector('[data-pdf-gap]') : null;
    if (!spacer) {
      const keep = anchor.ownerDocument.createElement('span');
      keep.setAttribute('data-pdf-keep', '');
      keep.style.whiteSpace = 'nowrap';
      spacer = anchor.ownerDocument.createElement('span');
      spacer.setAttribute('data-pdf-gap', '');
      spacer.style.cssText = 'display:inline-block;width:0;height:0;vertical-align:baseline';
      anchor.parentNode.insertBefore(keep, anchor);
      keep.append(spacer, anchor);
    }
    const box = anchor.nodeType === 3
      ? (range.selectNodeContents(anchor), range.getBoundingClientRect()) : anchor.getBoundingClientRect();
    let height = (parseFloat(spacer.style.height) || 0) + shift + 2 * box.height + 4;
    for (let i = 0; i < 4; i++) {
      spacer.style.height = `${height}px`;
      const short = want - topOf();
      if (short <= 0.25 && short > -1) return true;
      height += short;
    }
    return want - topOf() <= 0.25;
  }

  /** `B1676`. Move `block` — and the blocks it is the first thing in — down
   *  by its top margin until `topOf()` reads `want`. False, with the margin
   *  put back, when four tries do not get it there. */
  function _pdfMoveBlockDown(root, block, want, topOf, win) {
    const display = (el) => win.getComputedStyle(el).display;
    let mover = block;
    const firstInFlow = (parent) => {
      for (let c = parent.firstChild; c; c = c.nextSibling) {
        if (c.nodeType === 3 && /\S/.test(c.data)) return c;
        if (c.nodeType !== 1) continue;
        const cs = win.getComputedStyle(c);
        if (cs.display !== 'none' && cs.position !== 'absolute' && cs.position !== 'fixed') return c;
      }
      return null;
    };
    while (mover.parentElement && mover.parentElement !== root
      && ['block', 'list-item', 'flow-root'].includes(display(mover.parentElement))
      && firstInFlow(mover.parentElement) === mover) mover = mover.parentElement;
    const margin = parseFloat(win.getComputedStyle(mover).marginTop) || 0;
    let add = want - topOf();
    for (let i = 0; i < 4; i++) {
      mover.style.marginTop = `${margin + add}px`;
      const short = want - topOf();
      if (short <= 0.25) return true;
      add += short;
    }
    mover.style.marginTop = `${margin}px`;
    return false;
  }

  /**
   * `B2486`: a picture's bytes for the Word file. Only one this page already
   * shows from its own server, or one written into the document itself (a
   * `data:` address): an export never reaches out to another site. Word
   * takes PNG, JPEG, GIF and BMP; anything else is drawn to a PNG first.
   */
  async function _docxImage(src) {
    let url;
    try { url = new URL(src, location.href); } catch (_) { return null; }
    if (url.protocol !== 'data:' && url.origin !== location.origin) return null;
    const res = await fetch(url.href, { credentials: 'same-origin' });
    if (!res.ok) return null;
    let blob = await res.blob();
    const bmp = await createImageBitmap(blob);
    const { width, height } = bmp;
    const types = { 'image/png': 'png', 'image/jpeg': 'jpg', 'image/gif': 'gif', 'image/bmp': 'bmp' };
    let type = types[blob.type];
    if (!type) {
      const canvas = document.createElement('canvas');
      canvas.width = width;
      canvas.height = height;
      canvas.getContext('2d').drawImage(bmp, 0, 0);
      blob = await new Promise((resolve) => canvas.toBlob(resolve, 'image/png'));
      if (!blob) return null;
      type = 'png';
    }
    bmp.close?.();
    return { data: new Uint8Array(await blob.arrayBuffer()), type, width, height };
  }

  async function exportAsDocx() {
    if (!activeDocId) return;
    const textarea = document.getElementById('doc-editor-textarea');
    if (!textarea) return;
    try {
      await ensureDocx();
    } catch (e) {
      if (uiModule) uiModule.showError('Failed to load DOCX library');
      return;
    }
    // `B422`: XML 1.0 forbids the C0 controls other than tab, LF and CR (and
    // U+FFFE/U+FFFF) outright — they cannot be escaped, only removed — and
    // `docx` escapes only `& < >`, so one vertical tab pasted from a PDF or a
    // terminal made a `word/document.xml` that does not parse (Word: corrupt
    // file), at docx 8.5.0 and 9.7.1 alike. A vertical tab or form feed is a
    // line break where it came from, so it becomes one; the rest go.
    const text = (textarea.value || '')
      .replace(/[\u000B\u000C]/g, '\n')
      .replace(/[\u0000-\u0008\u000E-\u001F\uFFFE\uFFFF]/g, '');
    // `B2486`: the whole of what the writer wrote, as the preview shows it:
    // every heading level, lists and checklists, quotes, code, tables,
    // links, footnotes, formulas and pictures (`mdDocx.js`). A document in a
    // programming language is code, in a code font, not prose.
    const { Packer } = window.docx;
    const lang = document.getElementById('doc-language-select')?.value || '';
    const prose = !lang || ['markdown', 'md', 'text', 'plaintext', 'txt'].includes(lang);
    let doc;
    try {
      doc = await mdDocx.buildDocument(window.docx, text, {
        title: docs.get(activeDocId)?.title || '',
        locale: navigator.language || '',
        code: prose ? '' : lang,
        loadImage: _docxImage,
        layout: docs.get(activeDocId)?.layout || null,   // `B2558`
      });
    } catch (e) {
      console.error('Word export failed:', e);
      if (uiModule) uiModule.showError('Export as Word failed: ' + (e.message || e));
      return;
    }
    const blob = await Packer.toBlob(doc);
    const baseName = _getExportBaseName();
    const a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = baseName + '.docx';
    a.click();
    URL.revokeObjectURL(a.href);
    if (uiModule) uiModule.showToast('Exported as DOCX');
  }

  /** Delete the active document */
  async function deleteActiveDocument() {
    if (!activeDocId) return;
    const doc = docs.get(activeDocId);
    const name = doc ? doc.title : 'this document';
    const ok = uiModule && uiModule.styledConfirm
      ? await uiModule.styledConfirm(`Delete "${name}"?`, { confirmText: 'Delete', danger: true })
      : confirm(`Delete "${name}"?`);
    if (!ok) return;
    try {
      const res = await fetch(`${API_BASE}/api/document/${activeDocId}`, { method: 'DELETE' });
      if (!res.ok) throw new Error('Delete failed');
      // Remove tab
      const tab = document.querySelector(`.doc-tab[data-doc-id="${activeDocId}"]`);
      if (tab) tab.remove();
      const deletedSessionId = docs.get(activeDocId)?.sessionId || '';
      docs.delete(activeDocId);
      _releaseHelperChat(deletedSessionId).catch(() => {});   // `P23-08` (DOCS-M-1)
      // Switch to another doc or close panel
      const remaining = Array.from(docs.keys());
      if (remaining.length > 0) {
        switchToDoc(remaining[0]);
      } else {
        activeDocId = null;
        closePanel();
      }
      if (uiModule) uiModule.showToast('Document deleted');
    } catch (e) {
      console.error('Failed to delete document:', e);
      if (uiModule) uiModule.showError('Failed to delete document');
    }
  }

  /** Toggle fullscreen on doc editor pane */
  function toggleFullscreen() {
    const pane = document.getElementById('doc-editor-pane');
    const container = document.getElementById('chat-container');
    if (!pane) return;
    // Note: the divider stays in the DOM during fullscreen so its chevron can
    // act as the exit-fullscreen affordance (the CSS rule
    // `body:has(.doc-editor-pane.doc-fullscreen) .doc-divider-collapse` slides
    // it into a forced-inside position). Hiding the divider here would hide
    // the chevron with it.

    // Hide the tab bar during the layout shift so any in-flight smooth
    // scroll / reflow doesn't visibly "fly" the active tab across the
    // pane as it expands. Restored after the layout settles.
    const tabBar = document.getElementById('doc-tab-bar');
    if (tabBar) {
      tabBar.style.visibility = 'hidden';
      clearTimeout(tabBar._fsHideTimer);
      tabBar._fsHideTimer = setTimeout(() => {
        tabBar.style.visibility = '';
      }, 240);
    }

    if (pane.classList.contains('doc-fullscreen')) {
      pane.classList.remove('doc-fullscreen');
      if (container) container.style.display = '';
    } else {
      pane.classList.add('doc-fullscreen');
      if (container) container.style.display = 'none';
    }
    // Re-check md toolbar overflow after layout change
    const mdToolbar = document.getElementById('doc-md-toolbar');
    if (mdToolbar?._syncOverflow) requestAnimationFrame(mdToolbar._syncOverflow);
  }

  /* ───────────── `B2479`: the Visual view of a markdown document ─────────────
   * `static/js/mdLiveEditor.js` edits the text itself with its markup tucked
   * away, so a save of what was not touched is the text as it was. It is
   * loaded the first time someone picks Visual. The textarea stays what
   * everything else reads and writes; `mirrorTextarea` keeps the two the same.
   * The choice is kept per document, and the last one made is where a
   * document nobody has chosen for starts. */
  const MD_VIEW_PREF = 'pantheon-doc-md-view';
  let _mdLive = null;
  let _mdLiveMirror = null;
  let _mdLiveLoading = null;
  let _mdLiveDocId = undefined;

  function _mdVisualWanted(lang) {
    if (lang !== 'markdown') return false;
    const doc = activeDocId && docs.get(activeDocId);
    if (doc && doc.language === 'email') return false;
    if (doc && typeof doc._mdVisual === 'boolean') return doc._mdVisual;
    try { return localStorage.getItem(MD_VIEW_PREF) === 'visual'; } catch (_) { return false; }
  }

  function _chooseMdVisual(on) {
    const doc = activeDocId && docs.get(activeDocId);
    if (doc) doc._mdVisual = !!on;
    try { localStorage.setItem(MD_VIEW_PREF, on ? 'visual' : 'source'); } catch (_) {}
  }

  function _mdLiveIsOn() {
    return !!document.getElementById('doc-editor-wrap')?.classList.contains('md-visual-active');
  }

  async function _ensureMdLive() {
    if (_mdLive) return _mdLive;
    if (!_mdLiveLoading) {
      _mdLiveLoading = (async () => {
        const mod = await import('./mdLiveEditor.js');
        const cm = await mod.loadCM();
        const host = document.getElementById('doc-md-live');
        const ta = document.getElementById('doc-editor-textarea');
        if (!host || !ta) throw new Error('document editor is not on the page');
        let mirror = null;
        // `B2480`: the toolbar's shortcuts, the same three Source answers.
        const fmt = (action) => () => { applyMdFormat(action); return true; };
        const live = mod.createMdLiveEditor(cm, host, {
          text: ta.value,
          onChange: (text) => mirror && mirror.fromEditor(text),
          onSelection: (anchor, head) => { if (mirror) mirror.selectionFromEditor(anchor, head); _syncRibbonState(); _slashCheck(); },
          blocks: mod.liveBlocks(markdownModule.drawLiveBlock),   // `B2480`
          keys: [
            { key: 'Mod-b', run: fmt('bold') },
            { key: 'Mod-i', run: fmt('italic') },
            { key: 'Mod-k', run: fmt('link') },
            { key: 'Mod-j', run: () => _openAssistMenu() },   // `B2482`
          ],
        });
        mirror = mod.mirrorTextarea(ta, live, { isOn: _mdLiveIsOn });
        _mdLive = live;
        _mdLiveMirror = mirror;
        return live;
      })().catch((e) => { _mdLiveLoading = null; throw e; });
    }
    return _mdLiveLoading;
  }

  function _syncMdVisual(lang) {
    const wrap = document.getElementById('doc-editor-wrap');
    const ta = document.getElementById('doc-editor-textarea');
    if (!wrap || !ta) return;
    const want = _mdVisualWanted(lang);
    if (!want) { wrap.classList.remove('md-visual-active'); return; }
    if (!_mdLive) {
      _ensureMdLive().then(() => _syncHeaderActions()).catch((e) => {
        console.warn('Visual markdown editor did not load:', e);
        _chooseMdVisual(false);
        _syncHeaderActions();
      });
      return;
    }
    // Another document, or text written while the view was closed: start
    // from the textarea, with an undo history of its own.
    if (_mdLiveDocId !== activeDocId || _mdLive.getText() !== ta.value) {
      _mdLive.load(ta.value);
      _mdLiveDocId = activeDocId;
    }
    wrap.classList.add('md-visual-active');
  }

  /** Toggle markdown preview */
  function _setMarkdownPreviewActive(active, { remember = true } = {}) {
    const preview = document.getElementById('doc-md-preview');
    const wrap = document.getElementById('doc-editor-wrap');
    const textarea = document.getElementById('doc-editor-textarea');
    if (!preview || !wrap || !textarea) return;

    if (active) {
      const md = textarea.value || '';
      if (markdownModule && markdownModule.mdToHtml) {
        preview.innerHTML = markdownModule.mdToHtml(md, { shortcodes: false }); // doc preview: keep :shortcodes: literal
        // `B2487`: each footnote number is a stop on the keyboard, going to its note.
        preview.querySelectorAll('sup.md-fnref').forEach((ref) => {
          ref.tabIndex = 0;
          ref.setAttribute('role', 'link');
          ref.setAttribute('aria-label', `Footnote ${ref.textContent}`);
        });
      } else {
        preview.innerHTML = md.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/\n/g, '<br>');
      }
      if (window.hljs) {
        preview.querySelectorAll('pre code').forEach(b => window.hljs.highlightElement(b));
      }
      if (markdownModule && markdownModule.renderMermaid) {
        markdownModule.renderMermaid(preview);
      }
      preview.style.display = '';
      wrap.style.display = 'none';
    } else {
      preview.style.display = 'none';
      preview.innerHTML = '';
      const isEmailDoc = docs.get(activeDocId)?.language === 'email';
      const richEmailBody = document.getElementById('doc-email-richbody');
      if (!(isEmailDoc && richEmailBody && richEmailBody.style.display !== 'none')) {
        wrap.style.display = '';
      }
    }
    if (remember && activeDocId && docs.has(activeDocId)) {
      docs.get(activeDocId)._markdownPreviewActive = !!active;
    }
    _syncHeaderActions();
  }

  function toggleMarkdownPreview() {
    const preview = document.getElementById('doc-md-preview');
    _setMarkdownPreviewActive(!(preview && preview.style.display !== 'none'));
  }

  /** Parse CSV text into a 2D array (handles quoted fields) */
  function parseCSV(text) {
    const rows = [];
    let row = [];
    let field = '';
    let inQuotes = false;
    for (let i = 0; i < text.length; i++) {
      const ch = text[i];
      if (inQuotes) {
        if (ch === '"' && text[i + 1] === '"') { field += '"'; i++; }
        else if (ch === '"') { inQuotes = false; }
        else { field += ch; }
      } else {
        if (ch === '"') { inQuotes = true; }
        else if (ch === ',') { row.push(field); field = ''; }
        else if (ch === '\n' || (ch === '\r' && text[i + 1] === '\n')) {
          if (ch === '\r') i++;
          row.push(field); field = '';
          if (row.some(c => c.trim())) rows.push(row);
          row = [];
        } else { field += ch; }
      }
    }
    row.push(field);
    if (row.some(c => c.trim())) rows.push(row);
    return rows;
  }

  /** Escape a CSV field (quote if it contains comma, quote, or newline) */
  function csvEscapeField(val) {
    if (val.includes(',') || val.includes('"') || val.includes('\n')) {
      return '"' + val.replace(/"/g, '""') + '"';
    }
    return val;
  }

  /** Rebuild CSV text from the live table DOM */
  function syncTableToTextarea(preview, textarea) {
    const table = preview.querySelector('.csv-table');
    if (!table) return;
    const lines = [];
    // Header
    const ths = table.querySelectorAll('thead th');
    if (ths.length) lines.push([...ths].map(th => csvEscapeField(th.textContent)).join(','));
    // Body
    table.querySelectorAll('tbody tr').forEach(tr => {
      const cells = [...tr.querySelectorAll('td')].map(td => csvEscapeField(td.textContent));
      lines.push(cells.join(','));
    });
    textarea.value = lines.join('\n') + '\n';
    textarea.dispatchEvent(new Event('input', { bubbles: true }));
  }

  /** Toggle CSV table preview */
  function toggleCsvPreview() {
    const preview = document.getElementById('doc-csv-preview');
    const wrap = document.getElementById('doc-editor-wrap');
    const textarea = document.getElementById('doc-editor-textarea');
    if (!preview || !wrap || !textarea) return;

    if (preview.style.display === 'none') {
      const rows = parseCSV(textarea.value || '');
      if (rows.length === 0) {
        // Re-route the "no data" message to the shared run-output block so
        // every doc type surfaces errors/empty-state in the same place
        // (instead of stamping it inside the table view itself).
        let outputPanel = document.getElementById('doc-run-output');
        if (!outputPanel) {
          outputPanel = document.createElement('div');
          outputPanel.id = 'doc-run-output';
          outputPanel.className = 'doc-run-output';
          const editorWrap = document.getElementById('doc-editor-wrap');
          if (editorWrap) editorWrap.after(outputPanel);
        }
        outputPanel.style.display = 'block';
        outputPanel.innerHTML = '<pre class="doc-run-error">No data — CSV is empty or unparseable.</pre>';
        return;
      } else {
        const esc = s => uiModule.esc(String(s == null ? '' : s));  // `B866`: was `& < >` only
        const colCount = Math.max(...rows.map(r => r.length));
        let html = '<div class="csv-table-wrap"><table class="csv-table"><thead><tr>';
        for (let j = 0; j < colCount; j++) {
          html += `<th contenteditable="true">${esc(rows[0][j] || '')}</th>`;
        }
        html += '</tr></thead><tbody>';
        for (let i = 1; i < rows.length; i++) {
          html += '<tr>';
          for (let j = 0; j < colCount; j++) {
            html += `<td contenteditable="true">${esc(rows[i][j] || '')}</td>`;
          }
          html += '</tr>';
        }
        html += '</tbody></table>';
        html += '</div>';
        preview.innerHTML = html;

        // Sync edits back to textarea
        const table = preview.querySelector('.csv-table');
        if (table) {
          table.addEventListener('input', () => syncTableToTextarea(preview, textarea));
          // Prevent Enter from creating <br> inside cells
          table.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              // Move to next row, same column
              const cell = e.target.closest('td,th');
              if (!cell) return;
              const colIdx = [...cell.parentElement.children].indexOf(cell);
              const nextRow = cell.parentElement.nextElementSibling;
              if (nextRow && nextRow.children[colIdx]) {
                nextRow.children[colIdx].focus();
              }
            } else if (e.key === 'Tab') {
              e.preventDefault();
              const cell = e.target.closest('td,th');
              if (!cell) return;
              const next = e.shiftKey ? cell.previousElementSibling : cell.nextElementSibling;
              if (next) next.focus();
            }
          });
        }

        // Add row button
        const addBtn = preview.querySelector('.csv-add-row-btn');
        if (addBtn && table) {
          addBtn.addEventListener('click', () => {
            const tbody = table.querySelector('tbody');
            const tr = document.createElement('tr');
            for (let j = 0; j < colCount; j++) {
              const td = document.createElement('td');
              td.contentEditable = 'true';
              tr.appendChild(td);
            }
            tbody.appendChild(tr);
            tr.children[0].focus();
            syncTableToTextarea(preview, textarea);
          });
        }
      }
      preview.style.display = '';
      wrap.style.display = 'none';
    } else {
      preview.style.display = 'none';
      wrap.style.display = '';
    }
    // Update the segmented Code/Run toggle's active class so the icon
    // highlights match the new state — without this, opening a CSV that
    // auto-shows the table view left the Edit (code) side wrongly marked
    // active and the user had to flip the toggle to resync.
    _syncHeaderActions();
  }

  /** Toggle inline HTML preview (iframe) */
  function toggleHtmlPreview() {
    const iframe = document.getElementById('doc-html-preview');
    const wrap = document.getElementById('doc-editor-wrap');
    const textarea = document.getElementById('doc-editor-textarea');
    if (!iframe || !wrap || !textarea) return;

    if (!_htmlPreviewActive) {
      // Show preview — hide markdown preview if active
      const mdPreview = document.getElementById('doc-md-preview');
      if (mdPreview) mdPreview.style.display = 'none';
      const code = textarea.value || '';
      iframe.srcdoc = code;
      iframe.style.display = '';
      wrap.style.display = 'none';
      _htmlPreviewActive = true;
      renderTabs();
    } else {
      exitHtmlPreview();
    }
  }

  /** Exit HTML preview back to code view */
  function exitHtmlPreview() {
    const iframe = document.getElementById('doc-html-preview');
    const wrap = document.getElementById('doc-editor-wrap');
    if (!_htmlPreviewActive) return;
    _htmlPreviewActive = false;
    if (iframe) { iframe.style.display = 'none'; iframe.srcdoc = ''; }
    if (wrap) wrap.style.display = '';
    renderTabs();
  }

  // ---- Streaming animation engine ----

  /**
   * Simple diff: find the first and last differing positions between two strings.
   * Returns { prefixLen, oldMid, newMid } where:
   *   oldText = prefix + oldMid + suffix
   *   newText = prefix + newMid + suffix
   */
  function simpleDiff(oldText, newText) {
    let i = 0;
    const minLen = Math.min(oldText.length, newText.length);
    while (i < minLen && oldText[i] === newText[i]) i++;
    const prefixLen = i;

    let oj = oldText.length;
    let nj = newText.length;
    while (oj > prefixLen && nj > prefixLen && oldText[oj - 1] === newText[nj - 1]) {
      oj--; nj--;
    }

    return {
      prefixLen,
      oldMid: oldText.slice(prefixLen, oj),
      newMid: newText.slice(prefixLen, nj),
    };
  }

  /**
   * Animate the transition from oldText to newText in the editor textarea.
   * First deletes the old differing section char-by-char, then types the new one.
   */
  /**
   * Compute a line-level diff between two texts.
   * Returns array of { type: 'same'|'del'|'add', text: string }
   */
  function lineDiff(oldText, newText) {
    const oldLines = oldText.split('\n');
    const newLines = newText.split('\n');

    // Simple LCS-based diff (Myers-like, but O(n*m) for clarity)
    const m = oldLines.length, n = newLines.length;
    // For very large diffs, skip detailed diff
    if (m * n > 500000) return null;

    const dp = Array.from({ length: m + 1 }, () => new Uint16Array(n + 1));
    for (let i = m - 1; i >= 0; i--) {
      for (let j = n - 1; j >= 0; j--) {
        if (oldLines[i] === newLines[j]) {
          dp[i][j] = dp[i + 1][j + 1] + 1;
        } else {
          dp[i][j] = Math.max(dp[i + 1][j], dp[i][j + 1]);
        }
      }
    }

    const result = [];
    let i = 0, j = 0;
    while (i < m || j < n) {
      if (i < m && j < n && oldLines[i] === newLines[j]) {
        result.push({ type: 'same', text: oldLines[i] });
        i++; j++;
      } else if (j < n && (i >= m || dp[i][j + 1] >= dp[i + 1][j])) {
        result.push({ type: 'add', text: newLines[j] });
        j++;
      } else {
        result.push({ type: 'del', text: oldLines[i] });
        i++;
      }
    }
    return result;
  }

  async function animateDocChange(oldText, newText) {
    if (_animationCancel) _animationCancel();

    const textarea = document.getElementById('doc-editor-textarea');
    const wrap = document.getElementById('doc-editor-wrap');
    if (!textarea) return false;
    if (oldText === newText) return true;

    const diff = lineDiff(oldText, newText);
    if (!diff) return false; // too large for diff

    // Count changes
    const delCount = diff.filter(d => d.type === 'del').length;
    const addCount = diff.filter(d => d.type === 'add').length;
    if (delCount + addCount === 0) return true;

    _animationInProgress = true;
    let cancelled = false;
    _animationCancel = () => { cancelled = true; };

    textarea.readOnly = true;
    if (wrap) wrap.classList.add('animating');

    try {
      // Build diff overlay HTML
      const overlay = document.createElement('div');
      overlay.className = 'doc-diff-overlay';

      // Stats bar
      const stats = document.createElement('div');
      stats.className = 'doc-diff-stats';
      stats.innerHTML = `<span class="diff-stat-del">\u2212${delCount}</span> <span class="diff-stat-add">+${addCount}</span>`;
      overlay.appendChild(stats);

      const content = document.createElement('div');
      content.className = 'doc-diff-content';

      // Render diff lines — show context around changes
      let inContext = false;
      let skipped = 0;
      diff.forEach((line, idx) => {
        if (line.type === 'same') {
          // Show 2 lines of context around changes
          const nearChange = diff.slice(Math.max(0, idx - 2), idx + 3).some(d => d.type !== 'same');
          if (nearChange) {
            if (skipped > 0) {
              const sep = document.createElement('div');
              sep.className = 'doc-diff-sep';
              sep.textContent = `\u22EF ${skipped} unchanged`;
              content.appendChild(sep);
              skipped = 0;
            }
            const row = document.createElement('div');
            row.className = 'doc-diff-line same';
            row.textContent = line.text || '\u00A0';
            content.appendChild(row);
          } else {
            skipped++;
          }
        } else {
          if (skipped > 0) {
            const sep = document.createElement('div');
            sep.className = 'doc-diff-sep';
            sep.textContent = `\u22EF ${skipped} unchanged`;
            content.appendChild(sep);
            skipped = 0;
          }
          const row = document.createElement('div');
          row.className = 'doc-diff-line ' + line.type;
          row.textContent = (line.type === 'del' ? '\u2212 ' : '+ ') + (line.text || '\u00A0');
          content.appendChild(row);
        }
      });

      overlay.appendChild(content);

      // Insert overlay over the textarea
      const editorArea = textarea.parentElement;
      if (editorArea) editorArea.appendChild(overlay);

      // Show diff for a moment, then fade to final content
      overlay.offsetHeight; // force reflow
      overlay.classList.add('visible');

      const DIFF_DISPLAY_MS = 2500;
      await new Promise(r => setTimeout(r, cancelled ? 0 : DIFF_DISPLAY_MS));

      if (!cancelled) {
        overlay.classList.remove('visible');
        overlay.classList.add('fading');
        textarea.value = newText;
        syncHighlighting();
        await new Promise(r => setTimeout(r, 400));
      }

      overlay.remove();

      if (!cancelled) {
        textarea.value = newText;
        syncHighlighting();
      }

      return !cancelled;
    } finally {
      textarea.readOnly = false;
      _animationInProgress = false;
      _animationCancel = null;
      if (wrap) wrap.classList.remove('animating');
    }
  }

  // --- Streaming helpers: open panel & feed content as AI generates ---
  let _streamDocId = null;

  /** Sync the markdown toolbar + header actions for a streaming doc, so the
   *  Edit/Preview toggle and formatting tools appear without a manual refresh. */
  function _syncStreamDocChrome(doc) {
    if (!doc) return;
    const lang = (doc.language || 'markdown').toLowerCase();
    const isMd = lang === 'markdown';
    const isPdf = _isFormBackedDoc(doc.content || '');
    // Show the toolbar for any doc type that has a view toggle of its own
    // (markdown edit↔preview, or code↔run for renderable code types). The
    // `data-mode` attribute lets CSS hide markdown-only buttons (bold,
    // italic, headings, etc.) when we're in a code-mode doc.
    const renderable = ['svg', 'html', 'css', 'csv', 'python', 'javascript', 'typescript',
                        'json', 'xml', 'bash', 'sh', 'yaml', 'toml', 'sql'];
    const isCodeRenderable = renderable.includes(lang);
    const mt = document.getElementById('doc-md-toolbar');
    if (mt) {
      const showToolbar = isMd || isPdf || isCodeRenderable;
      mt.style.display = showToolbar ? '' : 'none';
      mt.dataset.mode = isMd ? 'md' : (isPdf ? 'pdf' : (isCodeRenderable ? 'code' : ''));
      if (showToolbar && mt._syncOverflow) requestAnimationFrame(mt._syncOverflow);
    }
    _syncHeaderActions();
  }

  /** Open the document panel immediately for a doc being streamed in */
  export function streamDocOpen(title, language) {
    // Discard any pending AI-edit diff before this stream changes the active
    // document. When the AI streams a NEW document while an unapproved diff is
    // open on the current one, streamDocOpen reassigns activeDocId below; if the
    // stale diff isn't cleared first, a later exitDiffMode applies the old doc's
    // content to the new one and overwrites it (issue #2467). activeDocId still
    // points at the previously-active doc here, so exitDiffMode(true) restores
    // and saves THAT doc — same guard handleDocUpdate/switchToDoc use.
    if (_diffModeActive) exitDiffMode(true);
    // If already streaming a doc, reuse it (don't create a second temp doc)
    if (_streamDocId && docs.has(_streamDocId)) {
      const existing = docs.get(_streamDocId);
      if (title) existing.title = title;
      if (language) existing.language = language;
      // Update UI fields
      const titleInput = document.getElementById('doc-title-input');
      const langSelect = document.getElementById('doc-language-select');
      if (title && titleInput) titleInput.value = title;
      if (langSelect) langSelect.value = existing.language || 'markdown';
      if (language === 'email') {
        _showEmailFields(existing);
      }
      _syncStreamDocChrome(existing);
      renderTabs();
      return;
    }

    const sessionId = sessionModule?.getCurrentSessionId() || '';
    // Reuse existing doc with same title in this session, or create a temp one
    let docId = null;
    if (title) {
      for (const [existingId, existingDoc] of docs) {
        if (existingDoc.title === title && existingDoc.sessionId === sessionId) {
          docId = existingId;
          break;
        }
      }
    }
    if (!docId) {
      docId = '_streaming_' + Date.now();
      docs.set(docId, {
        id: docId,
        title: title || '',
        language: language || '',
        content: '',
        version: 1,
        sessionId,
      });
    }
    _streamDocId = docId;
    activeDocId = docId;
    _syncDocIndicator();

    // `B1935`: a panel opened here starts unbound, so bind the stream again.
    if (!isOpen) { openPanel(); activeDocId = docId; }

    // Force doc button visible
    const toggleBtn = document.getElementById('overflow-doc-btn');
    if (toggleBtn) {
      toggleBtn.style.display = '';
      toggleBtn.classList.remove('toolbar-collapsed');
      toggleBtn.classList.add('has-docs');
    }
    const docInd2 = document.getElementById('doc-indicator-btn');
    if (docInd2) docInd2.classList.add('visible');

    const titleInput = document.getElementById('doc-title-input');
    const langSelect = document.getElementById('doc-language-select');
    const badge = document.getElementById('doc-version-badge');
    if (titleInput) titleInput.value = title || '';
    if (langSelect) langSelect.value = language || 'markdown';
    if (badge) badge.textContent = 'v1';

    const textarea = document.getElementById('doc-editor-textarea');
    if (textarea) {
      textarea.disabled = false;
      textarea.placeholder = 'Document content...';
      textarea.value = '';
    }
    // Show streaming indicator
    const indicator = document.getElementById('doc-stream-indicator');
    if (indicator) indicator.style.display = '';

    // Show email fields immediately when streaming an email doc so the user
    // doesn't have to refresh for the editor to flip into email mode.
    if (language === 'email') {
      const streamDoc = docs.get(_streamDocId);
      if (streamDoc) _showEmailFields(streamDoc);
    } else {
      _hideEmailFields();
    }

    syncHighlighting();
    _syncStreamDocChrome(docs.get(_streamDocId));
    renderTabs();
  }

  /** Simulate streaming effect for doc edits */
  let _editAnimFrame = null;
  function _animateDocEdit(textarea, newContent) {
    if (_editAnimFrame) cancelAnimationFrame(_editAnimFrame);
    const indicator = document.getElementById('doc-stream-indicator');
    if (indicator) indicator.style.display = '';
    const codeEl = document.getElementById('doc-editor-code');
    let cursor = document.getElementById('doc-stream-cursor');
    if (!cursor) {
      cursor = document.createElement('span');
      cursor.id = 'doc-stream-cursor';
      cursor.className = 'doc-stream-cursor';
      cursor.textContent = '\u258F';
    }

    const oldContent = textarea.value;

    // Find common prefix and suffix to isolate the changed region
    let prefixLen = 0;
    while (prefixLen < oldContent.length && prefixLen < newContent.length &&
           oldContent[prefixLen] === newContent[prefixLen]) prefixLen++;
    let suffixLen = 0;
    while (suffixLen < (oldContent.length - prefixLen) &&
           suffixLen < (newContent.length - prefixLen) &&
           oldContent[oldContent.length - 1 - suffixLen] === newContent[newContent.length - 1 - suffixLen]) suffixLen++;

    const deletedText = oldContent.slice(prefixLen, oldContent.length - suffixLen);
    const insertedText = newContent.slice(prefixLen, newContent.length - suffixLen);
    const suffix = oldContent.slice(oldContent.length - suffixLen);

    // Phase 1: delete characters one by one, then Phase 2: insert
    const deleteChunk = Math.max(2, Math.ceil(deletedText.length / 30));
    const insertChunk = Math.max(2, Math.ceil(insertedText.length / 30));
    let deletePos = deletedText.length;
    let insertPos = 0;
    let phase = deletedText.length > 0 ? 'delete' : 'insert';

    // Scroll to the edit region
    const linesBefore = oldContent.slice(0, prefixLen).split('\n').length;
    const lineH = parseFloat(getComputedStyle(textarea).lineHeight) || 20;
    textarea.scrollTop = Math.max(0, (linesBefore - 3) * lineH);

    function tick() {
      if (phase === 'delete') {
        deletePos = Math.max(0, deletePos - deleteChunk);
        const current = oldContent.slice(0, prefixLen) + deletedText.slice(0, deletePos) + suffix;
        textarea.value = current;
        if (codeEl) codeEl.textContent = current + '\n';
        if (codeEl && codeEl.parentElement) codeEl.parentElement.appendChild(cursor);
        updateLineNumbers(current);
        if (deletePos > 0) {
          _editAnimFrame = requestAnimationFrame(tick);
        } else {
          phase = 'insert';
          _editAnimFrame = requestAnimationFrame(tick);
        }
      } else {
        insertPos = Math.min(insertPos + insertChunk, insertedText.length);
        const current = newContent.slice(0, prefixLen + insertPos) + suffix;
        textarea.value = current;
        if (codeEl) codeEl.textContent = current + '\n';
        if (codeEl && codeEl.parentElement) codeEl.parentElement.appendChild(cursor);
        updateLineNumbers(current);
        if (insertPos < insertedText.length) {
          _editAnimFrame = requestAnimationFrame(tick);
        } else {
          // Done — set final content
          textarea.value = newContent;
          _editAnimFrame = null;
          if (indicator) indicator.style.display = 'none';
          if (cursor) cursor.remove();
          syncHighlighting();
        }
      }
    }
    _editAnimFrame = requestAnimationFrame(tick);
  }

  /** Append streaming content to the currently-streaming doc */
  let _streamHlDebounce = null;
  export function streamDocDelta(content) {
    if (!_streamDocId) return;
    const doc = docs.get(_streamDocId);
    if (doc) doc.content = content;

    if (_streamDocId === activeDocId) {
      if ((doc?.language || '').toLowerCase() === 'email') {
        _syncStreamingEmailFields(doc);
        return;
      }
      const textarea = document.getElementById('doc-editor-textarea');
      if (textarea) {
        textarea.value = content;
        // Auto-scroll to bottom as content streams in
        textarea.scrollTop = textarea.scrollHeight;
      }
      // Update text and line numbers immediately, debounce expensive highlighting
      const codeEl = document.getElementById('doc-editor-code');
      if (codeEl) codeEl.textContent = content + '\n';
      updateLineNumbers(content);
      // Show blinking cursor at end of content
      let cursor = document.getElementById('doc-stream-cursor');
      if (!cursor) {
        cursor = document.createElement('span');
        cursor.id = 'doc-stream-cursor';
        cursor.className = 'doc-stream-cursor';
        cursor.textContent = '\u258F';
      }
      if (codeEl && codeEl.parentElement) codeEl.parentElement.appendChild(cursor);
      clearTimeout(_streamHlDebounce);
      _streamHlDebounce = setTimeout(syncHighlighting, 150);
    }
  }

  /** Finalize streaming — called when doc_update arrives with the real ID.
   *  Returns the old _streamDocId so handleDocUpdate can migrate temp→real. */
  export function streamDocFinalize() {
    const oldId = _streamDocId;
    const finishingDoc = oldId ? docs.get(oldId) : null;
    if (oldId === activeDocId && (finishingDoc?.language || '').toLowerCase() === 'email') {
      const fields = _parseEmailHeader(finishingDoc.content || '');
      _renderStreamingEmailBody(fields.body || '', { immediate: true });
    }
    _streamDocId = null;
    // Hide streaming indicator + cursor
    const indicator = document.getElementById('doc-stream-indicator');
    if (indicator) indicator.style.display = 'none';
    const cursor = document.getElementById('doc-stream-cursor');
    if (cursor) cursor.remove();
    // Final highlighting pass + auto-detect language
    clearTimeout(_streamHlDebounce);
    syncHighlighting();
    attemptAutoDetect();
    return oldId;
  }

  function _isMarkdownPreviewVisible() {
    const preview = document.getElementById('doc-md-preview');
    return !!(preview && preview.style.display !== 'none');
  }

  /** `B2487`. Scroll from a footnote's number to its note in the Preview.
   *  The number is the note's place in the list under the text. */
  function _followFootnote(e) {
    const ref = e.target.closest?.('sup.md-fnref');
    if (!ref) return;
    const preview = ref.closest('.doc-md-preview');
    const n = parseInt(ref.textContent, 10);
    const note = n > 0 ? preview?.querySelector(`.md-footnotes > ol > li:nth-child(${n})`) : null;
    if (!note) return;
    e.preventDefault();
    e.stopPropagation();
    note.scrollIntoView({ block: 'center', behavior: scrollBehavior() });
    note.classList.add('is-flash');
    setTimeout(() => note.classList.remove('is-flash'), 1200);
  }


  function _handleMarkdownPreviewClickHint() {
    if (!_isMarkdownPreviewVisible()) return;
    const lang = ((docs.get(activeDocId)?.language) || document.getElementById('doc-language-select')?.value || '').toLowerCase();
    if (lang !== 'markdown') return;

    const now = Date.now();
    _mdPreviewClickTimes = _mdPreviewClickTimes.filter(ts => now - ts < 2500);
    _mdPreviewClickTimes.push(now);
    if (_mdPreviewClickTimes.length < 3 || now - _mdPreviewHintLastAt < 5000) return;

    _mdPreviewHintLastAt = now;
    _mdPreviewClickTimes = [];
    if (uiModule?.showToast) {
      uiModule.showToast('Preview is read-only. Click Write to edit the document.', {
        duration: 5000,
        action: 'Write',
        onAction: () => _setMarkdownPreviewActive(false, { remember: true }),
      });
    }
  }

  function _refreshMarkdownPreviewIfVisible(docId, content) {
    if (!_isMarkdownPreviewVisible()) return false;
    const doc = docs.get(docId);
    const lang = ((doc && doc.language) || document.getElementById('doc-language-select')?.value || '').toLowerCase();
    if (lang !== 'markdown') return false;
    const textarea = document.getElementById('doc-editor-textarea');
    if (textarea) textarea.value = content;
    syncHighlighting();
    _setMarkdownPreviewActive(true, { remember: false });
    return true;
  }

  /** Handle SSE doc_update event from AI */
  /** `B2592`. The person's typing since `base`, merged onto `theirs` (what a
   *  model just saved) by the server's merge (`POST /api/document/{id}/merge`,
   *  the Code window's own), then the update applied with the merged text and
   *  saved, since the server holds `theirs` and the typing is not in it yet.
   *  Typing that went on while the merge was asked is merged again. */
  async function _mergeTypingInto(docId, base, theirs, data, tries = 0) {
    const ta = document.getElementById('doc-editor-textarea');
    const ours = ta ? ta.value : '';
    let text = theirs;
    try {
      const res = await fetch(`${API_BASE}/api/document/${encodeURIComponent(docId)}/merge`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        credentials: 'same-origin',
        body: JSON.stringify({ base, ours, theirs }),
      });
      if (res.ok) {
        const got = await res.json();
        if (typeof got.text === 'string') text = got.text;
      }
    } catch (e) {
      console.warn('Your typing could not be merged with the update', e);
    }
    if (ta && ta.value !== ours && tries < 2 && docId === activeDocId) {
      return _mergeTypingInto(docId, base, theirs, data, tries + 1);
    }
    handleDocUpdate({ ...data, content: text, _typingMerged: true });
    const doc = docs.get(docId);
    if (doc) doc.base = theirs;
    if (text !== theirs && docId === activeDocId) {
      await saveDocument({ silent: true });
      if (uiModule) uiModule.showToast('Your typing was kept beside the model\u2019s changes');
    }
  }

  export function handleDocUpdate(data) {
    const streamingId = streamDocFinalize();
    // Discard any pending AI-edit diff before this update changes the active
    // document. The diff state (_diffModeActive/_diffOldContent/...) is a
    // module-global singleton bound to whatever doc was active when the diff
    // opened; if we switch documents without clearing it, a later tab switch or
    // Accept/Reject-All flushes the stale diff's content into the now-active
    // doc and silently overwrites it (issue #2467). activeDocId still points at
    // the previously-active doc here, so exitDiffMode(true) restores and saves
    // THAT doc before we reassign activeDocId below — mirroring switchToDoc()
    // and enterDiffMode().
    if (_diffModeActive) exitDiffMode(true);
    let docId = data.doc_id;
    let newContent = data.content || '';

    // `B2592`. A model saved this document while the person was typing in it
    // (another model in the chat, or one working beside it): the typing is
    // merged onto what the model saved and the update goes on with that, so
    // neither the person's words nor the model's are lost. The owner,
    // 2026-12-19: "LLM + LLM + Human ... all at once ... documents etc."
    if (!data._typingMerged && !streamingId && docId === activeDocId && docs.has(docId)) {
      const openDoc = docs.get(docId);
      const ta = document.getElementById('doc-editor-textarea');
      const typed = ta ? ta.value : '';
      const lang = ((openDoc.language || data.language || '') + '').toLowerCase();
      if (ta && lang !== 'email' && typeof openDoc.base === 'string'
          && typed !== openDoc.base && typed !== newContent && openDoc.base !== newContent) {
        _mergeTypingInto(docId, openDoc.base, newContent, data);
        return;
      }
    }

    // Migrate streaming temp doc to real ID
    if (streamingId && streamingId.startsWith('_streaming_') && docs.has(streamingId)) {
      const tempDoc = docs.get(streamingId);
      docs.delete(streamingId);
      tempDoc.id = docId;
      tempDoc.version = data.version || 1;
      if (data.title) tempDoc.title = data.title;
      if (data.language) tempDoc.language = data.language;
      tempDoc.content = newContent;
      docs.set(docId, tempDoc);
      // Fix activeDocId reference
      if (activeDocId === streamingId) activeDocId = docId;
    }

    // Deduplicate: if a new doc has same title as existing doc in this session, update it instead
    if (!docs.has(docId)) {
      const curSession = sessionModule?.getCurrentSessionId() || '';
      let reuseId = null;
      const incomingFields = _parseEmailHeader(newContent || '');

      // Email subjects repeat constantly ("test", "Re: ..."). Match open
      // compose docs by source email identity first; never let a same-title
      // draft steal an update meant for a different open email.
      if (incomingFields.sourceUid) {
        const wantFolder = (incomingFields.sourceFolder || 'INBOX').trim();
        for (const [existingId, existingDoc] of docs) {
          const existingFields = _parseEmailHeader(existingDoc.content || '');
          if (
            String(existingFields.sourceUid || '') === String(incomingFields.sourceUid)
            && ((existingFields.sourceFolder || 'INBOX').trim() === wantFolder)
          ) {
            reuseId = existingId;
            break;
          }
        }
      }

      // First: match by title
      if (!reuseId && data.title) {
        for (const [existingId, existingDoc] of docs) {
          if (
            existingDoc.title === data.title
            && existingDoc.sessionId === curSession
            && (existingDoc.language || '').toLowerCase() !== 'email'
          ) {
            reuseId = existingId;
            break;
          }
        }
      }

      // Second: if no title match, reuse an empty untitled doc in this session
      if (!reuseId) {
        for (const [existingId, existingDoc] of docs) {
          if (existingDoc.sessionId === curSession &&
              (!existingDoc.title || existingDoc.title === 'Untitled') &&
              (!existingDoc.content || existingDoc.content.trim() === '')) {
            reuseId = existingId;
            break;
          }
        }
      }

      if (reuseId) docId = reuseId;
    }

    // Capture old content before updating the map
    const textarea = document.getElementById('doc-editor-textarea');
    const oldContent = (docId === activeDocId && textarea) ? textarea.value : '';
    const isExistingDoc = docs.has(docId);
    if (isExistingDoc) {
      const existingDoc = docs.get(docId);
      const existingLang = ((existingDoc?.language || data.language || '') + '').toLowerCase();
      const oldFields = _parseEmailHeader(existingDoc?.content || '');
      const newFields = _parseEmailHeader(newContent || '');
      if (
        existingLang === 'email'
        && oldFields.body
        && newFields.body
        && (oldFields.inReplyTo || oldFields.sourceUid || newFields.inReplyTo || newFields.sourceUid)
      ) {
        const oldSplit = _splitEmailReplyQuote(oldFields.body);
        if (oldSplit.quote) {
          const newSplit = _splitEmailReplyQuote(newFields.body);
          const nextBody = `${(newSplit.body || newFields.body || '').trim()}\n\n${oldSplit.quote}`.trim();
          newContent = _buildEmailContent(
            newFields.to || oldFields.to,
            newFields.subject || oldFields.subject,
            newFields.inReplyTo || oldFields.inReplyTo,
            newFields.references || oldFields.references,
            nextBody,
            newFields.sourceUid || oldFields.sourceUid,
            newFields.sourceFolder || oldFields.sourceFolder,
            newFields.cc || oldFields.cc,
            newFields.bcc || oldFields.bcc,
          );
        }
      }
    }

    // Add or update in docs map
    if (isExistingDoc) {
      const doc = docs.get(docId);
      doc.content = newContent;
      doc.version = data.version || doc.version;
      if (data.title) doc.title = data.title;
      if (data.language) doc.language = data.language;
    } else {
      docs.set(docId, {
        id: docId,
        title: data.title || '',
        language: data.language || '',
        content: newContent,
        version: data.version || 1,
        sessionId: sessionModule?.getCurrentSessionId() || '',
      });
    }

    _syncDocIndicator();

    // Auto-title from content if still "Untitled" and AI didn't provide a title
    if (!data.title) autoTitleFromContent(newContent, docId);

    if (!isOpen) openPanel();

    // Force doc button visible (overrides appearance settings & toolbar collapse)
    const toggleBtn = document.getElementById('overflow-doc-btn');
    if (toggleBtn) {
      toggleBtn.style.display = '';
      toggleBtn.classList.remove('toolbar-collapsed');
      toggleBtn.classList.add('has-docs');
    }
    const docInd = document.getElementById('doc-indicator-btn');
    if (docInd) docInd.classList.add('visible');

    // Switch to this doc's tab
    activeDocId = docId;

    const badge = document.getElementById('doc-version-badge');
    const titleInput = document.getElementById('doc-title-input');
    const langSelect = document.getElementById('doc-language-select');

    // Re-enable editor if it was in empty state
    if (textarea) {
      textarea.disabled = false;
      textarea.placeholder = 'Document content...';
    }
    if (badge) badge.textContent = `v${data.version || 1}`;
    if (data.title && titleInput) titleInput.value = data.title;
    // Set language from data, or fall back to what the doc already has (e.g. from streaming)
    const docLang = data.language || (docs.has(docId) && docs.get(docId).language) || '';
    if (docLang && langSelect) langSelect.value = docLang;
    if (!docLang) attemptAutoDetect();
    const isEmailUpdate = (docLang || '').toLowerCase() === 'email';
    const markdownPreviewWasVisible = _isMarkdownPreviewVisible();

    // Animate content update for edits; apply directly for creates/streaming
    // `B2592`: merged text goes straight in; it holds the person's own typing,
    // which a review of "the model's changes" would offer to take back.
    const isEdit = !data._typingMerged && !isEmailUpdate && isExistingDoc && oldContent
      && oldContent !== newContent && !streamingId;
    if (isEdit && textarea) {
      // Count changed lines to decide between animation and diff mode
      const oldLines = oldContent.split('\n');
      const newLines = newContent.split('\n');
      let changedLines = 0;
      const maxLen = Math.max(oldLines.length, newLines.length);
      for (let li = 0; li < maxLen; li++) {
        if (oldLines[li] !== newLines[li]) changedLines++;
      }
      if (changedLines >= DIFF_MODE_THRESHOLD) {
        if (markdownPreviewWasVisible) _setMarkdownPreviewActive(false, { remember: false });
        enterDiffMode(oldContent, newContent);
      } else if (markdownPreviewWasVisible && _refreshMarkdownPreviewIfVisible(docId, newContent)) {
        // Preview is the visible surface, so refresh it instead of animating a hidden editor.
      } else {
        _animateDocEdit(textarea, newContent);
      }
    } else {
      if (isEmailUpdate) {
        const updatedDocForEmail = docs.get(docId);
        if (updatedDocForEmail) {
          const updatedFields = _parseEmailHeader(updatedDocForEmail.content || '');
          _clearEmailLocalDraft(updatedFields.sourceUid, updatedFields.sourceFolder, updatedFields.inReplyTo);
          _setMarkdownPreviewActive(false, { remember: false });
          _showEmailFields(updatedDocForEmail, { applyLocalDraft: false });
        }
      } else {
        if (textarea) textarea.value = newContent;
        syncHighlighting();
        _refreshMarkdownPreviewIfVisible(docId, newContent);
      }
    }

    // Flash the editor wrap to indicate content was updated
    const wrap = document.getElementById('doc-editor-wrap');
    if (wrap && !isEdit) {
      wrap.classList.remove('doc-updated-flash');
      void wrap.offsetWidth; // force reflow
      wrap.classList.add('doc-updated-flash');
      wrap.addEventListener('animationend', () => wrap.classList.remove('doc-updated-flash'), { once: true });
    }

    // Auto-detect language for docs with no language set
    const updatedDoc = docs.get(docId);
    if (isEmailUpdate && updatedDoc) {
      updatedDoc.language = 'email';
      if (langSelect) langSelect.value = 'email';
      const updatedFields = _parseEmailHeader(updatedDoc.content || '');
      _clearEmailLocalDraft(updatedFields.sourceUid, updatedFields.sourceFolder, updatedFields.inReplyTo);
      _showEmailFields(updatedDoc, { applyLocalDraft: false });
    }
    if (updatedDoc && !updatedDoc.userSetLanguage && !updatedDoc.language) {
      setTimeout(attemptAutoDetect, 100);
    }

    // Show/hide format-specific buttons and auto-toggle previews
    const finalLang = docLang || (updatedDoc && updatedDoc.language) || '';
    const mdToolbar = document.getElementById('doc-md-toolbar');
    // Toolbar shown for every doc type — items inside self-gate on language.
    if (mdToolbar) mdToolbar.style.display = '';
    // Auto-show table view for CSV after streaming
    const finalLangLower = (finalLang || '').toLowerCase();
    if (finalLangLower === 'csv') {
      requestAnimationFrame(() => {
        const csvPreview = document.getElementById('doc-csv-preview');
        if (csvPreview && csvPreview.style.display === 'none') toggleCsvPreview();
      });
    } else if (streamingId && finalLangLower === 'markdown') {
      requestAnimationFrame(() => _setMarkdownPreviewActive(true, { remember: true }));
    }

    renderTabs();

    // Refresh the header buttons (Run/Preview ▶, edit toggles) for the active
    // doc after ANY update — otherwise an AI-created html/svg/code doc wouldn't
    // show its ▶ Run button until the page was refreshed.
    if (docId === activeDocId) {
      _syncHeaderActions();
      // Form-backed (PDF) docs: re-fetch the rendered preview if it's showing.
      if (_isFormBackedDoc(newContent)) {
        const explicit = _pdfViewState.get(docId);
        if (explicit !== false) _refreshPdfPreviewIframe();
      }
    }
  }

  /** Toggle version history panel */
  let _versionClickOutside = null;
  let _versionEscRelease = null;    // `P23-01`: the drawer's place on the Escape stack
  let _versionView = null;

  function _leaveDocumentOverlays() {
    if (_versionView) _closeVersionPanel();
    if (_activeSuggestions.length) clearAllSuggestions(true);
  }

  function _ownsHistory(view) {
    return view && view === _versionView && view.id === activeDocId
      && view.editor === document.getElementById('doc-editor-textarea');
  }

  async function toggleVersionHistory() {
    const panel = document.getElementById('doc-version-panel');
    if (!panel || !activeDocId) return;

    if (panel.classList.contains('hidden')) {
      const id = activeDocId;
      if (_pendingEdits() && !await _settleEdits()) return;
      const editor = document.getElementById('doc-editor-textarea');
      if (!editor || !isOpen || id !== activeDocId || _versionView) return;
      const view = _versionView = {
        id, editor, parent: panel.parentElement, original: editor.value, request: 0,
      };
      document.querySelector('.doc-tab.active .doc-tab-version')?.setAttribute('aria-expanded', 'true');
      panel.style.zIndex = String(topPortalZ());

      // Position next to sidebar on desktop
      const sidebar = document.getElementById('sidebar');
      const isMobile = window.innerWidth <= 768;
      if (!isMobile && sidebar) {
        const sidebarRight = sidebar.classList.contains('right-side');
        const collapsed = document.body.classList.contains('sidebar-collapsed');
        if (sidebarRight || collapsed) {
          panel.style.left = '0';
          panel.style.right = 'auto';
        } else {
          panel.style.left = sidebar.offsetWidth + 'px';
          panel.style.right = 'auto';
        }
      } else if (isMobile) {
        // Clear any stale inline positioning from a prior desktop open so the
        // mobile bottom-sheet (CSS) isn't pushed off-screen.
        panel.style.left = '';
        panel.style.right = '';
        panel.style.top = '';
      }

      // Move panel to body so it's not clipped by doc pane overflow
      if (panel.parentElement !== document.body) {
        document.body.appendChild(panel);
      }

      panel.classList.remove('hidden');
      // `P23-01` (DOCS-U-2). The drawer opened at the sidebar's edge — the far
      // left — while the badge that opens it is on the editor, on the right.
      // On a desktop it sits against the editor's left edge when there is room.
      if (!isMobile) {
        const pane = document.getElementById('doc-editor-pane');
        const w = panel.offsetWidth;
        const left = pane ? pane.getBoundingClientRect().left - w : -1;
        if (w && left >= 0) panel.style.left = Math.round(left) + 'px';
      }
      // `P23-01` (DOCS-U-2, DOCS-M-8, NAV-M-4). The drawer was not on the
      // Escape stack: Escape over the editor collapsed the editor to its chip
      // and left the drawer open over the sidebar, and a second Escape did
      // nothing. It is a layer now — Escape and Back close it first.
      if (_versionEscRelease) _versionEscRelease();
      _versionEscRelease = registerMenuDismiss(() => { _versionEscRelease = null; _closeVersionPanel(); });
      // Install during the opening event's bubble phase. A late load
      // must not reinstall this listener once the drawer has closed.
      _versionClickOutside = e => {
        if (!panel.contains(e.target) && !e.target.closest('#doc-version-badge, .doc-tab.active .doc-tab-version')) {
          _closeVersionPanel();
        }
      };
      document.addEventListener('click', _versionClickOutside, true);
      document.getElementById('doc-version-close')?.focus({ preventScroll: true });
      await loadVersionHistory(view);
    } else {
      _closeVersionPanel();
    }
  }

  function _closeVersionPanel() {
    if (_versionEscRelease) { _versionEscRelease(); _versionEscRelease = null; }
    const panel = document.getElementById('doc-version-panel');
    const view = _versionView;
    const returnFocus = panel?.contains(document.activeElement);
    panel?.classList.add('hidden');
    // Restore only a preview actually displayed by this drawer. A late
    // response cannot put another tab's content into the shared editor.
    if (_ownsHistory(view) && view.editor.value === view.preview) {
      view.editor.value = view.original;
      syncHighlighting();
    }
    _versionView = null;
    if (panel && view?.parent?.isConnected) view.parent.appendChild(panel);
    const button = document.querySelector('.doc-tab.active .doc-tab-version');
    button?.setAttribute('aria-expanded', 'false');
    if (returnFocus) button?.focus({ preventScroll: true });
    if (_versionClickOutside) {
      document.removeEventListener('click', _versionClickOutside, true);
      _versionClickOutside = null;
    }
  }

  /** Build a short diff summary between two strings */
  function _buildDiffSummary(oldText, newText) {
    if (!oldText && !newText) return '';
    const oldLines = (oldText || '').split('\n');
    const newLines = (newText || '').split('\n');
    const added = [], removed = [];
    // Simple line diff — collect changed lines
    const maxCheck = Math.max(oldLines.length, newLines.length);
    for (let i = 0; i < maxCheck; i++) {
      const ol = oldLines[i], nl = newLines[i];
      if (ol === nl) continue;
      if (ol !== undefined && (nl === undefined || ol !== nl)) removed.push(ol.trim());
      if (nl !== undefined && (ol === undefined || ol !== nl)) added.push(nl.trim());
    }
    // Show up to 3 changes
    const parts = [];
    for (const line of removed.slice(0, 2)) {
      if (line) parts.push(`<span class="diff-del">${_escHtml(line.slice(0, 60))}</span>`);
    }
    for (const line of added.slice(0, 2)) {
      if (line) parts.push(`<span class="diff-add">${_escHtml(line.slice(0, 60))}</span>`);
    }
    const extra = (added.length + removed.length) - 4;
    if (extra > 0) parts.push(`<span>+${extra} more changes</span>`);
    return parts.join('<br>');
  }
  // `B866`'s sweep: escaped `& < >` and not `"`, and `_loadPantheonAttachItems` interpolates it
  // into `src="…"` for an email attachment thumbnail.
  function _escHtml(s) {
    return uiModule.esc(String(s == null ? '' : s));
  }

  /** Load version history list */
  async function loadVersionHistory(view) {
    if (!_ownsHistory(view)) return;
    const list = document.getElementById('doc-version-list');
    if (!list) return;

    // Retire the old buttons before the request. Otherwise Tab can land
    // on one during a slow refresh, then lose focus when it disappears.
    if (list.contains(document.activeElement)) {
      document.getElementById('doc-version-close')?.focus({ preventScroll: true });
    }
    list.textContent = 'Loading versions…';

    try {
      const res = await fetch(`${API_BASE}/api/document/${view.id}/versions`);
      if (!res.ok) throw new Error('Version history unavailable');
      const versions = await res.json();
      if (!_ownsHistory(view)) return;

      // Build diff summaries between consecutive versions
      const diffs = [];
      for (let i = 0; i < versions.length; i++) {
        if (i < versions.length - 1) {
          diffs.push(_buildDiffSummary(versions[i + 1].content, versions[i].content));
        } else {
          diffs.push('');
        }
      }

      list.innerHTML = versions.map((v, i) => `
        <div class="doc-version-item" data-version="${v.version_number}">
          <div class="doc-version-info">
            <button type="button" class="doc-version-num" aria-label="Preview version ${v.version_number}">v${v.version_number}</button>
            ${i === 0 ? '<span class="doc-version-latest">latest</span>' : `<span class="doc-version-source">${_escHtml(v.source)}</span><span class="doc-version-time">${v.created_at ? new Date(v.created_at).toLocaleString() : ''}</span>`}
          </div>
          ${v.summary ? `<div class="doc-version-summary">${_escHtml(v.summary)}</div>` : ''}
          ${diffs[i] ? `<div class="doc-version-diff">${diffs[i]}</div>` : ''}
          ${i > 0 ? `<button type="button" class="doc-version-restore" data-version="${v.version_number}" aria-label="Restore version ${v.version_number}">Restore</button>` : ''}
        </div>
      `).join('');

      // Wire restore buttons
      list.querySelectorAll('.doc-version-restore').forEach(btn => {
        btn.addEventListener('click', (e) => {
          e.stopPropagation();
          restoreVersion(parseInt(btn.dataset.version));
        });
      });

      // Wire click to preview version + active state
      list.querySelectorAll('.doc-version-item').forEach(item => {
        item.addEventListener('click', (e) => {
          if (e.target.classList.contains('doc-version-restore')) return;
          // Toggle active state
          list.querySelectorAll('.doc-version-item.active').forEach(el => el.classList.remove('active'));
          item.classList.add('active');
          previewVersion(parseInt(item.dataset.version));
        });
      });
    } catch (e) {
      if (_ownsHistory(view)) list.textContent = 'Failed to load versions';
    }
  }

  /** Preview a specific version in the editor (without saving) */
  async function previewVersion(num) {
    const view = _versionView;
    if (!_ownsHistory(view)) return;
    const request = ++view.request;
    try {
      const res = await fetch(`${API_BASE}/api/document/${view.id}/version/${num}`);
      if (!res.ok) throw new Error('Version unavailable');
      const ver = await res.json();
      if (!_ownsHistory(view) || view.request !== request || _pendingEdits()) return;
      view.preview = ver.content || '';
      view.editor.value = view.preview;
      syncHighlighting();
    } catch (e) {
      console.error('Failed to preview version:', e);
    }
  }

  /** Restore an old version (creates new version) */
  async function restoreVersion(num) {
    const view = _versionView;
    if (!_ownsHistory(view) || _pendingEdits()) return;
    const target = docs.get(view.id);
    if (!target) return;
    ++view.request;
    // A restore is a write. Closing the drawer cancels its previews,
    // not the write. Settle it before allowing the editor to leave.
    const write = _restoreVersionContent(view, target, num);
    target._writing = write;
    let restored;
    try {
      restored = await write;
    } finally {
      if (target._writing === write) target._writing = null;
    }
    if (restored && _ownsHistory(view)) await loadVersionHistory(view);
  }

  async function _restoreVersionContent(view, target, num) {
    try {
      const res = await fetch(`${API_BASE}/api/document/${view.id}/restore/${num}`, {
        method: 'POST',
      });
      if (!res.ok) throw new Error('Restore failed');
      const doc = await res.json();
      if (docs.get(view.id) !== target) return false;
      target.base = doc.current_content || '';
      target.version = doc.version_count || 1;
      if (!target._dirty) {
        target.content = target.base;
        if (view.id === activeDocId && view.editor === document.getElementById('doc-editor-textarea')) {
          populateEditor(doc);
          view.original = target.content;
          delete view.preview;
          if (uiModule) uiModule.showToast(`Restored to v${num}`);
        }
      }
      renderTabs();
      return true;
    } catch (e) {
      console.error('Failed to restore version:', e);
      if (activeDocId === view.id) {
        if (!target._dirty) _saveNotice('');
        if (uiModule) uiModule.showError('Failed to restore version');
      }
      return false;
    }
  }

  /** Update document title via PATCH */
  async function updateTitle(overrideDocId, overrideTitle) {
    const docId = overrideDocId || activeDocId;
    if (!docId) return;
    const title = overrideTitle || document.getElementById('doc-title-input')?.value;
    if (!title) return;
    try {
      await fetch(`${API_BASE}/api/document/${docId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title }),
      });
      if (docs.has(docId)) {
        docs.get(docId).title = title;
        renderTabs();
      }
    } catch (e) {
      console.error('Failed to update title:', e);
    }
  }

  /** Auto-detect title from content if still "Untitled" */
  function autoTitleFromContent(content, docId) {
    const id = docId || activeDocId;
    if (!id) return;
    const doc = docs.get(id);
    if (!doc || (doc.title && doc.title !== '' && doc.title !== 'Untitled')) return;

    const text = (content || '').trimStart();
    if (!text) return;

    let title = null;

    // Markdown header: # Title
    const mdMatch = text.match(/^#{1,3}\s+(.+)/m);
    if (mdMatch) {
      title = mdMatch[1].trim();
    }

    // HTML heading: <h1>Title</h1>
    if (!title) {
      const htmlMatch = text.match(/<h[1-3][^>]*>([^<]+)<\/h[1-3]>/i);
      if (htmlMatch) title = htmlMatch[1].trim();
    }

    // First non-empty line as fallback (only if short enough to be a title)
    if (!title) {
      const firstLine = text.split('\n').find(l => l.trim().length > 0);
      if (firstLine) {
        const cleaned = firstLine.trim();
        if (cleaned.length <= 60 && cleaned.length >= 2) {
          title = cleaned;
        }
      }
    }

    if (!title) return;

    // Clean up: strip trailing punctuation like : or ...
    title = title.replace(/[:#*`]+$/g, '').trim();
    if (title.length > 50) title = title.slice(0, 48) + '...';
    if (!title) return;

    updateTitle(id, title);
    const titleInput = document.getElementById('doc-title-input');
    if (titleInput && id === activeDocId) titleInput.value = title;
  }

  /** Update document language via PATCH */
  async function updateLanguage() {
    if (!activeDocId) return;
    const select = document.getElementById('doc-language-select');
    if (!select) return;
    try {
      await fetch(`${API_BASE}/api/document/${activeDocId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ language: select.value }),
      });
      if (docs.has(activeDocId)) {
        docs.get(activeDocId).language = select.value;
        renderTabs();
      }
    } catch (e) {
      console.error('Failed to update language:', e);
    }
  }

  /** Clear all tab state (e.g. on session switch) */
  export function clearAll() {
    docs.clear();
    activeDocId = null;
    _lastSessionId = '';
    if (isOpen) closePanel();
    _syncDocIndicator();
  }

  export function isPanelOpen() {
    return isOpen;
  }

  export function getCurrentDocId() {
    return activeDocId;
  }

  export function getActiveEmailComposerContext() {
    if (!activeDocId) return null;
    const doc = docs.get(activeDocId);
    if (!doc || doc.language !== 'email') return null;
    const fields = _parseEmailHeader(doc.content || '');
    return {
      docId: activeDocId,
      sourceUid: fields.sourceUid || '',
      sourceFolder: fields.sourceFolder || 'INBOX',
      inReplyTo: fields.inReplyTo || '',
      to: fields.to || '',
      subject: fields.subject || '',
    };
  }

  /** Find an open email tab by source UID + folder. Returns docId or null. */
  export function findEmailDocId(uid, folder) {
    if (uid == null) return null;
    const wantUid = String(uid);
    const wantFolder = (folder || '').trim();
    for (const [id, d] of docs) {
      if (d.language !== 'email') continue;
      const fields = _parseEmailHeader(d.content || '');
      if (fields.sourceUid && String(fields.sourceUid) === wantUid &&
          (!wantFolder || (fields.sourceFolder || '').trim() === wantFolder)) {
        return id;
      }
    }
    return null;
  }



const documentModule = {
  init,
  openPanel,
  closePanel,
  swapSide,
  createDocument,
  newDocument,
  loadDocument,
  injectFreshDoc,
  replaceEmailReplyBody,
  ensureEmailDraftEnvelope,
  loadSessionDocs,
  ensureDocPanel,
  saveDocument,
  handleDocUpdate,
  handleDocSuggestions,
  streamDocOpen,
  streamDocDelta,
  streamDocFinalize,
  isPanelOpen,
  enterDiffMode,
  exitDiffMode,
  getCurrentDocId,
  getActiveEmailComposerContext,
  findEmailDocId,
  noteHelperChat,
  getSelectionContext,
  clearSelection,
  clearAll,
  openLibrary,
  closeLibrary,
  isLibraryOpen,
};

export default documentModule;
window.documentModule = documentModule;
