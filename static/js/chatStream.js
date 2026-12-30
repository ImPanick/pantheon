// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/chatStream.js
// SSE event handlers extracted from chat.js handleChatSubmit
// Handles: ui_control events, background stream management, mid-run steering

import uiModule from './ui.js';
import Storage from './storage.js';
import themeModule from './theme.js';
import markdownModule from './markdown.js';
import sessionModule from './sessions.js';
import { labelInfo, notificationFor, toastFor } from './chatLabels.js';   // `B2415`
import documentModule from './document.js?v=20261009approvalcensus';

import { scrollBehavior } from './motion.js';
// Tool approvals are control-plane submits for the current chat. chat.js
// deliberately leaves the composer untouched, then programmatically clicks the
// shared send button after it records the sealed approval id/decision. That
// button is polymorphic: with an empty composer it can mean New chat or Record
// voice instead of Send. Intercept only the programmatic approval click and
// route it through the form submit path, which already reaches chat.js directly.
document.addEventListener('pantheon:tool-approval', () => {
  const sendButton = document.querySelector('.send-btn');
  const chatForm = document.getElementById('chat-form');
  if (!sendButton || !chatForm) return;

  const interceptApprovalClick = (event) => {
    // A real user click must retain the normal send/new-chat/STT behavior.
    if (event.isTrusted) return;
    sendButton.removeEventListener('click', interceptApprovalClick, true);
    event.preventDefault();
    event.stopImmediatePropagation();
    if (chatForm.requestSubmit) chatForm.requestSubmit();
    else chatForm.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
  };

  sendButton.addEventListener('click', interceptApprovalClick, true);
  // Fail-safe cleanup if the approval continuation never reaches its deferred
  // synthetic click (for example because the surrounding view is torn down).
  setTimeout(() => {
    sendButton.removeEventListener('click', interceptApprovalClick, true);
  }, 60000);
}, true);

/* ══ Mid-run steering (P6-18) ══════════════════════════════════════════════
 *
 * Two verbs, not one. **Enter queues** — the message waits until the current
 * response has finished, which is `chat.js` `_queueAgentRequest` and is not
 * touched here. **Cmd/Ctrl+Enter steers** — the message is handed to the run
 * that is *already going*.
 *
 * What steering can honestly promise, read off the backend rather than wished
 * for: `src/agent_loop.py` binds one provider request per round and cannot
 * interrupt a round that is already streaming, so a steer lands at the agent's
 * **next step**, not instantly. Every string in this file says "next step" for
 * that reason — see the `Mid-run steering` block in `src/agent_loop.py`.
 *
 * `Law 15`: a key binding nobody can discover is not a feature. The visible
 * control is **Steer now on a queued message** (`queuePanel.js`): Enter queues,
 * which everyone finds, and the queued row then offers to hand those words to
 * the run instead of waiting. Until 2026-11-01 this module also drew a bar of
 * its own over the composer for the whole run ("Working… ⌘⏎ steers, ⏎ queues
 * · Steer now"); the owner: *"we know it's working — not needed until a
 * message pops up in queue, and even then the message should be unaccompanied
 * aside from Edit and Steer Now, and its number in the queue."* So this module
 * now keeps only the ANSWER — is a steer on offer for the run in flight — and
 * says it (`pantheon:steer-offer`); the queue draws the control.
 *
 * Capability probe: the transport is `POST /api/chat/steer/{session_id}`. Until
 * that route exists the probe fails, **nothing is offered, and Cmd/Ctrl+Enter
 * keeps its current behaviour** — no dead control, no stolen key binding, no
 * promise the server cannot keep (`Law 13`).
 */

const STEER_API_BASE = window.location.origin;

let _steerSupported = null;      // null = not probed yet, then true | false
let _steerProbeInFlight = false;
let _steerOffered = false;       // a steer is on offer for the run in flight
let _steerPending = 0;           // steers accepted and not yet `steer_applied`
let _steerPendingQueued = 0;     // of those, the ones that came off the queue's rows (`B1741`)
let _steerBoundSessionId = '';   // the session the offer currently belongs to
let _steerKeyBound = false;
// Set the first time a `steer_applied` event actually reaches this module. It
// is the difference between "the confirmation channel is live and this steer
// missed the run" and "we have no confirmation channel, so say nothing".
let _steerConfirmSeen = false;
// `B14`. null until THIS run says what it is; then true | false. The capability
// probe answers a per-BUILD question and `_steerChatModeOnly` answers a
// per-COMPOSER one, and steerability is neither: the server decides it per run
// (`routes/chat_routes.py` `_stream_is_steerable`) and now announces the same
// value it gates the refusal on. Null keeps today's behaviour exactly — an old
// server never sends the event and the composer's guess stands — so nothing
// that works now stops working.
let _steerRunAnswer = null;
// `B81`. null until the composer says, then true | false. The PROVISIONAL half
// of the same question `_steerRunAnswer` answers authoritatively — not a second
// fact and not a second transport, just the existing client-side guess moved to
// where its terms are readable and delivered on the event that already
// announces the turn (`pantheon:chat-busy-change`). Held until the run ends, so
// a later re-announcement of the same busy state (`setStreamingState`) cannot
// erase it; reset to null there, because the next run is a new question.
let _steerComposerAnswer = null;
// Whether this page's `chat.js` announces verdicts at all. `B14` established
// that a second `active` edge with no `inactive` between them is a new run and
// must reset the run's own answer, because on a build with no verdicts those
// edges are all there is. `B81` gives the send path a marker the
// re-announcements do not carry, so the two can finally be told apart — but
// only once one verdict has actually been seen. Until then, `B14`'s rule stands
// unchanged.
let _steerVerdictsSeen = false;

const _steerIsMac = (() => {
  try {
    const p = (navigator.userAgentData && navigator.userAgentData.platform)
      || navigator.platform || '';
    return /mac|iphone|ipad|ipod/i.test(p);
  } catch (_) { return false; }
})();
/** The steer key, named where the queue offers *Steer now* (`queuePanel.js`). */
export const STEER_KEY_LABEL = _steerIsMac ? '⌘⏎' : 'Ctrl+⏎';

/** Same predicate app.js uses to decide the composer is talking to a live run
 *  (`_isForegroundChatBusy`). Reused verbatim rather than re-derived so the two
 *  can never disagree about whether Enter queues. Note its deliberate ~1.2s
 *  tail after a stream ends: a steer sent inside that tail is refused by the
 *  server (no active run) and falls back to the queue, which is correct.
 *  `B1558`: the run's window (`__pantheonChatRunUntil`), not the chat-priority
 *  one, which typing in the composer holds open for 15 s with nothing running. */
