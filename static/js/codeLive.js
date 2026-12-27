// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Live editing together (`code-ide` P13, `B2333`). One open text file is one
// live document on the server (`src/code_live.py`, `/api/code/live/*`), shared
// by every editor of it (another tab, another browser, another person on the
// same workstation) and by the agents working in the project. This module is
// one editor's side of it, on CodeMirror's own `@codemirror/collab`:
//
//   * a change typed here is sent with the version it was made on; when the
//     server has moved on, this editor pulls what it missed, rebases its own
//     changes over it (`receiveUpdates`) and sends again;
//   * a long-held pull brings every change made elsewhere, which the window
//     applies as a remote change: never in this editor's undo history, so
//     Ctrl+Z undoes only what this person typed;
//   * the other editors' cursors and selections, and an agent's while it
//     writes, are drawn with their names (`peersField`).
//
// Nothing here writes the file: the server writes it from the document. The
// window keeps the file's other behaviour (tabs, split groups, the language
// server) unchanged.

/** How long a pull waits on the server, in ms. */
export const PULL_WAIT_MS = 20000;
/** `B2539`: how often a file open in a tab but not on screen asks for
 *  changes, in ms. Only a file on screen holds a waiting pull: a browser opens
 *  six connections to one server, and a waiting pull for every open tab took
 *  them all, so opening one more file waited up to 20 s for a pull to end. */
export const HIDDEN_PULL_MS = 4000;
/** How long a burst of typing is gathered before it is sent, in ms. */
export const PUSH_DELAY_MS = 30;

/** A random id for one editor of one file. */
export function newClientId() {
  const a = new Uint32Array(2);
  (globalThis.crypto || { getRandomValues: (x) => { for (let i = 0; i < x.length; i += 1) x[i] = Math.floor(Math.random() * 2 ** 32); return x; } }).getRandomValues(a);
  return `e${a[0].toString(36)}${a[1].toString(36)}`;
}

/** The change from `a` to `b` as one replaced span (their common start and
 *  end kept), as a CodeMirror ChangeSet on `a`. */
function _diff(S, a, b) {
  if (a === b) return S.ChangeSet.empty(a.length);
  const n = Math.min(a.length, b.length);
  let s = 0;
  while (s < n && a.charCodeAt(s) === b.charCodeAt(s)) s += 1;
  let e = 0;
  while (e < n - s && a.charCodeAt(a.length - 1 - e) === b.charCodeAt(b.length - 1 - e)) e += 1;
  return S.ChangeSet.of([{ from: s, to: a.length - e, insert: b.slice(s, b.length - e) }], a.length);
}

/**
 * One editor's connection to a file's live document. `deps`: `cm` (the
 * CodeMirror bundle), `api(path, init)` (the window's fetch, which throws an
 * Error with `status`), `project`, `path` (relative to the project),
 * `onRemote(changes, names)` (apply a change made elsewhere to every editor of
 * the file), `onPeers(peers)`, `onReset(text)` (the editor fell too far behind:
 * replace its text), `onLost(error)` (live editing stopped; the window goes on
 * as before), `wait(ms)` (for tests), `autosave()` (`B2443`: true when the
 * server may write the file on its own after typing; false leaves writing to
 * Save and Ctrl+S), `onSaved(unsaved)` (the file on disk caught up with the
 * text, or fell behind it).
 */
