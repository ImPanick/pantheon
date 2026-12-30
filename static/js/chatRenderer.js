// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/chatRenderer.js
// Extracted from chat.js — message rendering, sources, images, metrics

import uiModule from './ui.js';
import { topPortalZ } from './toolWindowZOrder.js';
import { anchorFloat } from './floatPlace.js';   // menus beside their buttons, above every window
import markdownModule from './markdown.js';
import { svgifyEmoji } from './markdown.js';
import { addAITTSButton } from './tts-ai.js';
import { providerLogo, providerLabel } from './providers.js';
import settingsModule from './settings.js?v=20261009census';
import spinnerModule from './spinner.js';
import { bindMenuDismiss, registerMenuDismiss } from './escMenuStack.js';
import { matchModelKey } from './model/matchKey.js';
import { getTools } from './appConfig.js';
import { CHECKLIST_SURFACES, checklistProgress, stepChipClass } from './checklist.js';
// P7-04's "always allow this". The chooser and its words live beside the trust
// ladder's, because they are one vocabulary; this file only decides where on the
// card it goes. It returns null unless the server has said it takes rules AND
// the rung is the one that reads them — see the header of that module.
import { buildAllowRuleChooser } from './trustLadder.js';
// `P4-10`. Why the agent stopped itself — the same line the live stream draws.
import { renderAgentStop, renderAgentNote, withdrawContinueOffers, compactionFromRecord, trimFromRecord } from './agentStops.js';
import { scrollBehavior } from './motion.js';
import { forkIcon } from './icons.js';
import replyQuotes from './replyQuotes.js';   // `B2262` reply-to quotes
import reactionsModule from './reactions.js';   // `B1736`
import { isPlan, planCard } from './infraPlan.js';   // `B2727`
import { accessAsk, asksOf, givenFirst } from './accessAsk.js';   // `B3040`
import { buildReplyError } from './chatStreamErrors.js';   // `B1200`
import { memoryConfidencePill } from './memoryFacts.js';
import { applyAgentThreadNode, verifierCardOptions, approvalOutcome,
         blockedCardOptions, toolOutputPanesHtml, screenshotSummary, shownStep } from './agentThread.js';
// `B1247` (fx2-chat). One agent turn, one reply.
import { bubbleParts, isReasoningOnly, reasoningAbove, threadAbove,
         carryTurnReasoning } from './turnReasoning.js';
import { prepBreakdownRows } from './agentMeter.js';   // P4-08

// The decisions that mean yes, and the whole of that set.
//
// `src/tool_approval_scopes.py` defines exactly three wire values —
// `TASK_APPROVAL_DECISION` ("approve_task"), `CHAT_SESSION_APPROVAL_DECISION`
// ("approve") and `DENY_APPROVAL_DECISION` ("deny") — and
// `scope_for_decision()` returns a scope for the first two and `None` for
// everything else. This is that same "affirmative or not" test, spelled as the
// closed set rather than as its complement. `static/js/chat.js` already refuses
// to submit any decision outside those three, so a value not listed here is
// either a denial or a button the server should not have sent.
const APPROVAL_DECISIONS_THAT_GRANT = ['approve', 'approve_task'];

const SEARCH_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="8"/><path d="M21 21l-4.35-4.35"/></svg>';
const REPORT_ICON = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/><line x1="10" y1="9" x2="8" y2="9"/></svg>';
const CHAT_ABOUT_ICON = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>';
const COPY_ICON = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>';
const CHECK_ICON = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>';
const PAPERCLIP_ICON = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 17.93 8.8l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48"/></svg>';

/** Sanitize a URL for use in href — only allow http(s) and protocol-relative. */
function _safeHref(url) {
  if (!url) return '#';
  try {
    var parsed = new URL(url, window.location.origin);
    if (parsed.protocol === 'http:' || parsed.protocol === 'https:') return uiModule.esc(url);
  } catch(e) { /* invalid URL */ }
  return '#';
}

/**
 * `B1214`. The compaction marker in a drawn chat: the bubble whose record says
 * `compacted` — the visible line `POST /api/session/{id}/compact` saves. Found
 * by its flag, never its words: it said *Conversation compacted* until the
 * writer said *Chat compacted*, and every chat compacted before that keeps the
 * old words in its history.
 */
export function compactMarkerIn(root) {
  return root && typeof root.querySelector === 'function'
    ? root.querySelector('.msg[data-compacted]')
    : null;
}

/**
 * One saved version of a reply, drawn from its `raw` markdown. The `html` kept
 * beside it comes back out of the chat's stored metadata, which whoever wrote
 * the row chose, so it is never set as it is: a version with no `raw` shows
 * what of its `html` a message may hold.
 */
export function variantHtml(v) {
  if (v && v.raw) return markdownModule.processWithThinking(markdownModule.squashOutsideCode(String(v.raw)));
  return v && v.html ? markdownModule.sanitizeAllowedHtml(v.html) : '';
}

export function safeToolScreenshotSrc(raw) {
  const src = String(raw || '').trim();
  if (/^data:image\/(?:png|jpe?g|gif|webp);base64,[a-z0-9+/=\s]+$/i.test(src)) {
    return src;
  }
  return '';
}

export function safeDisplayImageSrc(raw) {
  const src = String(raw || '').trim();
  if (!src) return '';
  if (/^data:image\/(?:png|jpe?g|gif|webp);base64,[a-z0-9+/=\s]+$/i.test(src)) {
    return src;
  }
  try {
    const parsed = new URL(src, window.location.origin);
    if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
      return parsed.href;
    }
  } catch (_) {}
  return '';
}

// `B61`. Whether semantic search failed to run for this message.
//
// The ChromaDB service is a separate process and can go down long after a
// working install; without saying so, the Brain gets quietly worse at its one
// job and the pill looks identical while it happens. Named and exported rather
// than inlined so it can be executed by a test instead of read by one — a test
// that greps the renderer is testing the file, not the behaviour.
//
// Only recalled memories carry a retrieval engine: pinned ones were injected,
// not found, so a message with nothing but pinned memories is not degraded —
// no search ran, and there is nothing to warn about.
export function memoryRecallDegraded(mems) {
  const list = Array.isArray(mems) ? mems : [];
  if (list.some(m => m && m.engine === 'vector')) return false;
  // `type` is authoritative, not `engine`. The server pairs `pinned` with
  // `pinned`, but this data arrives over a wire and a pinned memory carrying
  // some other engine must still not raise a search warning — nothing searched
  // for it, so there is nothing to warn about.
  return list.some(m => m && m.type === 'recalled' && m.engine === 'keyword');
}

// `B61`. What the memory pill says, as data. Extracted with the check above
// because testing `memoryRecallDegraded` alone proves the ingredient and not
// the recipe: a mutation that computed the warning correctly and then never
// put it on the pill survived every test of the helper.
export function memoryPillParts(mems) {
  const list = Array.isArray(mems) ? mems : [];
  const pinned = list.filter(m => m && m.type === 'pinned').length;
  const recalled = list.filter(m => m && m.type === 'recalled').length;
  const parts = [];
  // `P23-04` (CHAT-U-17): "1 memory", not "1 recalled". The pinned /
  // recalled split is in the pill's tooltip and its popup. The keyword-only
  // warning stays on the pill (`B61`: it is the one sign that semantic recall
  // did not run, and a warning in a tooltip is a warning nobody reads).
  const total = pinned + recalled;
  if (total) parts.push(`${total} memor${total === 1 ? 'y' : 'ies'}`);
  if (memoryRecallDegraded(list)) parts.push('keyword only');
  return parts;
}

function _makeActionBtn(className, title, text, handler) {
  const btn = document.createElement('button');
  btn.className = className;
  btn.type = 'button';
  btn.title = title;
  btn.textContent = text;
  btn.addEventListener('click', handler);
  return btn;
}

// Attachment card helpers
function _attachIcon(mimeOrName) {
  const s = (mimeOrName || '').toLowerCase();
  if (s.startsWith('image/') || /\.(png|jpg|jpeg|gif|webp|svg)$/i.test(s))
    return '<svg class="attach-card-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="M21 15l-5-5L5 21"/></svg>';
  if (s.startsWith('audio/') || /\.(mp3|wav|ogg|m4a|webm)$/i.test(s))
    return '<svg class="attach-card-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>';
  if (s === 'application/pdf' || /\.pdf$/i.test(s))
    return '<svg class="attach-card-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/></svg>';
  // Default: generic document
  return '<svg class="attach-card-icon" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>';
}
function _formatSize(bytes) {
  if (bytes < 1024) return bytes + ' B';
  if (bytes < 1048576) return (bytes / 1024).toFixed(1) + ' KB';
  return (bytes / 1048576).toFixed(1) + ' MB';
}

// Build the `.attach-cards` element for a message's attachment list. Shared by
// addMessage and updateMessageAttachments so a live (optimistic) user bubble
// can be re-rendered with real upload ids once the upload resolves.
export function buildAttachCards(attachments) {
  const attachWrap = document.createElement('div');
  attachWrap.className = 'attach-cards';
  for (const att of attachments) {
    const isImage = (att.mime || '').startsWith('image/') || /\.(png|jpg|jpeg|gif|webp|svg|bmp)$/i.test(att.name || '');
    if (isImage) {
      // Image preview. Shown for both uploaded (att.id present) and still-
      // uploading attachments. A shimmering skeleton + whirlpool fills the
      // space until either the upload resolves (no id yet) or the thumbnail
      // image finishes loading, so the photo doesn't pop in abruptly.
      const imgWrap = document.createElement('div');
      imgWrap.className = 'attach-image-preview';
      imgWrap.style.cursor = att.id ? 'zoom-in' : 'default';
      if (att.id) imgWrap.dataset.fileId = att.id;
      if (att.id) {
        imgWrap.addEventListener('click', (e) => {
          // Tapping the corner OCR button shouldn't also open the lightbox.
          if (e.target.closest('.attach-ocr-btn')) return;
          _openImageLightbox(att);
        });
        // `B1576`. Reached from the keyboard: focusable, and pressed on
        // Enter/Space by `a11y.js`'s delegated activation. Not `role="button"`
        // — it can hold the OCR button, and a button in a button is invalid.
        imgWrap.tabIndex = 0;
        imgWrap.dataset.a11yActivatable = '1';
        if (!imgWrap.title) imgWrap.title = `Open ${att.name || 'the image'}`;
      }

      let skel = null;
      let sp = null;
      if (!att.previewUrl) {
        // Skeleton placeholder with a centered whirlpool. Self-stops when removed.
        skel = document.createElement('div');
        skel.className = 'attach-image-skeleton';
        // Match the photo's aspect ratio when the backend knew it at upload
        // time, so the skeleton doesn't sit at a 4:3 default and then snap to
        // a portrait shape when the image arrives.
        if (att.width && att.height) {
          skel.style.aspectRatio = att.width + ' / ' + att.height;
          skel.style.width = 'auto';
          skel.style.height = 'auto';
          skel.style.maxWidth = '300px';
          skel.style.maxHeight = '200px';
          skel.style.minWidth = '80px';
        }
        sp = spinnerModule.createWhirlpool(20);
        skel.appendChild(sp.element);
        imgWrap.appendChild(skel);
      }

      if (att.id || att.previewUrl) {
        const img = document.createElement('img');
        // Small cached thumbnail — the preview is tiny, no need to pull the
        // full-resolution photo. Click still opens the full image.
        img.alt = att.name || 'Image';
        img.loading = 'lazy';
        // `B301`. A refused SVG preview is a drawn picture that says *"Preview
        // blocked"* and why — and an `<img>` can read neither the response
        // header carrying the reason nor the `<title>` inside the SVG it draws,
        // so a screen reader was told the filename and nothing else. The
        // explanation existed and one class of user could not reach it
        // (`Law 15`). This asks for it.
        _announceRefusedPreview(img, att);
        img.style.cssText = 'max-width:300px;max-height:200px;border-radius:6px;display:' + (att.previewUrl ? 'block' : 'none') + ';';
        let _revealed = false;
        let _revealTimer = null;
        const _reveal = () => {
          if (_revealed) return;
          _revealed = true;
          if (_revealTimer) { clearTimeout(_revealTimer); _revealTimer = null; }
          img.style.display = 'block';
          try { sp && sp.stop(); } catch {}
          if (skel) skel.remove();
        };
        img.addEventListener('load', _reveal);
        img.addEventListener('error', _reveal);
        img.src = att.previewUrl || `/api/upload/${att.id}?thumb=1`;
        // Cached images can be complete before the load listener attaches.
        if (img.complete && img.naturalWidth) _reveal();
        // Failsafe: if neither load nor error fires within 8s, reveal anyway.
        // The timer is cleared on reveal AND when updateMessageAttachments
        // replaces the card (which scrubs the img / skel from the DOM), so
        // repeated re-renders don't accumulate stranded timers.
        if (!att.previewUrl) _revealTimer = setTimeout(_reveal, 8000);
        imgWrap.appendChild(img);

        if (att.id) {
          // Small corner button → opens the vision/OCR editor so the user can
          // correct what the vision model extracted. The edit is cached on the
          // server keyed by file id, so any later message referencing this same
          // image picks up the corrected text instead of re-running the model.
          const ocrBtn = document.createElement('button');
          ocrBtn.type = 'button';
          ocrBtn.className = 'attach-ocr-btn';
          ocrBtn.title = 'View / edit OCR text';
          ocrBtn.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4 12.5-12.5z"/></svg><span class="attach-ocr-label">Caption</span>';
          ocrBtn.addEventListener('click', (e) => {
            e.stopPropagation();
            _openVisionEditor(att, ocrBtn.closest('.msg'));
          });
          imgWrap.appendChild(ocrBtn);
        }
      }

      if (att.vision_model) {
        const visionLabel = document.createElement('div');
        visionLabel.className = 'attach-vision-model';
        visionLabel.textContent = 'Vision: ' + String(att.vision_model).split('/').pop();
        imgWrap.appendChild(visionLabel);
      }
      if (att.name) {
        const label = document.createElement('div');
        label.className = 'attach-image-name';
        label.textContent = att.name;
        imgWrap.appendChild(label);
      }
      _setReachNote(imgWrap, att);
      attachWrap.appendChild(imgWrap);
    } else {
      // Non-image file card
      const card = document.createElement('div');
      card.className = 'attach-card';
      card.dataset.name = att.name;
      if (att.id) {
        card.dataset.fileId = att.id;
        card.style.cursor = 'pointer';
        // `B1576`. A button to a keyboard, pressed by `a11y.js`'s delegated
        // activation; it holds no control of its own.
        card.tabIndex = 0;
        card.setAttribute('role', 'button');
        card.dataset.a11yActivatable = '1';
        card.setAttribute('aria-label', `Open ${att.name || 'the attachment'}`);
        card.addEventListener('click', () => {
          // PDFs & text/code/markdown → open in the Documents viewer
          // (others fall back to the raw file).
          if (window.chatModule?.openAttachment) window.chatModule.openAttachment(att, false);
          else window.open(`/api/upload/${att.id}`, '_blank');
        });
      }
      const icon = _attachIcon(att.mime || att.name);
      const nameSpan = document.createElement('span');
      nameSpan.className = 'attach-card-name';
      nameSpan.textContent = att.name;
      card.innerHTML = icon;
      card.appendChild(nameSpan);
      if (att.size) {
        const sizeSpan = document.createElement('span');
        sizeSpan.className = 'attach-card-size';
        sizeSpan.textContent = _formatSize(att.size);
        card.appendChild(sizeSpan);
      }
      _setReachNote(card, att);
      attachWrap.appendChild(card);
    }
  }
  return attachWrap;
}

/**
 * fx5-vision (`B1284`). The one sentence a person reads under an attachment
 * the model did not get whole — cut to fit, not read, not heard, not seen —
 * the server's `reach_note`, beside the bracket the model was given. Without
 * it the bubble showed the file as sent and the reply was the only way to
 * find out (the owner, 2026-10-08: *"Ensure … that ALL attachments … reach the
 * model"*). Text only, never markup; one per attachment, replaced not stacked.
 */
function _setReachNote(el, att) {
  if (!el) return;
  const old = Array.from(el.children || []).find((c) => c.className === 'attach-reach-note') || null;
  const note = att && typeof att.reach_note === 'string' ? att.reach_note.trim() : '';
  if (!note) { if (old) old.remove(); return; }
  const line = old || document.createElement('div');
  line.className = 'attach-reach-note';
  line.setAttribute('role', 'note');
  line.style.cssText = 'flex-basis:100%;font-size:12px;line-height:1.35;margin-top:4px;'
    + 'color:var(--color-muted-alt, var(--fg));white-space:normal;max-width:300px;';
  line.textContent = note;
  // A file card is one row (icon, name, size); the sentence goes under it.
  if (el.classList && el.classList.contains('attach-card')) el.style.flexWrap = 'wrap';
  if (!old) el.appendChild(line);
}

/** The live half: the `attachments` event names each file's id (and name), and
 *  each one the model did not get whole gets its sentence on the card or
 *  picture the bubble already drew for it. */