function _steerChatBusy() {
  try {
    const sendBtn = document.querySelector('.send-btn');
    return !!window.__pantheonChatBusy
      || Date.now() < (window.__pantheonChatRunUntil || 0)
      || !!document.querySelector('.send-btn[data-mode="streaming"], .send-btn.send-pending')
      || !!(sendBtn && (sendBtn.title || '').toLowerCase().includes('stop'));
  } catch (_) { return false; }
}

function _steerSessionId() {
  try { return (sessionModule && sessionModule.getCurrentSessionId()) || ''; }
  catch (_) { return ''; }
}

/**
 * True when this turn is a plain chat turn — no agent loop, so no rounds.
 *
 * Unknown counts as steerable: the server is the authority and refuses what it
 * cannot deliver, so a missing getter costs one honest refusal rather than
 * silently hiding a working control.
 *
 * `B14`: this is a GUESS, and it is only consulted until the run says otherwise.
 * It reads the composer's mode toggle, which is not what the server decides the
 * turn is — see `_steerRunAnswer`.
 */
function _steerChatModeOnly() {
  try {
    const get = window.__pantheonGetChatMode;
    return typeof get === 'function' && get() === 'chat';
  } catch (_) {
    return false;
  }
}

/**
 * Does anything the CLIENT can see say this turn cannot take a steer? (`B81`)
 *
 * `P6-18` asked one term — is the composer in chat mode — and drew the bar
 * whenever the answer was no. That left a research turn drawing a bar for the
 * ~880 lines of composer setup plus a network round trip it takes
 * `stream_steerable` to contradict it, because research is sent in AGENT mode:
 * the one term it read says nothing about the case. `chat.js` now evaluates the
 * terms it can actually see — the mode AND the research toggle, which is still
 * checked at send-path entry and cleared just before the POST — and ships the
 * verdict on the busy edge that raises the bar.
 *
 * `_steerChatModeOnly` stays as the fallback rather than being deleted
 * (`Law 1`): the busy event has other dispatchers' worth of history and any
 * edge that arrives without a verdict must behave exactly as it does today.
 *
 * Whatever this says, the run overrules it — `handleStreamSteerable` runs in
 * both directions, so a turn the composer wrote off still gets its bar if the
 * server says it is steerable.
 */
function _steerComposerSaysNo() {
  if (_steerComposerAnswer !== null) return _steerComposerAnswer === false;
  return _steerChatModeOnly();
}

function _steerComposer() {
  return document.getElementById('message');
}

/** The offer, said once each time it changes. `queuePanel.js` listens and
 *  draws *Steer now* on each queued message while it stands, *Send now* when
 *  it does not; `chat.js` asks `canSteerNow()` for the same answer. */
function _announceSteerOffer() {
  try {
    window.dispatchEvent(new CustomEvent('pantheon:steer-offer', { detail: { offered: _steerOffered } }));
  } catch (_) {}
}

function _withdrawSteer() {
  const was = _steerOffered;
  _steerOffered = false;
  _steerPending = 0;
  _steerBoundSessionId = '';
  if (was) _announceSteerOffer();
}

/** A steer is on offer for the run in flight, bound to the session current at
 *  THIS moment (the `P6-01` defect class: a steer belongs to one conversation). */
function _offerSteer() {
  if (_steerSupported !== true) return false;
  const sid = _steerSessionId();
  if (_steerOffered && _steerBoundSessionId === sid) return true;
  _steerOffered = true;
  _steerBoundSessionId = sid;
  _announceSteerOffer();
  return true;
}

/** Whether a steer is on offer right now. The queue's rows read `canSteerNow`,
 *  which adds the live-run check; this is the offer itself, for the tests that
 *  pin WHEN it is made (`B81`: never before the run has answered on a turn the
 *  composer can see is not steerable). */
export function isSteerOffered() {
  return _steerOffered;
}

/** How many accepted steers are still waiting for a `steer_applied`. */
function _steerPendingCount() {
  return _steerPending;
}

/** Hand the text to the queue instead, and say so. The queue is `chat.js`'s and
 *  stays the only queue (`Law 14`); this never builds a second one.
 *  `B1718`: `spoken` is a voice chat's turn, which is not in the composer —
 *  it goes to the same queue by `queueSpokenTurn`. */
function _queueInsteadOfSteering(reason, spoken = '') {
  let queued = false;
  try {
    const cm = window.chatModule;
    queued = spoken
      ? !!(cm && cm.queueSpokenTurn && cm.queueSpokenTurn(spoken))
      : !!(cm && cm.queueStreamingComposerRequest && cm.queueStreamingComposerRequest());
  } catch (_) { queued = false; }
  try {
    if (queued) {
      uiModule.showToast && uiModule.showToast(reason + ' — queued for after this response instead');
    } else if (!spoken) {
      // The queue declined too (nothing is streaming any more). The text was
      // never cleared, so say where it is rather than leaving the user guessing.
      uiModule.showError && uiModule.showError(
        reason + ' — your message is still in the composer, press Enter to send it');
    }
  } catch (_) {}
  return queued;
}

/** Whether the composer holds a file the send would take (fx5-vision). */
function _composerHoldsFiles() {
  try {
    const fh = window.fileHandlerModule;
    return !!(fh && typeof fh.getPendingCount === 'function' && fh.getPendingCount() > 0);
  } catch (_) { return false; }
}

function _clearComposerAfterSteer(input) {
  if (!input) return;
  input.value = '';
  try { input.dispatchEvent(new Event('input', { bubbles: true })); } catch (_) {}
  try { if (uiModule.autoResize) uiModule.autoResize(input); } catch (_) {}
  try { window._updateSendBtnIcon && window._updateSendBtnIcon(); } catch (_) {}
}

/**
 * Ask the server whether this build can steer, once per page load.
 * A missing route is the expected answer on a build where the transport has
 * not landed: it resolves `false`, nothing is drawn and no key is rebound.
 */
