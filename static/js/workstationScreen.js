// SPDX-License-Identifier: AGPL-3.0-or-later
//
// `P20-05`. A window onto the workstation: watch it, take it over, hand it back.
//
// The person's own workstation screen in a tool window. *Take over* gives the
// person the mouse and keyboard: from then on the agent's `computer` calls are
// refused with the daemon's sentence (`busy`), and the person's clicks, keys
// and wheel go to the workstation. *Hand back* returns them. *Reset to clean*
// is the Settings panel's own reset, behind its own confirmation
// (`workstation.js`, `confirmAndResetMine`).
//
// **Live, where it can be** (`D-2026-10-31-01`, which replaced
// `D-2026-09-30-03`'s screenshot stream). The window asks
// `GET /api/workstation/desktop` whether this screen streams; where it does,
// the stage holds a frame of KasmVNC's web client — Pantheon's own copy, from
// Pantheon's origin (`src/desktop_client.py`) — which draws the display as it
// moves and, while the person holds the screen, sends their mouse and keyboard
// straight to it. Who may drive is still decided by *Take over* and *Hand
// back*, at the workstation, which changes the stream's rights as they are
// pressed; the frame only shows what it is allowed. The clipboard crosses
// through this window (`_onMessage`): what the workstation copies is put on the
// person's clipboard, and *Paste* sends theirs to the workstation. While the
// window is minimized or the page hidden the frame is taken down, so nothing
// streams that nobody sees. Anywhere there is no stream — no KasmVNC in the
// workstation, no client in this install, a refusal — the window shows the
// screenshots the agent sees, a few a second, as below, and says why.
//
// **Every rule is the server's.** Whose screen it is, whether this person may
// see it, whether the workstation is on and answering, and every bound on an
// input — all of it is answered by `routes/workstation_routes.py` and the
// daemon behind it; this module shows what they say. A refusal is shown in
// their words, as plain status text, and the window keeps asking slowly so it
// comes back on its own when the workstation does.
//
// **Only while someone is looking.** Pictures are asked for one at a time, never
// overlapping, at most every `FRAME_MS`, and only while the window is open, not
// minimized, and the page is visible. A frame the person already has is not
// sent again (`304` on the digest). Who holds the screen is read every
// `HOLDER_MS` — a person can take over from another tab.
//
// **Coordinates.** The picture is drawn at whatever size the window gives it,
// keeping the screen's shape, and a point on it is mapped from that drawn size
// to the screen's own pixels (`mapPoint`) — 1280×800 by the protocol, read off
// each frame rather than assumed.
//
// **The keyboard.** While the person holds the screen and the picture has the
// focus, every key goes to the workstation — Tab and Escape included, because
// a terminal needs both. Shift+Escape gives the keyboard back to the page,
// and the line under the picture says so while it has the focus.
//
// Nothing here animates. The window is a tool window like the others
// (`modalManager` for the minimized dock, `windowDrag` for moving and resizing
// it, from the keyboard too — `P10-06`); its markup is built with
// `createElement`, so no server string is ever parsed as HTML.

import * as Modals from './modalManager.js?v=20261009census';
import uiModule from './ui.js';
import { makeWindowDraggable } from './windowDrag.js';
import {
  changeStartingPoint, confirmAndPowerOffMine, confirmAndResetMine, confirmAndRestartMine,
  powerOnMine, readComputerUse, readPower, setComputerUse,
} from './workstation.js';
import { mountPairPanel, onPairs, pairWith, pairs, readPairs } from './workstationPair.js';

export const MODAL_ID = 'workstation-screen-modal';
/** The address that opens this window. */
export const ROUTE = '#/workstation';
const isScreenRoute = (hash) => String(hash || '') === ROUTE;

// The cadence, in milliseconds. A few frames a second is the row; a frame
// through Pantheon took about 200 ms under load in `P20-01`'s measurement, so
// the loop is paced from the start of one request to the start of the next and
// never runs two at once.
const TIMING = {
  FRAME_MS: 300,          // ~3 frames a second while the screen is changing
  HOLDER_MS: 4000,        // who holds it, re-read this often
  RETRY_MS: 5000,         // asking again after a refusal or a failure
  AFTER_INPUT_MS: 120,    // a frame soon after the person did something
  CLICK_SETTLE_MS: 250,   // a second click inside this is a double click
  TYPE_FLUSH_MS: 40,      // typed characters are sent together
  WHEEL_FLUSH_MS: 80,     // wheel turns are summed, then sent
  ACTIVITY_MS: 450,       // `B1754`: the agent's hand, re-read this often while it moves
  ACTIVITY_IDLE_MS: 1500, // … and this often while it is still
  BUSY_FOR_MS: 6000,      // the hand counts as moving this long after its last step
  CAPTION_MS: 2600,       // how long the caption stays after a step ends
  RIPPLE_MS: 700,
};
const DRAG_PX = 4;              // further than this between press and release is a drag
const WHEEL_PX_PER_CLICK = 100; // a pixel-mode wheel delta per wheel click
const MAX_WHEEL_CLICKS = 50;    // the protocol's `MAX_SCROLL_CLICKS`; the daemon checks it too

const SCREEN_ICON = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" '
  + 'stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" '
  + 'aria-hidden="true"><rect x="2" y="3" width="20" height="14" rx="2"/>'
  + '<path d="M8 21h8M12 17v4"/></svg>';

// `PHW-CTL`. The controls' glyphs: constants, never server text.
const GLYPHS = {
  copy: '<rect x="8.5" y="8.5" width="11" height="11" rx="2"/><path d="M15.5 8.5V6a1.5 1.5 0 0 0-1.5-1.5H6A1.5 1.5 0 0 0 4.5 6v8A1.5 1.5 0 0 0 6 15.5h2.5"/>',
  paste: '<rect x="5.5" y="5" width="13" height="15.5" rx="2"/><path d="M9 5V3.8h6V5M9 11h6M9 14.5h4"/>',
  more: '<circle cx="6" cy="12" r="1.3" fill="currentColor"/><circle cx="12" cy="12" r="1.3" fill="currentColor"/><circle cx="18" cy="12" r="1.3" fill="currentColor"/>',
  save: '<path d="M7 4.5h10v15.5l-5-3.6-5 3.6z"/>',
  reset: '<path d="M4.5 12a7.5 7.5 0 1 0 2.2-5.3"/><path d="M4.2 4.2v4.5h4.5"/>',
  restart: '<path d="M12 3.5v7"/><path d="M7.4 6.3a7.5 7.5 0 1 0 9.2 0"/>',
  off: '<circle cx="12" cy="12" r="7.5"/><path d="M9.8 9.8h4.4v4.4H9.8z"/>',
  hand: '<path d="M8.5 12.5V6.8a1.3 1.3 0 0 1 2.6 0V11M11.1 10.6V5.4a1.3 1.3 0 0 1 2.6 0v5.2M13.7 10.6V6.9a1.3 1.3 0 0 1 2.6 0v6.6a6 6 0 0 1-6 6h-.5a5 5 0 0 1-3.9-1.9l-2.4-3a1.4 1.4 0 0 1 2.1-1.8l1.3 1.4"/>',
  giveback: '<path d="M9 7.5L4.5 12 9 16.5"/><path d="M4.8 12h9.7a5 5 0 0 1 0 10"/>',
  agent: '<path d="M12 3.5l7.5 4.2v8.6L12 20.5l-7.5-4.2V7.7z"/><path d="M12 12l7.5-4.3M12 12v8.5M12 12L4.5 7.7"/>',
  pair: '<circle cx="9" cy="8.5" r="3"/><path d="M3.5 19.5a5.5 5.5 0 0 1 11 0"/><circle cx="16.5" cy="9.5" r="2.5"/><path d="M15.5 14.6a4.6 4.6 0 0 1 5 4.9"/>',
};
function _glyph(name) {
  return '<svg class="ctl-i" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" '
    + `stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${GLYPHS[name] || ''}</svg>`;
}

// The lines a person reads under the picture. The sentences about who holds
// the screen come from the server with each answer (`holder_sentence`).
const HINT = {
  watching: 'Take over to use the mouse and keyboard yourself. The agent stops until you hand them back.',
  holding: 'Click the picture, then type: your keys go to the workstation.',
  typing: 'Your keys go to the workstation. Shift+Esc gives the keyboard back to this page.',
  other: "You are watching another person's screen. Only they can take it over or reset it.",
  // `B2570`: a pair guest.
  pair: 'You are watching at their invitation. They can hand you the mouse and keyboard.',
  pairControl: 'They handed you the mouse and keyboard. Take over to use them; they can take them back at any time.',
  live: 'Click the desktop, then type: your keys go to the workstation. Click outside it to give the keyboard back to this page.',
};

// What the live desktop's client says of its stream (`connection_state`),
// in words under the stage. Connected says nothing: the moving screen says it.
const LIVE_NOTE = {
  connecting: 'Connecting to the live desktop…',
  reconnecting: 'The live desktop dropped; reconnecting…',
  disconnecting: 'The live desktop is closing…',
  disconnected: 'The live desktop is not connected; it tries again on its own.',
};
const CLIP_NOTE_MS = 6000;     // how long a clipboard note stays under the stage
// `B1754`. The agent's pointer on the desktop: the live browser's own arrow
// (`browserWindow.js`'s `HAND_SVG`, `P25-07`), in the theme's accent, outlined
// in the panel colour so it reads on any wallpaper in any theme. The real X
// pointer is the person's too; this one is only ever the agent's.
const HAND_SVG = '<svg width="22" height="22" viewBox="0 0 24 24" aria-hidden="true">'
  + '<path d="M4 2.5 L4 19 L8.6 14.8 L11.6 21.5 L14.4 20.3 L11.4 13.7 L17.6 13.4 Z" '
  + 'fill="currentColor" stroke="var(--panel)" stroke-width="1.6" stroke-linejoin="round"/></svg>';