export function markAttachmentReach(cardsEl, attachments) {
  if (!cardsEl || !Array.isArray(attachments)) return 0;
  let n = 0;
  for (const att of attachments) {
    if (!att) continue;
    let el = null;
    if (att.id) el = cardsEl.querySelector('[data-file-id="' + String(att.id).replace(/"/g, '\\"') + '"]');
    if (!el && att.name) el = cardsEl.querySelector('.attach-card[data-name="' + String(att.name).replace(/"/g, '\\"') + '"]');
    if (!el) continue;
    _setReachNote(el, att);
    if (att.reach_note) n += 1;
  }
  return n;
}

// Re-render the attachment cards of an already-rendered message. Used to swap
// in real upload ids (and image thumbnails) on the optimistic user bubble once
// uploadPending() resolves — otherwise image previews only appear after a
// refresh, because the bubble is rendered before the upload assigns ids.
export function updateMessageAttachments(msgWrap, attachments) {
  if (!msgWrap || !attachments?.length) return;
  const body = msgWrap.querySelector('.body') || msgWrap;
  const existing = body.querySelector('.attach-cards');
  const fresh = buildAttachCards(attachments);
  if (existing) existing.replaceWith(fresh);
  else body.appendChild(fresh);
}

/**
 * `B301`. Name a refused SVG preview, out loud.
 *
 * `B160` made a refusal a *drawing* that says which rule fired, and put the
 * slug on the response as `X-Preview-Refused` so anything that can read a
 * header does not have to re-derive it. The chip is an `<img>`, which can read
 * neither — so the picture explained itself to a sighted person and the
 * accessible name stayed `diagram.svg`.
 *
 * One `HEAD`, and only for an SVG: every other attachment type has nothing to
 * say here, and a request per photo would be a cost for nothing. The sentence
 * comes off `X-Preview-Refused-Text` rather than out of a table in this file,
 * because `src/svg_runtime.SVG_REFUSAL_TEXT` is the vocabulary and a second
 * copy of it in the browser is the defect this product keeps finding
 * (`Law 14`).
 *
 * The `Caption` button is deliberately left alone. Measured: `B163` reads an
 * SVG's caption out of its own `<title>`, `<desc>` and `<text>` runs with no
 * model and no render, so it still works on a file whose *preview* was refused
 * — and on a refused chip it is the only thing that can say what the drawing
 * contains. Hiding it would have removed a working affordance to tidy up a
 * different one (`Law 1`).
 *
 * Best-effort throughout: a failed request, a missing header or a browser that
 * hides it leaves the alt exactly as it was.
 */
async function _announceRefusedPreview(img, att) {
  if (!att || !att.id) return;
  const name = att.name || '';
  const mime = att.mime || '';
  if (!/\.svg$/i.test(name) && mime.split(';')[0].trim().toLowerCase() !== 'image/svg+xml') return;
  try {
    const res = await fetch(`/api/upload/${att.id}?thumb=1`, {
      method: 'HEAD', credentials: 'same-origin',
    });
    if (!res.ok) return;
    const slug = res.headers.get('X-Preview-Refused');
    if (!slug) return;
    const why = res.headers.get('X-Preview-Refused-Text') || 'It did not pass the safety check.';
    // Filename first: it is what the person is looking for in a list of chips,
    // and the reason is what they need next. The file itself still downloads,
    // which is what the drawn placeholder also says.
    img.alt = `${name || 'Image'}: preview blocked. ${why} The file itself is unchanged.`;
    img.title = img.alt;
  } catch (_) { /* best effort — the drawn placeholder still says it */ }
}

// Quick full-size preview when the user taps a chat photo thumbnail. Just an
// overlay with the original image centered — no Gallery panel, no editor.
function _openImageLightbox(att) {
  if (!att?.id) return;
  const overlay = document.createElement('div');
  overlay.className = 'attach-lightbox';
  // Show the cached thumb immediately so the overlay doesn't sit blank
  // while a 25MB original streams in. The full image swaps in once loaded;
  // if the full load fails (404 / network), we keep the thumb + show an
  // error label rather than a blank overlay forever.
  const img = document.createElement('img');
  img.alt = att.name || '';
  img.src = `/api/upload/${att.id}?thumb=1`;
  overlay.appendChild(img);
  const full = new Image();
  full.addEventListener('load', () => { img.src = full.src; });
  full.addEventListener('error', () => {
    const err = document.createElement('div');
    err.className = 'attach-lightbox-err';
    err.textContent = 'Failed to load full-resolution image.';
    overlay.appendChild(err);
  });
  full.src = `/api/upload/${att.id}`;

  document.body.appendChild(overlay);
  // `B1294` (fx5-cards). On the Escape stack, as the card preview's
  // `.attach-lightbox` is (`attachHand.js`) — never a `document` listener of
  // its own. That listener ran after the `ui.js` arbiter, which found nothing
  // on the stack, closed the window behind the picture and stopped the key: a
  // window open behind a chat picture closed first and left the picture over
  // the place it had been. Now the arbiter's first question
  // (`dismissTopMenu`) is answered by this picture. A click anywhere closes
  // it, as before; `overlay._dismiss` lets a sweep close it properly
  // (`dismissOrRemove`).
  bindMenuDismiss(overlay, () => overlay.remove(), () => true);
  // `P3-24`. Read the live stack, not a literal. `ui.js` promotes every visible
  // `.modal` from a counter that only climbs, and `#styled-confirm-overlay` is a
  // `.modal` pinned at 99999 — so any hardcoded z ends up underneath. `B65`.
  overlay.style.zIndex = String(topPortalZ());
}

// Vision/OCR editor modal — opened from the corner "Aa" button on a chat photo
// thumbnail. Lets the user view and correct the text the vision model fed to
// the LLM (e.g. when OCR misreads a word). Persists to the server's vision
// cache (PUT /api/upload/{id}/vision), so any subsequent message that
// references the same file picks up the corrected text.
let _visionEditorEl = null;
let _visionEditorUnreg = null;
function _closeVisionEditor() {
  const unreg = _visionEditorUnreg;
  _visionEditorUnreg = null;
  if (unreg) unreg();
  if (_visionEditorEl) { _visionEditorEl.remove(); _visionEditorEl = null; }
}
function _openVisionEditor(att, userMsgEl) {
  if (!att?.id) return;
  _closeVisionEditor();
  const overlay = document.createElement('div');
  overlay.className = 'vision-editor-overlay';
  overlay.addEventListener('click', (e) => { if (e.target === overlay) _closeVisionEditor(); });
  const panel = document.createElement('div');
  panel.className = 'vision-editor-panel';
  const title = document.createElement('div');
  title.className = 'vision-editor-title';
  // Eye icon matches the one in Settings → Vision so users recognise where
  // this text originates.
  title.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="opacity:0.7;flex-shrink:0"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/></svg><span>Vision text</span>';
  panel.appendChild(title);
  const desc = document.createElement('div');
  desc.className = 'vision-editor-desc';
  desc.textContent = 'Edit text and save, new chats will have the new context. Regenerate or continue from there.';
  panel.appendChild(desc);
  const ta = document.createElement('textarea');
  ta.className = 'vision-editor-text';
  ta.rows = 10;
  ta.placeholder = 'Loading…';
  ta.disabled = true;
  panel.appendChild(ta);
  const actions = document.createElement('div');
  actions.className = 'vision-editor-actions';
  const closeBtn = document.createElement('button');
  closeBtn.type = 'button';
  closeBtn.className = 'vision-editor-btn';
  closeBtn.innerHTML = '<span class="vision-btn-label">Close</span>';
  closeBtn.addEventListener('click', _closeVisionEditor);
  const _saveVisionText = async () => {
    const res = await fetch(`/api/upload/${att.id}/vision`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify({ text: ta.value }),
    });
    if (!res.ok) throw new Error('save failed');
  };
  const saveBtn = document.createElement('button');
  saveBtn.type = 'button';
  saveBtn.className = 'vision-editor-btn vision-editor-btn-primary';
  saveBtn.innerHTML = '<span class="vision-btn-label">Save</span>';
  saveBtn.disabled = true;
  saveBtn.addEventListener('click', async () => {
    saveBtn.disabled = true;
    saveBtn.innerHTML = '<span class="vision-btn-label">Saving…</span>';
    try {
      await _saveVisionText();
      if (uiModule?.showToast) uiModule.showToast('Saved');
      _closeVisionEditor();
    } catch (e) {
      saveBtn.disabled = false;
      saveBtn.innerHTML = '<span class="vision-btn-label">Save</span>';
      if (uiModule?.showError) uiModule.showError('Failed to save OCR text');
    }
  });
  // Regenerate-message: save the edited text, close, then trigger a resend of
  // the user message so the new AI reply uses the edit immediately.
  const regenBtn = document.createElement('button');
  regenBtn.type = 'button';
  regenBtn.className = 'vision-editor-btn vision-editor-btn-primary';
  regenBtn.title = 'Save and regenerate the message';
  regenBtn.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 12a9 9 0 1 0 9-9 9.74 9.74 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/></svg><span class="vision-btn-label">Regenerate message</span>';
  regenBtn.disabled = true;
  regenBtn.addEventListener('click', async () => {
    regenBtn.disabled = true;
    saveBtn.disabled = true;
    try {
      await _saveVisionText();
      _closeVisionEditor();
      if (userMsgEl && window.chatModule?.resendUserMessage) {
        window.chatModule.resendUserMessage(userMsgEl, { replaceFromHere: true });
      } else if (uiModule?.showToast) {
        uiModule.showToast('Saved');
      }
    } catch (e) {
      regenBtn.disabled = false;
      saveBtn.disabled = false;
      if (uiModule?.showError) uiModule.showError('Failed to save OCR text');
    }
  });
  actions.appendChild(closeBtn);
  actions.appendChild(saveBtn);
  actions.appendChild(regenBtn);
  panel.appendChild(actions);
  overlay.appendChild(panel);
  document.body.appendChild(overlay);
  // `P3-24`. Read the live stack, not a literal. `ui.js` promotes every visible
  // `.modal` from a counter that only climbs, and `#styled-confirm-overlay` is a
  // `.modal` pinned at 99999 — so any hardcoded z ends up underneath. `B65`.
  overlay.style.zIndex = String(topPortalZ());
  _visionEditorEl = overlay;

  // `B1531`, the twin of `B1294`. Escape closes the editor through the Escape
  // stack, not a `document` listener of its own. That listener (bubble phase)
  // ran after the `ui.js` arbiter, which found nothing on the stack, closed
  // the window behind the editor and stopped the key — so with a window open
  // behind it, the first Escape closed the window and left the editor over
  // the place it had been. The arbiter's first question (`dismissTopMenu`) is
  // asked before its text-field rule, so Escape typed in the textarea closes
  // the editor as it did. `registerMenuDismiss` rather than `bindMenuDismiss`:
  // this is a dialog with a text box, not a menu — an outside click is the
  // backdrop's (above), and Tab must not close it the way it closes a
  // keyboard-opened menu. `overlay._dismiss` lets a sweep close it properly.
  _visionEditorUnreg = registerMenuDismiss(_closeVisionEditor);
  overlay._dismiss = _closeVisionEditor;

  fetch(`/api/upload/${att.id}/vision`, { credentials: 'same-origin' })
    .then(r => r.ok ? r.json() : Promise.reject(r))
    .then(data => {
      ta.value = data.text || '';
      ta.placeholder = '';
      ta.disabled = false;
      saveBtn.disabled = false;
      regenBtn.disabled = !userMsgEl;
      ta.focus();
    })
    .catch(() => {
      ta.value = '';
      ta.placeholder = 'Could not load OCR text — type your correction and save.';
      ta.disabled = false;
      saveBtn.disabled = false;
      regenBtn.disabled = !userMsgEl;
    });
}

// Tool call syntax patterns to strip from displayed text
const TOOL_CALL_RE = /\[TOOL_CALL\][\s\S]*?\[\/TOOL_CALL\]/gi;
// Strip fenced tool-call blocks that look like structured invocations, not
// regular code examples. The tool tags are NOT hard-coded here — they are the
// backend's authoritative TOOL_TAGS set, fetched once from GET /api/tools and
// built into EXEC_FENCE_RE at load. TOOL_TAGS (src/agent_tools/__init__.py) is
// thus the single source: the live-strip list can never drift from the backend
// or miss a future tool (#3993). bash/python are carved out on purpose — they
// are languages a user may legitimately have asked the model to show, not tool
// invocations.
//
// Until the fetch resolves, EXEC_FENCE_RE stays null and exec fences aren't
// stripped — normally a sub-second window before the first stream. If the fetch
// fails it stays null for the rest of the session (logged below), so live exec
// fences won't be stripped until reload. Either way the backend already strips
// persisted history (src/tool_parsing.py builds the same regex from TOOL_TAGS),
// so a reload always renders clean.
let EXEC_FENCE_RE = null;
const EXEC_FENCE_NON_TOOL = new Set(['bash', 'python']);

function escapeRegex(source) {
  return String(source).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function stripExecutedFence(match, tag, inline, body) {
  const inlineArgs = (inline || '').trim();
  if (!inlineArgs) return '';
  const bodyText = (body || '').trim();
  const content = bodyText ? `${inlineArgs}\n${bodyText}` : inlineArgs;
  try {
    JSON.parse(content);
  } catch {
    return match;
  }
  return '';
}

async function loadExecFenceRegex() {
  try {
    // Shared with admin.js: several modules want /api/tools at startup and
    // appConfig.js gives them one fetch and one snapshot between them.
    //
    // CORRECTED 2026-08-29 (P3-11). This comment used to say the sharper
    // reason was that chatRenderer.js is imported under three different ?v=
    // query strings — three module instances, three identical /api/tools
    // requests. That was true and is no longer: all nine importers now use
    // one specifier and .pantheon/check-specifiers.py holds them there at
    // --max 0 in CI. The cache is still worth having for the first reason.
    const data = await getTools();
    const tags = (data.tools || [])
      .map((t) => t.id)
      .filter((id) => id && !EXEC_FENCE_NON_TOOL.has(id));
    if (tags.length) {
      EXEC_FENCE_RE = new RegExp(
        '```(' + tags.map(escapeRegex).join('|') + ')(?![\\w-])' +
        '[ \\t]*([\\[{][^\\n]*?)?[ \\t]*(?=\\r?\\n|```)' +
        '\\r?\\n?([\\s\\S]*?)```',
        'gi'
      );
    }
  } catch (err) {
    // Surface the failure rather than swallowing it: EXEC_FENCE_RE stays null,
    // so this session won't strip live exec fences until reload (persisted path
    // stays clean regardless).
    console.warn('chatRenderer: /api/tools fetch failed; live exec-fence stripping disabled until reload', err);
  }
}
loadExecFenceRegex();
// XML-style tool calls: <minimax:tool_call>, <tool_call>, <function_call>, bare <invoke>
const XML_TOOL_CALL_RE = /<(?:[\w]+:)?(?:tool_call|function_call)>[\s\S]*?<\/(?:[\w]+:)?(?:tool_call|function_call)>/gi;
const XML_INVOKE_RE = /<invoke\s+name=['"][^'"]*['"]>[\s\S]*?<\/invoke>/gi;
// DeepSeek "DSML" tool-call markup (fullwidth-pipe ｜ or ascii | delimited) that
// leaks into content when the model emits a text tool call instead of a native
// one. Strip the whole block; the second pattern catches stray/partial tags
// (e.g. mid-stream before the closing tag arrives).
const DSML_TOOL_RE = /<\s*[｜|]+\s*DSML\s*[｜|]+\s*tool_calls\s*>[\s\S]*?(?:<\s*\/\s*[｜|]+\s*DSML\s*[｜|]+\s*tool_calls\s*>|$)/gi;
const DSML_STRAY_RE = /<\s*\/?\s*[｜|]+\s*DSML\s*[｜|]+[^>]*>/gi;
const DSML_INVOKE_RE = /<\s*[｜|]+\s*DSML\s*[｜|]+\s*invoke\b[^>]*>[\s\S]*?(?:<\s*\/\s*[｜|]+\s*DSML\s*[｜|]+\s*invoke\s*>|$)/gi;
const RAW_OPENAI_TOOL_JSON_RE = /(?:\[\s*)?\{\s*"function"\s*:\s*\{[\s\S]*?\}\s*,\s*"id"\s*:\s*"[^"]*"\s*,\s*"type"\s*:\s*"function"\s*\}\s*\]?/gi;
const QWEN_ROLE_MARKER_RE = /<\/?\|(?:assistant|assistan|user|system|tool)\|>?|<\/\|end\|>?/gi;
// Keep in sync with _QWEN_BARE_MARKER_RE in src/tool_parsing.py. At least one
// pipe is required around `end`: with both optional (`\|?end\|?`) this also ate
// a bare `end` on its own line, breaking Ruby/Lua/shell snippets (#5547).
const QWEN_BARE_MARKER_RE = /(?:^|[\t\r\n ])(?:\/?\|end\||\|end|end\|)(?=[\t\r\n ]|$)|(?:^|[\r\n])[ \t]*assistan(?:t)?[ \t]*(?=[\r\n]|$)/gi;
// Self-narration about tool results (model echoing stdout/exit_code)
const TOOL_NARRATION_RE = /(?:The (?:result|output) shows?:?\s*)?-?\s*(?:stdout|stderr|exit_code):\s*.+/gi;


// Model pricing table — per million tokens
// Model info: pricing (per 1M tokens) + context window length
const MODEL_INFO = {
  // --- Anthropic --- (`B2941`: 1M from 4.6 on, Anthropic's price page, Dec 2026)
  'claude-fable-5-2':     { input: 8.00,  output: 40.00, ctx: 1000000 },
  'claude-fable-5':       { input: 10.00, output: 50.00, ctx: 1000000 },
  'claude-opus-5-6':      { input: 4.00,  output: 20.00, ctx: 1000000 },
  'claude-opus-5-5':      { input: 4.00,  output: 20.00, ctx: 1000000 },
  'claude-opus-5':        { input: 5.00,  output: 25.00, ctx: 1000000 },
  'claude-sonnet-5':      { input: 2.00,  output: 10.00, ctx: 1000000 },
  'claude-haiku-5-5':     { input: 0.10,  output: 0.50,  ctx: 1000000 },
  'claude-sonnet-4-5':    { input: 3.00,  output: 15.00, ctx: 200000 },
  'claude-sonnet-4-6':    { input: 3.00,  output: 15.00, ctx: 1000000 },
  'claude-sonnet-4':      { input: 3.00,  output: 15.00, ctx: 200000 },
  'claude-opus-4':        { input: 15.00, output: 75.00, ctx: 200000 },
  'claude-opus-4-5':      { input: 5.00,  output: 25.00, ctx: 200000 },
  'claude-opus-4-6':      { input: 5.00,  output: 25.00, ctx: 1000000 },
  'claude-opus-4-7':      { input: 5.00,  output: 25.00, ctx: 1000000 },
  'claude-opus-4-8':      { input: 5.00,  output: 25.00, ctx: 1000000 },
  'claude-haiku-4-5':     { input: 1.00,  output: 5.00,  ctx: 200000 },
  'claude-haiku-4':       { input: 0.80,  output: 4.00,  ctx: 200000 },
  'claude-haiku-3-5':     { input: 0.80,  output: 4.00,  ctx: 200000 },
  'claude-3-5-sonnet':    { input: 3.00,  output: 15.00, ctx: 200000 },
  'claude-3-5-haiku':     { input: 0.80,  output: 4.00,  ctx: 200000 },
  'claude-3-opus':        { input: 15.00, output: 75.00, ctx: 200000 },
  'claude-3-sonnet':      { input: 3.00,  output: 15.00, ctx: 200000 },
  'claude-3-haiku':       { input: 0.25,  output: 1.25,  ctx: 200000 },
  // --- OpenAI ---
  'gpt-5':                { input: 2.00,  output: 8.00,  ctx: 400000 },
  'gpt-4.1':              { input: 2.00,  output: 8.00,  ctx: 1047576 },
  'gpt-4.1-mini':         { input: 0.40,  output: 1.60,  ctx: 1047576 },
  'gpt-4.1-nano':         { input: 0.10,  output: 0.40,  ctx: 1047576 },
  'gpt-4o':               { input: 2.50,  output: 10.00, ctx: 128000 },
  'gpt-4o-mini':          { input: 0.15,  output: 0.60,  ctx: 128000 },
  'gpt-4-turbo':          { input: 10.00, output: 30.00, ctx: 128000 },
  'o1':                   { input: 15.00, output: 60.00, ctx: 200000 },
  'o1-mini':              { input: 3.00,  output: 12.00, ctx: 128000 },
  'o1-pro':               { input: 150.0, output: 600.0, ctx: 200000 },
  'o3':                   { input: 2.00,  output: 8.00,  ctx: 200000 },
  'o3-mini':              { input: 1.10,  output: 4.40,  ctx: 200000 },
  'o4-mini':              { input: 1.10,  output: 4.40,  ctx: 200000 },
  // --- DeepSeek ---
  'deepseek-chat':        { input: 0.27,  output: 1.10,  ctx: 64000 },
  'deepseek-coder':       { input: 0.27,  output: 1.10,  ctx: 64000 },
  'deepseek-reasoner':    { input: 0.55,  output: 2.19,  ctx: 64000 },
  'deepseek-r1':          { input: 0.55,  output: 2.19,  ctx: 64000 },
  'deepseek-v3':          { input: 0.27,  output: 1.10,  ctx: 64000 },
  'deepseek-v2':          { input: 0.14,  output: 0.28,  ctx: 64000 },
  // --- Google ---
  'gemini-2.5-pro':       { input: 1.25,  output: 10.00, ctx: 1048576 },
  'gemini-2.5-flash':     { input: 0.15,  output: 0.60,  ctx: 1048576 },
  'gemini-2.0-flash':     { input: 0.10,  output: 0.40,  ctx: 1048576 },
  'gemini-1.5-pro':       { input: 1.25,  output: 5.00,  ctx: 1048576 },
  'gemini-1.5-flash':     { input: 0.075, output: 0.30,  ctx: 1048576 },
  'gemma-3':              { input: 0.10,  output: 0.10,  ctx: 128000 },
  // --- Mistral ---
  'mistral-large':        { input: 2.00,  output: 6.00,  ctx: 128000 },
  'mistral-medium':       { input: 2.00,  output: 6.00,  ctx: 32000 },
  'mistral-small':        { input: 0.20,  output: 0.60,  ctx: 32000 },
  'mistral-nemo':         { input: 0.15,  output: 0.15,  ctx: 128000 },
  'mixtral':              { input: 0.24,  output: 0.24,  ctx: 32000 },
  'codestral':            { input: 0.30,  output: 0.90,  ctx: 32000 },
  'pixtral':              { input: 2.00,  output: 6.00,  ctx: 128000 },
  // --- xAI ---
  'grok-4':               { input: 3.00,  output: 15.00, ctx: 131072 },
  'grok-3':               { input: 3.00,  output: 15.00, ctx: 131072 },
  'grok-2':               { input: 2.00,  output: 10.00, ctx: 131072 },
  // --- Meta ---
  'llama-4':              { input: 0.20,  output: 0.20,  ctx: 1048576 },
  'llama-3.3':            { input: 0.20,  output: 0.20,  ctx: 131072 },
  'llama-3.2':            { input: 0.20,  output: 0.20,  ctx: 131072 },
  'llama-3.1':            { input: 0.20,  output: 0.20,  ctx: 131072 },
  'llama-3':              { input: 0.20,  output: 0.20,  ctx: 131072 },
  // --- Qwen ---
  'qwen3':                { input: 0.30,  output: 1.20,  ctx: 131072 },
  'qwen2.5':              { input: 0.30,  output: 1.20,  ctx: 131072 },
  'qwq':                  { input: 0.30,  output: 1.20,  ctx: 32768 },
  // --- Cohere ---
  'command-a':            { input: 2.50,  output: 10.00, ctx: 256000 },
  'command-r-plus':       { input: 2.50,  output: 10.00, ctx: 128000 },
  'command-r':            { input: 0.15,  output: 0.60,  ctx: 128000 },
  // --- Perplexity ---
  'sonar-pro':            { input: 3.00,  output: 15.00, ctx: 200000 },
  'sonar':                { input: 1.00,  output: 1.00,  ctx: 128000 },
  // --- MiniMax ---
  'minimax':              { input: 0.70,  output: 0.70,  ctx: 1000000 },
  // --- Kimi / Moonshot ---
  'moonshot':             { input: 1.00,  output: 1.00,  ctx: 128000 },
  'kimi':                 { input: 1.00,  output: 1.00,  ctx: 128000 },
  // --- Microsoft ---
  'phi-4':                { input: 0.07,  output: 0.14,  ctx: 16000 },
  'phi-3':                { input: 0.07,  output: 0.14,  ctx: 128000 },
  // --- Nvidia ---
  'nemotron':             { input: 0.30,  output: 1.20,  ctx: 131072 },
  // --- Nous ---
  'hermes':               { input: 0.20,  output: 0.20,  ctx: 131072 },
};

// Compat alias
const MODEL_PRICING = MODEL_INFO;

// Image generation cost lookup (per-image, by model × quality × size)
const IMAGE_PRICING = {
  'gpt-image-1.5': { 'low': { '1024x1024': 0.009, '1024x1536': 0.013, '1536x1024': 0.013 }, 'medium': { '1024x1024': 0.034, '1024x1536': 0.05, '1536x1024': 0.05 }, 'high': { '1024x1024': 0.133, '1024x1536': 0.2, '1536x1024': 0.2 } },
  'gpt-image-1':   { 'low': { '1024x1024': 0.011, '1024x1536': 0.016, '1536x1024': 0.016 }, 'medium': { '1024x1024': 0.042, '1024x1536': 0.063, '1536x1024': 0.063 }, 'high': { '1024x1024': 0.167, '1024x1536': 0.25, '1536x1024': 0.25 } },
  'gpt-image-1-mini': { 'low': { '1024x1024': 0.005, '1024x1536': 0.006, '1536x1024': 0.006 }, 'medium': { '1024x1024': 0.011, '1024x1536': 0.015, '1536x1024': 0.015 }, 'high': { '1024x1024': 0.036, '1024x1536': 0.052, '1536x1024': 0.052 } },
};

export function shortModel(name) {
  if (!name) return '...';
  if (typeof name !== 'string') name = String(name);
  let short = name.split('/').pop();
  // Strip .gguf extension
  short = short.replace(/\.gguf$/i, '');
  // Strip quantization suffixes (Q4_K_M, Q8_0, etc.) and shard numbers
  short = short.replace(/-0000\d-of-\d+$/, '');
  short = short.replace(/[-_](Q\d[_A-Z\d]*|F16|F32|BF16|fp16|fp32)$/i, '');
  // Truncate if still too long (keep first meaningful part)
  if (short.length > 25) {
    // Try to find a natural break point (dash after model size like -35B or -7B)
    const sizeMatch = short.match(/^(.+?-\d+[BbMm])/);
    if (sizeMatch) short = sizeMatch[1];
    else short = short.substring(0, 22) + '…';
  }
  return short;
}

function modelValue(name) {
  if (name == null) return '';
  return String(name).trim();
}

export function sameModelName(left, right) {
  const a = modelValue(left);
  const b = modelValue(right);
  if (!a || !b) return false;
  return a.toLowerCase() === b.toLowerCase()
    || shortModel(a).toLowerCase() === shortModel(b).toLowerCase();
}

function shortEndpointLabel(label) {
  const value = modelValue(label);
  if (!value) return '';
  return value.length > 18 ? value.slice(0, 17) + '…' : value;
}

export function modelRouteLabel(
  requestedModel,
  actualModel,
  requestedEndpointLabel = '',
  actualEndpointLabel = '',
  requestedEndpointId = '',
  actualEndpointId = '',
) {
  const requested = modelValue(requestedModel);
  const actual = modelValue(actualModel) || requested;
  const requestedRoute = modelValue(requestedEndpointId || requestedEndpointLabel);
  const actualRoute = modelValue(actualEndpointId || actualEndpointLabel);
  const routeChanged = Boolean(
    actualRoute
    && requestedRoute
    && actualRoute !== requestedRoute
  );
  if (!requested || sameModelName(requested, actual)) {
    const model = shortModel(actual || requested);
    if (!routeChanged) return model;
    const from = shortEndpointLabel(requestedEndpointLabel || 'Selected route');
    const to = shortEndpointLabel(actualEndpointLabel || actualEndpointId);
    return model + ' (' + from + ' -> ' + to + ')';
  }
  return shortModel(requested) + ' -> ' + shortModel(actual);
}

/** The badge's words: "Local" or "Cloud · OpenRouter". */
export function localityText(locality, where = '') {
  if (locality === 'local') return 'Local';
  if (locality === 'cloud') return where ? `Cloud · ${where}` : 'Cloud';
  return '';
}

/**
 * `B2420`. Put (or refresh) the badge beside a labeled chat's reply's model
 * name: where it was answered, local or cloud, as the server said. The server
 * saves `locality` only on a labeled chat's replies, and the live stream
 * paints it only in one (`sessions.paintReplyBadge`).
 */
export function paintReplyLocality(roleEl, locality, where = '') {
  if (!roleEl) return null;
  const text = localityText(locality, where);
  let badge = roleEl.querySelector(':scope > .reply-locality');
  if (!text) { if (badge) badge.remove(); return null; }
  if (!badge) {
    badge = document.createElement('span');
    badge.className = 'reply-locality';
    roleEl.appendChild(badge);
  }
  badge.classList.toggle('is-cloud', locality === 'cloud');
  badge.textContent = text;
  badge.title = locality === 'cloud'
    ? 'Answered by a cloud model: this message left this server.'
    : 'Answered by a model on this server.';
  return badge;
}

export function replyModelPair(modelName, metadata) {
  const meta = metadata || {};
  const actualFromMeta = modelValue(meta.model || meta.actual_model);
  const requestedFromMeta = modelValue(meta.requested_model || meta.selected_model);
  if (actualFromMeta || requestedFromMeta) {
    const actual = actualFromMeta || requestedFromMeta || modelValue(modelName);
    const requested = requestedFromMeta || actual;
    return {
      requestedModel: requested,
      actualModel: actual,
      requestedEndpointId: meta.requested_endpoint_id || null,
      requestedEndpointLabel: meta.requested_endpoint_label || 'Selected route',
      actualEndpointId: meta.endpoint_id || null,
      actualEndpointLabel: meta.endpoint_label || meta.requested_endpoint_label || 'Selected route',
    };
  }
  const fallback = modelValue(modelName);
  return {
    requestedModel: fallback,
    actualModel: fallback,
    requestedEndpointId: null,
    requestedEndpointLabel: 'Selected route',
    actualEndpointId: null,
    actualEndpointLabel: 'Selected route',
  };
}

/**
 * Generate a consistent colour for a model name.
 * The hue is derived from a string hash; the colour is a `light-dark()` pair,
 * so it follows the palette's `color-scheme` (`theme.js:applyColors`) when the
 * palette changes, without a redraw.
 */
export function modelColor(name) {
  if (!name) return null;
  const key = name.toLowerCase();
  let hash = 0;
  for (let i = 0; i < key.length; i++) {
    hash = ((hash << 5) - hash + key.charCodeAt(i)) | 0;
  }
  const hue = ((hash % 360) + 360) % 360;
  return modelColorForHue(hue);
}

// `B1072`. The name above a reply was `hsl(hue, 55%, 65%)` on every palette —
// a lightness chosen for dark backgrounds. On the four light palettes it was
// 1.41–1.73:1 against the bubble (measured on the seeded demo: `scripted-demo`
// `rgb(117, 212, 215)` on `rgb(250, 246, 240)`, 1.60:1; the worst hue, a yellow,
// 1.41:1 on `light`). The light arm keeps the hue and saturation and takes the
// lightness at which the colour's relative luminance is `MODEL_NAME_LIGHT_Y`:
// at most 0.12, so ≥ 5.7:1 on `light`'s bubble (luminance 0.92), ≥ 6.1:1 on
// `paper`'s white, and ≥ 4.5:1 on any bubble of luminance ≥ 0.72. Searched per
// hue because HSL lightness is not luminance: at one lightness a yellow is
// three times as bright as a blue. The dark arm is the colour every dark
// palette had before.
export const MODEL_NAME_LIGHT_Y = 0.12;

// `B1084`. The dark arm was `hsl(hue, 55%, 65%)` for every hue, and at that
// lightness a blue-violet is far darker than a cyan: over 410 names on the
// seeded demo the worst, `model-320` (`rgb(125, 117, 215)`), read 3.40:1 on
// `claude`'s bubble, 4.09 on `retrowave`, 4.18 on `forest`, 4.45 on
// `midnight`. The same shape as the light arm, the other way up: a hue whose
// 65% colour has relative luminance under `MODEL_NAME_DARK_Y` is lifted to the
// lightness where it reaches it — at least 0.32, so ≥ 4.5:1 on any bubble of
// luminance ≤ 0.032 (`claude`'s, the brightest dark bubble, is 0.029) — and
// every other hue keeps the 65% it had, to the character.
export const MODEL_NAME_DARK_Y = 0.32;

/** WCAG relative luminance of `hsl(h, s, l)` (s and l in 0–1). The formula
 *  `calendar/utils.js:_relativeLuminance` and `theme.js:_isLightBackground` use. */
function _hslLuminance(h, s, l) {
  const k = (n) => (n + h / 30) % 12;
  const a = s * Math.min(l, 1 - l);
  const channel = (n) => l - a * Math.max(-1, Math.min(k(n) - 3, 9 - k(n), 1));
  const lin = (c) => (c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4));
  return 0.2126 * lin(channel(0)) + 0.7152 * lin(channel(8)) + 0.0722 * lin(channel(4));
}

export function modelColorForHue(hue) {
  // Luminance rises with HSL lightness at a fixed hue and saturation, so the
  // largest lightness at or under the target is found by halving.
  let lo = 0, hi = 0.65;
  for (let i = 0; i < 20; i++) {
    const mid = (lo + hi) / 2;
    if (_hslLuminance(hue, 0.55, mid) <= MODEL_NAME_LIGHT_Y) lo = mid; else hi = mid;
  }
  const light = `hsl(${hue}, 55%, ${(Math.floor(lo * 1000) / 10).toFixed(1)}%)`;
  // `B1084`: the smallest lightness at or over the floor, rounded UP to the
  // tenth so the colour a browser draws is still over it.
  let dark = `hsl(${hue}, 55%, 65%)`;
  if (_hslLuminance(hue, 0.55, 0.65) < MODEL_NAME_DARK_Y) {
    let dlo = 0.65, dhi = 1;
    for (let i = 0; i < 20; i++) {
      const mid = (dlo + dhi) / 2;
      if (_hslLuminance(hue, 0.55, mid) >= MODEL_NAME_DARK_Y) dhi = mid; else dlo = mid;
    }
    dark = `hsl(${hue}, 55%, ${(Math.ceil(dhi * 1000) / 10).toFixed(1)}%)`;
  }
  return `light-dark(${light}, ${dark})`;
}

/** Look up model info (pricing + context) by substring match */
export function getModelInfo(modelName) {
  if (!modelName) return null;
  const key = matchModelKey(modelName, Object.keys(MODEL_INFO));
  return key ? { key, ...MODEL_INFO[key] } : null;
}

function _fmtCtx(n) {
  if (n >= 1000000) return (n / 1000000).toFixed(1).replace(/\.0$/, '') + 'M';
  return Math.round(n / 1000) + 'K';
}

/**
 * Apply model color to a role element (sets color + dot color).
 */
export function applyModelColor(roleEl, modelName) {
  if (!modelName) return;
  const color = modelColor(modelName);
  if (color) {
    roleEl.style.color = color;
    roleEl.style.setProperty('--model-dot', color);
  }
  // Replace generic dot with provider logo if available
  const logo = providerLogo(modelName);
  const existingLogo = roleEl.querySelector('.role-provider-logo');
  if (!logo) {
    if (existingLogo) existingLogo.remove();
    roleEl.classList.remove('has-logo');
  } else if (!existingLogo) {
    const span = document.createElement('span');
    span.className = 'role-provider-logo';
    span.innerHTML = logo;
    roleEl.classList.add('has-logo');
    roleEl.prepend(span);
  }
  // Click to show model info popup
  if (!roleEl._hasInfoClick) {
    roleEl._hasInfoClick = true;
    roleEl.style.cursor = 'pointer';
    roleEl.addEventListener('click', (e) => {
      e.stopPropagation();
      document.querySelectorAll('.ctx-popup').forEach(p => { if (typeof p._dismiss === 'function') p._dismiss(); else p.remove(); });
      const info = getModelInfo(modelName);
      const short = shortModel(modelName);
      const logoHtml = providerLogo(modelName);
      const popup = document.createElement('div');
      popup.className = 'ctx-popup';
      let html = '<div style="font-weight:600;margin-bottom:6px;color:var(--fg);display:flex;align-items:center;gap:6px;">';
      if (logoHtml) html += '<span class="role-provider-logo" style="opacity:0.7">' + logoHtml + '</span>';
      html += uiModule.esc(short) + '</div>';
      html += '<div><span class="ctx-label">Model</span> ' + uiModule.esc(modelName.split('/').pop()) + '</div>';
      // Provider = the serving endpoint, distinct from the model vendor/logo
      // (e.g. the same model via OpenRouter vs Copilot vs Anthropic direct).
      const _epUrl = (window.sessionModule && window.sessionModule.getCurrentEndpointUrl)
        ? window.sessionModule.getCurrentEndpointUrl() : null;
      const _provLabel = providerLabel(_epUrl);
      if (_provLabel) html += '<div><span class="ctx-label">Provider</span> ' + uiModule.esc(_provLabel) + '</div>';
      // Show static context initially, then fetch real from server
      const _realCtx = window._realContextLengths && window._realContextLengths[modelName];
      if (_realCtx) {
        html += '<div><span class="ctx-label">Context</span> ' + _fmtCtx(_realCtx) + ' tokens';
        if (info && info.ctx && info.ctx !== _realCtx) html += ' <span style="opacity:0.35">(spec: ' + _fmtCtx(info.ctx) + ')</span>';
        html += '</div>';
      } else if (info && info.ctx) {
        html += '<div><span class="ctx-label">Context</span> <span id="_ctx-val">' + _fmtCtx(info.ctx) + ' tokens</span></div>';
      }
      // Fetch real context from server async
      if (!_realCtx && window.sessionModule) {
        const _sid = window.sessionModule.getCurrentSessionId();
        if (_sid) {
          fetch('/api/session/' + _sid + '/context_info').then(r => r.ok ? r.json() : null).then(d => {
            if (d && d.context_length) {
              if (!window._realContextLengths) window._realContextLengths = {};
              window._realContextLengths[modelName] = d.context_length;
              const el = document.getElementById('_ctx-val');
              if (el) {
                el.innerHTML = _fmtCtx(d.context_length) + ' tokens';
                if (info && info.ctx && info.ctx !== d.context_length) {
                  el.innerHTML += ' <span style="opacity:0.35">(spec: ' + _fmtCtx(info.ctx) + ')</span>';
                }
              }
            }
          }).catch(() => {});
        }
      }
      // Show configured max tokens if set
      if (window.presetsModule) {
        const _pid = window.presetsModule.getSelectedPreset();
        const _preset = _pid ? window.presetsModule.getPreset(_pid) : null;
        const _mt = _preset?.max_tokens;
        if (_mt && _mt > 0 && _mt <= 8192) {
          html += '<div><span class="ctx-label">Max tokens</span> ' + _mt.toLocaleString() + ' <span style="opacity:0.4">(configured)</span></div>';
        }
      }
      if (isCostTrackedEndpoint(_epUrl)) {
        if (info && info.input != null) html += '<div><span class="ctx-label">Input</span> $' + info.input.toFixed(2) + ' / 1M</div>';
        if (info && info.output != null) html += '<div><span class="ctx-label">Output</span> $' + info.output.toFixed(2) + ' / 1M</div>';
        if (!info) html += '<div style="opacity:0.4;font-size:0.85em;margin-top:4px;">No pricing data available</div>';
      }
      popup.innerHTML = html;
      document.body.appendChild(popup);
      // Below the model's name, above any open tool window (its own z-index
      // sat under them), flipped above when the window's foot is near.
      anchorFloat(roleEl, popup, { side: 'bottom', align: 'start', gap: 4, keepWidth: false });
      bindMenuDismiss(popup, () => popup.remove());
    });
  }
}

export function getModelCost(modelName, inputTokens, outputTokens) {
  if (!modelName) return null;
  const key = matchModelKey(modelName, Object.keys(MODEL_PRICING));
  if (!key) return null;
  const price = MODEL_PRICING[key];
  return (inputTokens * price.input + outputTokens * price.output) / 1_000_000;
}

/**
 * Is this endpoint a local / self-hosted model server (vLLM, Ollama, …)?
 * Local models are free, so we must NOT bill them at cloud rates — the
 * pricing table matches on a name substring, so a local `qwen2.5-coder`
 * would otherwise be charged like cloud `qwen2.5`. When the serving host is
 * loopback, a private LAN range, Tailscale CGNAT (100.64–100.127.x), a
 * `.local` name, or the app's own host, the model is local → free.
 * Unknown / missing endpoint also counts as local (bias to not over-bill).
 */
export function isLocalEndpoint(url) {
  if (!url) return true;
  let host;
  try { host = new URL(url).hostname; } catch (_e) { return true; }
  if (!host) return true;
  if (host === 'localhost' || host === '0.0.0.0' || host === 'host.docker.internal' || host.endsWith('.local')) return true;
  if (typeof window !== 'undefined' && window.location && host === window.location.hostname) return true;
  // A single-label hostname (no dot) is an internal/Docker service name
  // (e.g. "nim-nano", "llamaswap", "nemotron-super-49b") or a LAN shortname —
  // never a public API, which always needs an FQDN. Treat as local → free.
  // (Without this, container-name endpoints get billed at cloud rates because
  // the pricing table matches on a name substring, e.g. "nemotron".)
  if (!host.includes('.')) return true;
  if (/^127\./.test(host)) return true;
  if (/^10\./.test(host)) return true;
  if (/^192\.168\./.test(host)) return true;
  if (/^172\.(1[6-9]|2\d|3[01])\./.test(host)) return true;
  const cg = host.match(/^100\.(\d+)\./);            // Tailscale CGNAT
  if (cg && +cg[1] >= 64 && +cg[1] <= 127) return true;
  return false;
}

export function isSubscriptionEndpoint(url) {
  if (!url) return false;
  try {
    const parsed = new URL(url);
    const path = parsed.pathname.replace(/\/+$/, '');
    return parsed.hostname === 'chatgpt.com'
      && (path === '/backend-api/codex' || path.startsWith('/backend-api/codex/'));
  } catch (_e) {
    return false;
  }
}

function _currentEndpointUrl() {
  return (window.sessionModule && window.sessionModule.getCurrentEndpointUrl)
    ? window.sessionModule.getCurrentEndpointUrl() : null;
}

export function isCostTrackedEndpoint(url) {
  return !isLocalEndpoint(url) && !isSubscriptionEndpoint(url);
}

/** Cost for the current turn, returning null for non-billable endpoints. */
function _billableCost(model, inputTokens, outputTokens, endpointCostTracked, selectedEndpointUrl) {
  // Foreground fallback can answer on a different endpoint than the session's
  // selected route. Prefer the backend's non-secret actual-route
  // classification; retain the selected-endpoint check for older history.
  if (endpointCostTracked === false) return null;
  const selectedUrl = selectedEndpointUrl === undefined
    ? _currentEndpointUrl()
    : selectedEndpointUrl;
  if (endpointCostTracked !== true && !isCostTrackedEndpoint(selectedUrl)) {
    return null;
  }
  return getModelCost(model, inputTokens, outputTokens);
}

/** Sum cost using the route/model that produced each Agent round. */
function _metricsBillableCost(metrics, model, inputTokens, outputTokens, selectedEndpointUrl) {
  const buckets = Array.isArray(metrics.usage_buckets) ? metrics.usage_buckets : [];
  if (!buckets.length) {
    return _billableCost(
      model,
      inputTokens,
      outputTokens,
      metrics.endpoint_cost_tracked,
      selectedEndpointUrl,
    );
  }
  let total = 0;
  let hasPricedUsage = false;
  for (const bucket of buckets) {
    if (!bucket || typeof bucket !== 'object') continue;
    const bucketCost = _billableCost(
      bucket.model || model,
      Number(bucket.input_tokens) || 0,
      Number(bucket.output_tokens) || 0,
      bucket.endpoint_cost_tracked,
      selectedEndpointUrl,
    );
    if (bucketCost === null) continue;
    total += bucketCost;
    hasPricedUsage = true;
  }
  return hasPricedUsage ? total : null;
}

export function getImageCost(model, quality, size) {
  if (!model) return null;
  const m = model.toLowerCase();
  for (const [key, quals] of Object.entries(IMAGE_PRICING)) {
    if (m.includes(key)) {
      const q = quals[(quality || 'medium').toLowerCase()] || quals['medium'];
      return q ? (q[size] || q['1024x1024'] || null) : null;
    }
  }
  return null;
}

/* ── Session cost helpers ─────────────────────────────────────────── */
const _COST_KEY = 'pan-session-cost';
const _COST_RUNS_KEY = 'pan-session-cost-runs';
const _MAX_COST_RUNS_PER_SESSION = 256;
const _COST_LEDGER_LOCK = 'pantheon-session-cost-ledger';

/** Return the accumulated cost for the current (or given) session. */
export function getSessionCost(sessionId) {
  const sid = sessionId || (window.sessionModule && window.sessionModule.getCurrentSessionId());
  if (!sid) return 0;
  try {
    const costs = JSON.parse(localStorage.getItem(_COST_KEY) || '{}');
    const runCosts = JSON.parse(localStorage.getItem(_COST_RUNS_KEY) || '{}');
    const recordedRuns = runCosts[sid] && typeof runCosts[sid] === 'object'
      ? Object.values(runCosts[sid])
      : [];
    return (costs[sid] || 0) + recordedRuns.reduce(
      (total, value) => total + (Number(value) || 0),
      0,
    );
  } catch (_e) { return 0; }
}

/** Reset session cost for the given session (defaults to current). */
export function resetSessionCost(sessionId) {
  const sid = sessionId || (window.sessionModule && window.sessionModule.getCurrentSessionId());
  if (!sid) return;
  try {
    const costs = JSON.parse(localStorage.getItem(_COST_KEY) || '{}');
    delete costs[sid];
    localStorage.setItem(_COST_KEY, JSON.stringify(costs));
    const runCosts = JSON.parse(localStorage.getItem(_COST_RUNS_KEY) || '{}');
    delete runCosts[sid];
    localStorage.setItem(_COST_RUNS_KEY, JSON.stringify(runCosts));
  } catch (_e) { /* ignore */ }
  updateSessionCostUI();
}

/** Update the persistent session-cost badge in the input bar. */
export function updateSessionCostUI() {
  const el = document.getElementById('session-cost-display');
  if (!el) return;
  // The ledger records billable work already performed in this session. A
  // selected local endpoint does not erase cost from a paid fallback route.
  const cost = getSessionCost();
  if (cost > 0) {
    el.textContent = '$' + (cost < 0.01 ? cost.toFixed(4) : cost < 1 ? cost.toFixed(3) : cost.toFixed(2));
    el.style.display = '';
  } else {
    el.style.display = 'none';
  }
}

/** Record one metrics payload in a session ledger at most once. */
export function recordSessionMetricsCost(metrics, sessionId, selectedEndpointUrl) {
  if (!metrics || typeof metrics !== 'object') return null;
  const cost = _metricsBillableCost(
    metrics,
    metrics.model || 'Unknown',
    metrics.input_tokens || 0,
    metrics.output_tokens || 0,
    selectedEndpointUrl,
  );
  if (metrics._fromHistory) return cost;
  const sid = sessionId || (
    window.sessionModule && window.sessionModule.getCurrentSessionId()
  );
  if (!sid || cost === null) return cost;
  const runId = typeof metrics._costRecordId === 'string'
    ? metrics._costRecordId.trim()
    : '';
  if ((metrics._costRecorded || metrics._costRecordPending) && !runId) return cost;
  // Recorded is only set once the write actually runs; pending covers the
  // window while the write waits on the cross-tab lock, so a replay in that
  // window cannot double-add and a tab closed mid-queue never claims recorded.
  metrics._costRecordPending = true;
  const writeCost = () => {
    if (runId) {
      try {
        const runCosts = JSON.parse(localStorage.getItem(_COST_RUNS_KEY) || '{}');
        const sessionRuns = runCosts[sid] && typeof runCosts[sid] === 'object'
          ? runCosts[sid]
          : {};
        // Assigning by detached-run identity is replay-idempotent even when a
        // refresh produces a fresh metrics object. The Web Lock around this
        // read/modify/write also keeps distinct runs from two tabs from
        // overwriting one another's stale snapshot.
        sessionRuns[runId] = cost;
        const entries = Object.entries(sessionRuns);
        if (entries.length > _MAX_COST_RUNS_PER_SESSION) {
          const overflow = entries.slice(0, entries.length - _MAX_COST_RUNS_PER_SESSION);
          const costs = JSON.parse(localStorage.getItem(_COST_KEY) || '{}');
          costs[sid] = (costs[sid] || 0) + overflow.reduce(
            (total, entry) => total + (Number(entry[1]) || 0),
            0,
          );
          overflow.forEach(([oldRunId]) => delete sessionRuns[oldRunId]);
          localStorage.setItem(_COST_KEY, JSON.stringify(costs));
        }
        runCosts[sid] = sessionRuns;
        localStorage.setItem(_COST_RUNS_KEY, JSON.stringify(runCosts));
      } catch (_e) { /* ignore */ }
    } else {
      try {
        const costs = JSON.parse(localStorage.getItem(_COST_KEY) || '{}');
        costs[sid] = (costs[sid] || 0) + cost;
        localStorage.setItem(_COST_KEY, JSON.stringify(costs));
      } catch (_e) { /* ignore */ }
    }
    metrics._costRecorded = true;
    metrics._costRecordPending = false;
    const currentSid = window.sessionModule && window.sessionModule.getCurrentSessionId();
    if (currentSid === sid) updateSessionCostUI();
  };

  let writeStarted = false;
  const guardedWrite = () => {
    writeStarted = true;
    writeCost();
  };
  try {
    if (
      typeof navigator !== 'undefined'
      && navigator.locks
      && typeof navigator.locks.request === 'function'
    ) {
      const pendingWrite = navigator.locks.request(_COST_LEDGER_LOCK, guardedWrite);
      if (pendingWrite && typeof pendingWrite.catch === 'function') {
        pendingWrite.catch(() => {
          if (!writeStarted) guardedWrite();
        });
      }
    } else {
      guardedWrite();
    }
  } catch (_e) {
    if (!writeStarted) guardedWrite();
  }
  return cost;
}

/** Create a timestamp span for role labels.
 * Pass an ISO string / Date / epoch-ms to render the message's own time
 * (used when replaying history). Falls back to "now" when no value is given. */
export function roleTimestamp(when) {
  const ts = document.createElement('span');
  ts.className = 'role-timestamp';
  let d;
  if (when instanceof Date) d = when;
  else if (typeof when === 'number') d = new Date(when);
  else if (typeof when === 'string' && when) d = new Date(when);
  else d = new Date();
  if (isNaN(d.getTime())) d = new Date();
  ts.textContent = d.toLocaleTimeString([], {hour: '2-digit', minute:'2-digit'});
  ts.title = d.toLocaleString();
  return ts;
}

// `B1727`. Other model families' own tool-call text: Qwen3-Coder's
// `<function=…>`, Mistral's `[TOOL_CALLS]`, Llama's `<|python_tag|>`,
// Granite/Phi's `<|tool_call|>`, Kimi's section tokens, gpt-oss's
// `to=functions.…`. The server reads and hides every one
// (`tool_parsing._normalize_foreign_tool_markup`); these keep them out of view
// while a reply streams in, a closing tag not yet arrived included.
const FOREIGN_TOOL_MARKUP_RES = [
  /<tool_call>\s*<function=[\w.\-]+>[\s\S]*?(?:<\/tool_call>|$)/gi,
  /<function=[\w.\-]+>[\s\S]*?(?:<\/function>|$)/gi,
  /\[TOOL_CALLS\][\s\S]*$/g,
  /<\|python_tag\|>\s*[[{][\s\S]*$/g,
  /<\|tool_call\|>[\s\S]*?(?:<\|\/tool_call\|>|$)/g,
  /<\|tool_calls_section_begin\|>[\s\S]*?(?:<\|tool_calls_section_end\|>|$)/g,
  /(?:<\|start\|>assistant)?<\|channel\|>commentary to=functions\.[\s\S]*?(?:<\|call\|>|$)/g,
];

/**
 * Strip tool invocation blocks from text before rendering.
 */
export function stripToolBlocks(text) {
  let cleaned = text.replace(TOOL_CALL_RE, '');
  if (EXEC_FENCE_RE) cleaned = cleaned.replace(EXEC_FENCE_RE, stripExecutedFence);
  cleaned = cleaned.replace(DSML_TOOL_RE, '');
  cleaned = cleaned.replace(DSML_INVOKE_RE, '');
  cleaned = cleaned.replace(DSML_STRAY_RE, '');
  for (const re of FOREIGN_TOOL_MARKUP_RES) cleaned = cleaned.replace(re, '');
  cleaned = cleaned.replace(XML_TOOL_CALL_RE, '');
  cleaned = cleaned.replace(XML_INVOKE_RE, '');
  cleaned = cleaned.replace(RAW_OPENAI_TOOL_JSON_RE, '');
  cleaned = cleaned.replace(QWEN_ROLE_MARKER_RE, '');
  cleaned = cleaned.replace(QWEN_BARE_MARKER_RE, ' ');
  cleaned = cleaned.replace(TOOL_NARRATION_RE, '');
  cleaned = cleaned.replace(/\n{3,}/g, '\n\n');
  return cleaned.trim();
}

/**
 * Plain-text payload for the message copy buttons: the reply as the renderer
 * displays it — tool blocks and <think> reasoning stripped. dataset.raw keeps
 * the full model output (chat.js even embeds the elapsed time into the
 * <think> tag for reload persistence), so copying it verbatim leaks the
 * thinking block (#3722). Falls back to the raw text when stripping leaves
 * nothing (e.g. turns interrupted mid-thinking).
 */
export function copyMessageText(msgElement) {
  const raw = msgElement.dataset.raw || msgElement.querySelector('.body')?.textContent || '';
  const { content } = markdownModule.extractThinkingBlocks(stripToolBlocks(raw));
  return content || raw;
}

/**
 * Build a collapsible sources box (used by both research and web search).
 */
export function buildSourcesBox(sources, type, expanded) {
  var esc = uiModule.esc;
  var id = 'sources-' + Date.now() + '-' + Math.random().toString(36).substr(2, 5);
  var count = sources.length;
  var label = type === 'research' ? 'Research sources' : 'Web sources';
  var lines = '';
  for (var i = 0; i < count; i++) {
    var s = sources[i];
    var domain = '';
    try { domain = new URL(s.url).hostname.replace('www.', ''); } catch(e) { domain = s.url; }
    var title = esc(s.title || domain || '');
    var safeUrl = _safeHref(s.url);
    lines += '<a href="' + safeUrl + '" target="_blank" rel="noopener noreferrer" class="source-link">'
      + '<span class="source-num">' + (i + 1) + '</span>'
      + '<span class="source-title">' + title + '</span>'
      + '<span class="source-domain">' + esc(domain) + '</span>'
      + '</a>';
  }
  var arrow = expanded ? 'down' : 'right';
  var expandedClass = expanded ? ' expanded' : '';
  return '<div class="sources-section">'
    + '<div class="sources-header" data-sources-id="' + id + '" onclick="window.toggleSources(\'' + id + '\')">'
    + '<div class="sources-header-left">' + SEARCH_ICON + '<span>' + count + ' ' + label + '</span></div>'
    + '<span class="sources-toggle" id="' + id + '-toggle" data-arrow="' + arrow + '"></span>'
    + '</div>'
    + '<div class="sources-content' + expandedClass + '" id="' + id + '">'
    + '<div class="sources-content-inner">' + lines + '</div>'
    + '</div></div>';
}

/**
 * Build the RAG "Sources (N documents)" box — mirrors the live render in
 * chat.js so persisted rag_sources survive a refresh. Items carry a
 * filename, similarity %, and snippet (not URLs, unlike web sources).
 * @param {Array<{filename, similarity, snippet}>} sources
 */
export function buildRagSourcesBox(sources) {
  if (!sources || !sources.length) return '';
  var esc = uiModule.esc;
  var items = '';
  for (var i = 0; i < sources.length; i++) {
    var s = sources[i] || {};
    var pct = (typeof s.similarity === 'number') ? (s.similarity * 100).toFixed(1) + '%' : '';
    items += '<div class="rag-source-item"><strong>' + esc(s.filename || '') + '</strong>'
      + (pct ? ' <span class="rag-similarity">' + pct + '</span>' : '')
      + '<div class="rag-snippet">' + esc(s.snippet || '') + '</div></div>';
  }
  return '<details class="rag-sources"><summary>Sources (' + sources.length + ' documents)</summary>' + items + '</details>';
}

/**
 * Build a collapsible "Raw collected findings" section, styled like the sources box.
 * @param {Array<{url, title, summary}>} findings
 * @param {boolean} [expanded=false]
 */
export function buildFindingsBox(findings, expanded) {
  if (!findings || !findings.length) return '';
  var esc = uiModule.esc;
  var id = 'findings-' + Date.now() + '-' + Math.random().toString(36).substr(2, 5);
  var count = findings.length;
  var lines = '';
  for (var i = 0; i < count; i++) {
    var f = findings[i];
    var domain = '';
    try { domain = new URL(f.url).hostname.replace('www.', ''); } catch(e) { domain = f.url; }
    var title = esc(f.title || domain || '');
    var summary = esc(f.summary || '');
    var safeUrl = _safeHref(f.url);
    lines += '<div class="finding-item">'
      + '<a href="' + safeUrl + '" target="_blank" rel="noopener noreferrer" class="source-link">'
      + '<span class="source-num">' + (i + 1) + '</span>'
      + '<span class="source-title">' + title + '</span>'
      + '<span class="source-domain">' + esc(domain) + '</span>'
      + '</a>'
      + '<div class="finding-summary">' + summary + '</div>'
      + '</div>';
  }
  var FINDINGS_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/></svg>';
  var arrow = expanded ? 'down' : 'right';
  var expandedClass = expanded ? ' expanded' : '';
  return '<div class="sources-section">'
    + '<div class="sources-header" data-sources-id="' + id + '" onclick="window.toggleSources(\'' + id + '\')">'
    + '<div class="sources-header-left">' + FINDINGS_ICON + '<span>' + count + ' Raw collected findings</span></div>'
    + '<span class="sources-toggle" id="' + id + '-toggle" data-arrow="' + arrow + '"></span>'
    + '</div>'
    + '<div class="sources-content' + expandedClass + '" id="' + id + '">'
    + '<div class="sources-content-inner">' + lines + '</div>'
    + '</div></div>';
}

/* ── The agent's own todo list (P6-17) ──────────────────────────────────────
   `todowrite` (`src/agent_tools/coding_tools.py`) keeps a structured task list
   for the current session, persists it to `DATA_DIR/agent_todos/<sid>.json`,
   and the system prompt tells the model to use it for multi-step work
   (`src/agent_loop.py`'s `_workspace_coding_rules`). It had no renderer anywhere in `static/`, so a
   model doing exactly what it was told showed the person a JSON blob inside a
   collapsed tool card.

   ── Where the data comes from, measured rather than assumed ────────────────
   The executor returns a *normalised* `todos` array alongside its text output
   (`TodoWriteTool.execute`), but nothing forwards it: `stream_agent_loop`
   builds the `tool_output` SSE event from `tool` / `command` / `output` /
   `exit_code` plus a fixed whitelist of document, image, ui_event, screenshot
   and diff keys, and the persisted `tool_event` (also `stream_agent_loop`) carries
   the same four. So the array never reaches the browser and this renderer
   cannot use it.

   What does reach the browser is `command`. For any non-document tool
   `cmd_display` is the untruncated block content (`stream_agent_loop`),
   and for `todowrite` that content is `json.dumps(args)`
   (`src/tool_schemas.py`'s `function_call_to_tool_block` for a native tool call;
   the fenced form is the same JSON object — see the prompt example in
   `TOOL_SECTIONS["todowrite"]`). That is
   the parse source, identical live and on reload. `output` — the executor's
   own `"[x] text (priority)"` listing, capped at `MAX_OUTPUT_CHARS` = 10,000
   which a task list never approaches — is the fallback for anything that
   arrives without parseable args.

   ── Why this is not a second card system (Law 14) ──────────────────────────
   The block is emitted into the `.agent-thread-node` the tool already
   produces. The rows are the checklist idiom `markdown.js` emits for `- [ ]`
   lines — `li.task-item` / `.task-check` / `.task-text` / `.task-done`,
   `mdToHtml`'s task-list rule in `markdown.js` — and the in-progress row and its chips are
   `.plan-step-now` / `.plan-step-meta` / `.plan-step-chip`, introduced by the
   docked plan window (P6-11). One visual language for "the step the agent is
   on", whether it came from `update_plan` or from `todowrite`.

   ── Law 15 ────────────────────────────────────────────────────────────────
   The card sits OUTSIDE `.agent-thread-content`, so it is readable without a
   click and without decoding: a ticked box and a strikethrough for done, an
   `in progress` chip in words next to the accent-tinted row, a plain box for
   pending. Nothing is hidden that used to be visible — the raw output stays in
   its `<details>` behind the same chevron every other tool card uses. */
const FALLBACK_ICON = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-2px;margin-right:3px"><path d="M3 12h13"/><path d="m12 5 7 7-7 7"/><path d="M3 6v12"/></svg>';

const PROMOTED_ICON = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-2px;margin-right:3px"><path d="M12 19V5"/><path d="m5 12 7-7 7 7"/></svg>';

const SKILL_PILL_ICON = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-2px;margin-right:3px"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></svg>';

const TODO_ICON = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 11l3 3L22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg>';

/** The three statuses `todowrite` accepts — `TodoWriteTool.execute`'s `allowed_statuses`. */
const TODO_STATUSES = { pending: 1, in_progress: 1, completed: 1 };
/** The three priorities it accepts; anything else is coerced to `medium`. */
const TODO_PRIORITIES = { low: 1, medium: 1, high: 1 };
/** The markers the executor prints in its text output — `TodoWriteTool.execute`. */
const TODO_OUT_MARKS = { ' ': 'pending', '>': 'in_progress', x: 'completed' };
// `X` is in the class deliberately: models emit both cases, and the
// normaliser below folds it. Without it the uppercase branch there was
// unreachable — a guard against something the regex had already rejected.
const TODO_OUT_RE = /^\[([ xX>])\]\s+(.*?)(?:\s+\(([a-zA-Z]+)\))?$/;

/**
 * Normalise one raw todo the same way the executor does
 * (`TodoWriteTool.execute`): `content` or its `text` alias, status defaulting
 * to `pending` and priority to `medium`, unknown priority coerced rather than
 * rejected. Returns null for a record the executor would itself have refused.
 */
function _normalizeTodo(raw) {
  if (!raw || typeof raw !== 'object') return null;
  var text = String(raw.content != null ? raw.content : (raw.text != null ? raw.text : '')).trim();
  if (!text) return null;
  var status = String(raw.status || 'pending').trim();
  if (!TODO_STATUSES[status]) return null;
  var priority = String(raw.priority || 'medium').trim();
  if (!TODO_PRIORITIES[priority]) priority = 'medium';
  return { content: text, status: status, priority: priority };
}

/**
 * Read a `todowrite` tool event into `{ items, done, total }`, or null when
 * the event is not a renderable todo list.
 *
 * Returns null for a FAILED call on purpose. `todowrite` rejects a list with
 * two `in_progress` items, an empty `content`, or an unknown status
 * (`TodoWriteTool.execute`) and nothing is written to disk — drawing the
 * rejected list as if it were state would be the renderer telling the same
 * kind of lie this phase exists to remove. The red node and its error text
 * stand instead.
 *
 * @param {{tool?: string, command?: string, output?: string, exit_code?: number}} ev
 */
export function parseTodoList(ev) {
  if (!ev || String(ev.tool || '').toLowerCase() !== 'todowrite') return null;
  if (!(ev.exit_code === 0 || ev.exit_code == null)) return null;

  var items = [];
  var raw = String(ev.command == null ? '' : ev.command).trim();
  if (raw.charAt(0) === '{') {
    try {
      var args = JSON.parse(raw);
      if (args && Array.isArray(args.todos)) {
        for (var i = 0; i < args.todos.length; i++) {
          var one = _normalizeTodo(args.todos[i]);
          if (one) items.push(one);
        }
      }
    } catch (e) { items = []; }
  }

  // Fallback: the executor's own rendering, "[x] content (priority)" per line
  // under an "Updated todo list:" header. Used when the args did not arrive as
  // JSON — an older persisted event, or a provider that reshapes tool args.
  if (!items.length) {
    var lines = String(ev.output == null ? '' : ev.output).split('\n');
    for (var j = 0; j < lines.length; j++) {
      var m = TODO_OUT_RE.exec(lines[j].trim());
      if (!m) continue;
      var status = TODO_OUT_MARKS[m[1] === 'X' ? 'x' : m[1]];
      if (!status) continue;
      var one2 = _normalizeTodo({
        content: m[2], status: status,
        priority: m[3] ? String(m[3]).toLowerCase() : m[3],
      });
      if (one2) items.push(one2);
    }
  }

  if (!items.length) {
    // An empty list is a successful call, not an unparseable one: the executor
    // accepts {"todos": []}, writes the file and returns exit 0. Returning null
    // here sent that single case back to the raw-JSON <pre> this card exists to
    // replace. `cleared` lets buildTodoCard say so in words.
    var wasTodo = String((ev && ev.tool) || '') === 'todowrite';
    return wasTodo ? { items: [], done: 0, total: 0, cleared: true } : null;
  }
  var done = 0;
  for (var k = 0; k < items.length; k++) if (items[k].status === 'completed') done++;
  return { items: items, done: done, total: items.length };
}

/**
 * Build the todo card for a `todowrite` tool event. Returns '' when the event
 * is not a renderable todo list, so a call site can use it as the test for
 * "did this render" as well as for the markup.
 *
 * @param {{tool?: string, command?: string, output?: string, exit_code?: number}} ev
 * @returns {string} HTML, or '' when nothing to draw.
 */
/**
 * A file diff, rendered as the collapsed `<details>` card the agent thread
 * shows under an edit.
 *
 * `P4-01`: this existed twice — here for history replay and in `chat.js` for
 * the live path — and the two were behaviourally identical, differing only in
 * their comments and in whether `−` was written as a literal or an escape. So
 * this extraction needed no decision, unlike the card shell around it. Compare
 * mode had **no** copy at all, which is why a file edit there could never show
 * what changed; it calls this now.
 *
 * @param {{text?: string, file?: string, added?: number, removed?: number,
 *          new_file?: boolean}} diff
 * @returns {string} HTML, or '' when there is nothing to show
 */
export function buildDiffHtml(diff) {
  // `B938`. This module binds no `esc` at its top, so the bare calls below
  // threw on every diff — live, on reload and in a compare pane.
  const esc = uiModule.esc;
  const d = diff || {};
  if (!d.text) return '';
  // Collapsed summary: filename + +adds (green) / −dels (red).
  const stat = [
    d.new_file ? '<span class="diff-stat-new">new</span>' : '',
    d.added ? `<span class="diff-stat-add">+${d.added}</span>` : '',
    d.removed ? `<span class="diff-stat-del">\u2212${d.removed}</span>` : '',
  ].filter(Boolean).join(' ');
  const rows = d.text.split('\n').map(line => {
    let cls = 'diff-ctx', text = line;
    if (line.startsWith('+++') || line.startsWith('---')) cls = 'diff-meta';
    else if (line.startsWith('@@')) cls = 'diff-hunk';
    // Drop the leading diff marker (+/-/space) — the row colour already
    // encodes add/del, and keeping it doubles up with markdown "- " bullets
    // (reads as "+-"/"--").
    else if (line.startsWith('+')) { cls = 'diff-add'; text = line.slice(1); }
    else if (line.startsWith('-')) { cls = 'diff-del'; text = line.slice(1); }
    else if (line.startsWith(' ')) { text = line.slice(1); }
    return `<span class="${cls}">${esc(text) || '&nbsp;'}</span>`;
  }).join('');  // spans are display:block — a literal \n would double-space
  return `<details class="agent-tool-output agent-tool-diff"><summary>`
    + `<span class="diff-file">${esc(d.file || 'diff')}</span> `
    + `<span class="diff-summary-stats">${stat}</span></summary>`
    + `<pre class="diff-pre">${rows}</pre></details>`;
}


export function buildTodoCard(ev) {
  var list = parseTodoList(ev);
  if (!list) return '';
  var esc = uiModule.esc;
  var rows = '';
  for (var i = 0; i < list.items.length; i++) {
    var item = list.items[i];
    var cls = 'task-item plan-step';
    if (item.status === 'completed') cls += ' task-done';
    else if (item.status === 'in_progress') cls += ' plan-step-now';
    var chips = '';
    if (item.status === 'in_progress') {
      chips += '<span class="' + stepChipClass('todo-now-chip') + '">in progress</span>';
    }
    // `medium` is the schema default and what an unknown value is coerced to,
    // so printing it on every row would be noise rather than information.
    // `high` and `low` are a deliberate choice by the model and are shown.
    if (item.priority !== 'medium') {
      chips += '<span class="' + stepChipClass('todo-prio-' + item.priority) + '">' + esc(item.priority) + '</span>';
    }
    // The box is decorative in `markdown.js` because a `- [x]` line carries no
    // other state; here the state is structured, so the box can name it and a
    // screen reader gets the same three readings the eye does. `in_progress`
    // keeps the box hidden — its visible chip already says the word, and
    // labelling both would announce it twice.
    var boxAria = item.status === 'in_progress'
      ? 'aria-hidden="true"'
      : 'role="img" aria-label="' + (item.status === 'completed' ? 'done' : 'to do') + '"';
    rows += '<li class="' + cls + '">'
      + '<span class="task-check" ' + boxAria + '></span>'
      + '<span class="plan-step-main">'
      + '<span class="task-text">' + esc(item.content) + '</span>'
      + (chips ? '<span class="plan-step-meta">' + chips + '</span>' : '')
      + '</span></li>';
  }
  // `B11`. This card and the docked plan window draw the same rows out of the
  // same row system — deliberately, and it stays that way — but they mean
  // opposite things: a plan is a commitment the user approved, this is the
  // model's own list. The heads had converged to "<icon> <title> N of M done"
  // in both, and this one's visible title said less than its OWN aria-label,
  // which already read "Agent task list". Title, accessible name and the
  // sentence saying whose list it is all come from `checklist.js` now, where
  // they sit beside the plan window's so the pair is written as a contrast.
  var surface = CHECKLIST_SURFACES.agentTodo;
  var head = '<div class="todo-card-head">'
    + '<span class="todo-card-icon" aria-hidden="true">' + TODO_ICON + '</span>'
    + '<span class="todo-card-title">' + esc(surface.title) + '</span>';
  var note = '<p class="todo-card-note">' + esc(surface.blurb) + '</p>';
  var open = function (extra) {
    return '<div class="todo-card' + (extra ? ' ' + extra : '') + '"'
      + ' data-checklist="' + esc(surface.kind) + '" role="group"'
      + ' aria-label="' + esc(surface.ariaLabel) + '">';
  };
  // A cleared list keeps its head and its identity line and loses only its
  // rows, the same shape `demoteSupersededTodoCards` leaves behind — knowing
  // which card you are looking at is what a stack of collapsed cards needs
  // most, so the line is above the `<ul>` and outlives it.
  if (list.cleared) {
    return open('todo-card-cleared')
      + head + '<span class="todo-card-count">cleared</span></div>'
      + note + '</div>';
  }
  return open('')
    + head + '<span class="todo-card-count">'
    + esc(checklistProgress(list.done, list.total)) + '</span></div>'
    + note
    + '<ul class="todo-card-list">' + rows + '</ul>'
    + '</div>';
}

/**
 * Collapse every todo card except the newest one in `scope`.
 *
 * `todowrite` replaces the whole list and the model is instructed to call it
 * repeatedly, so without this a long task ends with a column of stacked lists
 * that contradict each other and are all equally prominent. The older ones keep
 * their header — how far along that revision was is real history — and lose
 * only their rows.
 */
export function demoteSupersededTodoCards(scope) {
  var root = scope || document;
  var cards = root.querySelectorAll('.todo-card');
  for (var i = 0; i < cards.length - 1; i++) {
    cards[i].classList.add('todo-card-superseded');
  }
  if (cards.length) cards[cards.length - 1].classList.remove('todo-card-superseded');
}

/** Append report button + continue research prompt. */
export function appendReportButton(container, sessionId) {
  _appendReportButton(container, sessionId);
  _appendContinuePrompt(container);
}

function _appendContinuePrompt(container) {
  var wrap = document.createElement('div');
  wrap.className = 'continue-research-wrap';
  wrap.innerHTML =
    '<div class="continue-research-hint">'
    + '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"/><path d="M21 21l-4.35-4.35"/></svg>'
    + '<span>Dig deeper? Activate Research again and type a follow-up question to continue this research.</span>'
    + '</div>';
  container.appendChild(wrap);
}
function _appendReportButton(container, sessionId) {
  var apiBase = window.API_BASE || '';

  // Wrapper holds report button + chat-about button
  var wrap = document.createElement('div');
  wrap.className = 'report-btn-wrap';

  var btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'view-report-btn';
  btn.innerHTML = REPORT_ICON + ' Open Visual Report';

  var reportUrl = apiBase + '/api/research/report/' + sessionId;
  btn.addEventListener('click', function() {
    window.open(reportUrl, '_blank');
  });
  wrap.appendChild(btn);

  var chatBtn = document.createElement('button');
  chatBtn.type = 'button';
  chatBtn.className = 'view-report-btn chat-about-btn';
  chatBtn.innerHTML = CHAT_ABOUT_ICON + ' Discuss';
  chatBtn.addEventListener('click', async function() {
    if (chatBtn.disabled) return;
    var origLabel = chatBtn.innerHTML;
    chatBtn.disabled = true;
    chatBtn.innerHTML = CHAT_ABOUT_ICON + ' Creating…';
    try {
      var res = await fetch(apiBase + '/api/research/spinoff/' + sessionId, { method: 'POST' });
      if (!res.ok) {
        var detail = '';
        try { detail = (await res.json()).detail || ''; } catch {}
        throw new Error(detail || ('HTTP ' + res.status));
      }
      var payload = await res.json();
      if (window.sessionModule && payload.session_id) {
        await window.sessionModule.loadSessions().catch(() => {});
        await window.sessionModule.selectSession(payload.session_id);
      }
    } catch (e) {
      chatBtn.disabled = false;
      chatBtn.innerHTML = origLabel;
      if (window.uiModule && uiModule.showError) {
        uiModule.showError('Could not start follow-up chat: ' + e.message);
      } else {
        alert('Could not start follow-up chat: ' + e.message);
      }
    }
  });
  wrap.appendChild(chatBtn);

  container.appendChild(wrap);
}

window.toggleSources = function(id) {
  // Debounce to prevent double-fire from both inline onclick and delegation
  var now = Date.now();
  if (window._lastSourcesToggle && now - window._lastSourcesToggle < 100) return;
  window._lastSourcesToggle = now;

  var content = document.getElementById(id);
  var toggle = document.getElementById(id + '-toggle');
  if (content && toggle) {
    var expanded = content.classList.contains('expanded');
    content.classList.toggle('expanded', !expanded);
    toggle.dataset.arrow = expanded ? 'right' : 'down';
  }
};

// Event delegation for sources toggle (capture phase, handles SVG targets)
document.addEventListener('click', function(e) {
  // Walk up from target manually to handle SVG elements that may not support closest()
  var el = e.target;
  while (el && el !== document) {
    if (el.classList && el.classList.contains('sources-header') && el.dataset && el.dataset.sourcesId) {
      e.stopPropagation();
      window.toggleSources(el.dataset.sourcesId);
      return;
    }
    el = el.parentElement || el.parentNode;
  }
}, true);

function resolveDocumentPlaceholderLinks(text, metadata) {
  if (!text || !metadata || !Array.isArray(metadata.tool_events)) return text;
  const docEvents = metadata.tool_events.filter(ev => ev && ev.doc_id);
  if (!docEvents.length) return text;
  return String(text).replace(/#document-(\d+)\b/g, (match, num) => {
    const idx = Number(num) - 1;
    const ev = Number.isInteger(idx) && idx >= 0 ? docEvents[idx] : null;
    return ev && ev.doc_id ? `#document-${ev.doc_id}` : match;
  });
}

// Jump-to-entity anchors — the agent emits links like
//   [New Chat](#session-89effa28)
//   [Notes](#document-abc123)
//   [Reminder](#note-42)
// and the chat-history click delegate turns them into navigation
// instead of default in-page anchor jumps. Each prefix routes to the
// matching module via a dynamic import (avoids circular deps —
// sessions.js itself imports chatRenderer.js).
document.addEventListener('click', function(e) {
  // Walk past Text nodes — clicking link text yields a Text node target
  // whose .closest is undefined, so preventDefault never fires and the
  // browser performs a default hash-navigation that resets the session.
  let _t = e.target;
  while (_t && _t.nodeType === Node.TEXT_NODE) _t = _t.parentElement;
  const a = _t && _t.closest && _t.closest('a[href]');
  if (!a) return;
  const rawHref = a.getAttribute('href') || '';
  let href = rawHref;
  try {
    const parsed = new URL(rawHref, window.location.origin);
    if (parsed.origin === window.location.origin && parsed.pathname === window.location.pathname) {
      href = parsed.hash || rawHref;
    }
  } catch (_) {}
  if (!href.startsWith('#')) return;
  let m = href.match(/^#(session|document|note|image|email|event|task|skill|research)-(.+)$/);
  if (!m) {
    const noteOpen = href.match(/^#open=notes&note=([^&]+)/);
    if (noteOpen) m = ['note', 'note', decodeURIComponent(noteOpen[1])];
  }
  if (!m) {
    const bareSession = href.match(/^#([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$/i);
    if (bareSession) m = ['session', 'session', bareSession[1]];
  }
  if (!m) return;
  e.preventDefault();
  e.stopPropagation();
  const [, kind, id] = m;
  if (kind === 'session') {
    try {
      a.classList.add('is-loading');
      a.setAttribute('aria-busy', 'true');
    } catch {}
    import('./sessions.js').then(mod => {
      const fn = mod.selectSession || (mod.default && mod.default.selectSession);
      if (fn) return fn(id, { showLoading: true, immediateLoading: true });
    }).finally(() => {
      try {
        a.classList.remove('is-loading');
        a.removeAttribute('aria-busy');
      } catch {}
    });
  } else if (kind === 'document') {
    import('./document.js?v=20261009approvalcensus').then(mod => {
      const open = mod.loadDocument
        || mod.openDocument
        || (mod.default && (mod.default.loadDocument || mod.default.openDocument));
      if (open) open(id);
    }).catch(() => {});
  } else if (kind === 'note') {
    import('./notes.js').then(mod => {
      const open = mod.openNote || (mod.default && mod.default.openNote);
      if (open) open(id);
      try {
        if (/^#(?:note-|open=notes&note=)/.test(window.location.hash || '')) {
          history.replaceState(null, '', window.location.pathname + window.location.search);
        }
      } catch (_) {}
    }).catch(() => {});
  } else if (kind === 'image') {
    import('./gallery.js?v=20260708match1').then(mod => {
      const open = mod.openGalleryImage || (mod.default && mod.default.openGalleryImage);
      if (open) open(id);
    }).catch(() => {});
  } else if (kind === 'email') {
    import('./emailLibrary.js?v=20261009approvalcensus').then(mod => {
      const open = mod.openEmailLibrary || (mod.default && mod.default.openEmailLibrary);
      if (open) open({ uid: id });
    }).catch(() => {});
  } else if (kind === 'event') {
    import('./calendar.js').then(mod => {
      const open = mod.openCalendarTo || (mod.default && mod.default.openCalendarTo);
      if (open) open(id);
    }).catch(() => {});
  } else if (kind === 'task') {
    import('./tasks.js?v=20261009census').then(mod => {
      const open = mod.openTasks || (mod.default && mod.default.openTasks);
      if (open) open(id);
      else { const b = document.getElementById('tool-tasks-btn'); if (b) b.click(); }
    }).catch(() => { const b = document.getElementById('tool-tasks-btn'); if (b) b.click(); });
  } else if (kind === 'skill') {
    import('./skills.js').then(mod => {
      const open = mod.openSkill || (mod.default && mod.default.openSkill);
      if (open) open(id);
    }).catch(() => {});
  } else if (kind === 'research') {
    import('./research/panel.js?v=20261009census').then(mod => {
      const open = mod.openPanel || (mod.default && mod.default.openPanel);
      if (open) open(id);
    }).catch(() => {});
  }
}, true);

/**
 * Build a generated-image bubble element.
 */
export function buildImageBubble(imageUrl, prompt, model, size, quality, imageId) {
  var esc = uiModule.esc;
  const wrap = document.createElement('div');
  wrap.className = 'msg msg-ai generated-image-wrap';
  wrap.dataset.imageUrl = imageUrl || '';
  wrap.dataset.imageKey = String(imageId || imageUrl || '');
  if (imageId) wrap.dataset.imageId = imageId;

  const role = document.createElement('div');
  role.className = 'role';
  role.textContent = (model || 'image').split('/').pop();
  wrap.appendChild(role);

  const body = document.createElement('div');
  body.className = 'body';

  const safeImageUrl = safeDisplayImageSrc(imageUrl);
  if (!safeImageUrl) {
    body.textContent = '[Image unavailable]';
    wrap.appendChild(body);
    return wrap;
  }

  const img = document.createElement('img');
  img.className = 'generated-image';
  img.alt = prompt || 'Generated image';
  img.title = prompt || 'Generated image';
  img.src = safeImageUrl;
  img.addEventListener('click', () => { window.open(safeImageUrl, '_blank', 'noopener,noreferrer'); });
  body.appendChild(img);

  if (prompt) {
    const caption = document.createElement('div');
    caption.className = 'generated-image-caption';
    caption.textContent = prompt;
    body.appendChild(caption);
  }

  wrap.appendChild(body);

  const footer = document.createElement('div');
  footer.className = 'msg-footer';

  const actions = document.createElement('span');
  actions.className = 'msg-actions';

  const copyBtn = document.createElement('button');
  copyBtn.className = 'footer-copy-btn';
  copyBtn.type = 'button';
  copyBtn.title = 'Copy prompt';
  copyBtn.innerHTML = COPY_ICON;
  copyBtn.addEventListener('click', (e) => {
    e.stopPropagation();
    uiModule.copyToClipboard(prompt || '');
    copyBtn.innerHTML = CHECK_ICON;
    setTimeout(() => { copyBtn.innerHTML = COPY_ICON; }, 1500);
  });
  actions.appendChild(copyBtn);

  const dlBtn = document.createElement('button');
  dlBtn.className = 'footer-copy-btn';
  dlBtn.type = 'button';
  dlBtn.title = 'Download image';
  dlBtn.textContent = '\u2913';
  dlBtn.addEventListener('click', async (e) => {
    e.stopPropagation();
    try {
      const resp = await fetch(imageUrl);
      const blob = await resp.blob();
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = (prompt || 'image').slice(0, 40).replace(/[^a-zA-Z0-9 ]/g, '') + '.png';
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(a.href);
      dlBtn.textContent = '\u2713';
      setTimeout(() => { dlBtn.textContent = '\u2913'; }, 1500);
    } catch { dlBtn.textContent = '\u2717'; setTimeout(() => { dlBtn.textContent = '\u2913'; }, 1500); }
  });
  actions.appendChild(dlBtn);

  const reuseBtn = document.createElement('button');
  reuseBtn.className = 'footer-copy-btn';
  reuseBtn.type = 'button';
  reuseBtn.title = 'Attach image to new prompt';
  reuseBtn.innerHTML = PAPERCLIP_ICON;
  reuseBtn.addEventListener('click', async (e) => {
    e.stopPropagation();
    reuseBtn.disabled = true;
    try {
      const resp = await fetch(safeImageUrl, { credentials: 'same-origin' });
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const blob = await resp.blob();
      const ext = (blob.type || '').includes('jpeg') ? 'jpg'
        : (blob.type || '').includes('webp') ? 'webp'
        : (blob.type || '').includes('gif') ? 'gif'
        : 'png';
      const base = (prompt || 'generated-image').slice(0, 36).replace(/[^a-zA-Z0-9_-]+/g, '-').replace(/^-+|-+$/g, '') || 'generated-image';
      const file = new File([blob], `${base}.${ext}`, { type: blob.type || 'image/png', lastModified: Date.now() });
      const mod = await import('./fileHandler.js?v=20261009census');
      const addFiles = mod.addFiles || (mod.default && mod.default.addFiles);
      if (!addFiles) throw new Error('attachment handler unavailable');
      await addFiles([file], { skipCrop: true });
      const input = document.getElementById('message');
      if (input) input.focus();
      reuseBtn.innerHTML = CHECK_ICON;
      // `B03` / `Law 14`. These two lines read `window.showToast`, which is
      // assigned nowhere in the tree, so neither has ever produced a toast —
      // the attach silently succeeded and the failure silently failed. This
      // module already imports and uses `uiModule` (see the OCR save above).
      uiModule.showToast('Image attached');
      setTimeout(() => { reuseBtn.innerHTML = PAPERCLIP_ICON; reuseBtn.disabled = false; }, 1400);
    } catch (err) {
      console.warn('Attach generated image failed', err);
      reuseBtn.textContent = '\u2717';
      uiModule.showError('Could not attach image');
      setTimeout(() => { reuseBtn.innerHTML = PAPERCLIP_ICON; reuseBtn.disabled = false; }, 1600);
    }
  });
  actions.appendChild(reuseBtn);

  const editBtn = document.createElement('button');
  editBtn.className = 'footer-copy-btn';
  editBtn.type = 'button';
  editBtn.title = 'Edit in image editor';
  editBtn.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17 3a2.83 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z"/></svg>';
  editBtn.addEventListener('click', async (e) => {
    e.stopPropagation();
    try {
      // `B1293`: the Gallery's one open-the-editor sequence, not a copy of it.
      const galleryMod = await import('./gallery.js?v=20260708match1');
      const label = (prompt || '').trim().slice(0, 60) || 'Generated image';
      await galleryMod.openInEditor(imageUrl, null, label);
    } catch (err) {
      console.error('[chat] open in editor failed', err);
    }
  });
  actions.appendChild(editBtn);

  if (imageId) {
    const galleryBtn = document.createElement('button');
    galleryBtn.className = 'footer-copy-btn footer-open-gallery-btn';
    galleryBtn.type = 'button';
    galleryBtn.title = 'Open in gallery';
    galleryBtn.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="M21 15l-5-5L5 21"/></svg><span>Open in gallery</span>';
    galleryBtn.addEventListener('click', async (e) => {
      e.stopPropagation();
      try {
        const mod = await import('./gallery.js?v=20260708match1');
        const open = mod.openGalleryImage || (mod.default && mod.default.openGalleryImage);
        if (open) open(imageId);
      } catch (err) {
        console.error('[chat] open in gallery failed', err);
      }
    });
    actions.appendChild(galleryBtn);
  }

  const delBtn = document.createElement('button');
  delBtn.className = 'footer-copy-btn footer-delete-btn';
  delBtn.type = 'button';
  delBtn.title = 'Delete image';
  delBtn.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/></svg>';
  delBtn.addEventListener('click', async (e) => {
    e.stopPropagation();
    const ok = await uiModule.styledConfirm('Delete this image?', {
      confirmText: 'Delete',
      cancelText: 'Cancel',
      danger: true,
    });
    if (!ok) return;
    // If we have a gallery id, delete server-side; otherwise just remove
    // the bubble from chat (e.g. external DALL-E url that wasn't saved).
    if (imageId) {
      try {
        const res = await fetch(`/api/gallery/${encodeURIComponent(imageId)}`, {
          method: 'DELETE', credentials: 'same-origin',
        });
        if (!res.ok && res.status !== 404) {
          uiModule.showToast?.('Delete failed', 4000);
          return;
        }
        window.dispatchEvent(new CustomEvent('gallery-refresh'));
      } catch (_) {
        uiModule.showToast?.('Delete failed', 4000);
        return;
      }
    }
    wrap.remove();
  });
  actions.appendChild(delBtn);

  footer.appendChild(actions);

  const metrics = document.createElement('span');
  metrics.className = 'response-metrics';
  const parts = [];
  if (model) parts.push(model.split('/').pop());
  if (size) parts.push(size);
  if (quality) parts.push(quality);
  const cost = getImageCost(model, quality, size);
  if (cost !== null) parts.push('$' + (cost < 0.01 ? cost.toFixed(4) : cost.toFixed(3)));
  metrics.textContent = parts.join(' \u00B7 ');
  footer.appendChild(metrics);

  wrap.appendChild(footer);
  return wrap;
}

export function hideWelcomeScreen() {
  const ws = document.getElementById('welcome-screen');
  const cc = document.getElementById('chat-container');
  if (ws) ws.classList.add('hidden');
  if (cc) cc.classList.remove('welcome-active');
  // Update send button — switches from muted arrow to + Chat
  if (window._updateSendBtnIcon) setTimeout(window._updateSendBtnIcon, 50);
  const ib = document.getElementById('incognito-btn');
  if (ib) ib.style.display = ib.classList.contains('active') ? '' : 'none';
}

export function showWelcomeScreen() {
  const ws = document.getElementById('welcome-screen');
  const cc = document.getElementById('chat-container');
  const alreadyVisible = !!(ws && !ws.classList.contains('hidden'));
  if (ws) ws.classList.remove('hidden');
  if (cc) cc.classList.add('welcome-active');
  if (alreadyVisible) {
    return;
  }
  // Entering the New Chat / welcome state: discard any stale draft left in the
  // composer from the previous session so the input starts empty (issue #1343).
  // Switching between existing sessions loads them directly and does NOT call
  // this, so genuine drafts are not erased. Reset the autosized height and fire
  // an `input` event so the send button + autosize listeners update.
  const _msg = document.getElementById('message');
  if (_msg) {
    _msg.value = '';
    _msg.style.height = '';
    _msg.dispatchEvent(new Event('input', { bubbles: true }));
  }
  // Re-trigger the L→R clip-wipe reveal on the welcome name each time the
  // welcome screen is shown (new session, deleted last session, etc.) — without
  // this, the CSS animation only fires on initial DOM insertion.
  const wn = document.querySelector('.welcome-name');
  if (wn) {
    wn.style.animation = 'none';
    // force reflow so the next assignment registers as a new animation
    void wn.offsetHeight;
    wn.style.animation = '';
  }
  // Update send button — switches from + Chat to muted arrow on empty session
  if (window._updateSendBtnIcon) setTimeout(window._updateSendBtnIcon, 50);
  const ib = document.getElementById('incognito-btn');
  const _researchChk = document.getElementById('research-toggle');
  if (ib && !(_researchChk && _researchChk.checked)) ib.style.display = '';
  if (window.innerWidth > 768) {
    const msg = document.getElementById('message');
    if (msg) msg.focus();
  }
}

// ── Dynamic action buttons (show 3 most recent, rest under ···) ──
const _ACTION_RECENTS_KEY = 'pantheon-msg-actions-recent';
const _MAX_VISIBLE = 2;

function _getRecentActions() {
  try { return JSON.parse(localStorage.getItem(_ACTION_RECENTS_KEY) || '[]'); } catch { return []; }
}
function _trackAction(id) {
  let recent = _getRecentActions().filter(x => x !== id);
  recent.unshift(id);
  if (recent.length > 10) recent.length = 10;
  localStorage.setItem(_ACTION_RECENTS_KEY, JSON.stringify(recent));
}

/**
 * Create a footer row for an AI message with timestamp and action buttons.
 */
export function createMsgFooter(msgElement) {
  // `B920`. The skills, promotion and fallback pills below write their labels
  // through `esc`, and this module binds no `esc` at its top — each function
  // that needs it takes `uiModule.esc` for itself, and this one never did. So
  // drawing any of the three threw `ReferenceError: esc is not defined`:
  // measured under node on the real module, a saved reply carrying
  // `skills_injected`, `fallback_chain` or `auto_escalated` was not drawn at
  // all on reload (one bubble) or lost its footer (several), each with a
  // "Failed to add message" toast, and live the footer threw on the bubble
  // that held them. Their tests read the source for `esc(` and never ran it.
  const esc = uiModule.esc;
  const footer = document.createElement('div');
  footer.className = 'msg-footer';

  const actions = document.createElement('span');
  actions.className = 'msg-actions';

  // Define all available actions: { id, icon, title, className, handler }
  const allActions = [
    { id: 'copy', icon: COPY_ICON, title: 'Copy message', cls: 'footer-copy-btn', html: true, handler(e) {
      e.stopPropagation();
      const btn = e.currentTarget;
      uiModule.copyToClipboard(copyMessageText(msgElement));
      btn.innerHTML = CHECK_ICON;
      setTimeout(() => { btn.innerHTML = COPY_ICON; }, 1500);
    }},
    { id: 'edit', icon: '\u270E', title: 'Edit', cls: 'msg-action-btn', handler(e) {
      e.stopPropagation();
      if (window.chatModule?.editAIMessage) window.chatModule.editAIMessage(msgElement);
    }},
    { id: 'regen', icon: '\u21BB', title: 'Regenerate from here', cls: 'msg-action-btn', handler(e) {
      e.stopPropagation();
      if (window.chatModule?.regenerateFrom) window.chatModule.regenerateFrom(msgElement);
    }},
    { id: 'shorten', icon: '\u2702', title: 'Rewrite shorter', cls: 'msg-action-btn', handler(e) {
      e.stopPropagation();
      if (window.chatModule?.rewriteWith) window.chatModule.rewriteWith(msgElement, 'Rewrite your last response to be shorter and more concise. Keep the key information but cut the fluff.');
    }},
    { id: 'explain', icon: '?', title: 'Explain simpler', cls: 'msg-action-btn', handler(e) {
      e.stopPropagation();
      if (window.chatModule?.rewriteWith) window.chatModule.rewriteWith(msgElement, 'Explain your last response in simpler terms. Use plain language and short sentences.');
    }},
    // `B1530`: the drawn fork the new chat's row and header carry, not U+2ADD.
    { id: 'fork', icon: forkIcon({ size: 12 }), html: true, title: 'Fork', cls: 'msg-action-btn', handler(e) {
      e.stopPropagation();
      if (window.chatModule?.forkFrom) window.chatModule.forkFrom(msgElement);
    }},
    { id: 'delete', icon: '\u2715', title: 'Delete message', cls: 'msg-action-btn msg-delete-btn', handler(e) {
      e.stopPropagation();
      if (window.chatModule?.deleteMessage) window.chatModule.deleteMessage(msgElement);
    }},
  ];

  // Filter out unavailable actions (e.g. TTS when not enabled)
  const availableActions = allActions.filter(a => !a.available || a.available());

  // Determine which 3 to show: use recent order, fallback to defaults
  const recent = _getRecentActions();
  const defaults = ['copy', 'delete', 'fork'];
  const order = recent.length > 0 ? recent : defaults;
  const sorted = [...availableActions].sort((a, b) => {
    const ai = order.indexOf(a.id), bi = order.indexOf(b.id);
    if (ai >= 0 && bi >= 0) return ai - bi;
    if (ai >= 0) return -1;
    if (bi >= 0) return 1;
    return 0;
  });
  const visible = sorted.slice(0, _MAX_VISIBLE);
  const overflow = sorted.slice(_MAX_VISIBLE);

  // Render visible buttons
  function _addBtn(action, container) {
    const btn = _makeActionBtn(action.cls, action.title, action.html ? '' : action.icon, (e) => {
      _trackAction(action.id);
      action.handler(e);
    });
    if (action.html) btn.innerHTML = action.icon;
    btn.dataset.action = action.id;
    container.appendChild(btn);
  }

  // `B1736`. React stays first and out of the recents order: it is how the
  // person answers the reply, not a tool used on it.
  actions.appendChild(reactionsModule.reactButton(msgElement));
  visible.forEach(a => _addBtn(a, actions));

  // Overflow "···" button
  if (overflow.length > 0) {
    const moreBtn = document.createElement('button');
    moreBtn.className = 'msg-action-btn msg-more-btn';
    moreBtn.type = 'button';
    moreBtn.title = 'More actions';
    moreBtn.textContent = '\u00B7\u00B7\u00B7';
    moreBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      // Toggle overflow menu — close any existing one first (through its own
      // dismiss so the Escape registry entry goes with it).
      const existing = document.querySelector('.msg-overflow-menu');
      if (existing) {
        if (typeof existing._dismiss === 'function') existing._dismiss(); else existing.remove();
        if (existing._trigger === moreBtn) return;
      }

      const menu = document.createElement('div');
      menu.className = 'msg-overflow-menu';
      let closeMenu = () => menu.remove();
      overflow.forEach(a => {
        const item = document.createElement('button');
        item.className = 'msg-overflow-item';
        item.type = 'button';
        item.title = a.title;
        item.innerHTML = `<span class="overflow-icon">${a.icon}</span> ${a.title}`;
        item.addEventListener('click', (ev) => {
          ev.stopPropagation();
          _trackAction(a.id);
          closeMenu();
          a.handler(ev);
        });
        menu.appendChild(item);
      });
      menu._trigger = moreBtn;
      document.body.appendChild(menu);
      // Above the ··· button, flipped below near the window's top, and above
      // any open tool window (its own z-index sat under them).
      anchorFloat(moreBtn, menu, { side: 'top', align: 'start', gap: 4, keepWidth: false });
      // Close on outside click or Escape. The trigger button is treated as
      // "inside" so its own click toggles rather than double-fires.
      closeMenu = bindMenuDismiss(menu, () => menu.remove(), (ev) => !menu.contains(ev.target) && ev.target !== moreBtn);    });
    actions.appendChild(moreBtn);
  }

  // `B61`. Mirrors `LABELS` in `src/retrieval_engine.py`. Two copies because
  // one is Python and one is a browser, and a test pins them equal rather than
  // trusting that whoever adds an engine remembers both.
  const MEMORY_ENGINE_LABELS = {
    vector: 'semantic',
    keyword: 'keyword only',
    hybrid: 'semantic + keyword',
    exact: 'exact match',
    pinned: 'pinned',
  };

  // Memory-used indicator pill
  const mems = msgElement._memoriesUsed;
  if (mems && mems.length > 0) {
    const pill = document.createElement('button');
    pill.className = 'memory-used-pill';
    pill.type = 'button';
    const parts = memoryPillParts(mems);
    const degraded = memoryRecallDegraded(mems);
    pill.innerHTML = `<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-2px;margin-right:3px"><path d="M12 2a7 7 0 0 1 7 7c0 2.5-1.3 4.8-3.5 6-.3.2-.5.5-.5.9V18h-6v-2.1c0-.4-.2-.7-.5-.9C6.3 13.8 5 11.5 5 9a7 7 0 0 1 7-7z"/><path d="M9 18h6v1a3 3 0 0 1-6 0v-1z"/><path d="M12 2v7"/><path d="M8.5 6.5L12 9l3.5-2.5"/></svg><span class="memory-used-pill-text">${parts.join(', ')}</span>`;
    pill.title = mems.map(m => `[${MEMORY_ENGINE_LABELS[m.engine] || m.type}] ${m.text}`).join('\n')
      + (degraded ? '\n\nSemantic search did not run for this message — these were '
                  + 'matched on wording alone. The vector service may be unreachable.' : '');

    bindFooterPopover(pill, 'memory-used-detail', (detail, closeDetail) => {
      mems.forEach(m => {
        const row = document.createElement('div');
        row.className = 'memory-used-row';
        row.style.cursor = 'pointer';
        row.title = 'Click to open memory manager';
        // `B1576`. Each row opens its memory; from the keyboard too.
        row.tabIndex = 0;
        row.setAttribute('role', 'button');
        row.dataset.a11yActivatable = '1';
        const badge = document.createElement('span');
        badge.className = 'memory-used-badge ' + (m.type === 'pinned' ? 'pinned' : 'recalled');
        badge.textContent = m.type === 'pinned' ? '\u25CF' : '\u21BB';
        // `B61`. Per row, because a hybrid run finds some of these by index and
        // some by wording, and one label on the pill would claim the index
        // found both.
        badge.title = MEMORY_ENGINE_LABELS[m.engine] || '';
        const text = document.createElement('span');
        text.className = 'memory-used-text';
        text.textContent = m.text;
        row.appendChild(badge);
        row.appendChild(text);
        if (m.engine && m.engine !== 'pinned') {
          const eng = document.createElement('span');
          eng.className = 'memory-used-engine';
          eng.textContent = MEMORY_ENGINE_LABELS[m.engine] || m.engine;
          row.appendChild(eng);
        }
        // `P13-01`. The payload has carried `confidence` since the server half
        // landed and nothing read it, which is the unwired half `Law 13` is
        // about. Nothing at all for a memory that has none: a memory written
        // before the field existed, and one a person typed in, both read
        // `None`, and a pill reading `80%` over a record nobody assessed is
        // the `PandAtlas` failure this phase's preamble cites.
        const conf = memoryConfidencePill(m);
        if (conf) {
          const span = document.createElement('span');
          span.className = 'memory-used-confidence';
          span.textContent = conf.text;
          span.title = conf.title;
          row.appendChild(span);
        }
        // `P13-10`. The reason the scorer already wrote. It was on the wire
        // with the confidence and equally unread — and it is the one line that
        // answers *why this memory and not another*, which a reader asks
        // before they ask how sure anything was.
        if (m.reason) {
          const why = document.createElement('div');
          why.className = 'memory-used-why';
          why.textContent = m.reason;
          row.appendChild(why);
        }
        row.addEventListener('click', (ev) => {
          ev.stopPropagation();
          closeDetail();
          // `P13-10` put the id on the payload "so the panel can open the
          // memory the pill names rather than matching on text", and then
          // nothing passed it: this opened the window at whatever it last
          // showed. With an id it opens on the memory you clicked.
          const memModal = document.getElementById('memory-modal');
          if (memModal) memModal.classList.remove('hidden');
          if (m.id && window.memoryModule?.revealMemory) {
            try { window.memoryModule.revealMemory(m.id); } catch (_) {}
          }
        });
        detail.appendChild(row);
      });
    });

    footer.appendChild(pill);
  }

  // `P4-16`. Which skills the agent was shown. Up to a dozen procedures enter a
  // request and nothing said which — the loop knew all of it and emitted none.
  // Same footer, same popover mechanics, deliberately the same shape as the
  // memory pill beside it, because it answers the same kind of question.
  const skills = msgElement._skillsInjected;
  if (skills && skills.length > 0) {
    const pill = document.createElement('button');
    pill.className = 'skills-used-pill';
    pill.type = 'button';
    const taught = skills.filter(s => s.source === 'teacher-escalation').length;
    // `B1363`. "Shown" is two different claims and the pill made one of them.
    // A skill in the catalogue is a line the model was given; an *applied*
    // skill had its whole procedure pasted into the turn under "follow them
    // step by step". The second is what a person wants to know when the answer
    // is wrong, and nothing said it.
    const applied = skills.filter(s => s.applied).length;
    const label = skills.length === 1 ? '1 skill' : `${skills.length} skills`;
    pill.innerHTML = SKILL_PILL_ICON
      + `<span class="skills-used-pill-text">${esc(label)}</span>`;
    pill.title = skills
      .map(s => `${s.name}${s.category ? ` (${s.category})` : ''}${s.applied ? ' — applied' : ''}`)
      .join('\n');
    const parts = [`${label} available`];
    if (applied) parts.push(`${applied} applied`);
    if (taught) parts.push(`${taught} written by the teacher`);
    pill.setAttribute('aria-label', parts.join(', '));
    bindFooterPopover(pill, 'skills-used-detail', (detail, closeDetail) => {
      skills.forEach(s => {
        const row = document.createElement('div');
        row.className = 'skills-used-row';
        row.style.cursor = 'pointer';
        row.title = 'Open this skill';
        row.tabIndex = 0;                         // `B1576`, as the memory rows above
        row.setAttribute('role', 'button');
        row.dataset.a11yActivatable = '1';
        const badge = document.createElement('span');
        const teacherWritten = s.source === 'teacher-escalation';
        badge.className = 'skills-used-badge' + (teacherWritten ? ' taught' : '');
        badge.textContent = s.category || 'general';
        const text = document.createElement('span');
        text.className = 'skills-used-text';
        // The provenance the row asks for, stated rather than implied: a
        // procedure a teacher model wrote after a failure is not the same
        // claim as one the user wrote, and which teacher wrote it matters
        // when the answer turns out to be wrong.
        text.textContent = s.name
          + (s.status === 'draft' ? ' (draft)' : '')
          + (s.applied ? ' — applied' : '')
          + (teacherWritten && s.teacher_model ? ` — taught by ${s.teacher_model}` : '')
          + (teacherWritten && !s.teacher_model ? ' — teacher-written' : '');
        row.appendChild(badge);
        row.appendChild(text);
        row.addEventListener('click', (ev) => {
          ev.stopPropagation();
          closeDetail();
          // `P9-06`. Skills have their own window now; this opens it on the
          // skill the row names, rather than on the list one screen short of
          // it (Law 15).
          import('./skills.js').then(m => (m.openSkill || m.default?.openSkill)?.(s.name))
            .catch(() => {});
        });
        detail.appendChild(row);
      });
    });
    footer.appendChild(pill);
  }

  // `P4-18`. The turn was typed in chat mode and answered in agent mode. Six
  // places promote a turn and every one of them said so to a log file; the
  // person who typed it saw an agent thread appear and was told nothing —
  // and when a tool had been withheld, nothing said a tool had been withheld.
  const promotion = msgElement._autoEscalated;
  if (promotion && (promotion.reasons?.length || promotion.withheld?.length)) {
    const pill = document.createElement('button');
    pill.className = 'promoted-pill';
    pill.type = 'button';
    const withheld = promotion.withheld || [];
    pill.innerHTML = PROMOTED_ICON
      + `<span class="promoted-pill-text">${esc(
          withheld.length ? 'Promoted to Agent · tools withheld' : 'Promoted to Agent')}</span>`;
    pill.title = (promotion.reasons || []).join('\n') || 'Promoted to Agent';
    bindFooterPopover(pill, 'promoted-detail', (detail) => {
      const why = document.createElement('div');
      why.className = 'promoted-row';
      why.textContent = (promotion.reasons || []).length
        ? 'Answered in agent mode because ' + promotion.reasons.join('; ') + '.'
        : 'Answered in agent mode.';
      detail.appendChild(why);
      if (withheld.length) {
        const held = document.createElement('div');
        held.className = 'promoted-row promoted-withheld';
        // Named rather than counted. A model that could not do something
        // because a tool was taken away should not read as a model that could
        // not work out how.
        held.textContent = 'Withheld for this turn: ' + withheld.join(', ') + '.';
        detail.appendChild(held);
      }
    });
    footer.appendChild(pill);
  }

  // `P4-05`. Which models were tried, and what each one said. The chain was on
  // the wire from the first version of the fallback and exactly one field of it
  // reached a reader — `reason`, inside a six-second toast. A reply answered by
  // a model nobody selected could not say what happened to the one they did.
  const chain = msgElement._fallbackChain;
  if (chain && chain.answered_by) {
    const hops = fallbackChainHops(chain);
    const pill = document.createElement('button');
    pill.className = 'fallback-chain-pill';
    pill.type = 'button';
    pill.innerHTML = FALLBACK_ICON
      + `<span class="fallback-chain-pill-text">${esc(fallbackChainSummary(hops))}</span>`;
    pill.title = hops.map(h => h.label).join('  →  ');
    bindFooterPopover(pill, 'fallback-chain-detail', (detail) => {
      hops.forEach((hop) => {
        const row = document.createElement('div');
        row.className = 'fallback-chain-row' + (hop.ok ? ' answered' : '');
        row.textContent = hop.label;
        detail.appendChild(row);
      });
    });
    footer.appendChild(pill);
  }

  footer.appendChild(actions);
  return footer;
}

/**
 * `P4-05`. The fallback chain as a list of hops, newest last.
 *
 * `gpt-4o ✗502 → claude ✗429 → llama ✓`. The failures come off the wire with a
 * model and a status; the candidate that answered is the tail and is the only
 * one with no status, because it did not fail.
 *
 * A status of `502` from a model that "returned no substantive output" is not
 * an HTTP round trip that happened — the loop synthesises it — so it is shown
 * as the number the wire carries rather than dressed up as something it is not.
 */
export function fallbackChainHops(chain) {
  const failures = Array.isArray(chain && chain.failures) ? chain.failures : [];
  const hops = failures
    .filter((f) => f && f.model)
    .map((f) => ({
      model: String(f.model),
      status: f.status,
      ok: false,
      label: `${String(f.model)} ✗${f.status == null ? '?' : f.status}`,
    }));
  const answered = chain && chain.answered_by;
  if (answered) {
    hops.push({ model: String(answered), status: null, ok: true,
                label: `${String(answered)} ✓` });
  }
  return hops;
}

/** The pill's own label: how many were tried before one answered. */
export function fallbackChainSummary(hops) {
  const tried = (hops || []).filter((h) => !h.ok).length;
  if (!tried) return 'Fallback';
  return tried === 1 ? 'Fallback · 1 tried first' : `Fallback · ${tried} tried first`;
}

/**
 * The footer pill popover, once.
 *
 * `P4-16`. The memory pill grew ~50 lines of "measure the pill, flip above or
 * below depending on room, clamp to the viewport, dismiss on outside click or
 * Escape" and the skills pill needs exactly that. Two copies of viewport
 * arithmetic drift in the way `P4-01` documents at length, so it is one
 * function and each caller supplies only its own rows (`Law 14`).
 *
 * `buildRows(detail, close)` fills the popover. `close` is safe to call from a
 * row handler — it closes whichever popover is actually open.
 */
export function bindFooterPopover(pill, detailClass, buildRows) {
  pill.addEventListener('click', (e) => {
    e.stopPropagation();
    let detail = pill._openDetail || document.querySelector('.' + detailClass);
    if (detail) {
      if (typeof detail._dismiss === 'function') detail._dismiss();
      else { detail.remove(); pill._openDetail = null; }
      return;
    }
    detail = document.createElement('div');
    detail.className = detailClass;
    // Reassigned below once `bindMenuDismiss` returns its own closer; rows
    // capture the binding, not the value, so a row clicked after that point
    // still closes through the dismisser rather than around it.
    let closeDetail = () => { detail.remove(); pill._openDetail = null; };
    buildRows(detail, (...args) => closeDetail(...args));
    document.body.appendChild(detail);
    // Above the pill unless below has more room, inside the window, and above
    // any open tool window.
    anchorFloat(pill, detail, { side: 'top', align: 'start', gap: 8, keepWidth: false });
    pill._openDetail = detail;
    // Close on outside click or Escape (pill click toggles, so it's inside).
    closeDetail = bindMenuDismiss(
      detail,
      () => { detail.remove(); pill._openDetail = null; },
      (ev) => !detail.contains(ev.target) && ev.target !== pill,
    );
  });
  return pill;
}

/**
 * Create a footer row for a user message with action buttons (same system as AI footer).
 */
const _USER_ACTION_RECENTS_KEY = 'pantheon-user-actions-recent';

function _getUserRecentActions() {
  try { return JSON.parse(localStorage.getItem(_USER_ACTION_RECENTS_KEY) || '[]'); } catch { return []; }
}
function _trackUserAction(id) {
  let recent = _getUserRecentActions().filter(x => x !== id);
  recent.unshift(id);
  if (recent.length > 10) recent.length = 10;
  localStorage.setItem(_USER_ACTION_RECENTS_KEY, JSON.stringify(recent));
}

export function createUserMsgFooter(msgElement) {
  const footer = document.createElement('div');
  footer.className = 'msg-footer';

  const actions = document.createElement('span');
  actions.className = 'msg-actions';

  const allActions = [
    { id: 'edit', icon: '\u270E', title: 'Edit message', cls: 'msg-action-btn', handler(e) {
      e.stopPropagation();
      if (window.chatModule?.editUserMessage) window.chatModule.editUserMessage(msgElement);
    }},
    { id: 'delete', icon: '\u2715', title: 'Delete message', cls: 'msg-action-btn msg-delete-btn', handler(e) {
      e.stopPropagation();
      if (window.chatModule?.deleteMessage) window.chatModule.deleteMessage(msgElement);
    }},
    { id: 'copy', icon: COPY_ICON, title: 'Copy message', cls: 'footer-copy-btn', html: true, handler(e) {
      e.stopPropagation();
      const btn = e.currentTarget;
      uiModule.copyToClipboard(msgElement.querySelector('.body')?.textContent || '');
      btn.innerHTML = CHECK_ICON;
      setTimeout(() => { btn.innerHTML = COPY_ICON; }, 1500);
    }},
    { id: 'resend', icon: '\u21BB', title: 'Resend message', cls: 'msg-action-btn', handler(e) {
      e.stopPropagation();
      if (window.chatModule?.resendUserMessage) window.chatModule.resendUserMessage(msgElement);
    }},
  ];

  const recent = _getUserRecentActions();
  const defaults = ['edit', 'delete', 'copy'];
  const order = recent.length > 0 ? recent : defaults;
  const sorted = [...allActions].sort((a, b) => {
    const ai = order.indexOf(a.id), bi = order.indexOf(b.id);
    if (ai >= 0 && bi >= 0) return ai - bi;
    if (ai >= 0) return -1;
    if (bi >= 0) return 1;
    return 0;
  });
  const visible = sorted.slice(0, _MAX_VISIBLE);
  const overflow = sorted.slice(_MAX_VISIBLE);

  visible.forEach(a => {
    const btn = _makeActionBtn(a.cls, a.title, a.html ? '' : a.icon, (ev) => {
      _trackUserAction(a.id);
      a.handler(ev);
    });
    if (a.html) btn.innerHTML = a.icon;
    btn.dataset.action = a.id;
    actions.appendChild(btn);
  });

  if (overflow.length > 0) {
    const moreBtn = document.createElement('button');
    moreBtn.className = 'msg-action-btn msg-more-btn';
    moreBtn.type = 'button';
    moreBtn.title = 'More actions';
    moreBtn.textContent = '\u00B7\u00B7\u00B7';
    moreBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      const existing = document.querySelector('.msg-overflow-menu');
      if (existing) {
        if (typeof existing._dismiss === 'function') existing._dismiss(); else existing.remove();
        if (existing._trigger === moreBtn) return;
      }

      const menu = document.createElement('div');
      menu.className = 'msg-overflow-menu';
      let closeMenu = () => menu.remove();
      overflow.forEach(a => {
        const item = document.createElement('button');
        item.className = 'msg-overflow-item';
        item.type = 'button';
        item.title = a.title;
        item.innerHTML = `<span class="overflow-icon">${a.icon}</span> ${a.title}`;
        item.addEventListener('click', (ev) => {
          ev.stopPropagation();
          _trackUserAction(a.id);
          closeMenu();
          a.handler(ev);
        });
        menu.appendChild(item);
      });
      menu._trigger = moreBtn;
      document.body.appendChild(menu);
      anchorFloat(moreBtn, menu, { side: 'top', align: 'start', gap: 4, keepWidth: false });
      closeMenu = bindMenuDismiss(menu, () => menu.remove(), (ev) => !menu.contains(ev.target) && ev.target !== moreBtn);    });
    actions.appendChild(moreBtn);
  }

  footer.appendChild(actions);
  return footer;
}

/**
 * Display performance metrics for a message.
 */
/**
 * `P4-22`. Prompt-cache read/write and the hit ratio, in Message Stats.
 *
 * The two counts were pulled out of the provider's stream, written to a
 * `logger.info` and dropped. A cached input token costs roughly a tenth of a
 * fresh one, so a run whose stable prefix stopped being cacheable gets an order
 * of magnitude more expensive **with no visible change at all** — which is the
 * row's reason for calling this the single biggest lever on real cost.
 *
 * Nothing is drawn when the provider did not report it. A local llama.cpp has
 * no prompt cache, and a row reading "Cache 0%" there would be a claim about a
 * mechanism that does not exist rather than a measurement of one that does.
 */
export function promptCacheRows(metrics) {
  const m = metrics || {};
  const read = Number(m.cache_read_tokens);
  const write = Number(m.cache_write_tokens);
  if (!Number.isFinite(read) || !Number.isFinite(write) || (!read && !write)) return '';
  const ratio = Number(m.cache_hit_ratio);
  const pct = Number.isFinite(ratio) ? `${Math.round(ratio * 1000) / 10}%` : 'n/a';
  return `<div><span class="ctx-label">Cache</span> ${pct} hit`
    + ` (${read.toLocaleString()} read, ${write.toLocaleString()} written)</div>`;
}

/** A duration a person can read at the magnitude it actually has. */
function _durationStr(ms) {
  const n = Number(ms);
  if (!Number.isFinite(n) || n <= 0) return '';
  return n < 1000 ? `${Math.round(n)}ms` : `${(n / 1000).toFixed(2)}s`;
}

/** A tokens-per-second figure, at a precision that does not invent digits. */
function _rateStr(value) {
  const n = Number(value);
  if (!Number.isFinite(n) || n <= 0) return '';
  return `${n >= 100 ? Math.round(n).toLocaleString() : n.toFixed(1)} tok/s`;
}

function _posInt(value) {
  const n = Number(value);
  return Number.isFinite(n) && n > 0 ? Math.round(n) : 0;
}

/**
 * `P4-14`. The two phases of generating an answer, as two rows.
 *
 * The Speed row was `${tps} tok/s` and nothing else, which is a single number
 * standing for two different measurements of two different things. **Prefill**
 * is the model reading what you sent; **decode** is the model writing the
 * reply. A 40ms prefill and a 4s one produced the identical card at the
 * identical 78 tok/s, so the one figure that grows with the size of your
 * conversation was the one the surface could not show.
 *
 * `tps_source` decides the word beside the decode rate and it is the row:
 * `backend` means llama.cpp's own `timings` block measured it, `computed` means
 * this is tokens divided by wall clock and therefore reads low, because the
 * wall clock includes the prefill and the overhead. "measured" and "estimated"
 * are what those two mean to a person, and the surface has never said which one
 * it was showing.
 *
 * Each figure is drawn exactly when a backend reported it — the absence
 * contract `P4-22`'s cache counters set, for the same reason. `prefill_ms: 0`
 * on a cloud API would read as an instantaneous prefill rather than as a
 * backend that does not say, so an unreported prefill says *not reported*
 * rather than drawing a zero.
 *
 * Returns markup and takes only numbers and a two-member enum, none of which
 * reaches it from a user or a document.
 */
export function speedRows(metrics) {
  const m = metrics || {};
  const line = (label, value, tag) => `<div><span class="ctx-label">${label}</span> ${value}`
    + (tag ? ` <span class="ctx-measure">${tag}</span>` : '') + '</div>';
  const sub = (text) => `<div class="ctx-sub">${text}</div>`;

  const out = [];

  // ── Prefill: reading the prompt ──
  const prefillRate = _rateStr(m.prefill_tps);
  const prefillMs = _durationStr(m.prefill_ms);
  const prefillTokens = _posInt(m.prefill_tokens);
  const prefillQuotient = [
    prefillTokens ? `${prefillTokens.toLocaleString()} tokens` : '',
    prefillMs ? `in ${prefillMs}` : '',
  ].filter(Boolean).join(' ');
  if (prefillRate) {
    out.push(line('Prefill', prefillRate, 'measured'));
    out.push(sub(`reading your prompt${prefillQuotient ? ` — ${prefillQuotient}` : ''}`));
  } else if (prefillQuotient) {
    out.push(line('Prefill', prefillQuotient, 'measured'));
    out.push(sub('reading your prompt'));
  } else {
    out.push(line('Prefill', 'not reported'));
    out.push(sub('reading your prompt — this backend does not measure it'));
  }

  // ── Decode: writing the answer ──
  const tps = m.tokens_per_second;
  const decodeRate = tps != null && tps !== 'undefined' ? _rateStr(tps) : '';
  const backendTimed = m.tps_source === 'backend';
  const decodeMs = _durationStr(m.decode_ms);
  const decodeTokens = _posInt(m.decode_tokens);
  const decodeQuotient = [
    decodeTokens ? `${decodeTokens.toLocaleString()} tokens` : '',
    decodeMs ? `in ${decodeMs}` : '',
  ].filter(Boolean).join(' ');
  if (decodeRate) {
    out.push(line('Decode', decodeRate, backendTimed ? 'measured' : 'estimated'));
    out.push(sub(backendTimed
      ? `writing the answer${decodeQuotient ? ` — ${decodeQuotient}` : ''}`
      : 'writing the answer — from the wall clock, so it reads low'));
  } else {
    out.push(line('Decode', 'not reported'));
    out.push(sub('writing the answer'));
  }

  return out.join('\n');
}

/** A server-measured duration as the popup prints it, or '' for anything that
 *  is not one. */
function _secondsStr(value) {
  if (value === null || value === undefined || value === '' || typeof value === 'boolean') return '';
  const n = Number(value);
  if (!Number.isFinite(n) || n < 0) return '';
  return `${Math.round(n * 100) / 100}s`;
}

/**
 * `B905`. *Time*, *Prep* and *Model wait*, each saying which clock it is on.
 *
 * The three were printed as bare figures, Time first, as though Time contained
 * the other two. It does not. The agent loop starts `total_start` — the clock
 * `response_time` and the model's wait are read on — *after* the four prep steps
 * have finished, so Prep and Time are two windows side by side, and Model wait
 * is the first stretch of Time. On a turn with no prep figure (a chat turn) Time
 * is the only one of the three, and it stands alone as it always has.
 *
 * Model wait is drawn only when the loop measured it (`B905`: absent when the
 * model sent nothing back), never as a `0` that would read as instant. Returns
 * markup built from numbers only.
 */
export function timingRows(metrics) {
  const m = metrics || {};
  const line = (label, value) => `<div><span class="ctx-label">${label}</span> ${value}</div>`;
  const sub = (text) => `<div class="ctx-sub">${text}</div>`;
  const time = _secondsStr(m.response_time);
  const prep = _secondsStr(m.agent_prep_time);
  const wait = _secondsStr(m.agent_model_wait_time);
  const out = [];
  if (!prep) {
    if (time) out.push(line('Time', time));
    return out.join('\n');
  }
  out.push(line('Prep', prep), sub('getting the request ready, before the model was asked'));
  if (wait) out.push(line('Model wait', wait), sub("from the end of prep to the model's first token or tool call"));
  if (time) out.push(line('Time', time), sub('from the end of prep to the end of the reply'));
  return out.join('\n');
}

/**
 * `P4-07`. One line per Agent round: which model answered it, what it spent,
 * how fast it was and what it cost.
 *
 * `_usage_bucket` (`src/agent_loop.py`) has carried every one of those fields
 * per round since before this wave, and `_metricsBillableCost` — four lines
 * above, walking this same array — was the tree's only consumer: it prices each
 * round on the route that answered it and returns **one float**, throwing every
 * round's attribution away inside the loop that read it. A four-round turn that
 * fell back from a local model to a paid one showed a single cost and a single
 * model name, and there was no way to ask which round was which.
 *
 * Built as DOM rather than markup because `model` and `endpoint_label` are
 * strings chosen by whoever configured the endpoint, and this popup is
 * assembled with `innerHTML`.
 *
 * Drawn only for a turn that actually had rounds to tell apart. One bucket says
 * nothing the Model and token rows above do not already say, and a block that
 * repeats its own summary is noise a reader learns to skip.
 */
function buildRoundBreakdown(metrics, fallbackModel, selectedEndpointUrl) {
  const buckets = Array.isArray(metrics.usage_buckets) ? metrics.usage_buckets : [];
  const rounds = buckets.filter((b) => b && typeof b === 'object');
  if (rounds.length < 2) return null;

  const box = document.createElement('div');
  box.className = 'ctx-rounds';

  const title = document.createElement('div');
  title.className = 'ctx-rounds-title';
  title.textContent = `Rounds (${rounds.length})`;
  box.appendChild(title);

  const caption = document.createElement('div');
  caption.className = 'ctx-sub';
  caption.textContent = 'each one a separate call — the totals above are their sum';
  box.appendChild(caption);

  rounds.forEach((bucket, index) => {
    const row = document.createElement('div');
    row.className = 'ctx-round';

    const number = document.createElement('span');
    number.className = 'ctx-round-n';
    number.textContent = String(_posInt(bucket.round) || index + 1);
    row.appendChild(number);

    const name = document.createElement('span');
    name.className = 'ctx-round-model';
    const roundModel = String(bucket.model || fallbackModel || 'Unknown');
    name.textContent = roundModel.split('/').pop();
    row.appendChild(name);

    const tokens = document.createElement('span');
    tokens.className = 'ctx-round-tokens';
    const inTok = _posInt(bucket.input_tokens);
    const outTok = _posInt(bucket.output_tokens);
    tokens.textContent = `${inTok.toLocaleString()} in / ${outTok.toLocaleString()} out`
      + (bucket.usage_source === 'real' ? '' : '~');
    row.appendChild(tokens);

    const speed = document.createElement('span');
    speed.className = 'ctx-round-speed';
    // The per-round decode speed, present only when a backend measured THIS
    // round — `backend_gen_tps` used to be one variable every round overwrote,
    // so the turn reported the last round's speed as its own.
    speed.textContent = _rateStr(bucket.gen_tps) || '—';
    row.appendChild(speed);

    const price = document.createElement('span');
    price.className = 'ctx-round-cost';
    const roundCost = _billableCost(
      roundModel, inTok, outTok, bucket.endpoint_cost_tracked, selectedEndpointUrl,
    );
    price.textContent = roundCost === null
      ? 'not billed'
      : `$${roundCost < 0.01 ? roundCost.toFixed(4) : roundCost.toFixed(3)}`;
    row.appendChild(price);

    // The route's own name, where there is one: two rounds on the same model
    // served by two different endpoints are two different bills.
    const label = bucket.endpoint_label ? String(bucket.endpoint_label) : '';
    row.title = label ? `Round ${number.textContent} · ${roundModel} · ${label}` : `Round ${number.textContent} · ${roundModel}`;
    box.appendChild(row);
  });

  return box;
}

export function displayMetrics(messageElement, metrics) {
  messageElement
    .querySelectorAll('.response-metrics, .metrics-divider, .ctx-divider, .ctx-ring')
    .forEach((el) => el.remove());

  const metricsContainer = document.createElement('span');
  metricsContainer.className = 'response-metrics';
  // `B1576`. Pressing the timings opens the reply's cost and context; from the
  // keyboard too (`a11y.js`'s delegated activation).
  metricsContainer.tabIndex = 0;
  metricsContainer.setAttribute('role', 'button');
  metricsContainer.dataset.a11yActivatable = '1';

  const responseTime = metrics.response_time;
  const inputTokens = Number(metrics.input_tokens) || 0;
  const outputTokens = Number(metrics.output_tokens) || 0;
  const tps = metrics.tokens_per_second;
  const isReal = metrics.usage_source === 'real';
  const ctxPct = Number.isFinite(Number(metrics.context_percent ?? NaN)) ? Number(metrics.context_percent) : undefined;
  const model = String(metrics.model || 'Unknown');
  // `P4-06`. The turn stopped rather than finished. Written at three sites —
  // `src/agent_loop.py`'s direct and agent terminals and `chat_terminal` in
  // `routes/chat_routes.py` — onto the same envelope `save_assistant_response`
  // stores, so it is on the reload as well as on the wire. Nothing in
  // `static/**` read either key, and a failed turn's footer was the same shape,
  // the same words and the same styling as a successful one.
  const failed = metrics.failed === true;
  const failure = (metrics.failure && typeof metrics.failure === 'object')
    ? metrics.failure : {};
  const failureMessage = typeof failure.message === 'string' ? failure.message.trim() : '';
  const failureStatus = failure.status;
  const cost = _metricsBillableCost(
    metrics,
    model,
    inputTokens,
    outputTokens,
  );

  // Nothing useful to show — bail out (only if ALL metrics are missing).
  // A failed turn is never nothing: the footer is the only place that says the
  // answer above it stopped early, so it draws even when every figure is absent.
  if (!failed && !responseTime && !inputTokens && !outputTokens && tps == null && !ctxPct) return;

  // Rendering can occur when metrics arrive and again after [DONE]. The
  // ledger mutation is idempotent for that shared payload.
  recordSessionMetricsCost(metrics);

  // Keep token counts in the Message Stats popup; the footer should stay slim.
  const costStr0 = cost !== null ? `$${cost < 0.01 ? cost.toFixed(4) : cost.toFixed(3)}` : null;
  // `P23-04` (CHAT-U-17). A speed is said as a whole number ("615 tok/s",
  // not "615.32"), and not at all for a reply too short to have one — a
  // three-word placeholder read "1331.59 tok/s". The exact figure stays in
  // the Message Stats popup.
  const tpsNum = Number(tps);
  const hasTps = tps != null && tps !== 'undefined' && Number.isFinite(tpsNum) && tpsNum > 0
    && !(outputTokens && outputTokens < 20);
  const metricsLabel = hasTps
    ? `${Math.round(tpsNum).toLocaleString()} tok/s`
    : costStr0
      ? costStr0
      : responseTime != null
        ? `${responseTime}s`
        : '';
  if (!failed && !metricsLabel) return;
  // `P4-06`. The state, in a word, before any figure. A reader who never opens
  // the popup still learns that the answer above them is a fragment — the word
  // carries it, not the colour, so it survives greyscale, a colour-blind reader
  // and a screen reader, which is the standard `P7-06`'s effect ladder set on
  // the card above.
  if (failed) {
    metricsContainer.classList.add('response-metrics-failed');
    metricsContainer.textContent = metricsLabel ? `Stopped · ${metricsLabel}` : 'Stopped';
  } else {
    metricsContainer.textContent = metricsLabel;
  }
  metricsContainer.style.cursor = 'pointer';
  metricsContainer.title = failed
    ? (failureMessage
      ? `This answer stopped early: ${failureMessage} — click for details`
      : 'This answer stopped early — click for details')
    : 'Click for details';
  const metricsDivider = document.createElement('span');
  metricsDivider.className = 'metrics-divider';
  metricsDivider.textContent = ' | ';
  metricsDivider.style.color = 'var(--color-muted-alt)';
  metricsDivider.style.pointerEvents = 'none';
  metricsContainer.addEventListener('click', (e) => {
    e.stopPropagation();
    document.querySelectorAll('.ctx-popup').forEach(p => { if (typeof p._dismiss === 'function') p._dismiss(); else p.remove(); });

    const costStr = cost !== null ? `$${cost < 0.01 ? cost.toFixed(4) : cost.toFixed(3)}` : '';
    const costRows = costStr ? `<div><span class="ctx-label">Cost</span> ${costStr}</div>` : '';
    const totalTok = inputTokens + outputTokens;
    const ctxColor = ctxPct >= 85 ? 'var(--red, #e06c75)' : ctxPct >= 70 ? '#ff9900' : 'var(--color-muted-alt, #6b7280)';
    const prepBreakdown = metrics.agent_prep_breakdown || null;
    // `P4-08`. The breakdown in the words the live prep line used while it
    // ran, from the one table — this printed the raw keys (`tool_selection:
    // 0.84s`), so the same four figures had two names depending on when you
    // looked. Escaped: the keys and values come out of stored metadata.
    const prepDetails = prepBreakdownRows(prepBreakdown)
      .map((row) => `${uiModule.esc(row.label)} ${uiModule.esc(row.value)}`)
      .join('<br>');

    // Session total cost
    let sessionCostStr = '';
    const sc = getSessionCost();
    if (costStr && sc > 0) {
      sessionCostStr = `<div><span class="ctx-label">Chat</span> $${sc < 0.01 ? sc.toFixed(4) : sc.toFixed(3)}</div>`;
    }

    const popup = document.createElement('div');
    popup.className = 'ctx-popup';
    // The heading is a real node rather than the first line of the template
    // below, so the two blocks `P4-06` and `P4-07` build out of `textContent`
    // have somewhere to be inserted *relative to*. Index arithmetic against a
    // template whose row count varies with the payload is how a block ends up
    // above the title on one turn and below the cache row on the next.
    const heading = document.createElement('div');
    heading.className = 'ctx-popup-title';
    heading.textContent = 'Message Stats';
    popup.appendChild(heading);
    const rows = document.createElement('div');
    rows.className = 'ctx-popup-rows';
    popup.appendChild(rows);
    rows.innerHTML = `
      <div><span class="ctx-label">Model</span> ${uiModule.esc(model.split('/').pop())}</div>
      <div><span class="ctx-label">Input</span> ${inputTokens.toLocaleString()} tokens${isReal ? '' : '~'}</div>
      <div><span class="ctx-label">Output</span> ${outputTokens.toLocaleString()} tokens${isReal ? '' : '~'}</div>
      <div><span class="ctx-label">Total</span> ${totalTok.toLocaleString()} tokens</div>
      ${promptCacheRows(metrics)}
      ${speedRows(metrics)}
      ${timingRows(metrics)}
      ${costRows}
      ${sessionCostStr}
      ${prepDetails ? `<div style="margin-top:6px;padding-top:6px;border-top:1px solid var(--border);font-size:0.85em;opacity:0.8;">
        <div style="font-weight:600;margin-bottom:4px;color:var(--fg);">Agent prep</div>
        ${prepDetails}
      </div>` : ''}
      ${ctxPct !== undefined && ctxPct > 0 ? `<div style="margin-top:6px;padding-top:6px;border-top:1px solid var(--border);">
        <span class="ctx-label">Context</span> <span style="color:${ctxColor};font-weight:600;">${ctxPct}%</span> used
      </div>` : ''}
      ${isReal ? '' : '<div style="margin-top:4px;font-size:0.8em;opacity:0.4;">~ estimated token count</div>'}
    `;

    // `P4-06`. What went wrong, in the server's own words, at the top of the
    // popup because it is the only thing here that is news. The HTTP status is
    // the half a person can act on — a 429 is "wait", a 502 is "the endpoint",
    // a 400 is "the request" — and it existed nowhere on any surface.
    //
    // Built as a node and inserted rather than interpolated: `failure.message`
    // is a sentence from a provider and this popup is assembled with
    // `innerHTML`.
    if (failed) {
      const failureBox = document.createElement('div');
      failureBox.className = 'ctx-failed';
      const headline = document.createElement('div');
      headline.className = 'ctx-failed-headline';
      headline.textContent = failureStatus
        ? `Stopped — HTTP ${failureStatus}`
        : 'Stopped before it finished';
      failureBox.appendChild(headline);
      if (failureMessage) {
        const detail = document.createElement('div');
        detail.className = 'ctx-failed-message';
        detail.textContent = failureMessage;
        failureBox.appendChild(detail);
      }
      popup.insertBefore(failureBox, rows);
    }

    // `P4-07`. Per-round attribution, under the turn's own totals.
    const roundBreakdown = buildRoundBreakdown(metrics, model);
    if (roundBreakdown) popup.appendChild(roundBreakdown);

    document.body.appendChild(popup);
    // Above the metrics unless below has more room, inside the window, and
    // above any open tool window (its own z-index sat under them).
    anchorFloat(metricsContainer, popup, { side: 'top', align: 'start', gap: 8, keepWidth: false });

    bindMenuDismiss(popup, () => popup.remove());
  });

  // Store real context length for model info popup
  if (metrics.context_length && metrics.model) {
    if (!window._realContextLengths) window._realContextLengths = {};
    window._realContextLengths[metrics.model] = metrics.context_length;
  }

  // Context usage ring
  let ctxRing = null;
  const ctxLen = Number(metrics.context_length) || 0;
  // `P23-04` (CHAT-U-17): no grey "0%" wheel under every short reply — the
  // composer's wheel is the window; this one shows only when it says something.
  if (ctxPct !== undefined && Math.round(ctxPct) >= 1) {
    const r = 6, stroke = 1.5;
    const circ = 2 * Math.PI * r;
    const fill = circ * (ctxPct / 100);
    const ctxColor = ctxPct >= 85 ? 'var(--red, #e06c75)' : ctxPct >= 70 ? '#ff9900' : 'var(--green, #98c379)';
    ctxRing = document.createElement('span');
    ctxRing.className = 'ctx-ring';
    ctxRing.title = `${ctxPct}% context used — click for details`;
    ctxRing.style.cursor = 'pointer';
    ctxRing.style.setProperty('--ctx-color', ctxColor);
    ctxRing.innerHTML = `<svg width="14" height="14" viewBox="0 0 14 14">
      <circle cx="7" cy="7" r="${r}" fill="none" stroke="var(--border, #333)" stroke-width="${stroke}" opacity="0.3"/>
      <circle cx="7" cy="7" r="${r}" fill="none" stroke="var(--ctx-stroke)" stroke-width="${stroke}"
        stroke-dasharray="${fill} ${circ - fill}" stroke-dashoffset="${circ * 0.25}"
        stroke-linecap="round" transform="rotate(-90 7 7)"/>
    </svg><span class="ctx-ring-pct">${Math.round(ctxPct)}%</span>`;

    ctxRing.addEventListener('click', (e) => {
      e.stopPropagation();
      document.querySelectorAll('.ctx-detail-popup').forEach(p => { if (typeof p._dismiss === 'function') p._dismiss(); else p.remove(); });

      const usedTokens = inputTokens || 0;
      const totalCtx = ctxLen || 0;
      const modelShort = uiModule.esc(model.split('/').pop());
      const fmtNum = n => n ? n.toLocaleString() : '?';

      const popup = document.createElement('div');
      popup.className = 'ctx-detail-popup';
      popup.innerHTML = `
        <div style="font-weight:600;margin-bottom:8px;color:var(--fg);">Context Window</div>
        <div class="ctx-bar-wrap">
          <div class="ctx-bar-fill" style="width:${Math.min(ctxPct, 100)}%;background:${ctxColor};"></div>
        </div>
        <div style="display:flex;justify-content:space-between;font-size:0.75rem;margin-top:4px;opacity:0.6;">
          <span>${fmtNum(usedTokens)} used</span>
          <span>${fmtNum(totalCtx)} total</span>
        </div>
        <div style="margin-top:8px;font-size:0.8rem;">
          <div><span class="ctx-label">Model</span> ${modelShort}</div>
          <div><span class="ctx-label">Usage</span> <span style="color:${ctxColor};font-weight:600;">${ctxPct}%</span></div>
          <div><span class="ctx-label">Window</span> ${fmtNum(totalCtx)} tokens</div>
        </div>
        ${ctxPct >= 70 ? `<button class="ctx-compact-btn" title="Summarize older messages to free up context">Compact context</button>` : ''}
      `;

      const compactBtn = popup.querySelector('.ctx-compact-btn');
      if (compactBtn) {
        compactBtn.addEventListener('click', async (e) => {
          e.stopPropagation();
          const sid = window.sessionModule && window.sessionModule.getCurrentSessionId();
          if (!sid) return;
          popup.remove();

          // Add a spinner bubble at the bottom of chat
          const chatBox = document.getElementById('chat-history');
          if (!chatBox) return;
          const compactMsg = document.createElement('div');
          compactMsg.className = 'msg msg-ai';
          const compactRole = document.createElement('div');
          compactRole.className = 'role';
          compactRole.textContent = 'Pantheon';
          const compactBody = document.createElement('div');
          compactBody.className = 'body';
          compactBody.innerHTML = 'Compacting context <span class="compact-wave">▁▂▃▅▂▁</span>';
          compactMsg.appendChild(compactRole);
          compactMsg.appendChild(compactBody);
          chatBox.appendChild(compactMsg);
          chatBox.scrollTop = chatBox.scrollHeight;

          // Animate the wave
          const waveFrames = ['▁▂▃▅▂▁', '▂▃▅▃▂▁', '▃▅▃▂▁▂', '▅▃▂▁▂▃', '▃▂▁▂▃▅', '▂▁▂▃▅▃'];
          let frame = 0;
          const waveEl = compactBody.querySelector('.compact-wave');
          const waveInterval = setInterval(() => {
            frame = (frame + 1) % waveFrames.length;
            if (waveEl) waveEl.textContent = waveFrames[frame];
          }, 150);

          try {
            const res = await fetch(window.location.origin + '/api/session/' + sid + '/compact', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
            });
            clearInterval(waveInterval);
            if (res.ok) {
              const data = await res.json();
              // Reload session — the compacted history will show
              if (window.sessionModule) await window.sessionModule.selectSession(sid);
              // Scroll to the compacted message (first msg with compacted metadata)
              setTimeout(() => {
                // `B1214`: by its flag, whatever its words say.
                const marker = compactMarkerIn(document.getElementById('chat-history'));
                if (marker) marker.scrollIntoView({ behavior: scrollBehavior(), block: 'center' });
              }, 200);
            } else {
              let detail = 'Compaction failed. Try again later.';
              try {
                const err = await res.json();
                if (err.detail) detail = err.detail;
              } catch {}
              compactBody.textContent = detail;
              compactBody.style.color = 'var(--red)';
            }
          } catch (err) {
            clearInterval(waveInterval);
            console.warn('compact failed:', err);
            compactBody.innerHTML = '<span style="color:var(--red);">Compaction failed: ' + uiModule.esc(String(err.message)) + '</span>';
          }
        });
      }

      const rect = ctxRing.getBoundingClientRect();
      popup.style.visibility = 'hidden';
      document.body.appendChild(popup);
      popup.style.zIndex = String(topPortalZ());   // `P3-24`
      const pr = popup.getBoundingClientRect();
      // Position above the ring, right-aligned
      popup.style.left = Math.max(8, rect.right - pr.width) + 'px';
      const spaceAbove = rect.top;
      if (spaceAbove >= pr.height + 8) {
        popup.style.top = (rect.top - pr.height - 8) + 'px';
      } else {
        popup.style.top = (rect.bottom + 8) + 'px';
      }
      popup.style.visibility = '';

      bindMenuDismiss(popup, () => popup.remove(), (ev) => !popup.contains(ev.target) && ev.target !== ctxRing && !ctxRing.contains(ev.target));
    });
  }

  let footer = messageElement.querySelector('.msg-footer');
  if (!footer) {
    footer = createMsgFooter(messageElement);
    if (messageElement.classList?.contains('agent-thread')) {
      footer.classList.add('agent-thread-footer');
    }
    messageElement.appendChild(footer);
  }
  if (footer) {
    const actions = footer.querySelector('.msg-actions');
    if (actions) {
      footer.insertBefore(metricsDivider, actions);
      footer.insertBefore(metricsContainer, metricsDivider);
    } else {
      footer.appendChild(metricsContainer);
      footer.appendChild(metricsDivider);
    }
    if (ctxRing) {
      const ctxDiv = document.createElement('span');
      ctxDiv.textContent = ' | ';
      ctxDiv.style.color = 'var(--color-muted-alt)';
      ctxDiv.style.pointerEvents = 'none';
      ctxDiv.className = 'ctx-divider';
      footer.appendChild(ctxDiv);
      footer.appendChild(ctxRing);
    }
  } else {
    messageElement.appendChild(metricsContainer);
    if (ctxRing) messageElement.appendChild(ctxRing);
  }

  if (uiModule) uiModule.scrollHistory();
}

/** Remove any unanswered multiple-choice cards currently in the chat. */
export function removeAskUserCards(root) {
  const scope = root || document.getElementById('chat-history') || document;
  scope.querySelectorAll('.ask-user-card').forEach((node) => node.remove());
}

// While a choice card is visible, let plain 1–3 activate the corresponding
// rendered option. Reuse the option's click path so the question keeps its
// existing submission semantics. Tool approval cards are excluded: that card
// exists to make consent deliberate after untrusted context influenced the
// run, and its first option is the widest grant, so a stray digit must not
// answer it.
function _handleAskUserShortcut(event) {
  if (
    event.defaultPrevented
    || event.repeat
    || event.isComposing
    || event.ctrlKey
    || event.altKey
    || event.metaKey
    || event.shiftKey
  ) return;
  if (!/^[1-3]$/.test(event.key)) return;

  const target = event.target;
  if (target?.closest?.('input, textarea, select, [contenteditable="true"]')) return;

  const focusedCard = document.activeElement?.closest?.('.ask-user-card') || null;
  const mainCard = document.querySelector('#chat-history .ask-user-card');
  const compareCards = document.querySelectorAll('.compare-pane .ask-user-card');
  const card = focusedCard || mainCard || (compareCards.length === 1 ? compareCards[0] : null);
  if (!card) return;
  if (card.dataset.askUserKind === 'tool_approval') return;
  const option = card.querySelectorAll('.ask-user-option')[Number(event.key) - 1];
  if (!option || option.disabled) return;

  event.preventDefault();
  option.click();
}

document.addEventListener('keydown', _handleAskUserShortcut);

/**
 * The keys `describe_effects()` puts on the wire, spelled once.
 *
 * Listed rather than pattern-matched on the `effect` prefix: a future field
 * that happens to start with those seven letters would be copied onto an
 * approval payload by accident, and this list is short enough to keep honest.
 */
const EFFECT_PRESENTATION_KEYS = [
  'effect', 'effects', 'effect_label', 'effect_labels',
  'effect_severity', 'effect_band',
];

/**
 * Split an approval payload into the effect presentation it was handed.
 *
 * `describe_effects()` (`src/tool_capabilities.py`) ranks the effects and
 * resolves the English once, beside the taxonomy it ranks. Neither the ranking
 * nor the phrases are repeated here. A JS copy of either is a second home for
 * one ordering and it drifts the first time the enum grows, which is how the
 * same action ends up reading as harmless on one surface and severe on the
 * other. What arrives is drawn in the order it arrives; what does not arrive is
 * not invented.
 *
 * Where it arrives from, corrected 2026-08-29 after refutation. The earlier
 * version of this comment said the sealed record "cannot carry more — the seal
 * is a control that never lifts", and that was wrong in a way worth recording,
 * because it is why three surfaces shipped this card unranked. The seal hashes
 * `_binding_payload`, a server-side dict; `public_payload()` is a derived view
 * that is never read back as authority, so it *can* carry the presentation and
 * now does. That is why the phrases arrive as siblings of `action` on the
 * payload itself and every producer of this card gets them — the chat loop, the
 * compare pane, the background monitor and a card rebuilt from history alike.
 *
 * `action.effects` stays alphabetical because *that* list is sealed; the ranked
 * one beside it is not. When only the sealed list arrives — a session saved
 * before this landed — the card shows those values as the machine identifiers
 * they are rather than inventing words for them.
 */
function approvalEffects(aq) {
  const action = (aq && aq.action) || {};
  const dressed = aq
    && (aq.effect_label || Array.isArray(aq.effect_labels) || aq.effect_band);
  const wire = dressed ? aq : action;
  const clean = (list) => (Array.isArray(list) ? list : [list])
    .map((v) => String(v == null ? '' : v).trim())
    .filter(Boolean);
  return {
    labels: clean(Array.isArray(wire.effect_labels) ? wire.effect_labels : wire.effect_label),
    // `wire.effects` is severity-ranked; the sealed `action.effects` is sorted
    // for a stable digest, so it leads with whatever starts with 'a'.
    values: clean(Array.isArray(wire.effects) ? wire.effects : action.effects),
    band: String(wire.effect_band || '').trim(),
  };
}

/**
 * The approval payload for a card being rebuilt from a saved session.
 *
 * Two places in a persisted `tool_event` can hold the resolved presentation,
 * and the precedence between them is the whole point of this function.
 *
 *   1. Inside `ev.ask_user`, which is `PendingToolApproval.public_payload()`
 *      (`src/tool_approvals.py`) and now carries the phrases as siblings of
 *      `action`. This is the one every producer of an approval card shares —
 *      the chat loop, the compare pane, the background monitor, the teacher
 *      escalation — so it is what a reloaded card should read, and it wins.
 *   2. On the event itself, from the `**block_effects` spread in
 *      `src/agent_loop.py`. That describes the tool the event records, which
 *      for an approval-gated block is the same action, but it is a second copy
 *      of one answer and so it is only a fallback.
 *
 * The fallback is not dead code: sessions saved before the presentation moved
 * into `public_payload()` have the keys only in position 2, and a card rebuilt
 * from one of those would otherwise drop to the raw sealed identifiers. That
 * path is no longer the common one, which is exactly why it needs a test —
 * refutation found a mutation deleting this merge outright and no assertion
 * anywhere noticed.
 *
 * A session older still has the keys in neither place, and the raw values are
 * then all there is; `approvalEffects` shows those as identifiers rather than
 * inventing English for them.
 */
function askUserWithEffects(ev) {
  const aq = (ev && ev.ask_user) || null;
  if (!aq) return aq;
  // Already dressed by the payload itself — nothing to merge, and merging
  // anyway would let the event's copy overwrite the shared one.
  if (aq.effect_label || aq.effect_labels || aq.effect_band) return aq;
  if (!(ev.effect_label || ev.effect_labels || ev.effect_band)) return aq;
  const merged = { ...aq };
  for (const key of EFFECT_PRESENTATION_KEYS) {
    if (ev[key] !== undefined) merged[key] = ev[key];
  }
  return merged;
}

/**
 * The consequences of the proposed action, most severe first.
 *
 * A destructive action and a panel repaint used to produce the same line of
 * grey text at the same size (`P7-06`). The lead phrase is the one the ranking
 * chose; it is drawn larger and heavier than the rows beneath it, and the band
 * it belongs to goes onto the box as data for the stylesheet.
 *
 * CORRECTED 2026-08-29 after refutation. This paragraph used to end "so the
 * three treatments differ in shape and weight and not only in colour", and
 * measured through the real cascade that was false in both halves: no band
 * changed `font-weight` at all (every lead resolved to 700), and `notable` and
 * `routine` shared a 3px rule, leaving a 7px circle-to-diamond swap and a
 * border alpha as the entire difference between them. Writing a claim like
 * that into a docstring is worse than not making it, because it is what a
 * later reader checks the design against instead of the screen.
 *
 * What is true now, and what `static/style.css` is written to keep true:
 * across `routine -> notable -> serious` the lead runs 13/13/15px at weight
 * 600/700/700, the box's left rule runs 2/4/6px, and the lead's mark runs
 * hollow circle -> filled diamond -> filled triangle. Adjacent bands differ on
 * at least three of those and none of them is a hue, so the ladder survives
 * greyscale. `tests/test_tool_effect_surfaces_js.py` asserts those values
 * rather than the property names, because a version of that test which
 * compared names only let the serious lead collapse to the routine size
 * without failing.
 *
 * The band is still the junior partner. The phrase is what actually carries
 * the warning — it survives greyscale, colour-blindness, a narrow phone and a
 * screen reader, none of which the geometry survives completely — and the
 * ladder exists to give a reader skimming rather than reading a second route
 * to the same conclusion.
 */
function buildApprovalEffects(aq) {
  const { labels, values, band } = approvalEffects(aq);
  const rows = labels.length ? labels : values;
  if (!rows.length) return null;

  const box = document.createElement('div');
  box.className = 'approval-effects';
  if (band) box.dataset.effectBand = band;
  // `B1202` (`CHAT-U-11`). The box had a heading, *What this can do*, and the
  // card's question now asks about its lead row (*Let it reach the internet?*,
  // `approvalTitle`), so the heading said again what the title says. The rows
  // stand under the question; the name stays for a screen reader.
  box.setAttribute('role', 'group');
  box.setAttribute('aria-label', 'What this can do');

  const list = document.createElement('ul');
  list.className = 'approval-effect-list';
  rows.forEach((phrase, i) => {
    const item = document.createElement('li');
    item.className = 'approval-effect'
      + (i === 0 ? ' approval-effect-lead' : '')
      // No phrase came with these, so they are shown undressed rather than
      // guessed at. Styled as machine detail so nobody reads one as a sentence.
      + (labels.length ? '' : ' approval-effect-raw');
    const mark = document.createElement('span');
    mark.className = 'approval-effect-mark';
    mark.setAttribute('aria-hidden', 'true');
    item.appendChild(mark);
    const text = document.createElement('span');
    text.className = 'approval-effect-text';
    // `textContent`, never `innerHTML`, and this is load-bearing rather than
    // stylistic. The dressed rows are prose from a fixed table in Python, but
    // the undressed rows are effect *values* read straight off a persisted
    // approval record, and this card is the one place in the app where the
    // user is being asked to consent to something — markup injected into the
    // sentence describing the action would be forging the description of the
    // thing being approved. Refutation found the swap invisible to every
    // assertion in the surface tests, so those now read the node's raw HTML.
    text.textContent = phrase;
    item.appendChild(text);
    list.appendChild(item);
  });
  box.appendChild(list);
  return box;
}

/**
 * Render an ask_user payload as a durable choice card.
 *
 * This lives in the history renderer rather than the streaming loop so the
 * same UI can be used both for a live SSE event and for a persisted tool event
 * after a session reload.
 */
/**
 * `P4-21`. The line under an approval card saying how long it has left.
 *
 * `expires_at` is absolute epoch seconds, on purpose: a card can be rebuilt
 * from history minutes after it was made, and a remaining-seconds count baked
 * in at render time would start again from ten minutes on every reload.
 *
 * The element updates itself once a second and stops when the card leaves the
 * page — a timer that outlives its card is the leak that makes a long chat
 * slow, and this one is torn down by a `MutationObserver`-free check on the
 * node's own `isConnected`.
 */
export function approvalExpiryLine(expiresAt) {
  const at = Number(expiresAt);
  if (!Number.isFinite(at) || at <= 0) return null;
  const line = document.createElement('div');
  line.className = 'ask-user-expiry';
  const paint = () => {
    const left = Math.round(at - (Date.now() / 1000));
    if (left <= 0) {
      line.textContent = 'This approval has expired — ask again to get a new one.';
      line.classList.add('expired');
      return false;
    }
    const mins = Math.floor(left / 60);
    const secs = left % 60;
    line.textContent = mins > 0
      ? `Expires in ${mins}m ${String(secs).padStart(2, '0')}s`
      : `Expires in ${secs}s`;
    // `P23-04` (CHAT-U-11): the clock shows in its last minute; a ten-minute
    // countdown ticking on every card was one more line to read.
    line.hidden = left >= 60;
    return true;
  };
  if (paint()) {
    const tick = setInterval(() => {
      if (!line.isConnected || !paint()) clearInterval(tick);
    }, 1000);
  }
  return line;
}

/**
 * `P23-04` (CHAT-U-11). The approval card asks the question its action is
 * about — *Let it read your private data?* — from the ranked lead effect the
 * payload already carries (`effect_label`, `P7-06`), rather than the same
 * "Allow this task to continue?" on every card. The payload's `question`
 * stays what the model is shown and the fallback when no effect was named.
 */
export function approvalTitle(aq) {
  const q = aq || {};
  const lead = typeof q.effect_label === 'string' ? q.effect_label.trim() : '';
  if (q.kind !== 'tool_approval' || !lead || q.asks_for) return String(q.question || '');
  const words = lead.split(/\s+/);
  let verb = words[0];
  if (/^can$/i.test(verb) && words.length > 1) { words.shift(); verb = words[0]; }
  else if (/(?:ch|sh|x|ss)es$/i.test(verb)) verb = verb.slice(0, -2);
  else if (/s$/i.test(verb) && !/ss$/i.test(verb)) verb = verb.slice(0, -1);
  words[0] = verb.toLowerCase();
  return `Let it ${words.join(' ')}?`;
}

/** `B1586`. The line a question card carries when windows stepped aside for
 *  it: `labels` are the windows' names (`modalManager.labelOf`). */
export function loweredForAQuestion(labels) {
  const names = (labels || []).map((l) => `“${l}”`);
  if (!names.length) return '';
  const list = names.length === 1 ? names[0]
    : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
  return names.length === 1
    ? `${list} is lowered so you can answer this; it comes back when you do.`
    : `${list} are lowered so you can answer this; they come back when you do.`;
}

/** `B2526`. What an approval acts on, in one line: the file a write names,
 *  the command a shell runs, never the body. A JSON call gives its `path`
 *  (or `file_path`, `command`, `url`); a path-line call gives its first line. */
export function approvalTarget(aq) {
  const action = (aq && aq.action) || {};
  const raw = typeof action.content === 'string' ? action.content : '';
  const text = raw.trim();
  if (text.startsWith('{')) {
    try {
      const args = JSON.parse(text);
      for (const key of ['path', 'file_path', 'filename', 'command', 'cmd', 'url']) {
        if (args && typeof args[key] === 'string' && args[key].trim()) return args[key].trim().split('\n')[0];
      }
    } catch (_) { /* not JSON after all: read its first line */ }
  }
  return text.split('\n')[0].trim();
}

const _BRIEF_WRITE_TOOLS = new Set(['write_file', 'edit_file', 'apply_patch', 'str_replace', 'create_file']);

/** `B2526`. The Code chat's approval: the question, the one line it acts on,
 *  and Yes / No. His words: "it needs to have just a Yes/No - we don't need to
 *  show the code in the box... that's what the diffs are for in the IDE". The
 *  file's body was printed here whole and pushed the buttons out of the pane.
 *  Yes is the payload's task-scope grant, No its deny; the sealed action and
 *  its fingerprint are unchanged, only fewer words of it are drawn. */
function fillBriefApproval(card, aq, onSubmit) {
  card.classList.add('ask-user-card-brief');
  const action = aq.action || {};
  const tool = String(action.tool || 'tool');
  const where = approvalTarget(aq);
  const name = where.split(/[\\/]/).filter(Boolean).pop() || where;
  const question = document.createElement('div');
  question.className = 'ask-user-question';
  question.id = `ask-user-q-${Date.now()}-${Math.floor(Math.random() * 1e4)}`;
  question.textContent = _BRIEF_WRITE_TOOLS.has(tool) && name
    ? `Let it change ${name}?`
    : `Let it run ${tool}?`;
  if (action.digest) question.title = `Approval fingerprint: ${action.digest}`;
  card.appendChild(question);
  card.setAttribute('aria-labelledby', question.id);
  if (where) {
    const line = document.createElement('div');
    line.className = 'ask-user-target';
    line.textContent = `${tool} · ${where}`;
    line.title = `${tool} · ${where}`;
    card.appendChild(line);
  }
  const opts = Array.isArray(aq.options) ? aq.options : [];
  const value = (opt) => String((opt && opt.value) || '').toLowerCase();
  const no = opts.find((opt) => value(opt) === 'deny');
  const yes = opts.find((opt) => APPROVAL_DECISIONS_THAT_GRANT.includes(value(opt)));
  const list = document.createElement('div');
  list.className = 'ask-user-options ask-user-yes-no';
  [[yes, 'Yes'], [no, 'No']].forEach(([opt, label]) => {
    if (!opt) return;
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'ask-user-option';
    button.dataset.decision = value(opt);
    const span = document.createElement('span');
    span.className = 'ask-user-option-label';
    span.textContent = label;
    button.appendChild(span);
    button.addEventListener('click', () => {
      const detail = {
        approval_id: aq.approval_id,
        decision: value(opt),
        label,
        document_id: action.document_id ? String(action.document_id) : '',
      };
      if (onSubmit) {
        if (onSubmit({ kind: 'tool_approval', ...detail, payload: aq, card }) !== false) card.remove();
      } else {
        card.remove();
        document.dispatchEvent(new CustomEvent('pantheon:tool-approval', { detail }));
      }
    });
    list.appendChild(button);
  });
  card.appendChild(list);
  return card;
}

/** `B2672`. A host fix's steps and check, as text nodes only: this is a
 *  consent card, and its commands are shown exactly as they will run. */
export function buildHostFix(fix) {
  const box = document.createElement('div');
  box.className = 'host-fix';
  const found = document.createElement('p');
  found.className = 'host-fix-found';
  found.textContent = String(fix.found || '');
  box.appendChild(found);
  if (fix.playbook && fix.playbook.title) {
    // `B2678`: a playbook's fixed commands, named, so the yes is to it.
    const book = document.createElement('p');
    book.className = 'host-fix-check';
    const params = Object.entries(fix.playbook.params || {}).map(([k, v]) => `${k} ${v}`).join(', ');
    book.textContent = `Playbook: ${fix.playbook.title}${params ? ` (${params})` : ''}`;
    box.appendChild(book);
  }
  const list = document.createElement('ol');
  list.className = 'host-fix-steps';
  (Array.isArray(fix.steps) ? fix.steps : []).forEach((st) => {
    const item = document.createElement('li');
    const destructive = st && st.tag === 'destructive';
    item.className = `host-fix-step ${destructive ? 'host-fix-destructive' : 'host-fix-reversible'}`;
    const code = document.createElement('code');
    code.textContent = String((st && st.command) || '');
    item.appendChild(code);
    const tag = document.createElement('span');
    tag.className = 'host-fix-tag';
    tag.textContent = destructive ? 'destructive' : 'reversible';
    item.appendChild(tag);
    list.appendChild(item);
  });
  box.appendChild(list);
  if (fix.check) {
    const check = document.createElement('p');
    check.className = 'host-fix-check';
    check.textContent = `Then the check: ${fix.check}`;
    box.appendChild(check);
  }
  return box;
}

export function renderAskUserCard(payload, options) {
  const aq = payload || {};
  if (aq.resolved) return null;
  if (Array.isArray(aq.questions) && aq.questions.length) return renderBriefCard(aq, options || {});
  const opts = Array.isArray(aq.options) ? aq.options : [];
  const renderOptions = options || {};
  const chatBox = renderOptions.root || document.getElementById('chat-history');
  const onSubmit = typeof renderOptions.onSubmit === 'function'
    ? renderOptions.onSubmit
    : null;
  if (!chatBox || !aq.question || opts.length < 2) return null;

  removeAskUserCards(chatBox);

  const card = document.createElement('div');
  card.className = 'ask-user-card';
  card.setAttribute('role', 'group');
  card.tabIndex = -1;
  const multi = !!aq.multi;
  const isToolApproval = aq.kind === 'tool_approval' && !!aq.approval_id;
  card.dataset.askUserKind = isToolApproval ? 'tool_approval' : 'question';
  if (isToolApproval && renderOptions.brief && !asksOf(aq.summary).length) {       // what is asked for is read whole
    return mountQuestionCard(fillBriefApproval(card, aq, onSubmit), chatBox,
      { ...renderOptions, scroll: false });
  }
  const emojiText = (value) => svgifyEmoji(uiModule.esc(String(value)));

  const head = document.createElement('div');
  head.className = 'ask-user-head';
  const closeBtn = document.createElement('button');
  closeBtn.type = 'button';
  closeBtn.className = 'modal-close ask-user-close';
  closeBtn.setAttribute('aria-label', 'Dismiss question');
  if (isToolApproval) closeBtn.setAttribute('aria-label', 'Deny');   // `P23-01` (CHAT-M-17), below
  closeBtn.addEventListener('click', () => {
    // `P23-01` (CHAT-M-17). × on an approval took the card away and left the
    // run parked server-side (10-minute expiry) with nothing on screen saying
    // a decision was owed. On an approval × is the card's own Deny.
    const deny = isToolApproval && card.querySelector('.ask-user-option[data-decision="deny"]');
    if (deny) { deny.click(); return; }
    card.remove();
    const input = uiModule.el('message');
    if (input) input.focus();
  });
  head.appendChild(closeBtn);
  card.appendChild(head);

  const question = document.createElement('div');
  question.className = 'ask-user-question';
  question.id = `ask-user-q-${Date.now()}-${Math.floor(Math.random() * 1e4)}`;
  // `P23-04` (CHAT-U-11): an approval asks about its action; the seal's
  // fingerprint is the title's tooltip, not a line in the card.
  question.innerHTML = emojiText(isToolApproval ? approvalTitle(aq) : aq.question);
  if (isToolApproval && aq.action && aq.action.digest) question.title = `Approval fingerprint: ${aq.action.digest}`;
  card.appendChild(question);
  card.setAttribute('aria-labelledby', question.id);

  // `P4-04`. The gate's own written sentence for why this card exists.
  //
  // `PendingToolApproval.public_payload()` (`src/tool_approvals.py`) has put it
  // on `description` since exact approvals shipped and this renderer never read
  // the field — the card asked for consent and could say what the tool was able
  // to do, but never why it was stopping *this* action.
  //
  // Between the question and the effects box on purpose: the sentence says
  // **why you are being asked**, the box under it says **what the action can
  // do**, and that is the order a reader needs them in. Above the sealed
  // `action` dump for the same reason the effects box is.
  //
  // `Law 14`, explicitly — this is not a second explanation. `gate.tripped_effects`
  // and `gate.tripped_effect_labels` (`P7-07`) are the *structured* half of this
  // same answer, and the server derives the fallback sentence from the payload's
  // own state (`default_reason()`), so the sentence and the block cannot
  // disagree. Nothing is re-derived here.
  //
  // `textContent`, never `innerHTML`, and it is load-bearing for the reason
  // `buildApprovalEffects` states at length: this is the one card in the app
  // where a person is being asked to consent to something, and markup injected
  // into the description of the thing being approved would be forging it.
  //
  // Drawn on presence rather than on `isToolApproval`, because a plain
  // `ask_user` payload is `{question, options, multi}` and carries no
  // `description` at all (`src/agent_tools/interaction_tools.py`) — so the only
  // card this can fire on is the one the field was written for.
  const askReason = typeof aq.description === 'string' ? aq.description.trim() : '';
  if (askReason) {
    const reason = document.createElement('div');
    reason.className = 'ask-user-reason';
    reason.textContent = askReason;
    card.appendChild(reason);
  }

  // `B2672`. A host fix: the commands in order, each marked reversible or
  // destructive, and the check that proves it worked, above the sealed call.
  const fix = isToolApproval && aq.summary && aq.summary.kind === 'host_fix' ? aq.summary : null;
  if (fix) card.appendChild(buildHostFix(fix));
  // `B2727`. A plan for the infrastructure: its steps, each with its way back.
  const plan = isToolApproval && isPlan(aq.summary) ? aq.summary : null;
  if (plan) card.appendChild(planCard({ card: plan }));

  if (isToolApproval && aq.action) {
    // Above the technical block, because it is the part that decides the
    // answer. The block below stays a verbatim dump of what was sealed.
    const consequences = buildApprovalEffects(aq);
    if (consequences) card.appendChild(consequences);

    // `P4-21`. The card has a ten-minute life and used to say nothing about
    // it: it stopped working silently, and answering a lapsed one returned
    // "This tool approval could not be consumed." A deadline the reader can
    // see, and a card that says so once it passes rather than looking live and
    // failing on the click.
    const expiry = approvalExpiryLine(aq.expires_at);
    if (expiry) card.appendChild(expiry);

    const action = document.createElement('div');
    action.className = 'ask-user-option-desc';
    action.textContent = [
      aq.action.tool || 'tool',
      aq.action.content || '',
      aq.action.workspace ? `Workspace: ${aq.action.workspace}` : '',
      aq.action.document_id ? `Document: ${aq.action.document_id}` : '',
      aq.action.document_version != null
        ? `Document version: ${aq.action.document_version}`
        : '',
    ].filter(Boolean).join('\n');
    action.style.whiteSpace = 'pre-wrap';
    card.appendChild(action);
  }

  // Below the sealed action and directly above the buttons, because it changes
  // what the button beside it will mean and a person has to have read it before
  // they press one. `null` on every build that has no rule store — see
  // `buildAllowRuleChooser`.
  // A host fix and a plan offer no standing rule: each is its own card (`B2672`).
  const allowRule = isToolApproval && aq.action && !fix && !plan && !aq.asks_for ? buildAllowRuleChooser(aq) : null;
  if (allowRule) card.appendChild(allowRule);
  const more = isToolApproval ? accessAsk(aq.approval_id, aq.summary) : null;
  if (more) card.appendChild(more.el);

  const list = document.createElement('div');
  list.className = 'ask-user-options';
  card.appendChild(list);

  const send = (text) => {
    if (!text) return;
    if (onSubmit) {
      const accepted = onSubmit({
        kind: 'answer',
        text,
        label: text,
        payload: aq,
        card,
      });
      if (accepted !== false) card.remove();
      return;
    }
    card.remove();
    const input = uiModule.el('message');
    if (input) input.value = text;
    const sendButton = document.querySelector('.send-btn');
    if (sendButton) sendButton.click();
  };

  opts.forEach((opt) => {
    const label = (opt && opt.label) ? String(opt.label) : String(opt || '');
    if (!label) return;
    // `P23-04` (CHAT-U-11): an approval's buttons are their labels; what
    // separates *this task* from *this chat* is said once, under them.
    const description = (!isToolApproval && opt && opt.description) ? String(opt.description) : '';
    const row = document.createElement(multi ? 'label' : 'button');
    row.className = 'ask-user-option';
    if (multi) {
      const checkbox = document.createElement('input');
      checkbox.type = 'checkbox';
      checkbox.value = label;
      row.appendChild(checkbox);
    }
    const labelText = document.createElement('span');
    labelText.className = 'ask-user-option-label';
    labelText.innerHTML = emojiText(label);
    row.appendChild(labelText);
    if (description) {
      const descriptionText = document.createElement('span');
      descriptionText.className = 'ask-user-option-desc';
      descriptionText.innerHTML = emojiText(description);
      row.appendChild(descriptionText);
    }
    if (!multi) {
      row.type = 'button';
      if (isToolApproval) row.dataset.decision = String((opt && opt.value) || '').toLowerCase();
      row.addEventListener('click', async () => {
        if (isToolApproval && more) {      // `B3040`: the access first; a no to it keeps the card
          const all = card.querySelectorAll('.ask-user-options button');
          all.forEach((b) => { b.disabled = true; });
          const ok = await givenFirst(more, String((opt && opt.value) || '').toLowerCase());
          all.forEach((b) => { b.disabled = false; });
          if (!ok) return;
        }
        if (isToolApproval) {
          const detail = {
            approval_id: aq.approval_id,
            decision: String((opt && opt.value) || '').toLowerCase(),
            label,
            document_id: aq.action && aq.action.document_id
              ? String(aq.action.document_id)
              : '',
          };
          // A standing rule is sent by the buttons that grant the thing it
          // would keep granting, and by no other button — refusing an action
          // must not be a way to create permission for it. Not awaited: the
          // approval is the urgent half and the rule is the convenience, and
          // `createAllowRule` reports its own outcome, including the store's
          // own refusals, verbatim.
          //
          // CORRECTED 2026-08-29. This read `detail.decision !== 'deny'` — a
          // blacklist of one string, under a comment claiming the opposite of
          // what it did. Refutation drove it with denial options that do not
          // carry that literal: a Deny button with no `value` at all normalises
          // to '', and any second refusal (`deny_all`, "Deny and stop") is its
          // own string; both passed the test and created the standing rule. Not
          // reachable through shipped code — `public_payload` always sends
          // `DENY_APPROVAL_DECISION` — but one server-side copy change away,
          // and the failure is silent and grants permission, which is the
          // combination that must never be one edit deep. A whitelist cannot
          // fail that way: a decision nobody taught this line about grants
          // nothing.
          if (allowRule && APPROVAL_DECISIONS_THAT_GRANT.includes(detail.decision)) {
            allowRule.commit();
          }
          if (onSubmit) {
            const accepted = onSubmit({
              kind: 'tool_approval',
              ...detail,
              payload: aq,
              card,
            });
            if (accepted !== false) card.remove();
          } else {
            card.remove();
            document.dispatchEvent(new CustomEvent('pantheon:tool-approval', { detail }));
          }
        } else {
          send(label);
        }
      });
    }
    list.appendChild(row);
  });

  if (fix) {
    // Edit: the sealed commands cannot change, so the card is dismissed and
    // the corrected steps go back as your message; the fix returns as a new
    // card with exactly those commands.
    const edit = document.createElement('button');
    edit.type = 'button';
    edit.className = 'ask-user-option';
    edit.textContent = 'Edit';
    edit.addEventListener('click', () => {
      const deny = card.querySelector('.ask-user-option[data-decision="deny"]');
      if (deny) deny.click();
      const input = uiModule.el('message');
      if (input) {
        input.value = `Don't run that fix on ${fix.host}. Propose this instead:\n`
          + fix.steps.map((st, i) => `${i + 1}. ${st.command}`).join('\n');
        input.dispatchEvent(new Event('input', { bubbles: true }));
        input.focus();
      }
    });
    list.insertBefore(edit, list.lastChild);
    const scope = document.createElement('div');
    scope.className = 'ask-user-scope-note';
    scope.textContent = 'Runs exactly these commands, once. The next fix asks again.';
    card.appendChild(scope);
  } else if (isToolApproval && aq.asks_for !== 'switch') {      // that one says how long under its question (`B3044`)
    const scope = document.createElement('div');
    scope.className = 'ask-user-scope-note';
    scope.textContent = (aq.summary && aq.summary.kind === 'infra_plan') ? 'Runs this plan, once. The next one asks again.'
      : 'This task stops at the end of this request; this chat stops asking here again.';
    card.appendChild(scope);
  }

  const other = document.createElement('div');
  other.className = 'ask-user-other';
  const otherInput = document.createElement('input');
  otherInput.type = 'text';
  otherInput.className = 'styled-prompt-input ask-user-other-input';
  otherInput.placeholder = multi ? 'Other (added to selection)…' : 'Other… (type your own answer)';
  otherInput.setAttribute('aria-label', multi ? 'Add a custom option' : 'Type a custom answer');
  const otherSend = document.createElement('button');
  otherSend.type = 'button';
  otherSend.className = 'confirm-btn confirm-btn-primary ask-user-other-send';
  otherSend.setAttribute('aria-label', 'Send answer');
  otherSend.textContent = multi ? 'Send selection' : 'Send';
  const submit = () => {
    const freeText = otherInput.value.trim();
    if (multi) {
      const picked = Array.from(card.querySelectorAll('.ask-user-option input:checked')).map((input) => input.value);
      if (freeText) picked.push(freeText);
      if (picked.length) send(picked.join(', '));
    } else if (freeText) {
      send(freeText);
    }
  };
  otherSend.addEventListener('click', submit);
  otherInput.addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      submit();
    }
  });
  other.appendChild(otherInput);
  other.appendChild(otherSend);
  if (!isToolApproval) card.appendChild(other);

  return mountQuestionCard(card, chatBox, renderOptions);
}