async function probeSteerSupport() {
  if (_steerSupported !== null || _steerProbeInFlight) return _steerSupported;
  const sid = _steerSessionId();
  if (!sid) return null;
  _steerProbeInFlight = true;
  try {
    const res = await fetch(`${STEER_API_BASE}/api/chat/steer/${encodeURIComponent(sid)}`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ probe: true }),
    });
    // 404/405 = route absent. Anything else (including 409 "no active run")
    // means the endpoint is there and answering.
    _steerSupported = !(res.status === 404 || res.status === 405 || res.status === 501);
  } catch (_) {
    _steerSupported = false;
  } finally {
    _steerProbeInFlight = false;
  }
  return _steerSupported;
}

/**
 * `B1718`. Whether a steer sent now can reach the run in flight: this build
 * has the route, a run is live, and neither the run (`stream_steerable`) nor
 * the composer's guess has said it cannot take one. A voice chat asks this
 * before it steers with what the person said, and otherwise stops the reply.
 */
export function canSteerNow() {
  if (_steerSupported !== true || !_steerChatBusy()) return false;
  if (_steerRunAnswer !== null) return _steerRunAnswer === true;
  return !_steerComposerSaysNo();
}

/**
 * Send one steer to the run in flight for the current session.
 * Bound to the session read at THIS moment, never at delivery: a steer is
 * addressed to one conversation and posting it into another is the P6-01
 * defect in a different costume.
 *
 * `B1718`. `{ spoken: true }` is a voice chat's turn: the words are not in
 * the composer, so the composer is neither read for pictures nor cleared,
 * and a refusal queues the words themselves (`queueSpokenTurn`). It answers
 * `'steered'`, `'queued'` or `false` rather than a boolean, because the call
 * waits for a steer differently from a queued turn.
 *
 * `{ queued: true }` is a message already in the queue (*Steer now* on its
 * row): the composer is not touched either, and a refusal leaves the message
 * where it is — it is queued already — and says why. Answers `'steered'` or
 * `false`.
 */
export async function submitSteer(text, { spoken = false, queued = false, ticket = null } = {}) {
  const body = String(text || '').trim();
  if (!body) return false;
  const fallBack = (reason) => {
    if (queued) {
      try { uiModule.showToast && uiModule.showToast(reason + ' — it stays in the queue'); } catch (_) {}
      return false;
    }
    const queuedNow = _queueInsteadOfSteering(reason, spoken ? body : '');
    return spoken ? (queuedNow ? 'queued' : false) : false;
  };
  const sid = _steerSessionId();
  if (!sid) return fallBack('No active chat to steer');
  // fx5-vision (`B1280`). A steer is words only — `/api/chat/steer` takes
  // text — so a picture in the composer stayed in the tray while its words
  // steered the run without it (measured on `0345288` in Chromium: the steer
  // posted `{"text": …}` alone and the thumbnail stayed). The queue carries
  // attachments, so a message with a picture waits for the run instead.
  if (!spoken && !queued && _composerHoldsFiles()) {
    _queueInsteadOfSteering("A picture can't steer a running reply");
    return false;
  }
  if (!queued && window.chatModule?.submitBoundCorrection) {
    return window.chatModule.submitBoundCorrection(body, sid, spoken);
  }
  const input = (spoken || queued) ? null : _steerComposer();
  try {
    const res = await fetch(`${STEER_API_BASE}/api/chat/steer/${encodeURIComponent(sid)}`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: body, ...(ticket || {}) }),
      ...(ticket && globalThis.AbortSignal?.timeout ? { signal: AbortSignal.timeout(15000) } : {}),
    });
    if (res.status === 404 || res.status === 405 || res.status === 501) {
      _steerSupported = false;
      _withdrawSteer();
      return fallBack('Steering is not available on this server');
    }
    let data = {};
    try { data = await res.json(); } catch (_) { data = {}; }
    // No acknowledgement is not evidence of non-delivery. Let the queue
    // reconcile with this generation's receipt before allowing a second send.
    if (ticket && (res.status >= 500 || data.accepted == null || data.reason === 'run_changed'
                   || data.reason === 'no_active_run' || data.state)) return 'unconfirmed';
    if (!res.ok || data.accepted === false) {
      const why = {
        // Covers both causes the server folds into this reason: the run
        // finished, and the run cannot take a steer at all (a plain chat or
        // image turn). Saying "already finished" for the second was wrong, and
        // the sentence has to hold for whichever one it was.
        no_active_run: 'There is no agent run to steer right now',
        too_many: 'Too many steers are already waiting',
        too_long: 'That steer is too long to send mid-run',
        empty: 'Nothing to steer with',
      }[data.reason] || 'Could not steer that';
      return fallBack(why);
    }
    if (input && sid === _steerSessionId() && input.value.trim() === body) _clearComposerAfterSteer(input);
    if (data.handed) {
      // `B3011`. The words were for Apollo, or may have been: chat.js draws it.
      try { document.dispatchEvent(new CustomEvent('pantheon:handed', { detail: { words: body, handed: data.handed, session: sid } })); } catch (_) {}
      // Passed on whole, no run is waiting to pick them up.
      if (data.handed.gone) return (spoken || queued) ? 'handed' : true;
    }
    // Identified rows own their own pending state. A late HTTP response
    // must not resurrect a count after its live receipt already arrived.
    if (ticket) return 'steered';
    _steerPending++;
    if (queued) _steerPendingQueued++;
    try {
      uiModule.showToast && uiModule.showToast('Steering — the agent picks this up at its next step');
    } catch (_) {}
    return (spoken || queued) ? 'steered' : true;
  } catch (err) {
    if (ticket) return 'unconfirmed';
    return fallBack('Steering failed: ' + ((err && err.message) || err));
  }
}

/** Cmd/Ctrl+Enter in the composer, in the CAPTURE phase.
 *  app.js binds plain Enter on `#message` itself and does not exclude the
 *  modifier, so without capturing first Cmd/Ctrl+Enter would fall through to
 *  the queue. The key is only taken when steering is genuinely available and a
 *  run is genuinely live; every other case is left exactly as it was. */
function _steerKeydown(e) {
  if (e.key !== 'Enter' || e.isComposing || e.repeat) return;
  if (!(e.metaKey || e.ctrlKey) || e.shiftKey || e.altKey) return;
  if (_steerSupported !== true) return;
  // The run has said it cannot consume a steer (`B14`). Hand the key back
  // rather than spending a round trip to be refused: app.js's plain-Enter
  // binding does not exclude the modifier, so the text lands in the same queue
  // the refusal would have put it in, with no "Steering…" toast in front of it.
  if (_steerRunAnswer === false) return;
  const input = _steerComposer();
  if (!input || e.target !== input) return;
  if (!_steerChatBusy()) return;
  const text = (input.value || '').trim();
  if (!text) return;
  e.preventDefault();
  e.stopImmediatePropagation();
  submitSteer(text);
}