// The tip of the arrow, in the drawn hand's own pixels: the point it stands on.
const HAND_TIP = { x: 4 * 22 / 24, y: 2.5 * 22 / 24 };
// The desktop's fixed size (`workstation/protocol.py`'s SCREEN_WIDTH/HEIGHT),
// which the live client scales into its frame.
const SCREEN = { w: 1280, h: 800 };
// The only page the stage frames: Pantheon's own copy of the client.
const DESKTOP_CLIENT = '/api/workstation/desktop/client/';

// ── pure parts (exported for the tests) ──────────────────────────────────────

/**
 * A point on the drawn picture, in the screen's own pixels — or `null` when it
 * is not on the picture. `rect` is the picture's box on the page.
 */
export function mapPoint(clientX, clientY, rect, screenW, screenH) {
  if (!rect || !(rect.width > 0) || !(rect.height > 0)) return null;
  if (!(screenW > 0) || !(screenH > 0)) return null;
  const fx = (clientX - rect.left) / rect.width;
  const fy = (clientY - rect.top) / rect.height;
  if (!(fx >= 0 && fx <= 1 && fy >= 0 && fy <= 1)) return null;
  return {
    x: Math.min(screenW - 1, Math.floor(fx * screenW)),
    y: Math.min(screenH - 1, Math.floor(fy * screenH)),
  };
}

// xdotool's names for the keys a browser names differently. Anything not here
// and not a single character is not sent (`keyAction` answers `null`).
const KEY_NAMES = {
  Enter: 'Return', Backspace: 'BackSpace', Tab: 'Tab', Escape: 'Escape', Delete: 'Delete',
  Insert: 'Insert', Home: 'Home', End: 'End', PageUp: 'Prior', PageDown: 'Next',
  ArrowLeft: 'Left', ArrowRight: 'Right', ArrowUp: 'Up', ArrowDown: 'Down',
  ContextMenu: 'Menu', ' ': 'space',
};
// Punctuation with a modifier held (Ctrl+-, Ctrl+/ …) goes by its keysym: the
// daemon's key syntax is letters, digits, `_`, `+` and `-`.
const PUNCTUATION = {
  '-': 'minus', '=': 'equal', '+': 'plus', '[': 'bracketleft', ']': 'bracketright',
  ';': 'semicolon', "'": 'apostrophe', ',': 'comma', '.': 'period', '/': 'slash',
  '\\': 'backslash', '`': 'grave', ' ': 'space',
};
const MODIFIER_ONLY = new Set(['Shift', 'Control', 'Alt', 'Meta', 'AltGraph', 'CapsLock',
  'NumLock', 'ScrollLock', 'OS', 'Super', 'Hyper', 'Fn', 'Dead', 'Process', 'Unidentified',
  'Compose']);

/**
 * One keydown as the protocol's input: `{ action: 'type', text }` for a
 * character, `{ action: 'key', keys }` for anything with a name or a modifier
 * (`ctrl+l`, `shift+Tab`, `Return`), or `null` when there is nothing to send.
 */
export function keyAction(ev) {
  if (!ev || ev.isComposing) return null;
  const key = typeof ev.key === 'string' ? ev.key : '';
  if (!key || MODIFIER_ONLY.has(key)) return null;
  const altGraph = typeof ev.getModifierState === 'function' && ev.getModifierState('AltGraph');
  const ctrl = !!ev.ctrlKey && !altGraph;
  const alt = !!ev.altKey && !altGraph;
  const meta = !!ev.metaKey;
  if (key.length === 1 && key !== ' ' && !ctrl && !alt && !meta) {
    return { action: 'type', text: key };
  }
  if (key === ' ' && !ctrl && !alt && !meta) return { action: 'type', text: ' ' };
  let name = null;
  if (key.length === 1) {
    if (/^[A-Za-z0-9]$/.test(key)) name = key.toLowerCase();
    else name = PUNCTUATION[key] || null;
  } else if (KEY_NAMES[key]) {
    name = KEY_NAMES[key];
  } else if (/^F([1-9]|1[0-9]|2[0-4])$/.test(key)) {
    name = key;
  }
  if (!name) return null;
  const mods = [];
  if (ctrl) mods.push('ctrl');
  if (alt) mods.push('alt');
  if (meta) mods.push('super');
  // Shift is already in a typed character; with a letter under Ctrl, or with a
  // named key (Shift+Tab), it is part of the chord.
  if (ev.shiftKey && (key.length > 1 || /^[A-Za-z]$/.test(key))) mods.push('shift');
  return { action: 'key', keys: [...mods, name].join('+') };
}

/**
 * `B1754`. A point on the screen (its own pixels) as a place in the overlay,
 * relative to the overlay's box — `mapPoint` the other way round. `box` is
 * where the screen is drawn: the picture's own box, or, live, the client's
 * frame, inside which the client scales the screen keeping its shape and
 * centres it (`resize=scale`, `fit: true`). `null` when there is no place.
 */
export function placeOnScreen(x, y, box, overlay, w, h, fit = false) {
  if (!box || !overlay || !(box.width > 0) || !(box.height > 0)) return null;
  if (!(w > 0) || !(h > 0) || !Number.isFinite(x) || !Number.isFinite(y)) return null;
  let left = box.left - overlay.left;
  let top = box.top - overlay.top;
  let kx = box.width / w;
  let ky = box.height / h;
  if (fit) {
    const k = Math.min(kx, ky);
    left += (box.width - w * k) / 2;
    top += (box.height - h * k) / 2;
    kx = k;
    ky = k;
  }
  return { left: left + x * kx, top: top + y * ky };
}

/** Wheel deltas, summed, as whole wheel clicks within the protocol's bound. */
export function wheelClicks(delta, deltaMode) {
  const perClick = deltaMode === 1 ? 3 : (deltaMode === 2 ? 1 / 3 : WHEEL_PX_PER_CLICK);
  const clicks = Math.trunc(delta / perClick) || (delta ? Math.sign(delta) : 0);
  return Math.max(-MAX_WHEEL_CLICKS, Math.min(MAX_WHEEL_CLICKS, clicks));
}

// ── state ────────────────────────────────────────────────────────────────────

let _win = null;          // { modal, content, header, status, statusText, take, give, reset,
                          //   paste, copy, stage, screen, img, empty, hint, note, whoLabel, who }
let _digest = '';         // the frame on screen
let _size = { w: 1280, h: 800 };   // the screen's own pixels, from the last frame
let _holder = null;       // 'agent' | 'person' | null (not known yet)
let _state = 'checking';  // 'checking' | 'up' | 'down' | 'off' | 'powered_off' | 'not_permitted'
let _power = null;        // `B2762`: `GET /api/workstation/power`'s answer, or null (not asked, not known)
let _waking = false;      // the person pressed *Turn it on* and it has not answered yet
let _timer = null;
let _inFlight = false;
let _soon = false;
let _holderAt = 0;
let _holderSentence = '';   // the server's words for who holds it, last said
let _error = false;         // the status line is showing a refusal or a failure
let _sendChain = Promise.resolve();
let _typed = '';
let _typeTimer = null;
let _wheel = null;        // { point, dx, dy, mode, timer }
let _press = null;        // { cx, cy, point }
let _clicks = null;       // { point, cx, cy, count, timer }
// `B1424`. Whose screen this window shows: '' is the caller's own; a name is
// another person's, which only an admin can pick, and only to watch.
let _watching = '';
// `B2570`. Whether the people picker holds the admin's list (anyone) or only
// the screens the caller was let into as a pair guest; the pair panel.
let _isAdmin = false;
let _pairPanel = null;
let _pairTimer = null;
let _offPairs = null;
const PAIRS_MS = 10000;
// `D-2026-10-31-01`. The live desktop.
let _live = '';           // the client page the server offered for this screen, or '' (pictures)
let _frame = null;        // the stage's <iframe> while it is up
let _liveState = '';      // the client's word for its stream (`LIVE_NOTE`)
let _why = '';            // why this screen is pictures, when the server said
let _desktopAsk = 0;      // the latest ask; an older answer is dropped
let _clip = '';           // text the workstation copied that the page could not place itself
let _clipNote = '';
let _clipNoteTimer = null;
// `B1754`. The agent's hand.
let _actSince = 0;        // the newest activity seq this window has drawn
let _actTimer = null;
let _actInFlight = false;
let _actAsk = 0;          // the latest ask; an older answer is dropped
let _lastAgentAt = 0;
let _handAt = null;       // { x, y } on the screen, or null before its first step
let _captionTimer = null;

function _hidden(node, on) {
  if (node) node.hidden = !!on;
}

function _say(text) {
  if (!_win) return;
  const t = String(text || '');
  if (_win.statusText.textContent !== t) _win.statusText.textContent = t;
}

/** A refusal or a failure, kept on screen until something works again — the
 *  next re-read of who holds the screen does not talk over it. */
function _sayError(text) {
  _error = true;
  _say(text);
}

function _cleared() {
  if (!_error) return;
  _error = false;
  _say(_holderSentence);
}

function _isMinimized() {
  if (!_win) return true;
  const m = _win.modal;
  return m.classList.contains('hidden') || m.classList.contains('modal-minimized')
    || m.style.display === 'none';
}

function _pageHidden() {
  return (typeof document.visibilityState === 'string' && document.visibilityState === 'hidden')
    || document.hidden === true;
}

/** Frames are asked for only while somebody can see them. */
function _shouldPoll() {
  return !!_win && _win.modal.isConnected !== false && !_isMinimized() && !_pageHidden();
}

// ── talking to Pantheon ──────────────────────────────────────────────────────

async function _detail(res) {
  let detail = `The workstation could not be reached (${res.status}).`;
  try {
    const body = await res.json();
    if (body && typeof body.detail === 'string' && body.detail) detail = body.detail;
  } catch (_) { /* a non-JSON refusal keeps its status */ }
  return detail;
}