/** Put a question card on the page: announced, scrolled to, focused. One
 *  tail for the single question and the brief. */
function mountQuestionCard(card, chatBox, renderOptions) {
  chatBox.appendChild(card);
  // `B1586`. The question is announced to the window manager, which lowers any
  // window lying over it (`modalManager.questionAsked`) and brings it back when
  // the card goes; the card says which, so a window that vanished is
  // explained where the person is looking.
  const asked = new CustomEvent('pantheon:question-asked', { detail: { card, lowered: [] } });
  document.dispatchEvent(asked);
  const lowered = asked.detail.lowered;
  if (lowered.length) {
    const note = document.createElement('div');
    note.className = 'ask-user-scope-note ask-user-lowered-note';
    note.textContent = loweredForAQuestion(lowered);
    card.appendChild(note);
  }
  if (renderOptions.scroll !== false) {
    card.scrollIntoView({ behavior: scrollBehavior(), block: 'nearest' });
  }
  if (renderOptions.focus !== false) {
    // `B2526`. Never let focus scroll: `scrollIntoView` above already brings
    // the card in, and a focus scroll also moves ancestors that clip
    // (`overflow: hidden` is still scrollable from script), which is how the
    // Code window's whole pane slid up and left a band below its status bar.
    try { card.focus({ preventScroll: true }); } catch (_) {}
  }
  return card;
}