/** `pantheon:chat-busy-change` is chat.js's own "a foreground run started /
 *  ended" signal (`_setForegroundChatBusy`) and app.js already listens to it.
 *  Reusing it means the bar can never disagree with the composer about whether
 *  a run is live, and costs no polling. */
export function initSteerControl() {
  if (_steerKeyBound) return false;   // idempotent: one keydown hook, one busy hook
  _steerKeyBound = true;
  document.addEventListener('keydown', _steerKeydown, true);
  window.addEventListener('pantheon:chat-busy-change', async (e) => {
    const active = !!(e && e.detail && e.detail.active);
    if (!active) {
      // A steer accepted in the last moments of a run can miss it: the loop
      // ended before it reached a round boundary. Say so — but only when the
      // confirmation channel has been seen working at least once, or a build
      // without it would cry wolf on every steer that landed perfectly well.
      // `B1741`. A steer that came off a queued row is not lost with the run:
      // the row stayed in the queue, marked, until the run picked it up
      // (`pantheon:steer-applied`), and chat.js un-marks it on this same edge
      // so the drain sends it next. Say that, rather than "send it again".
      const fromQueue = _steerPendingQueued;
      _steerPendingQueued = 0;
      const missed = _steerConfirmSeen ? Math.max(0, _steerPendingCount() - fromQueue) : 0;
      if (fromQueue) {
        try {
          uiModule.showToast && uiModule.showToast(
            fromQueue === 1
              ? 'The response finished before your queued message was picked up — it stays in the queue and goes next'
              : `${fromQueue} queued messages were not picked up before the response finished — they stay in the queue and go next`,
            { duration: 7000 });
        } catch (_) {}
      }
      if (missed) {
        try {
          uiModule.showToast && uiModule.showToast(
            missed === 1
              ? 'The response finished before your steer was picked up — send it again if it still applies'
              : `${missed} steers were not picked up before the response finished — send them again if they still apply`,
            { duration: 7000 });
        } catch (_) {}
      }
      _withdrawSteer();
      _steerRunAnswer = null;
      _steerComposerAnswer = null;
      return;
    }
    // A new run: what the last one said about itself does not carry over. This
    // is the whole reason the answer is per-run rather than per-page (`B14`).
    //
    // `B81`. A busy edge that CARRIES a verdict is a turn starting — that is
    // the send path, and only the send path, announcing itself. One without is
    // a re-announcement of the run already going (`setStreamingState`,
    // `_syncForegroundStreamGlobals`), and it must change nothing: resetting
    // the run's own answer there threw away the only authoritative fact in
    // hand, and recomputing the composer's would answer "steerable" for the
    // exact turn this row is about, because the research toggle has been
    // cleared by then. Per-run freshness is kept by the `active === false`
    // branch above, which clears both — including on a build whose `chat.js`
    // sends no verdict at all, where this stays exactly today's behaviour.
    if (typeof (e && e.detail && e.detail.steerable) === 'boolean') {
      _steerVerdictsSeen = true;
      _steerRunAnswer = null;
      _steerComposerAnswer = e.detail.steerable;
    } else if (!_steerVerdictsSeen) {
      // No verdict has ever been seen here, so this edge cannot be told apart
      // from a turn starting. `B14`'s rule, kept verbatim for that build.
      _steerRunAnswer = null;
    }
    if (_steerSupported === null) await probeSteerSupport();
    // `B1253` (fx2-doors). The probe is awaited the first time on a page, and
    // a turn can end inside that wait: a slash command raises the busy edge
    // before it knows it is one (`handleChatSubmit`) and drops it before the
    // probe answers. This went on to offer a steer over an idle chat, where it
    // stayed until the next turn took it down. The run's own flag, read after
    // the wait — not `_steerChatBusy()`, whose ~1.2 s tail outlives the run
    // (and which typing in the composer held true for 15 s until `B1558`).
    if (!window.__pantheonChatBusy) return;
    if (_steerSupported !== true) return;
    // The stream can beat the probe on the first run of a page, so its verdict
    // is re-read after the await rather than assumed not to have arrived (`B14`).
    if (_steerRunAnswer === false) { _withdrawSteer(); return; }
    // Chat mode has no rounds, so it has no step boundary to deliver a steer
    // at, and the server refuses one — correctly, since accepting it would
    // report words as landing that nothing would ever read. Drawing the bar
    // anyway would offer a control that always declines, which is the `Law 15`
    // failure this whole feature exists to avoid.
    //
    // This stays the PROVISIONAL answer only (`B14`). The composer's mode is
    // not the turn's mode: `research_pending` runs research on a message sent
    // with the toggle cleared, and auto-escalation runs the agent loop on a
    // turn typed in chat mode — so this guess is wrong in both directions, and
    // in the second it withholds a bar from a run that would have taken the
    // steer. It is kept because it costs nothing and is right most of the time
    // in the window before the run answers, and because a server that does not
    // send `stream_steerable` must keep behaving exactly as it does today.
    //
    // `B81` widened it from one term to the two the client can evaluate, so a
    // research turn started from the toggle is now caught here rather than a
    // round trip later. What remains wrong is what the client genuinely cannot
    // see: an image-generation session, and a `research_pending` continuation
    // whose toggle is already clear. Both are still corrected by the run's own
    // answer, which is the only thing that knows.
    if (_steerRunAnswer === null && _steerComposerSaysNo()) { _withdrawSteer(); return; }
    // A run that belongs to a different chat than the one on screen gets a
    // fresh offer rather than another session's pending count.
    if (_steerOffered && _steerBoundSessionId && _steerBoundSessionId !== _steerSessionId()) {
      _withdrawSteer();
    }
    _offerSteer();
  });
  return true;
}

/**
 * `stream_steerable` from `routes/chat_routes.py`: this run's own answer to
 * "can a steer reach you", emitted as the stream's first event and carrying the
 * exact value `agent_runs.start` was given (`B14`).
 *
 * `P6-18` gated the bar on the composer's mode getter, which closed the
 * chat-mode case and left three others open — a research turn, an
 * image-generation session, and a compare pane all draw a bar the server then
 * refuses with `no_active_run`. None of them is visible from the composer:
 * research in particular is decided server-side from `research_pending` on a
 * message whose research toggle `chat.js` has already cleared. So the fix is
 * not a fourth client-side rule but the end of client-side rules — the one
 * predicate that decides the refusal now also decides the affordance.
 *
 * It runs in both directions. `false` takes the bar down; `true` puts it up,
 * which is a control the user did not have before on an auto-escalated turn —
 * chat mode promoted to agent IS steerable, and the composer's guess was hiding
 * a bar that would have worked.
 */
