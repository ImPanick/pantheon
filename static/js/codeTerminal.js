// SPDX-License-Identifier: AGPL-3.0-or-later
//
// codeTerminal.js — the Code window's terminal panel (`code-ide` P3, `B2322`).
//
// Each tab is a process in the person's own workstation (`/api/code/term/*`,
// `routes/code_routes.py`, relaying the daemon's `proc_*` routes): a login
// shell on a pseudo-terminal, run as their account, started in the project.
// The page holds nothing a reload can lose. Output is a ring in the
// workstation read by offset, so reopening the window, or the page, lists the
// processes again and replays what each printed; a process ends only when
// its tab is closed (or the workstation is reset), never when the window is.
// A workstation restart ends the shells; Pantheon keeps each one's tail
// (`B2575`, `src/code_term_keep.py`) and it comes back as a new shell in the
// same folder, what it printed before shown first.
//
// Processes that are not terminals (a language server, a debug adapter, a
// long job started elsewhere) show as read-only tabs: their output, nothing
// typed into them, and closing such a tab only hides it.
//
// xterm.js draws the terminal (`static/lib/xterm/`, vendored, MIT). Its
// colours come from the app's tokens, read when the panel opens.

import uiModule from './ui.js';

export const XTERM_URL = '/static/lib/xterm/xterm.min.js';
export const XTERM_CSS = '/static/lib/xterm/xterm.css';
const READ_WAIT_MS = 20000;
const HEIGHT_LS = 'pantheon-code-term-height';
const HIDDEN_SS = 'pantheon-code-term-hidden';
const MIN_H = 120;

/* ───────────── bytes ───────────── */

/** Base64 to bytes, without going through a string of code units. */
export function b64ToBytes(b64) {
  const bin = atob(String(b64 || ''));
  const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i += 1) out[i] = bin.charCodeAt(i);
  return out;
}

/** Bytes to base64, in pieces so a large paste does not overflow the stack. */
export function bytesToB64(bytes) {
  let bin = '';
  const step = 0x8000;
  for (let i = 0; i < bytes.length; i += step) {
    bin += String.fromCharCode.apply(null, bytes.subarray(i, i + step));
  }
  return btoa(bin);
}

const _enc = new TextEncoder();
/** What a person typed (a string from xterm) as base64 of its UTF-8. */
export function textToB64(text) { return bytesToB64(_enc.encode(String(text))); }

/** xterm's `onBinary` hands bytes as a string of code units 0–255. */
export function binaryToB64(text) {
  const s = String(text);
  const out = new Uint8Array(s.length);
  for (let i = 0; i < s.length; i += 1) out[i] = s.charCodeAt(i) & 0xff;
  return bytesToB64(out);
}

/* ───────────── colours ───────────── */

// Two sets of the sixteen ANSI colours: one legible on a dark background, one
// on a light one. Programs choose among these by number, so they are not the
// app's accent tokens; the background, text, cursor and selection are.
const ANSI_DARK = ['#1f2329', '#f0717a', '#7fcf8a', '#e6c26b', '#71a7f0', '#c49cf0', '#62cdd6', '#d4d7dc',
  '#5c6370', '#ff8f97', '#9be0a4', '#f2d58b', '#93bdf7', '#d6b6f7', '#86dde4', '#ffffff'];
const ANSI_LIGHT = ['#24292f', '#c2232f', '#1f7a35', '#8a6100', '#1f5fbf', '#7a3bc2', '#0f7480', '#5b636e',
  '#57606a', '#d13540', '#278a42', '#9e7100', '#2f6fd1', '#8a4dd1', '#178896', '#24292f'];
const ANSI_NAMES = ['black', 'red', 'green', 'yellow', 'blue', 'magenta', 'cyan', 'white',
  'brightBlack', 'brightRed', 'brightGreen', 'brightYellow', 'brightBlue', 'brightMagenta', 'brightCyan', 'brightWhite'];