export function createLive(deps) {
  const { cm, api, project, path } = deps;
  const S = cm.state;
  const C = cm.collab;
  const clientID = deps.clientId || newClientId();
  let shadow = null;          // the document as this editor has it, with what isn't confirmed yet
  let early = null;           // what was typed while the join was on its way (a ChangeSet)
  let sel = null;             // { anchor, head } to show the others
  let pushing = false;
  let pushTimer = 0;
  let stopped = false;
  let pulling = false;
  let peersSig = '';
  let activity = null;
  let color = 0;
  let cursorTimer = 0;
  let connected = true;

  function tell(got) {
    if (got.activity) activity = got.activity;
    connected = true;
    if (deps.onActivity) deps.onActivity(activity);
  }
  let fails = 0;
  let unsavedNow = false;     // `B2443`: the server's text differs from the file on disk
  let shown = deps.shown !== false;   // `B2539`: on screen, so it waits on the server
  let waiting = null;         // the AbortController of a waiting pull
  let wake = null;            // ends the pause between a hidden file's pulls
  const wait = deps.wait || ((ms) => new Promise((r) => setTimeout(r, ms)));
  const body = (extra) => ({ project, path, client: clientID, ...extra });
  const autosave = () => (deps.autosave ? !!deps.autosave() : true);

  /** `B2443`: what the server says about the file on disk. */
  function _heard(got) {
    if (!got || typeof got.unsaved !== 'boolean' || got.unsaved === unsavedNow) return;
    unsavedNow = got.unsaved;
    if (deps.onSaved) deps.onSaved(unsavedNow);
  }

  function _shadow(text, version) {
    shadow = S.EditorState.create({ doc: text, extensions: [C.collab({ startVersion: version, clientID })] });
  }

  /**
   * Join the file's document: `{ text, version, peers, color, typed }`.
   * `base` is the editor's text when it asked to join. What was typed while
   * the join was on its way is kept: it goes to the server over the server's
   * text, and `typed` is the change that brings the editor to the same text
   * (the server's difference from `base`, over the typing), so the window
   * applies it in place of the server's text. `typed` is null when nothing
   * was typed, or `base` is not what the typing was made on.
   */
  async function start(base) {
    const got = await api('/api/code/live/join', { method: 'POST', body: body({ autosave: autosave() }) });
    const text = String(got.text);
    _shadow(text, got.version);
    got.typed = null;
    if (early && typeof base === 'string' && early.length === base.length) {
      const server = _diff(S, base, text);
      shadow = shadow.update({ changes: early.map(server) }).state;
      got.typed = server.map(early, true);
      unsavedNow = true;
      _schedulePush();
    }
    early = null;
    _heard(got);
    if (deps.onPeers) deps.onPeers(got.peers || []);
    color = got.color || 0;
    tell(got);
    _pullLoop();
    return got;
  }

  /** A change typed in this editor (a ChangeSet on the document as it was). */
  function local(changes) {
    if (stopped || changes.empty) return;
    // `B2619`: typed before the join came back. Kept, and sent once it has.
    if (!shadow) { early = early ? early.compose(changes) : changes; return; }
    shadow = shadow.update({ changes }).state;
    if (!unsavedNow) { unsavedNow = true; if (deps.onSaved) deps.onSaved(true); }
    _schedulePush();
  }

  function select(anchor, head) {
    if (sel && sel.anchor === anchor && sel.head === head) return;
    sel = { anchor, head };
    // A cursor move is an edit-free update. A waiting pull may otherwise
    // hide it for 20 seconds. Coalesce navigation and don't abort for typing.
    if (shown && !cursorTimer) cursorTimer = setTimeout(() => {
      cursorTimer = 0;
      if (waiting && !pending() && !stopped) waiting.abort();
    }, 110);
  }

  function _schedulePush() {
    clearTimeout(pushTimer);
    pushTimer = setTimeout(() => { _push(); }, PUSH_DELAY_MS);
  }

  async function _push() {
    if (pushing || stopped || !shadow) return;
    const sendable = C.sendableUpdates(shadow);
    if (!sendable.length) return;
    pushing = true;
    try {
      const version = C.getSyncedVersion(shadow);
      const got = await api('/api/code/live/push', { method: 'POST', body: body({
        version,
        updates: sendable.map((u) => ({ clientID: u.clientID, changes: u.changes.toJSON() })),
        sel,
        autosave: autosave(),
      }) });
      fails = 0;
      _heard(got);
      if (!got.ok) await _pullOnce(0);   // behind: take what's new, rebase, send again
    } catch (e) {
      if (_fatal(e)) return;
      fails += 1;
      await wait(Math.min(5000, 200 * 2 ** fails));
    } finally {
      pushing = false;
    }
    if (!stopped && C.sendableUpdates(shadow).length) _schedulePush();
  }

  function _fatal(e) {
    // The server no longer has this editor in the file (it restarted, or the
    // file stopped being text it can share): live editing stops here.
    if (e && (e.status === 409 || e.status === 403 || e.status === 415 || e.status === 413)) {
      stop();
      if (deps.onLost) deps.onLost(e);
      return true;
    }
    return false;
  }

  function _apply(got) {
    if (got.reset) {
      sel = null;
      _shadow(String(got.text), got.version);
      if (deps.onReset) deps.onReset(String(got.text));
    } else if (got.updates && got.updates.length) {
      const updates = got.updates.map((u) => ({ changes: S.ChangeSet.fromJSON(u.changes), clientID: u.clientID }));
      const tr = C.receiveUpdates(shadow, updates);
      shadow = tr.state;
      if (sel && !tr.changes.empty) {
        const map = pos => tr.changes.mapPos(Math.max(0, Math.min(pos, tr.changes.length)), -1);
        sel = { anchor: map(sel.anchor), head: map(sel.head) };
      }
      if (!tr.changes.empty && deps.onRemote) {
        const names = [...new Set(got.updates.filter((u) => u.clientID !== clientID).map((u) => u.who))];
        deps.onRemote(tr.changes, names);
      }
    }
    _heard(got);
    tell(got);
    if (got.peers && got.peers_sig !== peersSig) {
      peersSig = got.peers_sig || '';
      if (deps.onPeers) deps.onPeers(got.peers);
    }
  }

  async function _pullOnce(waitMs, signal) {
    const version = C.getSyncedVersion(shadow);
    const init = { method: 'POST', body: body({ version, wait_ms: waitMs, sel, peers_sig: peersSig }) };
    if (signal) init.signal = signal;
    const got = await api('/api/code/live/pull', init);
    // Another pull got here first: what this one brought is already applied.
    if (!stopped && C.getSyncedVersion(shadow) === version) _apply(got);
    return got;
  }

  async function _pullLoop() {
    if (pulling) return;
    pulling = true;
    while (!stopped) {
      try {
        if (shown) {
          waiting = new AbortController();
          await _pullOnce(PULL_WAIT_MS, waiting.signal);
        } else {
          await _pullOnce(0);
        }
        fails = 0;
        if (C.sendableUpdates(shadow).length) _schedulePush();
        if (!shown && !stopped) await _pause(HIDDEN_PULL_MS);
      } catch (e) {
        if (e && e.name === 'AbortError') continue;   // put off screen: it asks again, briefly
        if (_fatal(e)) break;
        if (connected) {
          connected = false;
          if (deps.onActivity) deps.onActivity(activity);
        }
        fails += 1;
        await wait(Math.min(15000, 500 * 2 ** Math.min(fails, 5)));
      } finally {
        waiting = null;
      }
    }
    pulling = false;
  }

  function _pause(ms) {
    if (deps.wait) return deps.wait(ms);
    return new Promise((done) => {
      const t = setTimeout(() => { wake = null; done(); }, ms);
      wake = () => { clearTimeout(t); wake = null; done(); };
    });
  }

  /** `B2539`: the file is on screen (a waiting pull, changes at once) or
   *  only in a tab (a short pull every `HIDDEN_PULL_MS`). */
  function setShown(on) {
    const next = !!on;
    if (next === shown) return;
    shown = next;
    if (!shown && waiting) waiting.abort();
    if (shown && wake) wake();
  }

  /** Changes typed here that the server hasn't confirmed yet. */
  function pending() {
    return !!shadow && C.sendableUpdates(shadow).length > 0;
  }

  /** Send what's typed, then have the server write the file now. */
  async function save() {
    for (let i = 0; i < 50 && pending() && !stopped; i += 1) {
      await _push();
      if (pending()) await _pullOnce(0);
    }
    const got = await api('/api/code/live/save', { method: 'POST', body: body({}) });
    _heard(got);
    return got;
  }

  /** `B2443`: what's typed here isn't in the file on disk yet. */
  function unsaved() {
    return pending() || unsavedNow;
  }

  async function review(action, { proposal, version, message } = {}) {
    if (!shadow || stopped || !connected) throw new Error('Reconnect to the live file first.');
    if (action !== 'message' && action !== 'inspect' && pending()) {
      throw new Error('Wait for your edits to sync before reviewing.');
    }
    const got = await api('/api/code/live/review', {
      method: 'POST', body: body({ action, proposal, version, message }),
    });
    if (action !== 'inspect' && !stopped) await _pullOnce(0);
    return got;
  }

  function stop() {
    stopped = true;
    clearTimeout(cursorTimer);
    clearTimeout(pushTimer);
    if (waiting) waiting.abort();
    if (wake) wake();
  }

  /** Close the file here: what's typed goes first, then the server is told.
   *  `B2443`: `{ save: false }` (Don't save, or autosave off) leaves the file
   *  on disk as it is. */
  async function leave(opts = {}) {
    if (stopped) return;
    const keep = opts.save !== false;
    try { if (keep && pending()) await save(); } catch (_) { /* the server writes what it has */ }
    stop();
    try { await api('/api/code/live/leave', { method: 'POST', body: body({ save: keep }) }); } catch (_) { /* it forgets an editor that stops pulling */ }
  }

  return {
    clientID,
    review,
    color: () => color,
    connected: () => connected && !stopped,
    version: () => shadow ? C.getSyncedVersion(shadow) : null,
    start,
    local,
    select,
    pending,
    unsaved,
    save,
    leave,
    stop,
    setShown,
    isShown: () => shown,
    isLive: () => !stopped && !!shadow,
    text: () => (shadow ? shadow.doc.toString() : null),
  };
}