/** What the brief's skip button sends. */
export const BRIEF_SKIP_TEXT = 'Plan with what you have. Use your judgement on anything I left open, and say what you assumed.';

/**
 * The message a brief's answers become: each question beside its answer, so
 * the model reads them together and the transcript keeps the person's vision
 * in one place. `answers[i]` is `{ picked: [labels], own: 'typed text' }`; a
 * question left blank is said to be the model's call rather than dropped, so
 * the model does not ask it again.
 */
export function briefAnswerText(aq, answers) {
  const questions = Array.isArray(aq && aq.questions) ? aq.questions : [];
  const lines = ['Here is what I have in mind:'];
  questions.forEach((q, i) => {
    const a = (answers && answers[i]) || {};
    const parts = [...(Array.isArray(a.picked) ? a.picked : []), String(a.own || '').trim()]
      .map((v) => String(v).trim()).filter(Boolean);
    lines.push(`${i + 1}. ${String((q && q.question) || '').trim()}`);
    lines.push(`   → ${parts.length ? parts.join('; ') : 'No preference: your call.'}`);
  });
  return lines.join('\n');
}

/**
 * Plan mode's brief: several questions on one card (`ask_user` with
 * `questions`, `src/agent_tools/interaction_tools.py` `_brief`). Each question
 * offers its suggestions as pills and a line for the person's own words; one
 * Send carries every answer back as a single message (`briefAnswerText`).
 * "Plan with what you have" is always there, so the questions never stand
 * between a person and their plan.
 *
 * Everything the model wrote reaches the card as text (`textContent`), never
 * as markup.
 */