function _stateFor(res) {
  const status = res.status;
  if (status === 403) return 'not_permitted';
  // `B2762`. Turned off, by the person or an agent of theirs: the one refusal
  // this window has a button for. The server names it beside its sentence.
  const code = res.headers && typeof res.headers.get === 'function' ? res.headers.get('X-Workstation-Code') : '';
  if (code === 'powered_off') return 'powered_off';
  if (status === 409) return 'off';
  return 'down';
}

async function _post(url, body, extra = {}) {
  return fetch(url, {
    method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body), ...extra,
  });
}

// ── drawing ──────────────────────────────────────────────────────────────────

function _render() {
  if (!_win) return;
  const up = _state === 'up';
  _win.status.dataset.state = up ? 'up' : (_state === 'checking' ? 'checking' : _state);
  const holding = _holding();
  // Another person's screen is watched, never driven: no take over, no hand
  // back, no reset — those are theirs (`B1424`) — unless they handed this
  // pair guest the mouse and keyboard (`B2570`).
  _hidden(_win.take, !up || _holder !== 'agent' || (!!_watching && !_mayDrive()));
  _hidden(_win.give, !holding);
  _hidden(_win.reset, !up || !!_watching);
  // `B1725`, `B1733`: this person's own switch and starting point — never
  // on a screen they only watch.
  _hidden(_win.save, !up || !!_watching);
  // `B2762`. Off is for a machine of the person's own; where people share one
  // system there is no power to cut without cutting everyone's.
  _hidden(_win.powerOff, !up || !!_watching || !_power || _power.scope !== 'machine');
  _hidden(_win.off, _state !== 'powered_off');
  _hidden(_win.powerOn, !!_watching);
  _win.powerOn.disabled = _waking;
  _win.powerOnText.textContent = _waking ? 'Turning it on\u2026' : 'Turn it on';
  // `PHW-CTL`. The rarer acts live behind ⋯; it goes when both are gone.
  _hidden(_win.moreWrap, _win.save.hidden && _win.reset.hidden);
  if (_win.moreWrap.hidden) _menu(false);
  // `PHW-CTL`. Agent ⇄ You: the lit side holds the mouse and keyboard; the
  // other side is the verb that moves them (Take over, Hand back).
  _hidden(_win.agentSide, holding);
  _hidden(_win.youSide, !holding && !_win.take.hidden);
  _win.youSide.setAttribute('aria-current', holding ? 'true' : 'false');
  _win.agentSide.setAttribute('aria-current', holding ? 'false' : 'true');
  _win.hold.dataset.who = holding ? 'person' : 'agent';
  _hidden(_win.hold, !up && !holding);
  _placeThumb();
  const cu = _computerUse;
  _hidden(_win.cu, !!_watching || !cu || (!cu.allowed && !cu.on));
  if (cu) {
    _win.cu.setAttribute('aria-checked', cu.on ? 'true' : 'false');
    _win.cu.dataset.tip = cu.on
      ? 'On: the agent acts here without asking. Switch off to make it ask again.'
      : 'Off: the agent asks before it acts here. Switch on, after a warning, to let it act without asking.';
  }
  // The holder's sentence is the switch's, said to a screen reader; the line
  // shows only what the switch cannot say (an error, a save, a reset).
  _win.status.classList.toggle('wsv-status-quiet', !_error && up && !!_holderSentence
    && _win.statusText.textContent === _holderSentence);
  // A picture is shown only while it is the screen as it is: when the
  // workstation stops answering, the last frame goes with it rather than
  // standing under a sentence that says it is down.
  _hidden(_win.stage, !up && _state !== 'checking');
  // Live, the client draws the workstation's own pointer and takes the keys
  // itself; the picture's crosshair and focus are for pictures only.
  _win.screen.classList.toggle('wsv-holding', holding && !_live);
  // `B1754`: while the person holds the screen the agent's hand is not on it.
  if (holding) { _hidden(_win.hand, true); _hidden(_win.caption, true); }
  _win.screen.classList.toggle('wsv-is-live', !!_live);
  // Live, the client's frame takes the pointer only while the person holds
  // the screen, and then draws the workstation's cursor as the only one.
  // Watching, the pointer passes it by and stays the person's own: the client
  // hides the page's cursor wherever it has the pointer, whoever holds it.
  _win.screen.classList.toggle('wsv-driving', holding && !!_live);
  _win.screen.tabIndex = _live ? -1 : 0;
  _win.stage.classList.toggle('wsv-held', holding);
  _win.screen.setAttribute('role', holding ? 'application' : 'img');
  _win.screen.setAttribute('aria-label', holding
    ? 'The workstation screen. You have the mouse and keyboard.'
    : 'The workstation screen.');
  _hidden(_win.paste, !(holding && _frame && _canReadClipboard()));
  _hidden(_win.copy, !_clip || !!_watching);
  let hint = '';
  if (up && _holder === 'agent') hint = HINT.watching;
  if (up && _watching) {
    hint = !pairWith(_watching) ? `${HINT.other} (${_watching})`
      : `${_mayDrive() ? HINT.pairControl : HINT.pair} (${_watching})`;
  }
  if (holding && _live) hint = HINT.live;
  else if (holding) hint = (document.activeElement === _win.screen) ? HINT.typing : HINT.holding;
  _win.hint.textContent = hint;
  _hidden(_win.hint, !hint);
  let note = '';
  if (up || _state === 'checking') {
    note = _clipNote || (_live ? (LIVE_NOTE[_liveState] || '') : _why);
  }
  if (_win.note.textContent !== note) _win.note.textContent = note;
  _hidden(_win.note, !note);
}

function _setUp() {
  const back = _state !== 'up' && _state !== 'checking';
  _state = 'up';
  if (back) {
    // Answering again: the refusal is over, and who holds the screen is read
    // again at once rather than at the next turn of `HOLDER_MS`.
    _error = false;
    _holderAt = 0;
    _say(_holderSentence);
    _askPower();
    // The workstation may stream now where it did not (rebuilt, restarted).
    if (!_live) _askDesktop();
  }
  _render();
}

function _setRefused(state, sentence) {
  _state = state;
  // `_holder` is kept: a person who took over and then lost the workstation
  // for a moment still hands it back when they close the window.
  _holderAt = 0;
  _sayError(sentence);
  _render();
}

function _showFrame(frame) {
  if (!_win || _live || !frame || typeof frame.data_b64 !== 'string') return;
  if (frame.mime !== 'image/jpeg' && frame.mime !== 'image/png') return;
  _win.img.src = `data:${frame.mime};base64,${frame.data_b64}`;
  _digest = typeof frame.digest === 'string' ? frame.digest : '';
  if (frame.width > 0 && frame.height > 0) _size = { w: frame.width, h: frame.height };
  _hidden(_win.img, false);
  _hidden(_win.empty, true);
}

function _applyHolder(answer, { announce = false } = {}) {
  if (!answer) return;
  const before = _holder;
  if (answer.holder === 'agent' || answer.holder === 'person') _holder = answer.holder;
  if (answer.sentence) _holderSentence = answer.sentence;
  _holderAt = Date.now();
  // Said when it changed, when the person just asked for it, or when nothing
  // else is on the line; an error stays until something works again.
  if (announce || _holder !== before || !_error) {
    _error = false;
    _say(_holderSentence);
  }
}

// ── the loop ─────────────────────────────────────────────────────────────────

function _schedule(ms) {
  if (_timer) clearTimeout(_timer);
  _timer = setTimeout(_tick, Math.max(0, ms));
}

/** A frame sooner than the cadence would ask for one — after an input, a take
 *  over or a reset. A request already on its way is followed by another. */
function _kick(ms = 0) {
  if (!_shouldPoll()) return;
  if (_inFlight) { _soon = true; return; }
  _schedule(ms);
}

async function _readHolder() {
  const res = await fetch(`/api/workstation/control${_whose()}`, { credentials: 'same-origin' });
  if (!res.ok) {
    _setRefused(_stateFor(res), await _detail(res));
    return false;
  }
  _applyHolder(await res.json());
  return true;
}

async function _tick() {
  _timer = null;
  if (!_shouldPoll()) { _dropFrame(); return; }
  if (_inFlight) return;
  if (_live) { await _tickLive(); return; }
  _inFlight = true;
  const started = Date.now();
  let wait = TIMING.FRAME_MS;
  try {
    const url = '/api/workstation/screen'
      + _whose(_digest ? [`if_none_match=${encodeURIComponent(_digest)}`] : []);
    const res = await fetch(url, { credentials: 'same-origin', cache: 'no-store' });
    if (res.status === 304) {
      if (_state !== 'up') _setUp();
    } else if (res.ok) {
      _showFrame(await res.json());
      if (_state !== 'up') _setUp();
    } else {
      _setRefused(_stateFor(res), await _detail(res));
      wait = TIMING.RETRY_MS;
    }
    if (_state === 'up' && (_holder === null || Date.now() - _holderAt >= TIMING.HOLDER_MS)) {
      if (!(await _readHolder())) wait = TIMING.RETRY_MS;
      _render();
    }
  } catch (e) {
    _setRefused('down', `Pantheon could not reach the workstation: ${String((e && e.message) || e)}`);
    wait = TIMING.RETRY_MS;
  } finally {
    _inFlight = false;
  }
  if (_soon) { _soon = false; wait = Math.min(wait, TIMING.AFTER_INPUT_MS); }
  if (_shouldPoll()) _schedule(wait - (Date.now() - started));
}

/** Live, the stream is the client's own: the loop reads who holds the screen
 *  every `HOLDER_MS`, takes the frame down while the workstation refuses (the
 *  client would only knock again and again) and puts it back when it answers. */
async function _tickLive() {
  _inFlight = true;
  const started = Date.now();
  let wait = TIMING.HOLDER_MS;
  try {
    if (await _readHolder()) {
      if (_state !== 'up') _setUp();
      _mountFrame();
    } else {
      _dropFrame();
      wait = TIMING.RETRY_MS;
    }
    _render();
  } catch (e) {
    _dropFrame();
    _setRefused('down', `Pantheon could not reach the workstation: ${String((e && e.message) || e)}`);
    wait = TIMING.RETRY_MS;
  } finally {
    _inFlight = false;
  }
  if (_soon) { _soon = false; wait = Math.min(wait, TIMING.AFTER_INPUT_MS); }
  if (_shouldPoll()) _schedule(wait - (Date.now() - started));
}