export function handleStreamSteerable(data) {
  const steerable = !!(data && data.steerable);
  _steerRunAnswer = steerable;
  if (!steerable) { _withdrawSteer(); return; }
  // Only while a run is actually live: this event is replayed from the run's
  // buffer on `/api/chat/resume`, and a replay that arrives after the run ended
  // must not resurrect the offer.
  if (_steerSupported === true && _steerChatBusy()) _offerSteer();
}

/**
 * `steer_applied` from `src/agent_loop.py`: the steer actually reached the
 * model, at round `round`. Purely a confirmation — the toast at acceptance
 * said it was on its way, and this one says it landed.
 */
export function handleSteerApplied(data) {
  _steerConfirmSeen = true;
  // The words the step picked up, as the loop names them. One steered while
  // this event was on its way is not among them: it waits for the next step.
  const steers = data && Array.isArray(data.steers) ? data.steers.map(String) : null;
  const ids = Array.isArray(data?.steer_ids) ? data.steer_ids : [];
  const anonymous = steers ? Math.max(0, steers.length - ids.filter(Boolean).length) : _steerPending;
  const landed = Math.min(_steerPending, anonymous);
  const fromQueue = Math.min(_steerPendingQueued, landed);
  _steerPending -= landed;
  _steerPendingQueued -= fromQueue;
  if (!landed && !(steers && steers.length)) return;
  const round = Number((data && data.round) || 0);
  // `B1741`. The queue's rows that were steered leave the queue now, not at
  // acceptance: the ones this step picked up, by their words. chat.js listens.
  try {
    window.dispatchEvent(new CustomEvent('pantheon:steer-applied', { detail: { count: landed, queued: fromQueue, round, ...(steers ? { steers } : {}),
      ...(ids.length ? { ids, runId: data.runId, sessionId: data.sessionId } : {}) } }));
  } catch (_) {}
  if (!landed) return;
  try {
    uiModule.showToast && uiModule.showToast(
      (landed === 1 ? 'Your steer was picked up' : `${landed} steers were picked up`)
      + (round ? ` at step ${round}` : ''));
  } catch (_) {}
}

initSteerControl();

/**
 * Handle a ui_control SSE event — AI-driven UI manipulation.
 * Extracted from the duplicated ui_control + tool_output.ui_event handlers.
 */
/**
 * Chat toggle name → the hidden checkbox that holds its state. `H19`.
 *
 * There were three copies of this map and they disagreed. This one was
 * complete; the two in `slashCommands.js` were missing `rag` and `incognito`,
 * which is why `_cmdToggleRag` — a handler that exists, in `slashCommands.js` — could not
 * have worked even if it had been registered: `toggleMap['rag']` was
 * `undefined`, `getElementById(undefined)` was null, and the function returned
 * without doing anything or saying so.
 *
 * `Law 14`, the same shape as the keybind table two commits earlier: not a
 * fourth map, the complete one becoming the only one.
 */
/**
 * `B701`. Where a mode the assistant set (`ui_control set_mode`) keeps the
 * person's own mode: `{ own, set }` inside the stored toggles. Read once, at
 * load, by `restorePersonsMode`; dropped the moment the person picks a mode
 * themselves, because from then on the mode is theirs again.
 */
export const ASSISTANT_MODE_KEY = 'mode_set_by_assistant';

/**
 * `B701`. On load: the person's own mode back, when the stored one is still the
 * one the assistant set. A mode changed since — by the person, Nobody, Compare
 * — is left as it is. Returns whether anything was put back.
 */
export function restorePersonsMode(store = Storage) {
  try {
    const ts = store.getJSON(store.KEYS.TOGGLES, {}) || {};
    const marker = ts[ASSISTANT_MODE_KEY];
    if (marker === undefined) return false;
    delete ts[ASSISTANT_MODE_KEY];
    const putBack = !!(marker && typeof marker === 'object' && marker.own && ts.mode === marker.set);
    if (putBack) ts.mode = marker.own;
    store.setJSON(store.KEYS.TOGGLES, ts);
    return putBack;
  } catch (_) {
    return false;
  }
}

/** `B701`. The person picking a mode themselves makes it theirs: the marker
 *  goes, so the next load does not put an older one back. */
function _forgetAssistantMode(event) {
  if (!event || !event.isTrusted) return;
  const t = event.target;
  const btn = t && typeof t.closest === 'function' ? t.closest('#mode-agent-btn, #mode-chat-btn') : null;
  if (!btn) return;
  try {
    const ts = Storage.getJSON(Storage.KEYS.TOGGLES, {}) || {};
    if (ts[ASSISTANT_MODE_KEY] === undefined) return;
    delete ts[ASSISTANT_MODE_KEY];
    Storage.setJSON(Storage.KEYS.TOGGLES, ts);
  } catch (_) {}
}

// Before `app.js` reads the stored mode: this module is evaluated as one of
// its imports, before its body runs.
restorePersonsMode();
document.addEventListener('click', _forgetAssistantMode, true);

export const TOGGLE_CHECKBOX_IDS = Object.freeze({
  web: 'web-toggle',
  bash: 'bash-toggle',
  rag: 'rag-toggle',
  research: 'research-toggle',
  incognito: 'incognito-toggle',
});