function renderBriefCard(aq, renderOptions) {
  const chatBox = renderOptions.root || document.getElementById('chat-history');
  const onSubmit = typeof renderOptions.onSubmit === 'function' ? renderOptions.onSubmit : null;
  const questions = aq.questions.filter((q) => q && String(q.question || '').trim());
  if (!chatBox || !questions.length) return null;

  removeAskUserCards(chatBox);

  const card = document.createElement('div');
  card.className = 'ask-user-card ask-brief';
  card.setAttribute('role', 'group');
  card.tabIndex = -1;
  card.dataset.askUserKind = 'brief';

  const head = document.createElement('div');
  head.className = 'ask-user-head';
  const eyebrow = document.createElement('span');
  eyebrow.className = 'ask-brief-eyebrow';
  eyebrow.textContent = questions.length === 1 ? 'Before the plan · 1 question' : `Before the plan · ${questions.length} questions`;
  head.appendChild(eyebrow);
  const closeBtn = document.createElement('button');
  closeBtn.type = 'button';
  closeBtn.className = 'modal-close ask-user-close';
  closeBtn.setAttribute('aria-label', 'Dismiss questions');
  closeBtn.addEventListener('click', () => {
    card.remove();
    const input = uiModule.el('message');
    if (input) input.focus();
  });
  head.appendChild(closeBtn);
  card.appendChild(head);

  const lead = document.createElement('div');
  lead.className = 'ask-user-question';
  lead.id = `ask-user-q-${Date.now()}-${Math.floor(Math.random() * 1e4)}`;
  lead.textContent = String(aq.question || '').trim() || 'A few things before I plan this.';
  card.appendChild(lead);
  card.setAttribute('aria-labelledby', lead.id);

  const answers = questions.map(() => ({ picked: [], own: '' }));
  const inputs = [];
  const items = [];

  const list = document.createElement('ol');
  list.className = 'ask-brief-list';
  card.appendChild(list);

  const foot = document.createElement('div');
  foot.className = 'ask-brief-foot';
  const count = document.createElement('span');
  count.className = 'ask-brief-count';
  count.setAttribute('aria-live', 'polite');
  const skip = document.createElement('button');
  skip.type = 'button';
  skip.className = 'ask-brief-skip';
  skip.textContent = 'Plan with what you have';
  const sendBtn = document.createElement('button');
  sendBtn.type = 'button';
  sendBtn.className = 'confirm-btn confirm-btn-primary ask-brief-send';
  sendBtn.textContent = 'Send answers';

  const answered = (a) => a.picked.length > 0 || !!a.own.trim();
  const paint = () => {
    const n = answers.filter(answered).length;
    count.textContent = `${n} of ${questions.length} answered`;
    sendBtn.disabled = n === 0;
    items.forEach((item, i) => item.classList.toggle('answered', answered(answers[i])));
  };

  const send = (text) => {
    if (!text) return;
    if (onSubmit) {
      const accepted = onSubmit({ kind: 'answer', text, label: text, payload: aq, card });
      if (accepted !== false) card.remove();
      return;
    }
    card.remove();
    const input = uiModule.el('message');
    if (input) input.value = text;
    const sendButton = document.querySelector('.send-btn');
    if (sendButton) sendButton.click();
  };
  const submit = () => {
    if (answers.some(answered)) send(briefAnswerText({ questions }, answers));
  };

  questions.forEach((q, i) => {
    const item = document.createElement('li');
    item.className = 'ask-brief-item';
    const qText = document.createElement('div');
    qText.className = 'ask-brief-q';
    qText.id = `${lead.id}-${i + 1}`;
    const num = document.createElement('span');
    num.className = 'ask-brief-n';
    num.setAttribute('aria-hidden', 'true');
    num.textContent = String(i + 1);
    qText.appendChild(num);
    const words = document.createElement('span');
    words.textContent = String(q.question).trim();
    qText.appendChild(words);
    item.appendChild(qText);

    const opts = Array.isArray(q.options) ? q.options : [];
    if (opts.length) {
      const pills = document.createElement('div');
      pills.className = 'ask-brief-options';
      pills.setAttribute('role', 'group');
      pills.setAttribute('aria-labelledby', qText.id);
      opts.forEach((opt) => {
        const label = String((opt && opt.label) || opt || '').trim();
        if (!label) return;
        const pill = document.createElement('button');
        pill.type = 'button';
        pill.className = 'ask-brief-option';
        pill.setAttribute('aria-pressed', 'false');
        pill.textContent = label;
        const descr = opt && opt.description ? String(opt.description).trim() : '';
        if (descr) pill.title = descr;
        pill.addEventListener('click', () => {
          const picked = answers[i].picked;
          const at = picked.indexOf(label);
          if (at >= 0) picked.splice(at, 1);
          else if (q.multi) picked.push(label);
          else picked.splice(0, picked.length, label);
          pills.querySelectorAll('.ask-brief-option').forEach((b) => {
            b.setAttribute('aria-pressed', picked.includes(b.textContent) ? 'true' : 'false');
          });
          paint();
        });
        pills.appendChild(pill);
      });
      item.appendChild(pills);
    }

    const own = document.createElement('input');
    own.type = 'text';
    own.className = 'styled-prompt-input ask-brief-own';
    own.placeholder = String(q.placeholder || '').trim()
      || (opts.length ? 'Or say it in your own words…' : 'Your answer…');
    own.setAttribute('aria-label', `Your answer to: ${String(q.question).trim()}`);
    own.addEventListener('input', () => { answers[i].own = own.value; paint(); });
    // Enter walks down the card; on the last line it sends, as a form would.
    own.addEventListener('keydown', (event) => {
      if (event.key !== 'Enter' || event.shiftKey || event.isComposing) return;
      event.preventDefault();
      answers[i].own = own.value;
      if (event.ctrlKey || event.metaKey || i === questions.length - 1) submit();
      else if (inputs[i + 1]) inputs[i + 1].focus();
    });
    inputs.push(own);
    item.appendChild(own);
    items.push(item);
    list.appendChild(item);
  });

  skip.addEventListener('click', () => send(BRIEF_SKIP_TEXT));
  sendBtn.addEventListener('click', submit);
  const actions = document.createElement('div');
  actions.className = 'ask-brief-actions';
  actions.appendChild(skip);
  actions.appendChild(sendBtn);
  foot.appendChild(count);
  foot.appendChild(actions);
  card.appendChild(foot);
  paint();

  return mountQuestionCard(card, chatBox, renderOptions);
}