// ── the agent's hand (`B1754`) ───────────────────────────────────────────────

/** The theme's accent, read from the page's own tokens each time, so a theme
 *  change is followed at the hand's next step. */
function _handColour() {
  try {
    return getComputedStyle(document.documentElement).getPropertyValue('--accent').trim();
  } catch (_) { return ''; }
}

/** Where a point on the screen is in the overlay, as the screen is drawn now. */
function _place(x, y) {
  if (!_win) return null;
  const overlay = _win.agent.getBoundingClientRect();
  if (_live && _frame) {
    return placeOnScreen(x, y, _frame.getBoundingClientRect(), overlay, SCREEN.w, SCREEN.h, true);
  }
  if (_win.img.hidden) return null;
  return placeOnScreen(x, y, _win.img.getBoundingClientRect(), overlay, _size.w, _size.h);
}

function _moveHand(x, y) {
  if (!_win) return;
  _handAt = { x, y };
  const at = _place(x, y);
  if (!at) return;
  const colour = _handColour();
  if (colour) _win.agent.style.color = colour;
  _win.hand.style.transform = `translate(${Math.round(at.left - HAND_TIP.x)}px, `
    + `${Math.round(at.top - HAND_TIP.y)}px)`;
  _hidden(_win.hand, _holder === 'person');
}

function _ripple(x, y) {
  if (!_win) return;
  const at = _place(x, y);
  if (!at) return;
  const r = _el('span', 'wsv-ripple');
  r.setAttribute('aria-hidden', 'true');
  r.style.left = `${Math.round(at.left)}px`;
  r.style.top = `${Math.round(at.top)}px`;
  _win.agent.appendChild(r);
  setTimeout(() => { if (r.parentNode) r.parentNode.removeChild(r); }, TIMING.RIPPLE_MS);
}

function _caption(text, phase) {
  if (!_win || _holder === 'person') return;
  const c = _win.caption;
  c.textContent = text;
  c.dataset.phase = phase;
  const colour = _handColour();
  if (colour) c.style.borderLeftColor = colour;
  _hidden(c, false);
  if (_captionTimer) { clearTimeout(_captionTimer); _captionTimer = null; }
  if (phase !== 'doing') {
    _captionTimer = setTimeout(() => { _captionTimer = null; _hidden(_win && _win.caption, true); },
      TIMING.CAPTION_MS);
  }
}

const _CLICKS = new Set(['click', 'double_click', 'triple_click', 'right_click', 'middle_click']);

/** What the agent did since this window last looked, drawn as it was done:
 *  the hand glides to where it acts (a drag's end once it is done), says what
 *  it does, and a click ripples where it landed. Only the agent's hand. */
export function applyDesktopActivity(entries) {
  (entries || []).forEach((a) => {
    if (!a || typeof a !== 'object') return;
    if (Number.isInteger(a.seq) && a.seq > _actSince) _actSince = a.seq;
    if (a.who !== 'agent') return;
    _lastAgentAt = Date.now();
    const done = a.phase === 'done';
    if (a.action === 'drag' && done && Number.isFinite(a.to_x) && Number.isFinite(a.to_y)) {
      _moveHand(a.to_x, a.to_y);
    } else if (Number.isFinite(a.x) && Number.isFinite(a.y)) {
      _moveHand(a.x, a.y);
    }
    if (typeof a.label === 'string' && a.label) _caption(a.label, a.phase || 'done');
    if (done && _CLICKS.has(a.action) && Number.isFinite(a.x)) _ripple(a.x, a.y);
  });
}

function _activityWait() {
  return Date.now() - _lastAgentAt < TIMING.BUSY_FOR_MS ? TIMING.ACTIVITY_MS : TIMING.ACTIVITY_IDLE_MS;
}

function _scheduleActivity(ms) {
  if (_actTimer) clearTimeout(_actTimer);
  _actTimer = setTimeout(_tickActivity, Math.max(0, ms));
}

async function _tickActivity() {
  _actTimer = null;
  if (!_shouldPoll() || _actInFlight) return;
  _actInFlight = true;
  const ask = ++_actAsk;
  let wait = _activityWait();
  try {
    const res = await fetch(`/api/workstation/desktop/activity${_whose([`since=${_actSince}`])}`,
      { credentials: 'same-origin', cache: 'no-store' });
    if (res.ok && ask === _actAsk && _win) {
      const answer = await res.json();
      // A Pantheon restarted since the last look counts again from 0.
      if (Number.isInteger(answer.seq) && answer.seq < _actSince) _actSince = 0;
      applyDesktopActivity(answer.activity);
      wait = _activityWait();
    } else if (!res.ok) {
      wait = TIMING.RETRY_MS;
    }
  } catch (_) {
    wait = TIMING.RETRY_MS;
  } finally {
    _actInFlight = false;
  }
  if (_shouldPoll()) _scheduleActivity(wait);
}

/** The hand put back where it stood, after the window moved or resized. */
function _replaceHand() {
  if (_handAt && _win && !_win.hand.hidden) _moveHand(_handAt.x, _handAt.y);
}

// ── the live desktop (`D-2026-10-31-01`) ─────────────────────────────────────

function _origin() {
  return (typeof location !== 'undefined' && location && location.origin) || '';
}

function _canReadClipboard() {
  return typeof navigator !== 'undefined' && !!navigator && !!navigator.clipboard
    && typeof navigator.clipboard.readText === 'function';
}

/**
 * Text onto the person's clipboard without a press, or false. Only the
 * asynchronous clipboard, and only where the page is a secure context: the
 * one helper's first path (`uiModule.copyText`, `B59`) selects a field of its
 * own, which would take the keyboard away from the live desktop the person is
 * typing into. Where this says no, the text waits behind *Copy*, and that
 * press goes through `copyText`, inside the gesture, over plain http too.
 */
async function _placeQuietly(text) {
  try {
    if (typeof isSecureContext === 'undefined' || !isSecureContext) return false;
    if (typeof navigator === 'undefined' || !navigator || !navigator.clipboard
        || typeof navigator.clipboard.writeText !== 'function') return false;
    await navigator.clipboard.writeText(text);
    return true;
  } catch (_) {
    return false;
  }
}

/** A line about the clipboard under the stage, for a few seconds. */
function _noteClip(text) {
  _clipNote = String(text || '');
  if (_clipNoteTimer) clearTimeout(_clipNoteTimer);
  _clipNoteTimer = setTimeout(() => { _clipNoteTimer = null; _clipNote = ''; _render(); },
    CLIP_NOTE_MS);
}

/**
 * Whether this screen streams, asked of the server; its answer picks the live
 * desktop or pictures. Anything but a clear yes — a refusal, an older
 * workstation, an install without the client, a failure — is pictures, with
 * the server's reason under the stage when it gave one.
 */
async function _askDesktop() {
  const win = _win;
  if (!win) return;
  const ask = ++_desktopAsk;
  let answer = null;
  try {
    const res = await fetch(`/api/workstation/desktop${_whose()}`,
      { credentials: 'same-origin', cache: 'no-store' });
    if (res.ok) answer = await res.json();
  } catch (_) {
    answer = null;
  }
  if (ask !== _desktopAsk || _win !== win) return;   // closed, or asked again since
  const client = answer && answer.kind === 'kasmvnc' && typeof answer.client === 'string'
    && answer.client.startsWith(DESKTOP_CLIENT) ? answer.client : '';
  if (client) {
    _goLive(client, answer);
  } else {
    _why = (answer && typeof answer.why === 'string') ? answer.why : '';
    _goPictures();
  }
}

function _goLive(client, answer) {
  _why = '';
  _digest = '';
  if (_live !== client) { _dropFrame(); _live = client; }
  _applyHolder(answer);
  if (_state !== 'up') _setUp();
  _mountFrame();
  _render();
  // From here the loop only reads who holds the screen.
  if (!_inFlight && _shouldPoll()) _schedule(TIMING.HOLDER_MS);
}

function _goPictures() {
  const was = !!_live;
  _dropFrame();
  _live = '';
  if (was && _win) {
    _hidden(_win.img, true);
    _hidden(_win.empty, false);
  }
  _render();
  _kick(0);
}

/** The client's page in the stage — only while somebody can see it. */
function _mountFrame() {
  if (!_win || !_live || _frame || !_shouldPoll()) return;
  const frame = document.createElement('iframe');
  frame.className = 'wsv-live';
  frame.title = _watching ? `The workstation desktop of ${_watching}` : 'The workstation desktop';
  frame.setAttribute('referrerpolicy', 'no-referrer');
  frame.src = _live;
  _frame = frame;
  _liveState = 'connecting';
  _hidden(_win.img, true);
  _hidden(_win.empty, true);
  _win.screen.appendChild(frame);
}

/** The frame taken down: its page is gone, and with it the stream. */
function _dropFrame() {
  if (!_frame) return;
  const frame = _frame;
  _frame = null;
  _liveState = '';
  if (frame.parentNode) frame.parentNode.removeChild(frame);
}

/**
 * What the client says to this window. Only the stage's own frame is heard,
 * and only from this origin (the client posts to any parent, `"*"`): its
 * stream's state, and text the workstation copied.
 */
function _onMessage(ev) {
  if (!_frame || !ev || ev.source !== _frame.contentWindow) return;
  if (ev.origin !== _origin()) return;
  const data = ev.data;
  if (!data || typeof data !== 'object' || typeof data.action !== 'string') return;
  if (data.action === 'connection_state' && typeof data.value === 'string') {
    _liveState = data.value;
    _render();
  } else if (data.action === 'clipboardrx' && typeof data.value === 'string') {
    _fromDesktop(data.value);
  }
}

/** The workstation copied `text`: onto the person's clipboard, or, where the
 *  browser will not have it without a press, behind *Copy*. Never from a
 *  screen being watched — what another person copies is theirs. */