export function handleUIControl(uiData) {
  var uiEvent = uiData.ui_event || uiData;
  var esc = uiModule.esc;

  try {
    if (uiEvent === 'toggle' || uiData.ui_event === 'toggle') {
      var toggleMap = TOGGLE_CHECKBOX_IDS;
      var btnMap = {
        web: 'web-toggle-btn', bash: 'bash-toggle-btn', rag: 'rag-indicator-btn',
      };
      var chkId = toggleMap[uiData.toggle_name];
      var btnId = btnMap[uiData.toggle_name];
      if (uiData.toggle_name === 'rag' && window._syncRagIndicator) {
        window._syncRagIndicator(!!uiData.state);
      } else {
        if (chkId) {
          var chk = document.getElementById(chkId);
          if (chk) chk.checked = !!uiData.state;
        }
        if (btnId) {
          var btn = document.getElementById(btnId);
          if (btn) btn.classList.toggle('active', !!uiData.state);
        }
      }
      // `B701` (p7trust). Applied to the live control and NOT written to the
      // person's stored toggles. It was written, so `ui_control toggle` —
      // something the model sent — became the person's saved default
      // (research and RAG are restored from it on the next load), which is a
      // stored preference changed by something other than the person. The
      // person's yes to a self-switch is for that one switch, not a standing
      // grant (`D-2026-10-25-01`).

    } else if (uiEvent === 'set_mode' || uiData.ui_event === 'set_mode') {
      var modeVal = uiData.mode;
      var agentBtn = document.getElementById('mode-agent-btn');
      var chatBtn = document.getElementById('mode-chat-btn');
      if (agentBtn && chatBtn) {
        agentBtn.classList.toggle('active', modeVal === 'agent');
        chatBtn.classList.toggle('active', modeVal !== 'agent');
      }
      // `B701`. The composer sends with the stored mode (`chat.js` reads it
      // at send), so the switch is written for this page — with the person's
      // own mode kept beside it, which the next load puts back
      // (`restorePersonsMode`). A mode the assistant set is not a default.
      var ts2 = Storage.getJSON(Storage.KEYS.TOGGLES, {}) || {};
      var marker = ts2[ASSISTANT_MODE_KEY];
      var own = (marker && typeof marker === 'object' && marker.own) || ts2.mode || 'chat';
      ts2[ASSISTANT_MODE_KEY] = { own: own, set: modeVal };
      ts2.mode = modeVal;
      Storage.setJSON(Storage.KEYS.TOGGLES, ts2);
      document.querySelectorAll('[data-mode-tool]').forEach(function(b) {
        b.style.display = modeVal === 'agent' ? '' : 'none';
      });

    } else if (uiEvent === 'switch_model' || uiData.ui_event === 'switch_model') {
      var modelDisplay = document.querySelector('.current-model-name, #current-model');
      if (modelDisplay) modelDisplay.textContent = uiData.model;

    } else if (uiEvent === 'set_theme' || uiData.ui_event === 'set_theme') {
      var tm = themeModule;
      if (tm && tm.THEMES && tm.applyColors && tm.save) {
        var themeName = uiData.theme_name;
        if (themeName === 'chatgpt') themeName = 'gpt';  // renamed preset
        var customThemes = tm.getCustomThemes ? tm.getCustomThemes() : {};
        var colors = tm.THEMES[themeName] || customThemes[themeName] || uiData.colors;
        if (colors) {
          tm.applyColors(colors);
          var themeFinish = (customThemes[themeName] && customThemes[themeName].finish) || (tm.defaultFinishFor ? tm.defaultFinishFor(themeName) : null);
          if (themeFinish && tm.applyFinish) tm.applyFinish(themeFinish);
          tm.save(themeName, colors, themeFinish ? { finish: themeFinish } : undefined);
          var grid = document.getElementById('themeGrid');
          if (grid) {
            grid.querySelectorAll('.theme-swatch').forEach(function(s) { s.classList.remove('active'); });
            var sw = grid.querySelector('[data-theme="' + themeName + '"]');
            if (sw) sw.classList.add('active');
          }
        }
      }

    } else if (uiEvent === 'create_theme' || uiData.ui_event === 'create_theme') {
      var tm2 = themeModule;
      if (tm2 && tm2.applyColors && tm2.save) {
        var colors2 = uiData.colors;
        var name = uiData.theme_name || 'custom';
        if (colors2) {
          tm2.applyColors(colors2);
          // A theme made in chat keeps the finish on screen (glass or hairline).
          var curFinish = document.documentElement.getAttribute('data-ck-finish');
          tm2.save(name, colors2, curFinish ? { finish: curFinish } : undefined);
          // Background effects (animated pattern / frosted glass) the model
          // optionally set — apply them live and persist with the theme so
          // they survive re-applying it later.
          var bg = uiData.bg || null;
          var opts = {};
          if (bg) {
            if (bg.pattern && tm2.applyBgPattern) { tm2.applyBgPattern(bg.pattern); opts.bgPattern = bg.pattern; }
            if (bg.effectColor && tm2.applyBgEffectColor) { tm2.applyBgEffectColor(bg.effectColor); opts.bgEffectColor = bg.effectColor; }
            if (bg.effectIntensity != null && tm2.applyBgEffectIntensity) { tm2.applyBgEffectIntensity(bg.effectIntensity); opts.bgEffectIntensity = bg.effectIntensity; }
            if (bg.effectSize != null && tm2.applyBgEffectSize) { tm2.applyBgEffectSize(bg.effectSize); opts.bgEffectSize = bg.effectSize; }
            if (bg.frosted != null && tm2.applyFrostedGlass) { tm2.applyFrostedGlass(bg.frosted); opts.frosted = bg.frosted; }
          }
          if (curFinish) opts.finish = curFinish;
          if (tm2.saveCustomTheme) tm2.saveCustomTheme(name, colors2, Object.keys(opts).length ? opts : undefined);
        }
      }

    } else if (uiEvent === 'highlight' || uiData.ui_event === 'highlight') {
      document.querySelectorAll('.pantheon-highlight').forEach(function(e) { e.classList.remove('pantheon-highlight'); });
      document.querySelectorAll('.pantheon-hl-label').forEach(function(e) { e.remove(); });
      var target = document.querySelector(uiData.selector);
      if (target) {
        target.classList.add('pantheon-highlight');
        target.scrollIntoView({ behavior: scrollBehavior(), block: 'nearest' });
        if (uiData.label) {
          var lbl = document.createElement('div');
          lbl.className = 'pantheon-hl-label';
          lbl.textContent = uiData.label;
          if (!target.style.position) target.style.position = 'relative';
          target.appendChild(lbl);
        }
      }
      // Apollo's orb, where it is out, glides over to what was highlighted.
      if (target) document.dispatchEvent(new CustomEvent('pantheon:orb-show', { detail: { place: 'selector', selector: uiData.selector, glideOnly: true } }));

    } else if (uiEvent === 'orb_show' || uiData.ui_event === 'orb_show') {
      // `ui_control show` (src/apollo/orb.py): `apolloOrb.js` resolves the place.
      if (uiData.place) document.dispatchEvent(new CustomEvent('pantheon:orb-show', { detail: uiData }));

    } else if (uiEvent === 'clear_highlight' || uiData.ui_event === 'clear_highlight') {
      document.querySelectorAll('.pantheon-highlight').forEach(function(e) { e.classList.remove('pantheon-highlight'); });
      document.querySelectorAll('.pantheon-hl-label').forEach(function(e) { e.remove(); });
      document.dispatchEvent(new CustomEvent('pantheon:orb-show', { detail: { place: 'home' } }));

    } else if (uiEvent === 'research_started' || uiData.ui_event === 'research_started') {
      // Agent kicked off deep research — adopt the session into the
      // sidebar immediately so the user sees it without waiting for
      // the 12s active-poll.
      var rsid = uiData.research_session_id || uiData.session_id;
      if (rsid) {
        import('./research/jobs.js?v=20260630researchthumb').then(function(mod) {
          var fn = mod.adoptSession || (mod.default && mod.default.adoptSession);
          if (fn) fn(rsid);
        }).catch(function(){});
        // The clickable "Open in Deep Research" link is now emitted by the
        // agent loop as a `#research-<id>` markdown anchor in the assistant's
        // response text — it renders as a regular clickable chat link AND
        // persists across refresh (saved with the message). No ephemeral
        // chip injection needed here anymore.
      }

    } else if (uiEvent === 'open_panel' || uiData.ui_event === 'open_panel') {
      var panel = uiData.panel;
      if (panel === 'documents') {
        import('./documentLibrary.js').then(function(mod) {
          var fn = mod.openLibrary || (mod.default && mod.default.openLibrary);
          if (fn) fn();
        }).catch(function(){});
      } else if (panel === 'gallery') {
        import('./gallery.js?v=20260708match1').then(function(mod) {
          var fn = mod.openGallery || (mod.default && mod.default.openGallery);
          if (fn) fn();
        }).catch(function(){});
      } else if (panel === 'email') {
        import('./emailLibrary.js?v=20261009approvalcensus').then(function(mod) {
          var fn = mod.openEmailLibrary || (mod.default && mod.default.openEmailLibrary);
          if (fn) fn();
        }).catch(function(){});
      } else if (panel === 'sessions') {
        // `B1194`: the chats, on the Chats tab — a door the Library's switches
        // leave open (with no tab it opened on Documents, and was refused with
        // the Library switched off).
        import('./sessions.js').then(function(mod) {
          var fn = mod.openLibrary || (mod.default && mod.default.openLibrary);
          if (fn) fn('chats');
        }).catch(function(){});
      } else if (panel === 'forge' || panel === 'cookbook') {
        // `P0-29`. `open_panel` is wire protocol between the model and this
        // switch, and a model that has read the new tool description says
        // `forge` while a model quoting an older conversation still says
        // `cookbook`. Both land here (`Law 1`); neither is the panel's id.
        import('./cookbook.js').then(function(mod) {
          var fn = mod.open || (mod.default && mod.default.open);
          if (fn) fn();
        }).catch(function(){});
      } else if (panel === 'workbench') {
        // `B1878`. The Workbench, on the workflow the assistant named — the
        // door the Tasks window and a workflow's notice already use.
        import('/static/js/workbench/workbench.js').then(function(m) {
          m.openWorkbench({ workflowId: uiData.workflow_id || null });
        }).catch(function(){});
      } else if (panel === 'notes') {
        import('./notes.js').then(function(mod) {
          var fn = mod.openPanel || mod.openNotes || (mod.default && (mod.default.openPanel || mod.default.openNotes));
          if (fn) fn();
        }).catch(function(){});
      } else if (panel === 'memories' || panel === 'skills' || panel === 'settings') {
        // CORRECTED 2026-08-30. This used to read
        //   `var ids = { memories: 'tool-memory-btn', skills: 'skills-btn',
        //                settings: 'open-settings-btn' };`
        // and **two of those three ids exist nowhere in the product** — the only
        // occurrence of either string in the whole repository was that line. The
        // `if (btn)` swallowed it, so `open_panel skills` and `open_panel
        // settings` did nothing while `ui_control` returned "Opening skills
        // panel" to the model, which then told the user it had opened.
        //
        // Worse, the system prompt steers *towards* this path: "'open skills'
        // … means OPEN THE PANEL — call `ui_control`, NOT a manage/list tool."
        // So the one phrasing a person would use was routed off a working tool
        // onto a silent no-op.
        //
        // It also shows what `check-wiring.py` cannot see: it matches only a
        // lookup whose argument is a string literal, and this one indexed an
        // object with a variable. A lookup with nothing behind it scored clean.
        // (Writing that sentence with the literal call spelled out made the
        // checker count *this comment* as a fourth unresolved lookup — it does
        // not strip comments before scanning. Filed with the rest of P3-15.)
        if (panel === 'memories' || panel === 'skills') {
          if (panel === 'skills') {
            // `P9-06`. Skills have their own window now.
            import('./skills.js').then(function (m) {
              var open = m.openSkillsWindow || (m.default && m.default.openSkillsWindow);
              if (open) open('browse');
            }).catch(function () {});
          } else {
            var memBtn = document.getElementById('tool-memory-btn');
            if (memBtn) memBtn.click();
          }
        } else {
          // Settings is a body-level modal with a module opener — the same one
          // the rail gear, the user bar, `/settings` and four other modules use
          // (`P1-05`). Going through the module rather than clicking a sidebar
          // button keeps this working when Customize UI hides that button.
          import('./settings.js?v=20261009census').then(function (mod) {
            var open = (mod && mod.open) || (mod && mod.default && mod.default.open);
            if (open) open();
          }).catch(function () {});
        }
      }

    } else if (uiEvent === 'open_email_reply' || uiData.ui_event === 'open_email_reply') {
      try {
        var activeCtx = documentModule && documentModule.getActiveEmailComposerContext
          ? documentModule.getActiveEmailComposerContext()
          : null;
        var sameActiveDraft = activeCtx
          && String(activeCtx.sourceUid || '') === String(uiData.uid || '')
          && String(activeCtx.sourceFolder || 'INBOX') === String(uiData.folder || 'INBOX');
        var existingDocId = sameActiveDraft && activeCtx.docId
          ? activeCtx.docId
          : (documentModule && documentModule.findEmailDocId
            ? documentModule.findEmailDocId(uiData.uid, uiData.folder || 'INBOX')
            : null);
        if (existingDocId && documentModule.replaceEmailReplyBody) {
          if (documentModule.loadDocument) documentModule.loadDocument(existingDocId);
          documentModule.replaceEmailReplyBody(existingDocId, uiData.body || '', { force: true });
          if (uiModule && uiModule.showToast) uiModule.showToast('Wrote reply into the open email');
          return;
        }
      } catch (e) {
        console.warn('open_email_reply existing draft update failed:', e);
      }
      import('./emailInbox.js?v=20261009approvalcensus').then(function(mod) {
        var fn = mod.openReplyDraft || (mod.default && mod.default.openReplyDraft);
        if (fn) fn(uiData.uid, uiData.folder || 'INBOX', uiData.mode || 'reply', uiData.body || '');
      }).catch(function(e) {
        console.warn('open_email_reply failed:', e);
      });
    }
  } catch(e) {
    console.warn('ui_control handler error:', e);
  }
}