/** `P23-04` (CHAT-U-18). The line under a reply the person stopped: one
 *  link-button, *Stopped · Continue* — it was "[Message interrupted]" in
 *  brackets beside a bare "▸" titled Continue. With no `onContinue` (a reply
 *  stopped before it said anything) it says *Stopped* and offers nothing.
 *  The live Stop, the reader's catch and a reload all draw it from here. */
export function buildStoppedIndicator(doc, onContinue) {
  const box = doc.createElement('div');
  box.className = 'stopped-indicator';
  if (typeof onContinue !== 'function') {
    const label = doc.createElement('span');
    label.textContent = 'Stopped';
    box.appendChild(label);
    return box;
  }
  const btn = doc.createElement('button');
  btn.type = 'button';
  btn.className = 'continue-btn';
  btn.textContent = 'Stopped · Continue';
  btn.addEventListener('click', () => { box.remove(); onContinue(); });
  box.appendChild(btn);
  return box;
}

/** A reply the person stopped, after a reload: *Stopped · Continue* under it.
 *  "Stopped mid-stream" (had content, can continue) and "cancelled before any
 *  content" differ — the latter has no Continue. One builder for a plain reply
 *  and (`B1247`, fx2-chat) an agent turn's, whose record now keeps its rows. */
function stoppedLine(wrap, metadata) {
  return buildStoppedIndicator(document, metadata && metadata.cancelled ? null : () => {
    if (window.chatModule) {
      window.chatModule.setHideUserBubble();
      window.chatModule.setPendingContinue(wrap);
      const rawText = wrap.dataset.raw || wrap.querySelector('.body')?.textContent || '';
      const cutoff = rawText;
      const msgInput = document.getElementById('message');
      if (msgInput) {
        msgInput.value = 'Your previous response was interrupted. It ended with:\n\n' + cutoff.slice(-500) + '\n\nDo NOT repeat what you already said. Continue exactly from where you were cut off.';
        const sb = document.querySelector('.send-btn');
        if (sb) sb.click();
      }
    }
  });
}