async function _fromDesktop(text) {
  if (_watching || !text) return;
  if (await _placeQuietly(text)) {
    _clip = '';
    _noteClip('Copied from the workstation to your clipboard.');
  } else {
    _clip = text;
    _noteClip('The workstation copied text. Press Copy to put it on your clipboard.');
  }
  _render();
}

/** *Copy*: what the workstation copied, onto the person's clipboard — the
 *  one helper, inside the press (`B59`). */
export async function copyFromDesktop() {
  if (!_clip) return false;
  const text = _clip;
  const ok = await uiModule.copyText(text);
  if (ok && _clip === text) _clip = '';
  _noteClip(ok ? 'Copied to your clipboard.'
    : 'This browser would not let the page use your clipboard.');
  _render();
  return ok;
}

/** *Paste*: the person's clipboard, onto the workstation's — then they paste
 *  there as they would anywhere. Only while they hold the screen. */
export async function pasteToDesktop() {
  if (!_frame || !_holding() || !_canReadClipboard()) return false;
  let text = '';
  try {
    text = await navigator.clipboard.readText();
  } catch (_) {
    _noteClip('This browser would not let the page read your clipboard.');
    _render();
    return false;
  }
  if (!text || !_frame || !_holding()) return false;
  try {
    _frame.contentWindow.postMessage({ action: 'clipboardsnd', value: text }, _origin());
  } catch (_) {
    return false;
  }
  _noteClip('Your clipboard is on the workstation now: paste there as usual.');
  try { _frame.focus(); } catch (_) {}
  _render();
  return true;
}

// ── the person's input ───────────────────────────────────────────────────────

/** One action to the workstation, in order after the ones before it. */
function _send(body) {
  _sendChain = _sendChain.then(async () => {
    try {
      const res = await _post(`/api/workstation/input${_whose()}`, body);
      if (!res.ok) _sayError(await _detail(res));
      else _cleared();
    } catch (e) {
      _sayError(`Pantheon could not reach the workstation: ${String((e && e.message) || e)}`);
    }
    _kick(TIMING.AFTER_INPUT_MS);
  });
  return _sendChain;
}

function _flushTyped() {
  if (_typeTimer) { clearTimeout(_typeTimer); _typeTimer = null; }
  if (!_typed) return;
  const text = _typed;
  _typed = '';
  _send({ action: 'type', text });
}

function _flushWheel() {
  if (!_wheel) return;
  const w = _wheel;
  _wheel = null;
  if (w.timer) clearTimeout(w.timer);
  const dx = wheelClicks(w.dx, w.mode);
  const dy = wheelClicks(w.dy, w.mode);
  if (dx || dy) _send({ action: 'scroll', x: w.point.x, y: w.point.y, dx, dy });
}

function _flushClicks() {
  if (!_clicks) return;
  const c = _clicks;
  _clicks = null;
  if (c.timer) clearTimeout(c.timer);
  const action = c.count >= 3 ? 'triple_click' : (c.count === 2 ? 'double_click' : 'click');
  _send({ action, x: c.point.x, y: c.point.y });
}

/** `B2570`. Whether the owner of the screen watched handed this pair guest
 *  its mouse and keyboard. */
function _mayDrive() {
  const pair = _watching ? pairWith(_watching) : null;
  return !!(pair && pair.control);
}

function _holding() {
  // Watching someone else, their holding the screen is theirs, never ours:
  // nothing typed here may reach any screen — unless they handed it over.
  return (!_watching || _mayDrive()) && _state === 'up' && _holder === 'person';
}

/** `?person=` for the screen being watched, joined to the other parameters. */
function _whose(params = []) {
  const q = params.slice();
  if (_watching) q.push(`person=${encodeURIComponent(_watching)}`);
  return q.length ? `?${q.join('&')}` : '';
}

/** The person drives the picture: they hold the screen, and it is pictures
 *  (live, the client takes the mouse and keys itself). */
function _drivesPicture() {
  return _holding() && !_live;
}

function _pointAt(ev) {
  return mapPoint(ev.clientX, ev.clientY, _win.img.getBoundingClientRect(), _size.w, _size.h);
}

function _onPointerDown(ev) {
  if (!_drivesPicture()) return;
  if (ev.button === 1) { ev.preventDefault(); return; }   // no page autoscroll
  if (ev.button !== 0) return;
  const point = _pointAt(ev);
  if (!point) return;
  ev.preventDefault();
  try { _win.screen.focus(); } catch (_) {}
  _flushTyped();
  _press = { cx: ev.clientX, cy: ev.clientY, point };
}

function _onPointerUp(ev) {
  if (!_drivesPicture() || ev.button !== 0 || !_press) return;
  const press = _press;
  _press = null;
  const moved = Math.hypot(ev.clientX - press.cx, ev.clientY - press.cy) > DRAG_PX;
  const end = _pointAt(ev);
  if (moved && end) {
    _flushClicks();
    _send({ action: 'drag', x: press.point.x, y: press.point.y, to_x: end.x, to_y: end.y });
    return;
  }
  // A click waits a moment for the next one, so two quick clicks reach the
  // workstation as one double click rather than two clicks a round trip apart.
  if (_clicks && Math.hypot(ev.clientX - _clicks.cx, ev.clientY - _clicks.cy) <= DRAG_PX
      && _clicks.count < 3) {
    clearTimeout(_clicks.timer);
    _clicks.count += 1;
  } else {
    _flushClicks();
    _clicks = { point: press.point, cx: ev.clientX, cy: ev.clientY, count: 1, timer: null };
  }
  _clicks.timer = setTimeout(_flushClicks, TIMING.CLICK_SETTLE_MS);
}

function _onContextMenu(ev) {
  if (!_drivesPicture()) return;
  ev.preventDefault();
  const point = _pointAt(ev);
  if (!point) return;
  _flushTyped();
  _flushClicks();
  _send({ action: 'right_click', x: point.x, y: point.y });
}

function _onAuxClick(ev) {
  if (!_drivesPicture() || ev.button !== 1) return;
  ev.preventDefault();
  const point = _pointAt(ev);
  if (point) _send({ action: 'middle_click', x: point.x, y: point.y });
}

function _onWheel(ev) {
  if (!_drivesPicture()) return;
  const point = _pointAt(ev);
  if (!point) return;
  ev.preventDefault();
  if (!_wheel) _wheel = { point, dx: 0, dy: 0, mode: ev.deltaMode || 0, timer: null };
  _wheel.dx += Number(ev.deltaX) || 0;
  _wheel.dy += Number(ev.deltaY) || 0;
  if (!_wheel.timer) _wheel.timer = setTimeout(_flushWheel, TIMING.WHEEL_FLUSH_MS);
}

function _onKeyDown(ev) {
  if (!_drivesPicture()) return;
  if (ev.key === 'Escape' && ev.shiftKey && !ev.ctrlKey && !ev.altKey && !ev.metaKey) {
    // The way out, said under the picture while it has the focus.
    ev.preventDefault();
    ev.stopPropagation();
    _flushTyped();
    try { _win.give.focus(); } catch (_) {}
    _render();
    return;
  }
  const act = keyAction(ev);
  if (!act) return;
  ev.preventDefault();
  ev.stopPropagation();
  if (act.action === 'type') {
    _typed += act.text;
    if (_typeTimer) clearTimeout(_typeTimer);
    _typeTimer = setTimeout(_flushTyped, TIMING.TYPE_FLUSH_MS);
    return;
  }
  _flushTyped();
  _send(act);
}

function _onPaste(ev) {
  if (!_drivesPicture()) return;
  const text = ev.clipboardData && typeof ev.clipboardData.getData === 'function'
    ? ev.clipboardData.getData('text/plain') : '';
  ev.preventDefault();
  if (!text) return;
  _flushTyped();
  _send({ action: 'type', text });
}

// ── the controls ─────────────────────────────────────────────────────────────

async function _control(holder) {
  try {
    const res = await _post(`/api/workstation/control${_whose()}`, { holder });
    if (!res.ok) {
      _sayError(await _detail(res));
      return false;
    }
    _applyHolder(await res.json(), { announce: true });
  } catch (e) {
    _sayError(`Pantheon could not reach the workstation: ${String((e && e.message) || e)}`);
    return false;
  }
  _render();
  _kick(0);
  return true;
}

/** *Take over*: the person has the mouse and keyboard; the agent waits. */
export async function takeOver() {
  const ok = await _control('person');
  if (ok && _win) { try { (_frame || _win.screen).focus(); } catch (_) {} _render(); }
  return ok;
}

/** *Hand back*: the agent has them again. Anything typed is sent first. */
export async function handBack() {
  _flushTyped();
  _flushClicks();
  _flushWheel();
  await _sendChain;
  const ok = await _control('agent');
  if (ok && _win) { try { _win.take.focus(); } catch (_) {} }
  return ok;
}

// ── `B1725` / `B1733`: Computer Use and the starting point ───────────────────

let _computerUse = null;   // `GET /api/workstation/computer-use`'s answer, or null

async function _askComputerUse() {
  _computerUse = await readComputerUse();
  _render();
}

/** Computer Use on (behind its warning, the panel's own) or off. */
export async function toggleComputerUse() {
  const answer = await setComputerUse(!(_computerUse && _computerUse.on), _computerUse);
  if (!answer) return false;
  if (!answer.ok) { _sayError(answer.message); return false; }
  _computerUse = answer.state;
  _say(_computerUse.on
    ? 'Computer Use is on: the agent acts here without asking.'
    : 'Computer Use is off: steps here ask again.');
  _render();
  return true;
}

/** *Save starting point*, behind the panel's own confirmation. */
export async function saveStartingPoint() {
  _say('Saving your starting point…');
  const answer = await changeStartingPoint('save');
  if (!answer) { _kick(0); return false; }
  if (answer.ok) _say('Saved. Reset now puts your workstation back to this.');
  else _sayError(answer.message);
  _kick(0);
  return !!answer.ok;
}