/**
 * `B2415`. The words a notification about a labeled chat may use, or null.
 * A chat not yet in the list (the first reply of a new one) is the chat on
 * screen, whose labels `currentLabelInfo` knows.
 */
function _labeledWords(sessionId, kind) {
  if (!sessionModule) return null;
  var sessions = sessionModule.getSessions ? sessionModule.getSessions() : [];
  var sess = sessions.find(function(s) { return s.id === sessionId; });
  var info = labelInfo(sess);
  if (!info && !sess && sessionModule.getCurrentSessionId && sessionModule.getCurrentSessionId() === sessionId
      && sessionModule.currentLabelInfo) {
    info = sessionModule.currentLabelInfo();
  }
  return notificationFor(info, kind);
}

/**
 * Notify user when a background stream completes.
 */
export function notifyStreamComplete(sessionId, query) {
  var isHidden = document.hidden;
  var isOtherSession = sessionModule && sessionModule.getCurrentSessionId() !== sessionId;
  if (!isHidden && !isOtherSession) return;
  if (!('Notification' in window) || Notification.permission !== 'granted') return;
  var body = query ? 'Response to "' + query.substring(0, 60) + '" is ready' : 'Your chat response has completed';
  // `B2415`: a labeled chat's notification names its labels and carries no
  // word of the chat, since it shows on a lock screen and in the OS's history.
  var labeled = _labeledWords(sessionId, 'reply');
  var notification = new Notification(labeled ? labeled.title : 'Response Complete', {
    body: labeled ? labeled.body : body,
    tag: 'stream-' + sessionId,
  });
  notification.onclick = function() {
    window.focus();
    if (isOtherSession && sessionModule) {
      sessionModule.selectSession(sessionId);
    }
    notification.close();
  };
  setTimeout(function() { notification.close(); }, 10000);
}