/** `P23-04` (CHAT-M-8). Take away the row that asked for the approval with
 *  this fingerprint, now that the call it asked about is drawn — and its thread
 *  with it, when that row was all the thread held. */
export function dropAskedTwin(box, digest) {
  if (!box || !digest) return 0;
  let dropped = 0;
  box.querySelectorAll('.agent-thread-node').forEach((node) => {
    if (!node.dataset || node.dataset.approvalDigest !== String(digest)) return;
    const thread = node.parentNode;
    node.remove();
    dropped += 1;
    if (thread && thread.classList && thread.classList.contains('agent-thread')
        && !thread.querySelectorAll('.agent-thread-node').length) {
      thread.remove();
    }
  });
  return dropped;
}

// A reply bubble's reasoning and its words, apart: `bubbleParts` in
// `turnReasoning.js` (fx2-chat, `B1247` reads bubbles the same way).
const _bubbleParts = bubbleParts;

/** What a reply bubble says, its reasoning left out; '' for a hidden one. */
export function bubbleReplyText(bubble) {
  if (!bubble || (bubble.style && bubble.style.display === 'none')) return '';
  return _bubbleParts(bubble).said;
}

/** `P23-04` (CHAT-M-3). The stand-in reply a turn paused at an approval card
 *  saved — the card's own question, "Allow this task to continue?" — taken off
 *  the live bubble, as the history renderer never draws it. The round's
 *  reasoning stays; a bubble left with nothing is hidden. Returns whether
 *  anything went. Reply text other than the question is left alone. */
export function dropApprovalPlaceholder(bubble, question) {
  const q = String(question || '').replace(/\s+/g, ' ').trim();
  const { body, kept, reply, said } = _bubbleParts(bubble);
  if (!q || !body || said !== q) return false;
  reply.forEach((n) => n.remove());
  if (!kept.length) {
    bubble.style.display = 'none';
    const above = bubble.previousElementSibling;
    if (above && above.classList && above.classList.contains('agent-thread')) above.classList.remove('has-bottom');
  }
  return true;
}

/**
 * Add a message to the chat history.
 */
/**
 * `B1200` (fx-chat). A saved reply that failed before it said anything: no
 * words, `failed: true` (`is_unanswered_reply`, `core/models.py`). It was not
 * saved at all, so a reload showed the person's message alone; it is drawn as
 * the live stream drew it — the model's bubble, one sentence and *Retry*.
 */
export function isUnansweredReply(content, metadata) {
  if (!metadata || metadata.failed !== true) return false;
  return !String(content == null ? '' : content).trim();
}

/** `B1200`. *Retry* resends the latest message, so it belongs to the latest
 *  turn only: a later message withdraws an earlier failure's, live and on
 *  reload alike (as `withdrawContinueOffers` does Continue's). */
export function withdrawRetryOffers(root) {
  if (!root || typeof root.querySelectorAll !== 'function') return 0;
  const offers = Array.from(root.querySelectorAll('.reply-error-retry'));
  offers.forEach((btn) => btn.remove());
  return offers.length;
}

function _drawUnansweredReply(box, modelName, metadata) {
  const wrap = document.createElement('div');
  wrap.className = 'msg msg-ai';
  wrap.dataset.failed = 'true';
  if (metadata._db_id) wrap.dataset.dbId = metadata._db_id;
  const r = document.createElement('div');
  r.className = 'role';
  const pair = replyModelPair(modelName, metadata);
  const model = pair.actualModel || pair.requestedModel;
  r.textContent = modelRouteLabel(pair.requestedModel, model, pair.requestedEndpointLabel,
    pair.actualEndpointLabel, pair.requestedEndpointId, pair.actualEndpointId);
  applyModelColor(r, model);
  r.appendChild(roleTimestamp(metadata.timestamp));
  wrap.appendChild(r);
  const b = document.createElement('div');
  b.className = 'body';
  // The status only: the provider's own words are not saved (`chat_routes`),
  // so the sentence is the one a status gives and there is no *Details*.
  const status = Number((metadata.failure || {}).status);
  b.appendChild(buildReplyError(document,
    { message: '', status: Number.isInteger(status) ? status : undefined },
    { model, onRetry: () => {
      const chat = typeof window !== 'undefined' ? window.chatModule : null;
      if (chat && typeof chat.retryLastTurn === 'function') chat.retryLastTurn();
    } }));
  wrap.appendChild(b);
  box.appendChild(wrap);
  return wrap;
}

// Each run keeps its own receipt, even when Continue joins two replies.
// The detached stream ID used by Stop is a different identity.
export function bindRunDiagnostics(holder, runId, previous = []) {
  if (!holder) return;
  const ids = new Set(Array.isArray(previous) ? previous.filter(
    id => typeof id === 'string' && /^[a-f0-9]{32}$/.test(id) && id !== runId) : []);
  if (!runId && !ids.size && !document.documentElement?.classList?.contains('apollo-view')) return;
  if (holder.querySelector('.apollo-run-details-btn')) return;
  ids.add(runId);
  const buttons = Array.from(ids, id => _runDiagnosticButton(holder, id));
  // Keep the controls when a turn hides its empty first step or merges
  // a continuation into a stopped reply.
  holder._placeRunDiagnostics = target => {
    if (!target || target.style.display === 'none') return;
    for (const button of buttons) {
      if (button.parentNode !== target) target.appendChild(button);
    }
  };
  for (const button of buttons) holder.appendChild(button);
}

function _runDiagnosticButton(holder, runId) {
  const bound = typeof runId === 'string' && /^[a-f0-9]{32}$/.test(runId);
  const button = document.createElement('button');
  button.className = 'apo-bar-btn apo-bar-btn-text apollo-run-details-btn';
  button.type = 'button';
  button.textContent = bound ? 'Download run log · ' + runId.slice(0, 8) : 'Run log unavailable';
  button.title = bound ? 'Download diagnostics for this turn without chat text' : 'This turn has no recorded run ID';
  button.setAttribute('aria-label', button.textContent + ' · ' + button.title);
  if (!bound) button.disabled = true;
  else {
    holder.dataset.hasRunReceipt = '1';
    button.addEventListener('click', () => _downloadRun(button, runId));
  }
  return button;
}

async function _downloadRun(button, runId) {
  if (button.getAttribute('aria-busy') === 'true') return;
  button.setAttribute('aria-busy', 'true');
  const status = (message) => uiModule.showToast(message);
  try {
    const S = await import('./sessions.js');
    const sid = S.getCurrentSessionId?.();
    if (!sid || !button.isConnected || S.isIncognitoSession?.(sid)) return status('Diagnostics unavailable for this turn');
    status('Preparing run diagnostics…');
    const url = '/api/session/' + encodeURIComponent(sid) + '/export?fmt=diagnostics&run_id=' + runId;
    const response = await fetch(url, {
      cache: 'no-store', credentials: 'same-origin',
      ...(globalThis.AbortSignal?.timeout ? { signal: AbortSignal.timeout(10000) } : {}),
    });
    if (response.status === 403 || response.status === 404) return status('Diagnostics unavailable for this turn');
    // An older server may default to a transcript. Never download that here.
    if (!response.ok || response.headers.get('X-Pantheon-Receipt-Id') !== runId ||
        !response.headers.get('Content-Type')?.startsWith('application/json')) throw Error();
    const data = await response.json();
    if (data.schema !== 'apollo.progress.v1' || data.receipt_prefix !== runId.slice(0, 8) ||
        !Array.isArray(data.timeline)) throw Error();
    if (!button.isConnected || S.getCurrentSessionId?.() !== sid) return;
    const a = document.createElement('a');
    a.download = 'apollo-' + data.receipt_prefix + '.json';
    a.href = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }));
    try { a.click(); } finally { setTimeout(() => URL.revokeObjectURL(a.href), 30000); }
    status('Download started · timings and counts only');
  } catch (_) {
    status('Could not download run diagnostics. Try again.');
  } finally {
    button.removeAttribute('aria-busy');
  }
}