/** *Restart*: the person's own workstation started again, nothing erased —
 *  the way back from a desktop they cannot reach (logged out of, frozen).
 *  The stream it had is gone with it, so the live desktop is asked for anew. */
export async function restartWorkstation() {
  const answer = await confirmAndRestartMine(() => { _say('Restarting your workstation…'); });
  if (!answer) return false;
  if (!answer.ok) { _sayError(answer.message); _kick(0); return false; }
  _say(answer.message);
  _digest = '';
  _dropFrame();
  _live = '';
  _askDesktop();
  _kick(0);
  return true;
}

async function _askPower() {
  if (!_win || _watching) return;
  const answer = await readPower();
  if (!_win) return;
  _power = answer;
  _render();
}

/** *Turn off*: the person's own VM shut down cleanly, behind a question that
 *  names what is open in it. It stays off until someone turns it on. */
export async function powerOffWorkstation() {
  const answer = await confirmAndPowerOffMine(() => { _say('Turning your VM off…'); });
  if (!answer) return false;
  if (!answer.ok) { _sayError(answer.message); _kick(0); return false; }
  _digest = '';
  _dropFrame();
  _live = '';
  _setRefused('powered_off', answer.message);
  _kick(TIMING.RETRY_MS);
  return true;
}

/** *Turn it on*, from the window that says it is off. */
export async function powerOnWorkstation() {
  if (_waking) return false;
  _waking = true;
  _say('Turning your VM on…');
  _render();
  const answer = await powerOnMine();
  _waking = false;
  if (!answer.ok) { _sayError(answer.message); _render(); _kick(0); return false; }
  _digest = '';
  _state = 'checking';
  _error = false;
  // The picture from before it was turned off is not its screen now.
  if (_win) { _hidden(_win.img, true); _hidden(_win.empty, false); }
  _say(answer.message);
  _render();
  _askDesktop();
  _askPower();
  _kick(0);
  return true;
}

/** *Reset to clean*, behind the Settings panel's own confirmation. */
export async function resetToClean() {
  const answer = await confirmAndResetMine();
  if (!answer) return false;
  if (answer.ok) _say(answer.message);
  else _sayError(answer.message);
  if (answer.ok) {
    _digest = '';
    _holder = null;   // the daemon forgets who held it; read it again
    _kick(0);
  }
  return !!answer.ok;
}

// ── the window ───────────────────────────────────────────────────────────────

function _el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text) node.textContent = text;
  return node;
}

function _button(cls, text, onClick) {
  const b = _el('button', `memory-toolbar-btn ${cls}`, text);
  b.type = 'button';
  b.addEventListener('click', (e) => { e.preventDefault(); onClick(); });
  return b;
}

/** An icon control: its name is its label, its tooltip and what a screen
 *  reader says. */
function _iconButton(cls, glyph, label, onClick) {
  const b = _el('button', `ctl-ibtn ctl-tip ${cls}`);
  b.type = 'button';
  b.innerHTML = _glyph(glyph);   // a constant above, never server text
  b.setAttribute('aria-label', label);
  b.dataset.tip = label;
  b.addEventListener('click', (e) => { e.preventDefault(); onClick(); });
  return b;
}

/** A menu row: its act in words and, under it, what the act does. */
function _menuItem(cls, glyph, text, detail, onClick) {
  const b = _el('button', `ctl-menu-item ${cls}`);
  b.type = 'button';
  b.setAttribute('role', 'menuitem');
  b.innerHTML = _glyph(glyph);
  const words = _el('span', 'ctl-menu-words', text);
  words.appendChild(_el('small', '', detail));
  b.appendChild(words);
  b.title = detail;
  b.addEventListener('click', (e) => { e.preventDefault(); _menu(false); onClick(); });
  return b;
}

/** The ⋯ menu, opened, closed or flipped. A press anywhere else closes it. */
let _escOff = null;   // the menu's place on the Escape stack, while it is open
function _onOutside(ev) {
  if (!_win) return;
  const t = ev.target;
  if (t && t.closest && t.closest('.wsv-more-wrap')) return;
  _menu(false);
}
function _menu(open) {
  if (!_win) return;
  const on = typeof open === 'boolean' ? open : _win.menu.hidden;
  if (on === !_win.menu.hidden) return;
  _win.menu.hidden = !on;
  _win.more.setAttribute('aria-expanded', String(on));
  _win.more.classList.toggle('is-open', on);
  if (typeof document.addEventListener === 'function') {
    if (on) document.addEventListener('pointerdown', _onOutside, true);
    else document.removeEventListener('pointerdown', _onOutside, true);
  }
  // The page's one Escape closes this menu before it closes the window.
  if (_escOff) { _escOff(); _escOff = null; }
  if (on) {
    import('./escMenuStack.js').then((m) => {
      if (_win && !_win.menu.hidden && !_escOff) _escOff = m.registerMenuDismiss(() => { _escOff = null; _menu(false); });
    }).catch(() => {});
  }
  if (on) {
    const first = [_win.restart, _win.save, _win.reset].find((x) => !x.hidden);
    try { if (first) first.focus(); } catch (_) {}
  }
}

/** The switch's raised half, under whichever side is lit. */
function _placeThumb() {
  if (!_win) return;
  const lit = [_win.agentSide, _win.youSide].find((x) => !x.hidden && x.getAttribute('aria-current') === 'true');
  const left = lit && lit.offsetLeft, width = lit && lit.offsetWidth;
  if (!lit || !(width > 0)) { _win.thumb.style.opacity = '0'; return; }
  _win.thumb.style.opacity = '1';
  _win.thumb.style.width = `${width}px`;
  _win.thumb.style.transform = `translateX(${left}px)`;
}