/* ───────────── the others' cursors ───────────── */

let _peers = null;

/**
 * The other editors' cursors and selections, with their names, as a
 * CodeMirror state field. `setPeers.of([{id, name, kind, color, sel}])`
 * replaces them; they move with every change after.
 */
export function peersField(cm) {
  if (_peers && _peers.cm === cm) return _peers;
  const { StateField, StateEffect, RangeSet } = cm.state;
  const { Decoration, EditorView, WidgetType } = cm.view;
  const setPeers = StateEffect.define();

  class Caret extends WidgetType {
    constructor(name, color, kind) { super(); this.name = name; this.color = color; this.kind = kind; }
    eq(o) { return o.name === this.name && o.color === this.color && o.kind === this.kind; }
    toDOM() {
      const span = document.createElement('span');
      span.className = `cde-peer-caret cde-peer-c${this.color} cde-peer-${this.kind}`;
      span.setAttribute('aria-hidden', 'true');
      span.title = this.name;
      return span;
    }
    ignoreEvent() { return true; }
  }

  // Labels go *after* the source, never covering the previous line.
  class Names extends WidgetType {
    constructor(people) { super(); this.people = people; }
    eq(other) { return JSON.stringify(this.people) === JSON.stringify(other.people); }
    toDOM() {
      const row = document.createElement('span');
      row.className = 'cde-peer-labels';
      row.title = this.people.map(p => p.name).join(', ');
      row.setAttribute('aria-hidden', 'true');
      for (const p of this.people.slice(0, 2)) {
        const label = document.createElement('span');
        label.className = `cde-peer-name cde-peer-c${p.color} cde-peer-${p.kind}`;
        label.textContent = p.name;
        row.appendChild(label);
      }
      if (this.people.length > 2) row.append('+' + (this.people.length - 2));
      return row;
    }
    ignoreEvent() { return true; }
  }

  class ProposedLine extends WidgetType {
    constructor(item) { super(); this.item = item; }
    eq(other) { return JSON.stringify(this.item) === JSON.stringify(other.item); }
    toDOM() {
      const row = document.createElement('div');
      row.className = 'cde-proposed-line';
      const code = document.createElement('code');
      code.textContent = this.item.preview || 'Line removed';
      const name = document.createElement('span');
      name.textContent = `${this.item.name} · ${this.item.id ? 'proposal' : 'writing'}`;
      row.append(code, name);
      return row;
    }
    ignoreEvent() { return true; }
  }

  const setProposal = StateEffect.define();
  const proposalField = StateField.define({
    create: () => Decoration.none,
    update(deco, tr) {
      for (const e of tr.effects) if (e.is(setProposal)) {
        if (!e.value) return Decoration.none;
        const doc = tr.state.doc;
        const end = doc.line(Math.max(1, Math.min(doc.lines, e.value.line))).to;
        // Keep the newline on the editable side of the block widget.
        const next = end < doc.length;
        return Decoration.set([Decoration.widget({
          widget: new ProposedLine(e.value), block: next, side: next ? -1 : 5,
        }).range(next ? end + 1 : end)]);
      }
      return tr.docChanged ? deco.map(tr.changes) : deco;
    },
    provide: f => EditorView.decorations.from(f),
  });

  function build(doc, peers) {
    const out = [], lines = new Map();
    const len = doc.length;
    for (const p of peers || []) {
      if (!p || !p.sel) continue;
      const a = Math.max(0, Math.min(len, Number(p.sel.anchor) || 0));
      const h = Math.max(0, Math.min(len, Number(p.sel.head) || 0));
      const color = Math.max(0, Math.min(7, Number(p.color) || 0));
      const kind = ['person', 'agent', 'workstation'].includes(p.kind) ? p.kind : 'person';
      if (a !== h) {
        out.push(Decoration.mark({ class: `cde-peer-sel cde-peer-c${color}`, attributes: { title: String(p.name || '') } })
          .range(Math.min(a, h), Math.max(a, h)));
      }
      out.push(Decoration.widget({ widget: new Caret(String(p.name || ''), color, kind), side: 1 }).range(h));
      const ln = doc.lineAt(h);
      if (!lines.has(ln.number)) lines.set(ln.number, []);
      lines.get(ln.number).push({ name: String(p.name || ''), kind, color, typed: p.typed, pulse: p.pulse });
    }
    for (const [number, group] of lines) {
      const ln = doc.line(number);
      const last = group.reduce((a, b) => a.typed < b.typed ? b : a);
      out.push(Decoration.line({ class: `cde-peer-line cde-peer-c${last.color} cde-peer-${last.kind}`,
        attributes: { 'data-revision': String(last.typed ?? ''), 'data-pulse': last.pulse || '' } }).range(ln.from));
      out.push(Decoration.widget({ widget: new Names(group), side: 2 }).range(ln.to));
    }
    return RangeSet.of(out, true);
  }

  const field = StateField.define({
    create: () => Decoration.none,
    update(deco, tr) {
      for (const e of tr.effects) if (e.is(setPeers)) return build(tr.state.doc, e.value);
      return tr.docChanged ? deco.map(tr.changes) : deco;
    },
    provide: (f) => EditorView.decorations.from(f),
  });
  _peers = { cm, field, setPeers, proposalField, setProposal };
  return _peers;
}

/** The names on a file's tab: everyone else in it. */
export function peerNames(peers) {
  return [...new Set((peers || []).map((p) => String(p.name || '')).filter(Boolean))];
}

export default { createLive, peersField, peerNames, newClientId, PULL_WAIT_MS, PUSH_DELAY_MS };