export function addMessage(role, content, modelName, metadata) {
  try {
    hideWelcomeScreen();
    const box = document.getElementById('chat-history');
    if (!box) { console.error('Chat history element not found'); return; }

    // Loading a later user message means any earlier ask_user card was
    // answered.  This also removes the live card as soon as a manual reply is
    // appended, even when the user did not click one of its buttons.
    if (role === 'user') removeAskUserCards(box);
    // `B915`: and a step limit's Continue offer is withdrawn the same way — it
    // continues the latest reply, so it belongs only to the last turn.
    if (role === 'user') withdrawContinueOffers(box);
    // `B1200`: and so is a failed reply's Retry.
    if (role === 'user') withdrawRetryOffers(box);

    var esc = uiModule.esc;
    const textRaw = Array.isArray(content) ? markdownModule.renderContent(content) : content;

    if (role === 'assistant' && isUnansweredReply(textRaw, metadata)) {
      return _drawUnansweredReply(box, modelName, metadata);
    }

    // --- Agent multi-bubble reconstruction from saved metadata ---
    if (
      role === 'assistant'
      && metadata
      && (
        (Array.isArray(metadata.tool_events) && metadata.tool_events.length > 0)
        || (Array.isArray(metadata.round_texts) && metadata.round_texts.length > 1)
        // `P4-10`. A stop is drawn only by this branch, so a reply that carries
        // one must reach it even in the one-round case.
        || (Array.isArray(metadata.agent_stops) && metadata.agent_stops.length > 0)
        // `B915`. So is a note.
        || (Array.isArray(metadata.agent_notes) && metadata.agent_notes.length > 0)
      )
    ) {
      // `B921`. A reply saved with a note and no rounds of its own — an agent
      // turn answered before any step ran (a one-line direct reply) after its
      // context was compacted — is one round, and its content is that round's
      // text. Without this the branch drew the note and dropped the reply.
      const hasRounds = (Array.isArray(metadata.round_texts) && metadata.round_texts.length > 0)
        || (Array.isArray(metadata.tool_events) && metadata.tool_events.length > 0);
      const roundTexts = hasRounds
        ? (metadata.round_texts || [])
        : (typeof textRaw === 'string' && textRaw.trim() ? [textRaw] : []);
      const roundModels = metadata.round_models || [];
      const roundEndpointIds = metadata.round_endpoint_ids || [];
      const roundEndpointLabels = metadata.round_endpoint_labels || [];
      const toolEvents = metadata.tool_events || [];
      const agentStops = Array.isArray(metadata.agent_stops) ? metadata.agent_stops : [];
      const agentNotes = Array.isArray(metadata.agent_notes) ? metadata.agent_notes : [];
      // `B939` / `B941`. A reply two runs made — a student's and the teacher's
      // that took over, or a run and the one Continue ▸ started — is saved as
      // one (`merge_runs`, `src/agent_stops.py`): the rounds of both, and each
      // earlier run's own record, with the reply's round its last round is.
      // That run's rounds are headed from its record, not the last run's, and
      // its footer goes under its last bubble, as the live stream drew them.
      const earlierRuns = (Array.isArray(metadata.earlier_runs) ? metadata.earlier_runs : [])
        .filter((run) => run && typeof run === 'object' && Number.isInteger(Number(run.last_round)))
        .sort((a, b) => Number(a.last_round) - Number(b.last_round));
      const runOf = (roundNum) => earlierRuns.find((run) => roundNum <= Number(run.last_round)) || metadata;
      // The step a card names is the step of its own run — the teacher's and a
      // continuation's count from 1 live, on their cards and their meter — not
      // the reply's round it is placed by.
      //
      // `B1199`. A run resumed from an approval card counts from 1 too, but
      // it is the same turn as the reply that paused: its events carry
      // `step_offset`, the steps the turn took before its round 1, and a card
      // names `stepOf(round)` plus that (`shownStep`, the one rule the live
      // cards use).
      const stepOf = (round) => {
        const n = Number(round);
        if (!Number.isInteger(n) || n < 1) return round;
        const start = earlierRuns.reduce((s, run) => (Number(run.last_round) < n
          ? Math.max(s, Number(run.last_round)) : s), 0);
        return n - start;
      };
      // A footer, with the turn's pills (`B920`) and a run's own figures.
      const footWith = (wrap, figures) => {
        if (metadata?.memories_used?.length) wrap._memoriesUsed = metadata.memories_used;
        if (figures?.skills_injected?.length) wrap._skillsInjected = figures.skills_injected;
        if (metadata?.auto_escalated) wrap._autoEscalated = metadata.auto_escalated;
        if (metadata?.fallback_chain) wrap._fallbackChain = metadata.fallback_chain;
        wrap.appendChild(createMsgFooter(wrap));
        reactionsModule.drawSavedReactions(wrap, metadata);   // `B1736`
        if (figures) displayMetrics(wrap, figures);
      };
      let pendingAskUser = null;
      let lastWrap = null;
      let firstMsgAi = null;
      let lastMsgAi = null;

      // `P23-04` (CHAT-M-8). The call an approval let through is the first
      // thing its continuation did. It carries the round it was *asked* in, a
      // round of the reply before, and grouped by that it was drawn after the
      // answer that reports it.
      //
      // `B1199`. It was grouped into the continuation's first round with tools
      // instead, and a round draws its bubble before its rows — so a reload
      // put the continuation's round-1 reasoning above the approved row, where
      // the live stream draws the row first (the replay runs before round 1
      // asks the model anything). Slot 0 is before round 1, which is where it
      // happened.
      const toolsByRound = {};
      for (const ev of toolEvents) {
        const r = ev.round ?? 1;
        const bucket = ev.approval_digest ? 0 : r;
        if (!toolsByRound[bucket]) toolsByRound[bucket] = [];
        toolsByRound[bucket].push(ev);
      }
      // `P23-04` (CHAT-M-21). Each round's own reasoning, where the reply
      // kept it per round; a record from before keeps one string for the
      // turn, and it is drawn once, with the first round.
      const roundThinking = Array.isArray(metadata.round_thinking) ? metadata.round_thinking : null;
      const thinkingFor = (r) => {
        if (r < 0) return '';
        if (roundThinking) return String(roundThinking[r] || '').trim();
        return r === 0 ? String(metadata.thinking || '').trim() : '';
      };
      // `B1247` (fx2-chat). One turn, one reply: a step that only thought
      // hands its reasoning on to the next bubble this reply draws
      // (`carryTurnReasoning`), and its rows go above the bubble that holds it.
      // `ownWraps` are this reply's bubbles. The continuation an approval let
      // through is the same turn as the reply that paused at the card, so its
      // first bubble takes that reply's reasoning too — as the live stream does.
      const ownWraps = [];
      const continuesApproval = toolEvents.some((ev) => ev && ev.approval_digest);
      const takeReasoningAbove = (wrap) => {
        const above = reasoningAbove(wrap);
        if (above && (ownWraps.includes(above) || (continuesApproval && !ownWraps.length))) {
          carryTurnReasoning(above, wrap);
        }
      };

      const toolRounds = Object.keys(toolsByRound).map(Number);
      const maxRound = Math.max(toolRounds.length ? Math.max(...toolRounds) : 0, roundTexts.length);

      const firstRound = (toolsByRound[0] || []).length ? 0 : 1;
      // `B915`. The turn's notes, where the live stream drew them: after the
      // round each followed (its text, tools and stops), `0` before the first
      // round, and at the end when the saved record says no round. Continue ▸
      // continues from the turn's first bubble, as it does live.
      const noteOpts = { reply: () => firstMsgAi || lastWrap };
      const noteSlot = (note) => {
        if (!note || note.round == null) return 'end';
        const r = Number(note.round);
        if (!Number.isInteger(r)) return 'end';
        if (r === 0 && firstRound > 0) return 'start';
        return (r >= firstRound && r <= maxRound) ? r : 'end';
      };
      for (const note of agentNotes) {
        if (noteSlot(note) === 'start') renderAgentNote(box, note, noteOpts);
      }
      // `B1033`. The route trimmed this turn's context before its first step
      // (after any compaction, which is a note above): said from the record.
      const trimmedTurn = trimFromRecord(metadata);
      if (trimmedTurn) renderAgentNote(box, trimmedTurn);
      for (let roundNum = firstRound; roundNum <= maxRound; roundNum++) {
        const r = roundNum - 1;
        const txt = r >= 0
          ? resolveDocumentPlaceholderLinks((roundTexts[r] || '').trim(), metadata)
          : '';
        const think = /<think\b/i.test(txt) ? '' : thinkingFor(r);

        if (txt || think) {
          const wrap = document.createElement('div');
          wrap.className = 'msg msg-ai' + (r > 0 ? ' msg-continuation' : '');
          const roleEl = document.createElement('div');
          roleEl.className = 'role';
          const pair = replyModelPair(modelName, runOf(roundNum));
          const contModel = roundModels[r] || pair.actualModel || pair.requestedModel;
          const contEndpointId = r < roundEndpointIds.length
            ? roundEndpointIds[r]
            : pair.actualEndpointId;
          const contEndpointLabel = r < roundEndpointLabels.length
            ? roundEndpointLabels[r]
            : pair.actualEndpointLabel;
          roleEl.textContent = modelRouteLabel(
            pair.requestedModel,
            contModel,
            pair.requestedEndpointLabel,
            contEndpointLabel,
            pair.requestedEndpointId,
            contEndpointId,
          );
          if (
            pair.requestedModel
            && contModel
            && (
              !sameModelName(pair.requestedModel, contModel)
              || (pair.requestedEndpointId && contEndpointId && pair.requestedEndpointId !== contEndpointId)
            )
          ) {
            roleEl.title = pair.requestedModel + ' -> ' + contModel
              + ' (' + pair.requestedEndpointLabel + ' -> ' + contEndpointLabel + ')';
          }
          applyModelColor(roleEl, contModel);
          if (r === 0) roleEl.appendChild(roleTimestamp(metadata?.timestamp));
          wrap.appendChild(roleEl);
          const body = document.createElement('div');
          body.className = 'body';
          // Check if this is the last text round — sources go on top of final response
          var agentSourcesPrefix = '';
          var isLastTextRound = true;
          for (let rr = r + 1; rr < maxRound; rr++) {
            if ((roundTexts[rr] || '').trim()) { isLastTextRound = false; break; }
          }
          var agentFindingsSuffix = '';
          if (isLastTextRound && metadata?.web_sources?.length) {
            agentSourcesPrefix = buildSourcesBox(metadata.web_sources, 'web');
          } else if (isLastTextRound && metadata?.research_sources?.length) {
            agentSourcesPrefix = buildSourcesBox(metadata.research_sources, 'research');
          }
          if (isLastTextRound && metadata?.research_findings?.length) {
            agentFindingsSuffix = buildFindingsBox(metadata.research_findings);
          }
          // RAG document sources — restored on the final text round.
          if (isLastTextRound && metadata?.rag_sources?.length) {
            agentFindingsSuffix += buildRagSourcesBox(metadata.rag_sources);
          }
          // `P23-04` (CHAT-M-21): the round's reasoning, drawn as the live
          // stream drew it — a thinking block above the round's words.
          const shownTxt = think ? '<think>' + think + '</think>\n\n' + txt : txt;
          body.innerHTML = agentSourcesPrefix + markdownModule.processWithThinking(markdownModule.squashOutsideCode(shownTxt)) + agentFindingsSuffix;
          wrap.appendChild(body);
          wrap.dataset.raw = txt;
          if (metadata?._db_id) wrap.dataset.dbId = metadata._db_id;
          box.appendChild(wrap);
          takeReasoningAbove(wrap);
          ownWraps.push(wrap);
          lastWrap = wrap;
          if (!firstMsgAi) firstMsgAi = wrap;
          lastMsgAi = wrap;
        }

        const roundTools = toolsByRound[roundNum] || [];
        if (roundTools.length > 0) {
          // Reuse previous thread if no text separated us (merge consecutive tool rounds)
          let threadWrap = null;
          // `P23-04` (CHAT-M-8). The approved call takes the place of the row
          // that asked for it: one row per call, not the same call twice. Done
          // before a thread is chosen — the asked row's thread, emptied, goes.
          for (const ev of roundTools) {
            if (ev.approval_digest) dropAskedTwin(box, ev.approval_digest);
          }
          // `B1247`. The bubble at the foot only thought: it stays the last
          // thing the turn shows, and the rows go into the thread above it.
          const foot = box.children[box.children.length - 1];
          const thinker = isReasoningOnly(foot)
            && (ownWraps.includes(foot) || (continuesApproval && !ownWraps.length)) ? foot : null;
          if (thinker) {
            threadWrap = threadAbove(thinker);
            if (!threadWrap) {
              threadWrap = document.createElement('div');
              threadWrap.className = 'agent-thread';
              box.insertBefore(threadWrap, thinker);
            }
            threadWrap.classList.add('has-bottom');
          } else if (!txt && lastWrap && lastWrap.classList.contains('agent-thread')) {
            threadWrap = lastWrap;
          } else {
            threadWrap = document.createElement('div');
            threadWrap.className = 'agent-thread';
            // Extend line up if there's a chat bubble above
            if (txt) threadWrap.classList.add('has-top');
            box.appendChild(threadWrap);
          }
          for (const ev of roundTools) {
            if (ev.ask_user && !ev.ask_user.resolved) {
              pendingAskUser = askUserWithEffects(ev);
            }
            const ok = (ev.exit_code === 0 || ev.exit_code == null);
            // `P23-04` (CHAT-M-3, CHAT-M-24). A call that asked for approval
            // never ran, so its `ok` says nothing: it is *waiting* until
            // answered and *denied* when refused — read from the event's own
            // `ask_user.resolved`, which the server writes when it is answered.
            const outcome = approvalOutcome(ev);
            const asked = outcome && ev.ask_user && ev.ask_user.action ? ev.ask_user.action : null;
            // `P4-19`: the same builder the live path uses. This was the
            // second copy of the merged-pane markup.
            let outHtml = toolOutputPanesHtml(ev);
            const screenshotSrc = safeToolScreenshotSrc(ev.screenshot);
            if (screenshotSrc) {
              // `P20-04`: the fold's words from the one builder the live card uses.
              outHtml += `<details class="agent-tool-output"><summary>${esc(screenshotSummary(ev))}</summary><img src="${esc(screenshotSrc)}" alt="${esc(screenshotSummary(ev))}" style="max-width:100%;border-radius:6px;margin-top:6px;border:1px solid var(--border)" /></details>`;
            }
            // File-write/edit diff (persisted in the tool event) \u2014 re-render it
            // so it survives reload, matching the live stream.
            const evDiffHtml = buildDiffHtml(ev.diff);
            const node = document.createElement('div');
            // The agent's own todo list (P6-17) — persisted events carry the
            // same `command`/`output` the live stream sends, so the card
            // survives a reload identically. Same placement as live: between
            // the header and the fold.
            const evTodoHtml = buildTodoCard(ev);
            // `P4-01`: one builder. Hiding the raw-JSON command beside a diff
            // or a todo card is its rule now, not three separate copies of it.
            //
            // `P4-20`: a refused call reads as a refusal here too. Live it has
            // its own event; after a reload it is a persisted tool event with
            // `blocked` on it, and without this it came back as an ordinary
            // failure — the same card a command that was attempted and went
            // wrong would draw.
            applyAgentThreadNode(node, ev.blocked
              ? { ...blockedCardOptions({
                    tool: ev.tool, round: stepOf(ev.round), step_offset: ev.step_offset, command: ev.command,
                    full_command: ev.full_command, reason: ev.output,
                  }) }
              : {
                tool: ev.tool, state: 'done', ok, approved: ev.approved,
                round: shownStep({ round: stepOf(ev.round), step_offset: ev.step_offset }),   // `B1199`
                // `P20-03`: persisted with the event, so a reload says where it ran.
                ranIn: ev.ran_in, ranAs: ev.ran_as,
                ranOn: ev.ran_on,   // `B2502`
                // `B1878`: persisted with the event, so its workflow's door survives.
                workflowId: ev.workflow_id,
                infraChange: ev.infra_change,   // `B2722`
                command: ev.command, fullCommand: ev.full_command,
                // A call that never ran has no output to show; the gate's own
                // "Waiting for an exact user approval." is not one.
                output: outcome ? '' : outHtml, diff: evDiffHtml, todo: evTodoHtml,
                outcome: outcome || undefined,
                approvalDigest: asked ? asked.digest : undefined,
                approvalId: outcome && ev.ask_user ? ev.ask_user.approval_id : undefined,
              });
            // Click handling is delegated globally \u2014 see chat.js init.
            threadWrap.appendChild(node);
            if (evTodoHtml) demoteSupersededTodoCards();
          }
          // `P4-17`. The independent check's verdict, back in the round it
          // judged. It is not a tool event and does not belong in `tool_events`
          // — it rides the metrics envelope like `skills_injected` — so it is
          // matched to the round here rather than swept up with the tools.
          for (const finding of (metadata?.verifier_findings || [])) {
            if (Number(finding?.round) !== r + 1) continue;
            const vNode = document.createElement('div');
            applyAgentThreadNode(vNode, verifierCardOptions({ ...finding, round: stepOf(finding.round) }));
            threadWrap.appendChild(vNode);
          }
          // Check if next round has text — extend line down to connect
          const nextTxt = (roundTexts[r + 1] || '').trim();
          if (nextTxt) threadWrap.classList.add('has-bottom');
          lastWrap = threadWrap;

          for (const ev of roundTools) {
            if (ev.image_url) {
              box.appendChild(buildImageBubble(ev.image_url, ev.image_prompt, ev.image_model, ev.image_size, ev.image_quality, ev.image_id));
            }
          }
        }

        // `P4-10`. A guard that stopped the agent in this round, after the
        // round's own text and tools and before the next round's answer —
        // where the live stream drew it, by the function that drew it.
        for (const stop of agentStops) {
          if (Number(stop?.round) === roundNum) renderAgentStop(box, stop);
        }
        // `B939` / `B941`. The end of an earlier run: its footer, under its
        // last bubble (the end footer's rule, below).
        for (const run of earlierRuns) {
          if (Number(run.last_round) !== roundNum) continue;
          if (lastMsgAi && !lastMsgAi.querySelector('.msg-footer')) {
            // Its cost was counted when its own `metrics` arrived, live.
            footWith(lastMsgAi, Object.assign({}, run, { _fromHistory: true }));
          }
        }
        for (const note of agentNotes) {
          if (noteSlot(note) !== roundNum) continue;
          const drawn = renderAgentNote(box, note, noteOpts);
          // A note ends the thread above it: the next round's cards start a
          // thread of their own below it, as live (`_threadForNextCard`).
          if (drawn) lastWrap = drawn;
        }
      }
      // A stop whose round the loop never visited is still said, at the end,
      // rather than dropped.
      for (const stop of agentStops) {
        const stopRound = Number(stop?.round);
        if (!(stopRound >= firstRound && stopRound <= maxRound)) renderAgentStop(box, stop);
      }
      for (const note of agentNotes) {
        if (noteSlot(note) === 'end') renderAgentNote(box, note, noteOpts);
      }

      const firstWrap = lastMsgAi || lastWrap;
      // `P23-04` (CHAT-M-3). A turn that paused at an approval card and wrote
      // nothing is not a reply: the card's question was saved in its place
      // (so the model sees it was asked), and drawing a reply's footer under
      // it — tokens per second, copy, regenerate — made it read as one.
      const pausedAtApproval = toolEvents.some((ev) => approvalOutcome(ev))
        && !roundTexts.some((t) => String(t || '').trim());
      // Not on a bubble an earlier run's footer is already under (a last run
      // that wrote nothing): one bubble, one footer.
      if (!pausedAtApproval && firstWrap && firstWrap.classList.contains('msg-ai') && !firstWrap.querySelector('.msg-footer')) {
        footWith(firstWrap, metadata);
      }
      // `B1247` (fx2-chat). A turn the person stopped says so under its
      // reply, as the live Stop drew it — now that its record keeps its rows,
      // it is drawn here rather than as a plain message. Not under a turn that
      // paused at a card: that one asked, it did not stop.
      if (metadata.stopped && !pausedAtApproval && lastMsgAi && lastMsgAi.querySelector('.body')) {
        lastMsgAi.querySelector('.body').appendChild(stoppedLine(lastMsgAi, metadata));
      }

      if (window.hljs) {
        box.querySelectorAll('pre code:not(.hljs)').forEach(b => window.hljs.highlightElement(b));
      }
      if (markdownModule.renderMermaid) markdownModule.renderMermaid(box);
      if (markdownModule.revealOpenInIde) markdownModule.revealOpenInIde(box);
      if (pendingAskUser) {
        // Session history is rendered oldest-to-newest.  A later user message
        // removes this card; if there is none, the pending choice survives a
        // refresh.  Avoid stealing focus while the history is loading.
        renderAskUserCard(pendingAskUser, { focus: false, scroll: false });
      }
      bindRunDiagnostics(firstWrap, metadata.diagnostic_run_id, metadata.prior_diagnostic_ids);
      return lastWrap;
    }

    // --- Wake-task / supervisor system check-in ---
    // The self-wake mechanism injects "Did you finish?" as a user message
    // (or persisted history shows a "[Task] Self-check: <id>" envelope)
    // so the agent loop re-enters and re-checks status. Render as a
    // normal user-style bubble — same chrome as a real user message,
    // just with role "Supervisor" and a short summary body — instead of
    // a slim system chip. Matches chat style and integrates cleanly
    // into the conversation flow.
    let _isWakeCheck = !!(metadata?.wake_check_in || metadata?.hidden_from_user_view);
    if (!_isWakeCheck && typeof textRaw === 'string') {
      // Also catch historical messages persisted as "[Task] Self-check: <sid>"
      // (older wake tasks that didn't set wake_check_in metadata).
      if (/^\s*\[Task\]\s+Self-check:/i.test(textRaw)) {
        _isWakeCheck = true;
      }
    }
    if (_isWakeCheck) {
      // Supervisor self-check messages are an internal control signal —
      // skip rendering entirely so they don't show up in the conversation.
      return null;
    }

    // --- Standard single-bubble message ---
    const wrap = document.createElement('div');
    wrap.className = 'msg ' + (role === 'user' ? 'msg-user' : 'msg-ai');

    const r = document.createElement('div');
    r.className = 'role';
    const isSlash = metadata?.source === 'slash';
    const isCompacted = metadata?.compacted;
    const replyModels = replyModelPair(modelName, metadata);
    const resolvedModel = replyModels.actualModel || replyModels.requestedModel;
    var _roleText = role === 'user' ? 'You' : (isSlash || isCompacted) ? 'Pantheon' : modelRouteLabel(
      replyModels.requestedModel,
      resolvedModel,
      replyModels.requestedEndpointLabel,
      replyModels.actualEndpointLabel,
      replyModels.requestedEndpointId,
      replyModels.actualEndpointId,
    );
    if (role === 'assistant' && (metadata?.research || metadata?.research_clarification)) {
      _roleText += ' (Research)';
    }
    if (metadata?.group_model && role !== 'user') {
      _roleText = metadata.group_model;
    } else if (metadata?.character_name && role !== 'user' && !isSlash && !isCompacted) {
      _roleText = metadata.character_name;
    } else if (role === 'user' && metadata?.author) {
      // `B2562`. Someone the chat's owner let send to it: their name.
      _roleText = metadata.author;
    }
    r.textContent = _roleText;
    if (role !== 'user' && metadata && metadata.locality) {
      paintReplyLocality(r, metadata.locality, replyModels.actualEndpointLabel || '');   // `B2420`
    }
    if (role !== 'user') {
      const endpointChanged = Boolean(
        replyModels.requestedEndpointId
        && replyModels.actualEndpointId
        && replyModels.requestedEndpointId !== replyModels.actualEndpointId
      );
      if (!isSlash && !isCompacted && replyModels.requestedModel && resolvedModel && (!sameModelName(replyModels.requestedModel, resolvedModel) || endpointChanged)) {
        r.title = replyModels.requestedModel + ' -> ' + resolvedModel
          + ' (' + replyModels.requestedEndpointLabel + ' -> ' + replyModels.actualEndpointLabel + ')';
      }
      if (!isSlash && !isCompacted) applyModelColor(r, resolvedModel);
      r.appendChild(roleTimestamp(metadata?.timestamp));
    }

    const b = document.createElement('div');
    b.className = 'body';

    let text = markdownModule.squashOutsideCode(stripToolBlocks(textRaw || ''));
    // `B2262`. A message that replies to highlighted words carries them as a
    // preamble (`replyQuotes.withQuotes`); the bubble draws them as quote cards
    // above the person's own words, live and after a reload alike.
    let _replyQuotes = [];
    if (role === 'user' && typeof textRaw === 'string') {
      const split = replyQuotes.splitQuotes(textRaw);
      if (split.quotes.length) {
        _replyQuotes = split.quotes;
        text = markdownModule.squashOutsideCode(stripToolBlocks(split.body));
      }
    }
    if (role === 'assistant') {
      text = resolveDocumentPlaceholderLinks(text, metadata);
    }

    // For user messages, pull out vision-model image descriptions ([Image: name]\n
    // <multi-line desc>) into a collapsible "image description" section. Done for
    // ALL user messages (not just ones with attachment metadata) so it rebuilds
    // from the stored text even after a browser restart drops the cached attachments.
    const attachments = metadata?.attachments;
    const _visionBlocks = [];
    if (role === 'user') {
      text = text.replace(
        /\n*\[Image: ([^\]]+)\]\n([\s\S]*?)(?=\n*\[Image: |\n*\[Image attached: |\n*=== File: |\n*\[PDF content\]:|$)/g,
        (_m, name, desc) => { const d = desc.trim(); if (d) _visionBlocks.push({ name: name, desc: d }); return ''; }
      );
    }
    // With attachments present, also strip the embedded file/PDF/image-marker text.
    if (role === 'user' && attachments?.length) {
      // Strip === File: ... === blocks, [PDF content]: blocks, and [Image attached: ...] lines
      text = text
        .replace(/\n*=== File: .+? ===\n\[Type: .+?\]\n+```[\s\S]*?```/g, '')
        .replace(/\n*=== File: .+? ===\n\[Type: .+?\]\n+[\s\S]*?(?=\n*=== File:|$)/g, '')
        .replace(/\n*\[PDF content\]:[\s\S]*?(?=\n*\[PDF content\]|\n*=== File:|$)/g, '')
        .replace(/\n*\[Image attached: [^\]]+\]/g, '')
        .replace(/\n*\[Attached (?:document|non-text) file\]/g, '')
        // fx5-vision (`B1284`): the brackets the model is handed about an
        // attachment — not read, not heard, a document's or a PDF's text, a
        // transcript, a cut — are said to the person once, under the
        // attachment (`reach_note`). A reload drew them in the bubble as well,
        // and the live bubble never did.
        .replace(/\n*\[(?:Attached file|Attached document|PDF attached|Form attached): [^\]]*\]/g, '')
        .replace(/\n*\[(?:Document|PDF) content — [^\]]*\]:[\s\S]*?(?=\n*\[(?:Document|PDF) content — |\n*\[Recording attached: |\n*=== File:|$)/g, '')
        .replace(/\n*\[Recording attached: [^\]]*\](?::\n[\s\S]*?(?=\n*\[Recording attached: |\n*=== File:|$))?/g, '')
        .replace(/\n*\[Attachment (?:content truncated|omitted from inline context): [^\]]*\]/g, '')
        .trim();
    }

	    wrap.dataset.raw = text;
	    // `B2262`: the whole message, quotes included, is what an edit, a
	    // re-send and the cut on the server match against.
	    if (_replyQuotes.length) wrap.dataset.raw = textRaw;
	    if (metadata?._db_id) wrap.dataset.dbId = metadata._db_id;
    // The workstation project this person's turn ran in, so its reply's code
    // blocks can open there (`revealOpenInIde`, `src/code_from_chat.py`).
    if (role === 'user' && metadata?.workstation_project) wrap.dataset.project = metadata.workstation_project;
    // `B1214`: the compaction marker says what it is, so it is found by that.
    if (isCompacted && role !== 'user') wrap.dataset.compacted = 'true';
    // Prepend sources box if saved in metadata
    var sourcesPrefix = '';
    var findingsSuffix = '';
    if (role === 'assistant' && metadata?.research_sources?.length) {
      sourcesPrefix = buildSourcesBox(metadata.research_sources, 'research');
    } else if (role === 'assistant' && metadata?.web_sources?.length) {
      sourcesPrefix = buildSourcesBox(metadata.web_sources, 'web');
    }
    if (role === 'assistant' && metadata?.research_findings?.length) {
      findingsSuffix = buildFindingsBox(metadata.research_findings);
    }
    // RAG document sources — restored from metadata so they survive refresh.
    if (role === 'assistant' && metadata?.rag_sources?.length) {
      findingsSuffix += buildRagSourcesBox(metadata.rag_sources);
    }
    // If thinking is stored in metadata (not in text), reconstruct the full display
    if (role === 'assistant' && metadata?.thinking) {
      const thinkTime = metadata.thinking_time || null;
      const thinkHtml = markdownModule.processWithThinking(
        '<think' + (thinkTime ? ` time="${thinkTime}"` : '') + '>' + metadata.thinking + '</think>\n\n' + text
      );
      b.innerHTML = sourcesPrefix + thinkHtml + findingsSuffix;
	    } else {
	      b.innerHTML = sourcesPrefix + markdownModule.processWithThinking(text) + findingsSuffix;
	    }
	    b.dataset.raw = text;

    // The vision/OCR caption is stripped from the displayed text above (so the
    // bubble doesn't show the raw model output) but no longer rendered as an
    // inline collapsible — the user can still view/edit it via the "Caption"
    // button on the photo thumbnail. _visionBlocks is intentionally left unused
    // so the parsing-and-strip side-effect on `text` still happens.
    void _visionBlocks;

    // Add "Open Visual Report" button for persisted research messages
    if (role === 'assistant' && metadata?.research) {
      var _sid = window.sessionModule?.getCurrentSessionId?.();
      if (_sid) _appendReportButton(b, _sid);
    }

    // Style [Doc edit: ...] prefix in user messages
    if (role === 'user') {
      // Match compact format: [Doc edit: line X] instruction
      b.innerHTML = b.innerHTML.replace(
        /^(\s*(?:<p>)?\s*)\[Doc edit: (lines? [\d–\-]+)\]\s*/,
        '$1<span class="doc-edit-tag">Doc edit: $2</span> '
      );
      // Match raw format: "In the document, edit this specific text (line X):\n```\n...\n```\n\nInstruction: ..."
      // After markdown processing this becomes a <p> + <pre><code> block + <p>Instruction: text</p>
      const rawDocMatch = b.innerHTML.match(/In the document, edit this specific text \((lines? [\d–\-]+)\)/);
      if (rawDocMatch) {
        const lineRef = rawDocMatch[1];
        // Extract instruction text (after "Instruction: ")
        const instrMatch = b.textContent.match(/Instruction:\s*([\s\S]*)$/);
        const instrText = instrMatch ? instrMatch[1].trim() : '';
        b.innerHTML = '<span class="doc-edit-tag">Doc edit: ' + lineRef + '</span> ' + markdownModule.processWithThinking(instrText);
      }

      if (_replyQuotes.length) {
        b.insertBefore(replyQuotes.renderQuoteCards(_replyQuotes), b.firstChild);
        wrap.classList.add('msg-has-quotes');
      }

      // Render attachment cards
      if (attachments?.length) {
        b.appendChild(buildAttachCards(attachments));
      }
    }

    wrap.appendChild(r);
    wrap.appendChild(b);

    // Add stopped indicator + continue button for messages that were stopped by user
    if (role === 'assistant' && metadata?.stopped) {
      b.appendChild(stoppedLine(wrap, metadata));
    }

    if (metadata?.edited) {
      const editedIndicator = document.createElement('div');
      editedIndicator.className = 'edited-indicator';
      // `P23-04` (§ 5): said as the stopped line is — a word, not a bracket.
      editedIndicator.textContent = 'Edited';
      b.appendChild(editedIndicator);
    }

    // Restore variant navigation from saved metadata
    if (role === 'assistant' && metadata?.variants && metadata.variants.length > 1) {
      wrap.dataset.variants = JSON.stringify(metadata.variants);
      const idx = metadata.variantIndex ?? metadata.variants.length - 1;
      wrap.dataset.variantIndex = String(idx);

      // Show the selected variant's content
      const v = metadata.variants[idx];
      if (v) {
        b.innerHTML = variantHtml(v);
        wrap.dataset.raw = v.raw;
      }

      // Render nav
      const nav = document.createElement('span');
      nav.className = 'variant-nav';
      nav.addEventListener('click', (e) => e.stopPropagation());

      const divider = document.createElement('span');
      divider.className = 'variant-divider';
      divider.textContent = '|';
      nav.appendChild(divider);

      const tagLabel = document.createElement('span');
      const _icons = { regen: '\u21BB', shorter: '\u2702', simpler: '?', original: '\u25CB' };
      const _tl0 = metadata.variants[idx]?.label;
      tagLabel.className = 'variant-tag' + (_tl0 === 'shorter' ? ' variant-tag-scissors' : '');
      tagLabel.textContent = _icons[_tl0] || '';
      nav.appendChild(tagLabel);

      const prevBtn = document.createElement('button');
      prevBtn.className = 'variant-btn';
      prevBtn.textContent = '<';
      prevBtn.disabled = idx === 0;
      nav.appendChild(prevBtn);

      const numLeft = document.createElement('button');
      numLeft.className = 'variant-num';
      numLeft.textContent = String(idx + 1);
      numLeft.disabled = idx === 0;
      nav.appendChild(numLeft);

      const slash = document.createElement('span');
      slash.className = 'variant-slash';
      slash.textContent = '/';
      nav.appendChild(slash);

      const numRight = document.createElement('button');
      numRight.className = 'variant-num';
      numRight.textContent = String(metadata.variants.length);
      numRight.disabled = idx === metadata.variants.length - 1;
      nav.appendChild(numRight);

      const nextBtn = document.createElement('button');
      nextBtn.className = 'variant-btn';
      nextBtn.textContent = '>';
      nextBtn.disabled = idx === metadata.variants.length - 1;
      nav.appendChild(nextBtn);

      const switchFn = (newIdx) => {
        const vars = metadata.variants;
        if (newIdx < 0 || newIdx >= vars.length) return;
        const sv = vars[newIdx];
        b.innerHTML = variantHtml(sv);
        wrap.dataset.raw = sv.raw;
        wrap.dataset.variantIndex = String(newIdx);
        if (window.hljs) wrap.querySelectorAll('pre code').forEach(bl => window.hljs.highlightElement(bl));
        tagLabel.textContent = _icons[sv.label] || '';
        tagLabel.className = 'variant-tag' + (sv.label === 'shorter' ? ' variant-tag-scissors' : '');
        numLeft.textContent = String(newIdx + 1);
        numLeft.disabled = newIdx === 0;
        numRight.disabled = newIdx === vars.length - 1;
        prevBtn.disabled = newIdx === 0;
        nextBtn.disabled = newIdx === vars.length - 1;
      };
      prevBtn.addEventListener('click', (e) => { e.stopPropagation(); switchFn(parseInt(wrap.dataset.variantIndex) - 1); });
      numLeft.addEventListener('click', (e) => { e.stopPropagation(); switchFn(parseInt(wrap.dataset.variantIndex) - 1); });
      numRight.addEventListener('click', (e) => { e.stopPropagation(); switchFn(parseInt(wrap.dataset.variantIndex) + 1); });
      nextBtn.addEventListener('click', (e) => { e.stopPropagation(); switchFn(parseInt(wrap.dataset.variantIndex) + 1); });

      r.appendChild(nav);
    }

    if (role === 'assistant') {
      // The "N pinned" / "N recalled" pill in the footer reads from
      // wrap._memoriesUsed — propagate it from saved metadata so the pill
      // survives a page refresh (live-stream path sets it via SSE, but
      // history reloads need this assignment).
      if (metadata?.memories_used?.length) wrap._memoriesUsed = metadata.memories_used;
      // `P4-16`. Same propagation, same reason: the live stream sets this over
      // SSE and a reloaded thread has only the saved metadata to read from.
      if (metadata?.skills_injected?.length) wrap._skillsInjected = metadata.skills_injected;
      if (metadata?.auto_escalated) wrap._autoEscalated = metadata.auto_escalated;
      if (metadata?.fallback_chain) wrap._fallbackChain = metadata.fallback_chain;
      wrap.appendChild(createMsgFooter(wrap));
      reactionsModule.drawSavedReactions(wrap, metadata);   // `B1736`
      if (metadata) displayMetrics(wrap, metadata);
      // `B953`. The turn's context was summarised to fit before this reply was
      // asked for: the line above it, in the words the live toast used.
      const compaction = compactionFromRecord(metadata);
      if (compaction) renderAgentNote(box, compaction);
      // `B1033`. And trimmed to fit after that — the second shaping step —
      // in the words the live toast used.
      const trimmed = trimFromRecord(metadata);
      if (trimmed) renderAgentNote(box, trimmed);
    } else {
      // Add timestamp to user header (like AI messages)
      r.appendChild(roleTimestamp(metadata?.timestamp));

      wrap.appendChild(createUserMsgFooter(wrap));
      reactionsModule.drawSavedReactions(wrap, metadata);   // `B1736`
    }

    if (role === 'assistant') bindRunDiagnostics(wrap, metadata?.diagnostic_run_id, metadata?.prior_diagnostic_ids);
    box.appendChild(wrap);

    // TTS is now part of the msg-actions system
    if (role === 'assistant' && markdownModule.renderMermaid) {
      markdownModule.renderMermaid(wrap);
    }
    if (role === 'assistant' && markdownModule.revealOpenInIde) markdownModule.revealOpenInIde(wrap);
    return wrap;
  } catch (error) {
    console.error('Error in addMessage:', error);
    if (uiModule) uiModule.showError('Failed to add message: ' + error.message);
  }
}

const chatRenderer = {
  buildStoppedIndicator,   // `P23-04` (CHAT-U-18)
  dropAskedTwin,           // `P23-04` (CHAT-M-8)
  dropApprovalPlaceholder, // `P23-04` (CHAT-M-3)
  bubbleReplyText,         // `P23-04` (CHAT-M-3)
  shortModel,
  sameModelName,
  modelRouteLabel,
  replyModelPair,
  localityText,         // `B2420`
  paintReplyLocality,   // `B2420`
  modelColor,
  applyModelColor,
  getModelCost,
  isCostTrackedEndpoint,
  isSubscriptionEndpoint,
  getImageCost,
  getSessionCost,
  resetSessionCost,
  updateSessionCostUI,
  recordSessionMetricsCost,
  roleTimestamp,
  stripToolBlocks,
  copyMessageText,
  safeToolScreenshotSrc,
  safeDisplayImageSrc,
  variantHtml,
  removeAskUserCards,
  renderAskUserCard,
  approvalExpiryLine,
  buildSourcesBox,
  buildFindingsBox,
  parseTodoList,
  buildTodoCard,
  appendReportButton,
  buildImageBubble,
  hideWelcomeScreen,
  showWelcomeScreen,
  bindRunDiagnostics,
  createMsgFooter,
  displayMetrics,
  addMessage,
  buildAttachCards,
  updateMessageAttachments,
  markAttachmentReach,
};

export default chatRenderer;