/**
 * Insert a clickable in-chat toast when a background stream finishes.
 */
export function insertStreamDoneToast(sessionId, query) {
  var box = document.getElementById('chat-history');
  if (!box) return;
  var sessions = sessionModule ? sessionModule.getSessions() : [];
  var sess = sessions.find(function(s) { return s.id === sessionId; });
  var name = sess ? sess.name : 'another chat';
  var preview = query ? '"' + query.substring(0, 50) + (query.length > 50 ? '...' : '') + '"' : '';
  // `B2415`: in another chat's view, a labeled chat shows its labels, not its words.
  var labeledToast = toastFor(labelInfo(sess));
  if (labeledToast) {
    var tdiv = document.createElement('div');
    tdiv.className = 'msg msg-system stream-done-toast';
    tdiv.tabIndex = 0;
    tdiv.setAttribute('role', 'button');
    tdiv.dataset.a11yActivatable = '1';
    var tbody = document.createElement('div');
    tbody.className = 'body';
    var tdot = document.createElement('span');
    tdot.className = 'stream-done-indicator';
    tdot.textContent = '●';
    var tword = document.createElement('span');
    tword.textContent = labeledToast;
    tbody.append(tdot, tword);
    tdiv.appendChild(tbody);
    tdiv.addEventListener('click', function() {
      if (sessionModule) sessionModule.selectSession(sessionId);
    });
    box.appendChild(tdiv);
    uiModule.scrollHistory();
    return;
  }
  var div = document.createElement('div');
  div.className = 'msg msg-system stream-done-toast';
  // `B1576`. Pressing it opens the chat whose reply is ready; from the
  // keyboard too, through `a11y.js`'s delegated activation.
  div.tabIndex = 0;
  div.setAttribute('role', 'button');
  div.dataset.a11yActivatable = '1';
  div.innerHTML = '<div class="body">'
    + '<span class="stream-done-indicator">●</span>'
    + '<span>Response ready in <strong>' + (name || 'chat').replace(/</g, '&lt;') + '</strong>'
    + (preview ? ' &mdash; ' + preview.replace(/</g, '&lt;') : '')
    + '</span>'
    + '</div>';
  div.addEventListener('click', function() {
    if (sessionModule) sessionModule.selectSession(sessionId);
  });
  box.appendChild(div);
  uiModule.scrollHistory();
}

/**
 * Notify when research completes (browser notification).
 */
export function notifyResearchComplete(sessionId, query) {
  var isHidden = document.hidden;
  var isOtherSession = sessionModule && sessionModule.getCurrentSessionId() !== sessionId;
  if (!isHidden && !isOtherSession) return;
  if (!('Notification' in window) || Notification.permission !== 'granted') return;
  var body = query ? 'Research on "' + query.substring(0, 60) + '" is ready' : 'Your deep research has completed';
  var labeled = _labeledWords(sessionId, 'research');   // `B2415`
  var notification = new Notification(labeled ? labeled.title : 'Research Complete', {
    body: labeled ? labeled.body : body,
    tag: 'research-' + sessionId,
  });
  notification.onclick = function() {
    window.focus();
    if (isOtherSession && sessionModule) {
      sessionModule.selectSession(sessionId);
    }
    notification.close();
  };
  setTimeout(function() { notification.close(); }, 10000);
}

const chatStream = {
  handleUIControl,
  notifyStreamComplete,
  insertStreamDoneToast,
  notifyResearchComplete,
  // P6-18. `handleSteerApplied` is the consumer for the `steer_applied` SSE
  // event; `chat.js` owns the SSE dispatch chain and routes it here.
  // `B14` adds `handleStreamSteerable` on the same chain, for the event that
  // says whether this run can take a steer at all.
  initSteerControl,
  probeSteerSupport,
  submitSteer,
  canSteerNow,
  isSteerOffered,
  STEER_KEY_LABEL,
  handleSteerApplied,
  handleStreamSteerable,
};

export default chatStream;