function _build() {
  const modal = _el('div', 'modal wsv-modal');
  modal.id = MODAL_ID;
  const content = _el('div', 'modal-content wsv-content');
  const header = _el('div', 'modal-header');
  const title = _el('h4', 'wsv-title');
  const icon = _el('span', 'wsv-title-icon');
  icon.innerHTML = SCREEN_ICON;   // a constant above, never server text
  title.appendChild(icon);
  title.appendChild(document.createTextNode('Workstation screen'));
  const close = _el('button', 'close-btn');
  close.type = 'button';
  close.title = 'Close';
  close.setAttribute('aria-label', 'Close');
  close.textContent = '✖';
  close.addEventListener('click', (e) => { e.preventDefault(); closeWorkstationScreen(); });
  header.appendChild(title);
  header.appendChild(close);

  const bar = _el('div', 'wsv-bar');
  const status = _el('div', 'ws-status wsv-status');
  status.dataset.state = 'checking';
  status.setAttribute('role', 'status');
  status.setAttribute('aria-live', 'polite');
  const dot = _el('span', 'ws-status-dot');
  dot.setAttribute('aria-hidden', 'true');
  const statusText = _el('span', 'ws-status-text', 'Connecting…');
  status.appendChild(dot);
  status.appendChild(statusText);
  const actions = _el('div', 'wsv-actions');
  // `PHW-CTL`. Who holds the mouse and keyboard, as one two-way switch. The
  // lit side is the holder; the other side is the verb: *Take over* while the
  // agent has them, *Hand back* while you do.
  const hold = _el('div', 'ctl-seg wsv-hold');
  hold.setAttribute('role', 'group');
  hold.setAttribute('aria-label', 'Who has the mouse and keyboard');
  hold.dataset.who = 'agent';
  const thumb = _el('span', 'ctl-seg-thumb');
  thumb.setAttribute('aria-hidden', 'true');
  const agentSide = _el('span', 'wsv-hold-side wsv-hold-agent');
  agentSide.innerHTML = '<span class="ctl-led" aria-hidden="true"></span>';
  agentSide.appendChild(_el('span', 'ctl-lbl', 'Agent'));
  const give = _el('button', 'ctl-tip wsv-give');
  give.type = 'button';
  give.innerHTML = _glyph('giveback');
  give.appendChild(_el('span', 'ctl-lbl', 'Hand back'));
  give.setAttribute('aria-label', 'Hand back: the agent gets the mouse and keyboard');
  give.dataset.tip = 'Give the mouse and keyboard back to the agent';
  give.addEventListener('click', (e) => { e.preventDefault(); handBack(); });
  const take = _el('button', 'ctl-tip wsv-take');
  take.type = 'button';
  take.innerHTML = _glyph('hand');
  take.appendChild(_el('span', 'ctl-lbl', 'Take over'));
  take.setAttribute('aria-label', 'Take over: you get the mouse and keyboard');
  take.dataset.tip = 'Use the mouse and keyboard yourself. The agent waits.';
  take.addEventListener('click', (e) => { e.preventDefault(); takeOver(); });
  const youSide = _el('span', 'wsv-hold-side wsv-hold-you');
  youSide.innerHTML = '<span class="ctl-led" aria-hidden="true"></span>';
  youSide.appendChild(_el('span', 'ctl-lbl', 'You'));
  hold.appendChild(thumb);
  hold.appendChild(agentSide);
  hold.appendChild(give);
  hold.appendChild(take);
  hold.appendChild(youSide);
  // `B1725`: Computer Use, as a real switch.
  const cu = _el('button', 'ctl-switch ctl-tip wsv-cu');
  cu.type = 'button';
  cu.setAttribute('data-tip-wrap', '');   // its tooltip is a sentence: 240px, wrapped
  cu.setAttribute('role', 'switch');
  cu.setAttribute('aria-checked', 'false');
  cu.innerHTML = '<span class="ctl-switch-track" aria-hidden="true"></span>';
  cu.appendChild(_el('span', 'ctl-lbl', 'Computer Use'));
  cu.addEventListener('click', (e) => { e.preventDefault(); toggleComputerUse(); });
  // The live desktop's clipboard, both ways (`_onMessage`).
  const paste = _iconButton('wsv-paste', 'paste', 'Paste your clipboard into the workstation', () => { pasteToDesktop(); });
  const copy = _iconButton('wsv-copy', 'copy', 'Copy what the workstation copied', () => { copyFromDesktop(); });
  // `B1733`, `PHW-CTL`: the starting point and Reset, behind ⋯. Both ask first.
  const moreWrap = _el('div', 'ctl-menu-wrap wsv-more-wrap');
  const more = _iconButton('wsv-more', 'more', 'Restart, starting point and reset', () => { _menu(); });
  more.setAttribute('aria-haspopup', 'menu');
  more.setAttribute('aria-expanded', 'false');
  const menu = _el('div', 'ctl-menu wsv-menu');
  menu.setAttribute('role', 'menu');
  menu.setAttribute('aria-label', 'Restart, starting point and reset');
  menu.hidden = true;
  const restart = _menuItem('wsv-restart', 'restart', 'Restart…',
    'Start the workstation again. Nothing is erased. Asks first.',
    () => { restartWorkstation(); });
  const powerOff = _menuItem('wsv-power-off', 'off', 'Turn off…',
    'Shut the VM down until it is needed again. Asks first.',
    () => { powerOffWorkstation(); });
  const save = _menuItem('wsv-save', 'save', 'Save starting point…', 'Make the workstation as it is now what Reset puts back.',
    () => { saveStartingPoint(); });
  const rule = _el('div', 'ctl-menu-rule');
  rule.setAttribute('role', 'separator');
  const reset = _menuItem('wsv-reset', 'reset', 'Reset…', 'Put the workstation back to its starting point. Asks first.',
    () => { resetToClean(); });
  reset.dataset.tone = 'danger';
  menu.appendChild(restart);
  menu.appendChild(powerOff);
  menu.appendChild(save);
  menu.appendChild(rule);
  menu.appendChild(reset);
  menu.addEventListener('keydown', (e) => {
    const items = [restart, powerOff, save, reset].filter((x) => !x.hidden);
    const at = items.indexOf(document.activeElement);
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); _menu(false); try { more.focus(); } catch (_) {} return; }
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
    e.preventDefault();
    const next = items[(at + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length];
    if (next) next.focus();
  });
  moreWrap.appendChild(more);
  moreWrap.appendChild(menu);
  moreWrap.hidden = true;
  take.hidden = true;
  give.hidden = true;
  reset.hidden = true;
  save.hidden = true;
  powerOff.hidden = true;
  cu.hidden = true;
  paste.hidden = true;
  copy.hidden = true;
  // Open the same Code surface as the rail, with its current project.
  const code = _button('wsv-open-code', 'Code', () => {
    import('./codePage.js').then(m => m.codePage().go()).catch(() => {
      statusText.textContent = 'Could not open Code. Try again.';
    });
  });
  code.title = 'Open the Code editor in this workstation';
  actions.appendChild(code);
  actions.appendChild(cu);
  actions.appendChild(copy);
  actions.appendChild(paste);
  actions.appendChild(moreWrap);
  // `B1424`. For an admin: whose screen. Hidden until the user list answers,
  // which it does only for an admin (`GET /api/auth/users`).
  const whoLabel = _el('label', 'wsv-who');
  whoLabel.hidden = true;
  const whoText = _el('span', 'wsv-who-text', 'Screen');
  const who = document.createElement('select');
  who.className = 'wsv-who-select';
  who.setAttribute('aria-label', 'Whose workstation screen to watch');
  const mine = document.createElement('option');
  mine.value = '';
  mine.textContent = 'Mine';
  who.appendChild(mine);
  who.addEventListener('change', () => { watchPerson(who.value); });
  whoLabel.appendChild(whoText);
  whoLabel.appendChild(who);
  bar.appendChild(hold);
  bar.appendChild(status);
  bar.appendChild(whoLabel);
  bar.appendChild(actions);

  const stage = _el('div', 'wsv-stage');
  const screen = _el('div', 'wsv-screen');
  screen.tabIndex = 0;
  screen.setAttribute('role', 'img');
  screen.setAttribute('aria-label', 'The workstation screen.');
  const img = _el('img', 'wsv-frame');
  img.alt = '';
  img.draggable = false;
  img.hidden = true;
  const empty = _el('div', 'wsv-empty', 'Asking the workstation for its screen…');
  screen.appendChild(img);
  screen.appendChild(empty);
  // `B1754`. The agent's hand and its words, over the screen (and over the
  // live client's frame, which the overlay never takes a click from).
  const agent = _el('div', 'wsv-agent');
  agent.setAttribute('aria-hidden', 'true');
  const hand = _el('span', 'wsv-hand');
  hand.innerHTML = HAND_SVG;   // a constant above, never server text
  hand.hidden = true;
  agent.appendChild(hand);
  const caption = _el('div', 'wsv-caption');
  caption.hidden = true;
  stage.appendChild(screen);
  stage.appendChild(agent);
  // The caption is read out; the hand is not (it is a picture of a pointer).
  caption.setAttribute('role', 'status');
  caption.setAttribute('aria-live', 'polite');
  stage.appendChild(caption);
  // `B2762`. In the screen's place while the VM is off: the way back on.
  const off = _el('div', 'wsv-off');
  off.hidden = true;
  const offMark = _el('span', 'wsv-off-mark');
  offMark.innerHTML = _glyph('off');   // a constant above, never server text
  off.appendChild(offMark);
  off.appendChild(_el('strong', 'wsv-off-title', 'The VM is off'));
  const powerOn = _el('button', 'memory-toolbar-btn wsv-power-on');
  powerOn.type = 'button';
  const powerOnText = _el('span', 'ctl-lbl', 'Turn it on');
  powerOn.appendChild(powerOnText);
  powerOn.addEventListener('click', (e) => { e.preventDefault(); powerOnWorkstation(); });
  off.appendChild(powerOn);
  const hint = _el('p', 'wsv-hint');
  hint.id = 'wsv-hint';
  hint.hidden = true;
  screen.setAttribute('aria-describedby', 'wsv-hint');
  // The live desktop's state, the clipboard's last word, or why this screen
  // is pictures.
  const note = _el('p', 'wsv-note');
  note.hidden = true;
  note.setAttribute('aria-live', 'polite');

  // `B2570`. Work together: invite someone to watch, hand them control.
  const pairBox = _el('section', 'wsp-panel');
  pairBox.setAttribute('aria-label', 'Work together on this screen');
  pairBox.hidden = true;
  const pairToggle = _iconButton('wsv-pair', 'pair', 'Work together: invite someone to watch your screen', () => {
    pairBox.hidden = !pairBox.hidden;
    pairToggle.setAttribute('aria-expanded', pairBox.hidden ? 'false' : 'true');
  });
  pairToggle.setAttribute('aria-expanded', 'false');
  actions.insertBefore(pairToggle, moreWrap);

  content.appendChild(header);
  content.appendChild(bar);
  content.appendChild(pairBox);
  content.appendChild(stage);
  content.appendChild(off);
  content.appendChild(hint);
  content.appendChild(note);
  modal.appendChild(content);

  screen.addEventListener('pointerdown', _onPointerDown);
  screen.addEventListener('pointerup', _onPointerUp);
  screen.addEventListener('contextmenu', _onContextMenu);
  screen.addEventListener('auxclick', _onAuxClick);
  screen.addEventListener('wheel', _onWheel, { passive: false });
  screen.addEventListener('keydown', _onKeyDown);
  screen.addEventListener('paste', _onPaste);
  screen.addEventListener('focus', _render);
  screen.addEventListener('blur', () => { _flushTyped(); _render(); });
  img.addEventListener('dragstart', (e) => e.preventDefault());
  img.addEventListener('load', _replaceHand);
  if (typeof ResizeObserver === 'function') {
    try { new ResizeObserver(_replaceHand).observe(stage); } catch (_) {}
  }

  return { modal, content, header, status, statusText, take, give, reset, save, cu, paste, copy,
    restart, powerOff, off, powerOn, powerOnText, hold, thumb, agentSide, youSide, more, menu, moreWrap,
    stage, screen, img, empty, hint, note, whoLabel, who, agent, hand, caption, pairBox, pairToggle };
}

/** Everything the window started, stopped; the screen handed back if this
 *  person still held it — nobody is left holding a screen they cannot see. */
function _teardown() {
  if (!_win) return;
  _menu(false);
  if (_timer) { clearTimeout(_timer); _timer = null; }
  if (_typeTimer) { clearTimeout(_typeTimer); _typeTimer = null; }
  if (_clicks && _clicks.timer) clearTimeout(_clicks.timer);
  if (_wheel && _wheel.timer) clearTimeout(_wheel.timer);
  _flushTyped();
  _clicks = null;
  _wheel = null;
  _press = null;
  if (_holder === 'person' && (!_watching || _mayDrive())) {
    _post(`/api/workstation/control${_whose()}`, { holder: 'agent' }, { keepalive: true }).catch(() => {});
  }
  if (_pairTimer) { clearTimeout(_pairTimer); _pairTimer = null; }
  if (_offPairs) { _offPairs(); _offPairs = null; }
  if (_pairPanel) { _pairPanel.unmount(); _pairPanel = null; }
  _isAdmin = false;
  _dropFrame();
  _live = '';
  _why = '';
  _clip = '';
  _clipNote = '';
  if (_clipNoteTimer) { clearTimeout(_clipNoteTimer); _clipNoteTimer = null; }
  if (_actTimer) { clearTimeout(_actTimer); _actTimer = null; }
  if (_captionTimer) { clearTimeout(_captionTimer); _captionTimer = null; }
  _actAsk += 1;
  _actSince = 0;
  _handAt = null;
  _lastAgentAt = 0;
  _desktopAsk += 1;     // an answer still on its way finds nothing to change
  const modal = _win.modal;
  _win = null;
  _digest = '';
  _holder = null;
  _holderSentence = '';
  _error = false;
  _state = 'checking';
  _power = null;
  _waking = false;
  _soon = false;
  _watching = '';
  if (modal.parentNode) modal.parentNode.removeChild(modal);
}