function _rgb(colour) {
  const m = String(colour || '').match(/rgba?\(\s*([\d.]+)[ ,]+([\d.]+)[ ,]+([\d.]+)/);
  if (m) return [Number(m[1]), Number(m[2]), Number(m[3])];
  const h = String(colour || '').trim().match(/^#([0-9a-f]{6})$/i);
  if (h) return [0, 2, 4].map((i) => parseInt(h[1].slice(i, i + 2), 16));
  return null;
}

/** Relative luminance of a CSS colour, 0 (black) to 1 (white); null if unknown. */
export function luminance(colour) {
  const c = _rgb(colour);
  if (!c) return null;
  const lin = c.map((v) => { const s = v / 255; return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4; });
  return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2];
}

/**
 * The terminal's theme from what the panel is drawn with: `read(name)` gives
 * a computed colour (`getComputedStyle(...).color` and the like).
 */
export function themeFrom({ background, foreground, accent, selection }) {
  const lum = luminance(background);
  const dark = lum === null ? true : lum < 0.4;
  const ansi = dark ? ANSI_DARK : ANSI_LIGHT;
  const theme = {
    background: background || (dark ? '#16181d' : '#ffffff'),
    foreground: foreground || (dark ? '#d4d7dc' : '#24292f'),
    cursor: accent || foreground || (dark ? '#d4d7dc' : '#24292f'),
    cursorAccent: background || (dark ? '#16181d' : '#ffffff'),
    selectionBackground: selection || (dark ? 'rgba(113, 167, 240, 0.35)' : 'rgba(31, 95, 191, 0.22)'),
  };
  ANSI_NAMES.forEach((n, i) => { theme[n] = ansi[i]; });
  return { theme, dark };
}

/* ───────────── the library ───────────── */

let _lib = null;
/** The xterm bundle, loaded once, with its stylesheet. */
export async function loadXterm() {
  if (_lib) return _lib;
  if (!document.querySelector(`link[data-xterm-css]`)) {
    const link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = XTERM_CSS;
    link.dataset.xtermCss = '1';
    document.head.appendChild(link);
  }
  _lib = await import(XTERM_URL);
  return _lib;
}

/* ───────────── the panel ───────────── */

function _el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null && text !== '') n.textContent = String(text);
  return n;
}

function _hiddenIds() {
  try { return new Set(JSON.parse(sessionStorage.getItem(HIDDEN_SS) || '[]')); } catch (_) { return new Set(); }
}
function _saveHidden(set) {
  try { sessionStorage.setItem(HIDDEN_SS, JSON.stringify([...set].slice(-100))); } catch (_) { /* private mode */ }
}

/** `B2524`: the open project's folders, as picked and as it really is, each
 *  once and without a trailing slash. None when no project is open. */
export function projectRoots(...paths) {
  return [...new Set(paths.filter((r) => typeof r === 'string' && r).map((r) => r.replace(/\/+$/, '') || '/'))];
}

/** `B2524`: whether a terminal that started in `cwd` belongs to the open
 *  project: its folder or one inside it, never a folder that only shares the
 *  start of its name. With no project open, none does. A workstation too old
 *  to say where a terminal started leaves it shown, as before. */
export function inProject(cwd, roots) {
  if (!roots || !roots.length) return false;
  if (!cwd) return true;
  const c = String(cwd).replace(/\/+$/, '') || '/';
  return roots.some((r) => c === r || c.startsWith(r === '/' ? '/' : `${r}/`));
}

/**
 * Build the panel. `opts`:
 *   api(path, {method, body}) — the window's fetch helper (throws with .status)
 *   project() — the open project folder, absolute, or ''
 *   (`setProject` tells the panel when it changes: `B2524`)
 *   ibtn(icon, label, onClick, cls) — the window's icon button
 *   say(text) — a toast
 *   status(text, tone) — the window's status line
 *   fontSize() — the editor's font size, so the two read alike
 *   onChange() — the tab count or visibility changed (the footer shows it)
 * Returns the panel's handle; `node` goes under the editor groups.
 */
export function createTerminalPanel(opts) {
  const api = opts.api;
  const node = _el('section', 'cde-term');
  node.hidden = true;
  node.setAttribute('aria-label', 'Terminal');
  const grip = _el('div', 'cde-term-grip');
  grip.setAttribute('role', 'separator');
  grip.setAttribute('aria-orientation', 'horizontal');
  grip.setAttribute('aria-label', 'Resize the terminal');
  grip.tabIndex = 0;
  const head = _el('div', 'cde-term-head');
  const tabs = _el('div', 'cde-term-tabs');
  tabs.setAttribute('role', 'tablist');
  const acts = _el('div', 'cde-term-acts');
  const find = _el('input', 'cde-term-find');
  find.type = 'search';
  find.placeholder = 'Find';
  find.setAttribute('aria-label', 'Find in the terminal');
  find.hidden = true;
  acts.appendChild(find);
  acts.appendChild(opts.ibtn('search', 'Find in the terminal', () => _toggleFind()));
  acts.appendChild(opts.ibtn('plus', 'New terminal', () => { newTerminal(); }));
  acts.appendChild(opts.ibtn('trash', 'Kill the terminal', () => { if (_active) _close(_active, true); }));
  const maxBtn = opts.ibtn('maximize', 'Make the terminal larger or smaller', () => _toggleMax());
  acts.appendChild(maxBtn);
  acts.appendChild(opts.ibtn('chevDown', 'Hide the terminal', () => hide()));
  head.appendChild(tabs);
  head.appendChild(acts);
  const body = _el('div', 'cde-term-body');
  const empty = _el('p', 'cde-term-empty', 'No terminal yet.');
  body.appendChild(empty);
  node.appendChild(grip);
  node.appendChild(head);
  node.appendChild(body);

  const sessions = new Map();   // id → session
  let _active = '';
  let _gen = 0;                 // loops of an earlier attach stop
  let _lib = null;
  let _theme = null;
  let _max = false;
  let _ro = null;
  const hidden = _hiddenIds();
  // `B2524`: the project the window has open, as picked and as it really is
  // in the workstation (a link in the home resolves into the projects folder).
  // A terminal belongs to the folder it started in, so only the open project's
  // show; the others keep running and come back when it opens again.
  let _roots = projectRoots(opts.project ? opts.project() : '');

  function _here(s) { return inProject(s.cwd, _roots); }

  /** Shown as a tab: not hidden by the person, and in the open project. */
  function _shown(s) { return !s.hiddenTab && _here(s); }

  let height = MIN_H * 2;
  try { const h = Number(localStorage.getItem(HEIGHT_LS)); if (h >= MIN_H) height = h; } catch (_) { /* private mode */ }
  node.style.setProperty('--cde-term-h', `${height}px`);

  function _changed() { try { opts.onChange && opts.onChange(); } catch (_) { /* the footer is optional */ } }

  function _readTheme() {
    const cs = getComputedStyle(body);
    const probe = getComputedStyle(node);
    _theme = themeFrom({
      background: cs.backgroundColor,
      foreground: cs.color,
      accent: probe.getPropertyValue('--ctl-accent').trim() || undefined,
      selection: undefined,
    }).theme;
    return _theme;
  }

  async function _ensureLib() {
    if (!_lib) _lib = await loadXterm();
    return _lib;
  }

  function _renderTabs() {
    tabs.textContent = '';
    for (const s of sessions.values()) {
      if (!_shown(s)) continue;
      const tab = _el('div', `cde-term-tab${s.id === _active ? ' is-on' : ''}${s.running ? '' : ' is-ended'}`);
      tab.setAttribute('role', 'tab');
      tab.setAttribute('aria-selected', String(s.id === _active));
      const name = _el('button', 'cde-term-tab-name', s.label());
      name.type = 'button';
      name.title = s.readOnly ? `${s.title} (read only)` : s.title;
      name.addEventListener('click', () => activate(s.id));
      const x = _el('button', 'cde-term-tab-x', '×');
      x.type = 'button';
      x.title = s.readOnly ? 'Hide this tab' : 'Kill and close';
      x.setAttribute('aria-label', x.title);
      x.addEventListener('click', (e) => { e.stopPropagation(); _close(s.id, true); });
      tab.appendChild(name);
      tab.appendChild(x);
      tabs.appendChild(tab);
    }
    empty.hidden = [...sessions.values()].some(_shown);
    empty.textContent = _roots.length ? 'No terminal yet.'
      : 'Open a project to use the terminal. Terminals of other projects keep running and come back when you open them.';
    _changed();
  }

  function _fit(s) {
    if (!s || !s.fitAddon || node.hidden || s.host.hidden) return;
    try { s.fitAddon.fit(); } catch (_) { /* not laid out yet */ }
  }

  function _session(proc) {
    const readOnly = proc.kind !== 'pty';
    const host = _el('div', 'cde-term-host');
    host.hidden = true;
    body.appendChild(host);
    const s = {
      id: proc.id, kind: proc.kind, title: String(proc.title || (readOnly ? 'Process' : 'Terminal')),
      readOnly, running: proc.running !== false, exitCode: proc.exit_code ?? null,
      cwd: typeof proc.cwd === 'string' ? proc.cwd.replace(/\/+$/, '') : '',
      since: { out: 0, err: 0 }, host, term: null, fitAddon: null, searchAddon: null,
      pending: '', flushing: Promise.resolve(), timer: 0, resizeTimer: 0, gen: _gen,
      hiddenTab: readOnly && hidden.has(proc.id), gone: false,
      label() { return this.running ? this.title : `${this.title} (ended)`; },
    };
    sessions.set(s.id, s);
    return s;
  }

  async function _mount(s) {
    if (s.term) return;
    const lib = await _ensureLib();
    const theme = _theme || _readTheme();
    const term = new lib.Terminal({
      allowProposedApi: true,
      cursorBlink: !s.readOnly,
      disableStdin: s.readOnly,
      convertEol: s.readOnly,      // a pipe prints \n; a pty already sends \r\n
      fontFamily: getComputedStyle(body).fontFamily || 'monospace',
      fontSize: Math.max(10, Math.min(24, Number(opts.fontSize && opts.fontSize()) || 13)),
      scrollback: 10000,
      theme,
      // `B2522`: the screen-reader setting keeps a text copy of what is shown.
      screenReaderMode: !!(opts.screenReader && opts.screenReader()),
    });
    const fitAddon = new lib.FitAddon();
    const searchAddon = new lib.SearchAddon();
    term.loadAddon(fitAddon);
    term.loadAddon(searchAddon);
    try {
      term.loadAddon(new lib.Unicode11Addon());
      term.unicode.activeVersion = '11';
    } catch (_) { /* proposed API absent */ }
    term.open(s.host);
    try {
      const gl = new lib.WebglAddon();
      gl.onContextLoss(() => gl.dispose());
      term.loadAddon(gl);
    } catch (_) { /* no WebGL here: the DOM renderer draws it */ }
    term.attachCustomKeyEventHandler((e) => {
      if (e.type !== 'keydown') return true;
      const mod = e.ctrlKey || e.metaKey;
      // Ctrl+Shift+C copies the selection; Ctrl+Shift+V (or Cmd+V) is the
      // browser's own paste, which xterm then sends as typed text.
      if (mod && e.shiftKey && e.key.toLowerCase() === 'c') {
        const text = term.getSelection();
        if (text) uiModule.copyToClipboard(text);
        e.preventDefault();
        return false;
      }
      if (mod && e.shiftKey && e.key.toLowerCase() === 'v') return false;
      if (e.metaKey && !e.ctrlKey && e.key.toLowerCase() === 'v') return false;
      if (e.metaKey && !e.ctrlKey && e.key.toLowerCase() === 'c' && term.hasSelection()) {
        uiModule.copyToClipboard(term.getSelection());
        e.preventDefault();
        return false;
      }
      return true;
    });
    if (!s.readOnly) {
      term.onData((data) => _type(s, textToB64(data)));
      term.onBinary((data) => _type(s, binaryToB64(data)));
      term.onResize(({ cols, rows }) => {
        clearTimeout(s.resizeTimer);
        s.resizeTimer = setTimeout(() => {
          if (!s.running || s.gone) return;
          api('/api/code/term/resize', { method: 'POST', body: { id: s.id, cols, rows } }).catch(() => {});
        }, 120);
      });
    }
    s.term = term;
    s.fitAddon = fitAddon;
    s.searchAddon = searchAddon;
  }

  // Keystrokes are sent in order: everything typed while a write is in
  // flight goes in the next one.
  function _type(s, b64) {
    if (!s.running || s.gone) return;
    s.pending += (s.pending ? '\n' : '') + b64;
    if (s.timer) return;
    s.timer = setTimeout(() => {
      s.timer = 0;
      const parts = s.pending.split('\n');
      s.pending = '';
      const bytes = parts.map(b64ToBytes);
      const total = bytes.reduce((n, b) => n + b.length, 0);
      const all = new Uint8Array(total);
      let at = 0;
      for (const b of bytes) { all.set(b, at); at += b.length; }
      s.flushing = s.flushing.then(() => api('/api/code/term/write', {
        method: 'POST', body: { id: s.id, data_b64: bytesToB64(all) },
      })).then(() => { s.writeFailed = false; }).catch((e) => {
        if (e && e.status === 404) { _ended(s, null, true); return; }
        // `B2442`: keys that didn't reach the process are said once, not lost quietly.
        if (s.writeFailed || !s.term) return;
        s.writeFailed = true;
        const why = (e && e.message) || 'the workstation didn’t answer';
        s.term.write(`\r\n\x1b[2m[What you typed didn't reach the process: ${why}. Type it again.]\x1b[0m\r\n`);
      });
    }, 4);
  }

  function _ended(s, code, gone = false) {
    if (!s.running && !gone) return;
    s.running = false;
    s.gone = s.gone || gone;
    s.exitCode = code;
    if (s.term) {
      const why = gone ? 'This process is no longer in your workstation.'
        : `The process ended${code === null || code === undefined ? '' : ` with code ${code}`}.`;
      s.term.write(`\r\n\x1b[2m[${why}${s.readOnly ? '' : ' Close the tab, or open a new terminal.'}]\x1b[0m\r\n`);
      // Said aloud too: the line above is drawn on a canvas.
      opts.status(`${s.title || 'Terminal'}: ${why}`);
    }
    _renderTabs();
  }

  async function _loop(s, stream, gen) {
    let quiet = 0;
    while (gen === _gen && sessions.get(s.id) === s && !s.gone) {
      let got;
      try {
        got = await api('/api/code/term/read', {
          method: 'POST',
          body: { id: s.id, since: s.since[stream], wait_ms: READ_WAIT_MS, ...(s.kind === 'pty' ? {} : { stream }) },
        });
      } catch (e) {
        if (gen !== _gen) return;
        if (e && e.status === 404) { _ended(s, null, true); return; }
        quiet = Math.min(quiet + 1, 5);
        await new Promise((r) => setTimeout(r, 1000 * quiet));
        continue;
      }
      if (gen !== _gen || !s.term) return;
      quiet = 0;
      if (got.dropped && s.since[stream] > 0) {
        s.term.write('\r\n\x1b[2m[Earlier output was more than the workstation keeps.]\x1b[0m\r\n');
      }
      const bytes = b64ToBytes(got.data_b64);
      if (bytes.length) {
        if (stream === 'err') s.term.write('\x1b[31m');
        s.term.write(bytes);
        if (stream === 'err') s.term.write('\x1b[0m');
      }
      s.since[stream] = got.next;
      if (got.running === false && !bytes.length) {
        if (stream === 'out') _ended(s, got.exit_code);
        return;
      }
    }
  }

  async function _attach(s) {
    await _mount(s);
    const gen = _gen;
    _loop(s, 'out', gen);
    if (s.kind === 'pipe') _loop(s, 'err', gen);
  }

  /** Bring a tab forward (and the panel with it). */
  function activate(id) {
    const s = sessions.get(id);
    if (!s) return;
    s.hiddenTab = false;
    if (hidden.delete(id)) _saveHidden(hidden);
    _active = id;
    for (const o of sessions.values()) o.host.hidden = o.id !== id;
    _renderTabs();
    show();
    requestAnimationFrame(() => { _fit(s); if (s.term) s.term.focus(); });
  }

  async function _close(id, kill) {
    const s = sessions.get(id);
    if (!s) return;
    if (s.readOnly && s.running) {
      // Hiding is all a read-only tab can do: the process is not the panel's.
      s.hiddenTab = true;
      hidden.add(id);
      _saveHidden(hidden);
    } else {
      sessions.delete(id);
      if (kill && !s.gone) {
        try { await api('/api/code/term/close', { method: 'POST', body: { id } }); } catch (e) {
          if (!(e && e.status === 404)) opts.say(e.message || 'The terminal could not be closed.');
        }
      }
      clearTimeout(s.timer);
      clearTimeout(s.resizeTimer);
      if (s.term) s.term.dispose();
      s.host.remove();
    }
    if (_active === id) {
      const next = [...sessions.values()].filter(_shown).pop();
      _active = '';
      if (next) activate(next.id);
    }
    _renderTabs();
  }

  /** Open a new terminal in the project (or a folder of it). */
  async function newTerminal({ path = '', title } = {}) {
    const project = opts.project();
    if (!project) { opts.say('Open a project first: a terminal starts in its folder.'); return null; }
    show();
    await _ensureLib();
    const n = [...sessions.values()].filter((s) => s.kind === 'pty').length + 1;
    let proc;
    try {
      const size = _measure();
      proc = await api('/api/code/term/open', {
        method: 'POST',
        body: { project, path, title: title || (n > 1 ? `Terminal ${n}` : 'Terminal'), ...size },
      });
    } catch (e) {
      opts.status(e.message || 'The terminal could not start.', 'error');
      return null;
    }
    const s = _session(proc);
    await _attach(s);
    activate(s.id);
    return s.id;
  }

  /** `code-ide` P4: the Code chat's `!command` — typed into the terminal in
   *  front (one is opened when there is none, or the one in front has ended),
   *  then Enter, as if the person had typed it there. */
  async function run(command) {
    let s = sessions.get(_active);
    if (!s || !s.running || s.gone || s.readOnly || s.kind !== 'pty' || !_here(s)) {
      const id = await newTerminal();
      s = id ? sessions.get(id) : null;
    } else {
      activate(s.id);
    }
    if (!s) return false;
    _type(s, textToB64(`${String(command).replace(/\r?\n/g, ' ')}\r`));
    return true;
  }

  // A size before the terminal exists: the panel's box over one cell.
  function _measure() {
    const box = body.getBoundingClientRect();
    const px = Math.max(10, Number(opts.fontSize && opts.fontSize()) || 13);
    const cols = Math.max(20, Math.min(1000, Math.floor((box.width - 16) / (px * 0.6))));
    const rows = Math.max(5, Math.min(1000, Math.floor((box.height - 8) / (px * 1.2))));
    return { cols, rows };
  }

  /** List the workstation's processes and attach to each one not yet shown. */
  // `B2442`: asked again as the agent works, so its background jobs show up
  // as they start; one read at a time, so no job is attached twice.
  let _attaching = null;
  function attachAll() {
    if (!_attaching) _attaching = _attachAll().finally(() => { _attaching = null; });
    return _attaching;
  }

  async function _attachAll() {
    let got;
    const known = new Set(sessions.keys());   // a terminal opened while this reads isn't in its answer yet
    try { got = await api('/api/code/term/list'); } catch (_) { return; }
    const procs = (got && got.procs) || [];
    const live = new Set(procs.map((p) => p.id));
    for (const s of [...sessions.values()]) {
      if (known.has(s.id) && !live.has(s.id) && !s.gone) _ended(s, s.exitCode, true);
    }
    let added = false;
    for (const p of procs) {
      if (sessions.has(p.id)) continue;
      const s = _session(p);
      added = true;
      await _attach(s);
    }
    if (await _revive(got && got.revive)) added = true;
    if (added) {
      if (!_active) {
        const first = [...sessions.values()].find(_shown);
        if (first) {
          _active = first.id;
          first.host.hidden = false;
        }
      }
      _renderTabs();
    }
  }

  // `B2575`: the terminals a workstation restart ended come back as new shells
  // in the same folder, under the same title, with what they printed before
  // shown first. Only this project's: another project's wait for it.
  async function _revive(rows) {
    const project = opts.project && opts.project();
    if (!project || !Array.isArray(rows)) return false;
    let added = false;
    for (const r of rows) {
      if (!r || !inProject(String(r.cwd || '').replace(/\/+$/, ''), _roots)) continue;
      let proc;
      try {
        proc = await api('/api/code/term/open', {
          method: 'POST',
          body: { project, revive: r.key, title: String(r.title || 'Terminal'), ..._measure() },
        });
      } catch (_) { continue; }   // let go meanwhile, or the folder is gone: nothing to bring back
      const s = _session(proc);
      await _mount(s);
      const tail = b64ToBytes(r.tail_b64);
      if (tail.length) s.term.write(tail);
      const when = r.at ? new Date(r.at * 1000).toLocaleString() : '';
      s.term.write(`\r\n\x1b[0m\x1b[2m[The workstation restarted${when ? ` after ${when}` : ''}. `
        + 'This is a new shell in the same folder; the output above is from before.]\x1b[0m\r\n');
      await _attach(s);
      added = true;
    }
    return added;
  }

  function show() {
    if (!node.hidden) return;
    node.hidden = false;
    _readTheme();
    for (const s of sessions.values()) if (s.term) s.term.options.theme = _theme;
    requestAnimationFrame(() => _fit(sessions.get(_active)));
    _changed();
  }

  function hide() {
    if (node.hidden) return;
    // Focus inside a panel that goes away would be lost: it goes back to the editor.
    const had = node.contains(document.activeElement);
    node.hidden = true;
    _changed();
    if (had && opts.leave) opts.leave();
  }

  /** `B2522`: the screen-reader setting, applied to terminals already open. */
  function setScreenReader(on) {
    for (const s of sessions.values()) if (s.term) s.term.options.screenReaderMode = !!on;
  }

  /** `B2524`: the window opened, switched or closed a project. Only that
   *  project's terminals show; with the panel open and none there yet, one
   *  opens in it, so the terminal in front is always in the open project. */
  function setProject(project, real) {
    _roots = projectRoots(project, real);
    const act = sessions.get(_active);
    if (!act || !_shown(act)) {
      const next = [...sessions.values()].filter(_shown).pop();
      _active = next ? next.id : '';
    }
    for (const o of sessions.values()) o.host.hidden = o.id !== _active;
    _renderTabs();
    if (_roots.length && !_active && !node.hidden) newTerminal();
    else requestAnimationFrame(() => _fit(sessions.get(_active)));
  }

  /** Show or hide; with no terminal yet, showing opens one. */
  function toggle() {
    if (!node.hidden) { hide(); return; }
    const act = sessions.get(_active);
    const any = act && _shown(act) ? act : [...sessions.values()].find(_shown);
    if (any) activate(any.id);
    else newTerminal();
  }

  function _toggleMax() {
    _max = !_max;
    node.classList.toggle('cde-term-max', _max);
    requestAnimationFrame(() => _fit(sessions.get(_active)));
  }

  function _toggleFind() {
    find.hidden = !find.hidden;
    if (!find.hidden) find.focus();
  }
  find.addEventListener('keydown', (e) => {
    const s = sessions.get(_active);
    if (e.key === 'Escape') { find.hidden = true; if (s && s.term) s.term.focus(); return; }
    if (e.key !== 'Enter' || !s || !s.searchAddon || !find.value) return;
    e.preventDefault();
    const found = e.shiftKey ? s.searchAddon.findPrevious(find.value) : s.searchAddon.findNext(find.value);
    if (!found) opts.status(`“${find.value}” is not in this terminal.`);
  });

  // Dragging the top edge sets the height, kept for the next time.
  grip.addEventListener('pointerdown', (e) => {
    e.preventDefault();
    const start = e.clientY;
    const from = node.getBoundingClientRect().height;
    grip.setPointerCapture(e.pointerId);
    const move = (ev) => {
      const parent = node.parentElement ? node.parentElement.getBoundingClientRect().height : 800;
      height = Math.round(Math.max(MIN_H, Math.min(parent - 80, from + (start - ev.clientY))));
      node.style.setProperty('--cde-term-h', `${height}px`);
    };
    const up = () => {
      grip.removeEventListener('pointermove', move);
      grip.removeEventListener('pointerup', up);
      try { localStorage.setItem(HEIGHT_LS, String(height)); } catch (_) { /* private mode */ }
      _fit(sessions.get(_active));
    };
    grip.addEventListener('pointermove', move);
    grip.addEventListener('pointerup', up);
  });
  grip.addEventListener('keydown', (e) => {
    if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return;
    e.preventDefault();
    height = Math.max(MIN_H, height + (e.key === 'ArrowUp' ? 24 : -24));
    node.style.setProperty('--cde-term-h', `${height}px`);
    try { localStorage.setItem(HEIGHT_LS, String(height)); } catch (_) { /* private mode */ }
    _fit(sessions.get(_active));
  });

  if (typeof ResizeObserver === 'function') {
    _ro = new ResizeObserver(() => _fit(sessions.get(_active)));
    _ro.observe(body);
  }

  /** Stop reading and drop the drawn terminals; the processes keep running. */
  function destroy() {
    _gen += 1;
    if (_ro) _ro.disconnect();
    for (const s of sessions.values()) {
      clearTimeout(s.timer);
      clearTimeout(s.resizeTimer);
      if (s.term) s.term.dispose();
    }
    sessions.clear();
    node.remove();
  }

  /** The editor's font size changed, or the theme did. */
  function restyle() {
    _readTheme();
    const px = Math.max(10, Math.min(24, Number(opts.fontSize && opts.fontSize()) || 13));
    for (const s of sessions.values()) {
      if (!s.term) continue;
      s.term.options.theme = _theme;
      s.term.options.fontSize = px;
    }
    _fit(sessions.get(_active));
  }

  return {
    node,
    newTerminal,
    run,
    attachAll,
    activate,
    toggle,
    show,
    hide,
    restyle,
    setScreenReader,
    setProject,
    destroy,
    isShown: () => !node.hidden,
    count: () => [...sessions.values()].filter(_shown).length,
    focus: () => { const s = sessions.get(_active); if (s && s.term) s.term.focus(); },
    list: () => [...sessions.values()].map((s) => ({ id: s.id, title: s.title, kind: s.kind, running: s.running, readOnly: s.readOnly })),
  };
}

export default { createTerminalPanel, loadXterm, themeFrom, luminance, b64ToBytes, bytesToB64, textToB64, binaryToB64 };