function _resume() {
  _holderAt = 0;      // whoever held it may have changed while nobody looked
  if (_live) _mountFrame();
  else _askDesktop(); // it may stream now (a rebuilt workstation)
  _kick(0);
  if (_shouldPoll()) _scheduleActivity(0);   // `B1754`
}

/**
 * Open the window, or bring it forward: restored from the dock when
 * minimized, raised when already open, built when closed.
 */
export function openWorkstationScreen({ focus = false } = {}) {
  if (_win && Modals.isRegistered(MODAL_ID)) {
    if (Modals.isMinimized(MODAL_ID)) Modals.restore(MODAL_ID);
    else Modals.showWindow(MODAL_ID);
    _resume();
  } else {
    if (_win) _teardown();
    _win = _build();
    document.body.appendChild(_win.modal);
    Modals.register(MODAL_ID, {
      restoreFn: _resume,
      closeFn: _teardown,
    });
    Modals.injectMinimizeButton(_win.modal, MODAL_ID);
    makeWindowDraggable(_win.modal, {
      content: _win.content, header: _win.header,
      skipSelector: 'button, input, select, label', minWidth: 360, minHeight: 280,
    });
    _render();
    _kick(0);
    _askDesktop();
    _offerPeople();
    _offerPairs();       // `B2570`
    _askComputerUse();   // `B1725`
    _askPower();         // `B2762`
    _scheduleActivity(0);   // `B1754`
  }
  // `B2760`. In the cockpit the window sits in the workspace column, which may
  // be tucked away or showing another surface: it is asked to show this one.
  if (typeof document.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
    document.dispatchEvent(new CustomEvent('pantheon:show-surface', { detail: { surface: 'vm' } }));
  }
  if (focus && _win) {
    // Opened from the keyboard somewhere `a11y.js` does not watch (a tool
    // card in the chat): the focus goes where it goes for any window.
    const handle = _win.header.querySelector('.window-move-handle');
    try { (handle || _win.take).focus(); } catch (_) {}
  }
  return true;
}

/**
 * `B2760`. An agent starts a job the person asked for in the VM: its screen
 * comes up so they can watch, without taking the focus from what they type.
 * Not on a phone, a narrow or a touch screen, where it would cover the chat
 * or squeeze it (the note's button is there), and a window they minimized stays minimized. Answers whether it came up.
 */
export function showWork() {
  if (_win) return !_isMinimized();
  try {
    if (window.innerWidth < 1024 || window.matchMedia('(pointer: coarse)').matches) return false;
  } catch (_) { /* a page that can't say is a desktop */ }
  return openWorkstationScreen({ focus: false });
}

/**
 * `B1424`. The people an admin may watch, offered in the window's own picker.
 * Anyone else is refused the list (`403`) and the picker stays hidden.
 */
async function _offerPeople() {
  const win = _win;
  if (!win) return;
  let users = [];
  try {
    const res = await fetch('/api/auth/users', { credentials: 'same-origin' });
    if (!res.ok) return;
    const body = await res.json();
    users = Array.isArray(body && body.users) ? body.users : [];
  } catch (_) { return; }
  if (_win !== win) return;
  const names = users.map(u => (u && typeof u.username === 'string') ? u.username : '')
    .filter(Boolean).sort((a, b) => a.localeCompare(b));
  for (const name of names) {
    const opt = document.createElement('option');
    opt.value = name;
    opt.textContent = name;
    win.who.appendChild(opt);
  }
  _isAdmin = true;
  _pairOptions(win);
}

/**
 * `B2570`. The pair panel, and the screens the caller was let into as a pair
 * guest in the picker. Read again every `PAIRS_MS` while the window is open:
 * the owner may hand control over, take it back, or end the pair, and a
 * screen no longer theirs to watch is left for their own.
 */
function _offerPairs() {
  const win = _win;
  if (!win) return;
  _pairPanel = mountPairPanel(win.pairBox, (owner) => { watchPerson(owner); });
  let drove = _mayDrive();
  _offPairs = onPairs(() => {
    if (_win !== win) return;
    _pairOptions(win);
    if (_watching && !_isAdmin && !pairWith(_watching)) { watchPerson(''); return; }
    // Handed control, or had it taken back: the live view is asked for again,
    // as the viewer that drives or the one that only watches.
    const drives = _mayDrive();
    if (_watching && drives !== drove) { _dropFrame(); _live = ''; _askDesktop(); }
    drove = drives;
    _render();
  });
  const again = () => {
    _pairTimer = setTimeout(async () => {
      if (_win !== win) return;
      if (!document.hidden) await readPairs();
      again();
    }, PAIRS_MS);
  };
  again();
}

function _pairOptions(win) {
  for (const o of Array.from(win.who.querySelectorAll('option[data-pair]'))) o.remove();
  if (!_isAdmin) {
    for (const p of (pairs() || {}).theirs || []) {
      if (p.state !== 'joined') continue;
      const opt = document.createElement('option');
      opt.value = p.owner;
      opt.dataset.pair = p.id;
      opt.textContent = `${p.owner_display || p.owner} (invited you)`;
      win.who.appendChild(opt);
    }
  }
  if (win.who.value !== _watching) win.who.value = _watching;
  win.whoLabel.hidden = win.who.options.length <= 1;
}

/** Watch `name`'s screen ('' for one's own). Starts from nothing: their
 *  picture and who holds their screen are read fresh. */
export function watchPerson(name) {
  const next = String(name || '');
  if (next === _watching) return;
  if ((!_watching || _mayDrive()) && _holder === 'person') handBack();
  _watching = next;
  _digest = '';
  _holder = null;
  _holderAt = 0;
  _error = false;
  // Another screen is another stream, asked for afresh — and nothing copied
  // from the one before stays behind *Copy*.
  _dropFrame();
  _live = '';
  _why = '';
  _clip = '';
  // `B1754`: another screen's hand, from its first step.
  _actAsk += 1;
  _actSince = 0;
  _handAt = null;
  if (_win) {
    _hidden(_win.hand, true);
    _hidden(_win.caption, true);
    if (_win.who.value !== next) _win.who.value = next;
    _hidden(_win.img, true);
    _hidden(_win.empty, false);
    _state = 'checking';
    _render();
  }
  _kick(0);
  _askDesktop();
}

export function closeWorkstationScreen() {
  if (Modals.isRegistered(MODAL_ID)) Modals.close(MODAL_ID);
  else _teardown();
}

// ── always on: the doors, the page's visibility, leaving the page ────────────

/**
 * Every door to the window — a workstation tool card's *View screen*, the
 * Settings panel's *Open the screen* — is a `[data-open-workstation-screen]`
 * control, answered here by one delegated listener, so a door added later
 * needs no wiring. In the capture phase on `document`: the card's own fold
 * listener sits on `document.body` (`chat.js`), and a press on a button in the
 * card's header must open the window without also folding the card.
 */
function _onDoor(ev) {
  const t = ev.target;
  const door = t && typeof t.closest === 'function'
    ? t.closest('[data-open-workstation-screen]') : null;
  if (!door) return;
  ev.preventDefault();
  ev.stopPropagation();
  openWorkstationScreen({ focus: ev.detail === 0 });
}

if (typeof document !== 'undefined' && document && typeof document.addEventListener === 'function') {
  document.addEventListener('click', _onDoor, true);
  // Hidden, the live desktop is taken down at once rather than at the loop's
  // next turn; visible again, it comes back.
  document.addEventListener('visibilitychange', () => {
    if (_shouldPoll()) _resume();
    else _dropFrame();
  });
}
if (typeof window !== 'undefined' && window && typeof window.addEventListener === 'function') {
  // `B2762`. A notice about the VM links here (`#/workstation`): it opens the
  // window over whatever the page shows, and the address goes back to that.
  const fromHash = (ev) => {
    if (!isScreenRoute(window.location && window.location.hash)) return;
    const was = ev && typeof ev.oldURL === 'string' && ev.oldURL.includes('#') ? ev.oldURL.slice(ev.oldURL.indexOf('#')) : '';
    const back = isScreenRoute(was) ? '' : was;
    try {
      window.history.replaceState(window.history.state, '', back || `${window.location.pathname}${window.location.search}`);
    } catch (_) {}
    openWorkstationScreen({ focus: true });
  };
  window.addEventListener('hashchange', fromHash);
  if (typeof document !== 'undefined' && document && isScreenRoute(window.location && window.location.hash)) {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', () => fromHash(null), { once: true });
    else fromHash(null);
  }
  // A person who leaves the page while holding the screen cannot hand it
  // back; the page does, on the way out.
  window.addEventListener('pagehide', () => {
    if (_win && _holder === 'person' && (!_watching || _mayDrive())) {
      _post(`/api/workstation/control${_whose()}`, { holder: 'agent' }, { keepalive: true }).catch(() => {});
    }
  });
  window.addEventListener('message', _onMessage);
}

export const _test = {
  TIMING, tick: _tick, shouldPoll: _shouldPoll, onDoor: _onDoor,
  state: () => ({ open: !!_win, state: _state, holder: _holder, digest: _digest,
    size: { ..._size }, polling: !!_timer || _inFlight, watching: _watching }),
  offerPeople: _offerPeople,
  win: () => _win,
  settled: () => _sendChain,
  onMessage: _onMessage,
  tickActivity: _tickActivity,
  hand: () => ({ since: _actSince, at: _handAt ? { ..._handAt } : null,
    shown: !!(_win && !_win.hand.hidden), transform: _win ? _win.hand.style.transform : '',
    caption: _win && !_win.caption.hidden ? _win.caption.textContent : null }),
  live: () => ({ client: _live, frame: _frame, state: _liveState, why: _why, clip: _clip,
    note: _win && !_win.note.hidden ? _win.note.textContent : null }),
};

export default { openWorkstationScreen, showWork, powerOffWorkstation, powerOnWorkstation, closeWorkstationScreen, takeOver, handBack, resetToClean,
  restartWorkstation,
  toggleComputerUse, saveStartingPoint,   // `B1725`, `B1733`
  watchPerson, pasteToDesktop, copyFromDesktop };
