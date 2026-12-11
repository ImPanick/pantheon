// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Tab completions: ghost text at the cursor (`code-ide` P16, `B2336`).
//
// When the person stops typing for a moment (the editor's "complete_delay",
// 400 ms by default), the text before and after the cursor in their own file
// goes to their own fill-in-the-middle model (`/api/code/complete`), and what
// it suggests shows after the cursor in grey. Tab puts it in, as their own
// typing; typing the same characters walks through it; typing anything else,
// moving the cursor or Escape drops it. Nothing is asked for until a model is
// picked (theirs, or the admin's default), and nothing but the person's own
// editor is ever sent.
//
// The state lives in one CodeMirror field (`kit(cm).ghost`); the asking is a
// small scheduler (`createScheduler`) that knows nothing about the DOM, so
// both can be tested without a browser.
//
// Next-edit jumps (`code-ide` P31, `B2521`): after the person changes a word,
// the next place that still needs the same change is marked (the old text
// struck through, the new beside it). Tab moves the cursor there; Tab again
// makes the change and marks the next one, so a rename is Tab, Tab, Tab. The
// guess is made here, from the person's own last edit, with no model; when a
// completion model is picked and nothing here fits, the model is asked for
// the one next place (`/api/code/next_edit`) and its answer is used only if
// the text it names is really on the line it names (`jumpFromAnswer`).

/** How much of the file each side of the cursor is sent, at most. */
export const PREFIX_MAX = 8000;
export const SUFFIX_MAX = 2000;

const _kits = new WeakMap();

/** The ghost's field and effect, one per CodeMirror bundle. */
export function kit(cm) {
  let k = _kits.get(cm);
  if (k) return k;
  const { StateField, StateEffect } = cm.state;
  const setGhost = StateEffect.define();
  const ghost = StateField.define({
    create: () => null,
    update(value, tr) {
      for (const e of tr.effects) if (e.is(setGhost)) return e.value;
      if (!value) return null;
      if (tr.docChanged) {
        // Typing the ghost's own next characters walks through it.
        let walked = null;
        let changes = 0;
        tr.changes.iterChanges((fromA, toA, _fromB, _toB, ins) => {
          changes += 1;
          const text = ins.toString();
          if (fromA === value.pos && toA === fromA && text && value.text.startsWith(text)) {
            walked = { pos: value.pos + text.length, text: value.text.slice(text.length) };
          }
        });
        if (changes === 1 && walked && walked.text) return walked;
        return null;
      }
      if (tr.selection && tr.state.selection.main.head !== value.pos) return null;
      return value;
    },
  });
  class Ghost extends cm.view.WidgetType {
    constructor(text) { super(); this.text = text; }
    eq(other) { return other.text === this.text; }
    toDOM() {
      const span = document.createElement('span');
      span.className = 'cde-ghost';
      span.setAttribute('aria-hidden', 'true');
      span.textContent = this.text;
      return span;
    }
    ignoreEvent() { return true; }
  }
  const deco = cm.view.EditorView.decorations.compute([ghost], (state) => {
    const g = state.field(ghost);
    if (!g || !g.text) return cm.view.Decoration.none;
    return cm.view.Decoration.set([cm.view.Decoration.widget({ widget: new Ghost(g.text), side: 1 }).range(g.pos)]);
  });
  // ── next-edit jumps ──
  const setJump = StateEffect.define();
  const jump = StateField.define({
    create: () => null,
    update(value, tr) {
      for (const e of tr.effects) if (e.is(setJump)) return e.value;
      if (!value || !tr.docChanged) return value;
      // The person's own typing drops it (a new pause may mark another); a
      // change inside the marked text drops it; else it moves with the text.
      if (typedByPerson(tr)) return null;
      let touched = false;
      tr.changes.iterChangedRanges((fromA, toA) => { if (fromA <= value.to && toA >= value.from) touched = true; });
      if (touched) return null;
      return { ...value, from: tr.changes.mapPos(value.from, 1), to: tr.changes.mapPos(value.to, -1) };
    },
  });
  const setEdits = StateEffect.define();
  const edits = StateField.define({
    create: () => [],
    update(value, tr) {
      for (const e of tr.effects) if (e.is(setEdits)) return e.value;
      if (!tr.docChanged) return value;
      const mine = typedByPerson(tr) || tr.isUserEvent('input.complete') || tr.isUserEvent('input.jump');
      if (!mine) return value.map((x) => ({ ...x, at: tr.changes.mapPos(x.at, -1) }));
      return noteEdit(value, tr);
    },
  });
  class Next extends cm.view.WidgetType {
    constructor(text) { super(); this.text = text; }
    eq(other) { return other.text === this.text; }
    toDOM() {
      const span = document.createElement('span');
      span.className = 'cde-jump-new';
      span.setAttribute('aria-hidden', 'true');
      span.textContent = this.text;
      return span;
    }
    ignoreEvent() { return true; }
  }
  class Hint extends cm.view.WidgetType {
    constructor(line) { super(); this.line = line; }
    eq(other) { return other.line === this.line; }
    toDOM() {
      const span = document.createElement('span');
      span.className = 'cde-jump-hint';
      span.setAttribute('aria-hidden', 'true');
      span.textContent = `Tab: next edit, line ${this.line}`;
      return span;
    }
    ignoreEvent() { return true; }
  }
  const jumpDeco = cm.view.EditorView.decorations.compute([jump, 'selection'], (state) => {
    const j = state.field(jump);
    if (!j) return cm.view.Decoration.none;
    const D = cm.view.Decoration;
    const marks = [];
    if (j.to > j.from) marks.push(D.mark({ class: 'cde-jump-old' }).range(j.from, j.to));
    if (j.insert) marks.push(D.widget({ widget: new Next(j.insert), side: 1 }).range(j.to));
    const head = state.selection.main.head;
    const here = state.doc.lineAt(head);
    const there = state.doc.lineAt(j.from);
    if (here.number !== there.number) {
      marks.push(D.widget({ widget: new Hint(there.number), side: 1 }).range(here.to));
    }
    return D.set(marks, true);
  });
  k = { ghost, setGhost, jump, setJump, edits, setEdits,
        extension: [ghost, deco, jump, edits, jumpDeco] };
  _kits.set(cm, k);
  return k;
}

// ── next-edit jumps (`B2521`) ──────────────────────────────────────────

/** How many of the person's last edits are kept, and sent. */
export const EDITS_KEPT = 6;

const WORD = /[A-Za-z0-9_$]/;

/** The word around [from, to] in `doc` (a CodeMirror Text): `{from, to, text}`. */
export function wordAround(doc, from, to = from) {
  let a = from;
  let b = to;
  while (a > 0 && WORD.test(doc.sliceString(a - 1, a))) a -= 1;
  while (b < doc.length && WORD.test(doc.sliceString(b, b + 1))) b += 1;
  return { from: a, to: b, text: doc.sliceString(a, b) };
}

const IDENT = /^[A-Za-z_$][A-Za-z0-9_$]*$/;

/**
 * One transaction of the person's added to their last edits. Typing that
 * carries on from the last edit's word joins it, so "rename `count` to
 * `total`" is one edit however many keys it took: each edit keeps the word as
 * it was before it began (`was`) and where that word starts now (`at`).
 */
export function noteEdit(list, tr) {
  let out = list.map((x) => ({ ...x, at: tr.changes.mapPos(x.at, -1) }));
  tr.changes.iterChanges((fromA, toA, fromB, toB) => {
    const before = wordAround(tr.startState.doc, fromA, toA);
    const last = out[out.length - 1];
    if (last && last.at <= fromB && wordAround(tr.state.doc, fromB, toB).from === last.at) return;
    out.push({ at: before.from === fromA && fromA !== toA ? fromB : tr.changes.mapPos(before.from, -1), was: before.text });
  });
  if (out.length > EDITS_KEPT) out = out.slice(out.length - EDITS_KEPT);
  return out;
}

/** Each kept edit as `{was, now, line}`: what the word was, what it is. */
export function editsNow(state, list) {
  return list.map((e) => {
    const w = wordAround(state.doc, Math.min(e.at, state.doc.length));
    return { was: e.was, now: w.text, line: state.doc.lineAt(w.from).number };
  }).filter((e) => e.was !== e.now);
}

function _wholeWordAt(text, i, len) {
  const before = i > 0 ? text[i - 1] : '';
  const after = text[i + len] || '';
  return !(before && WORD.test(before)) && !(after && WORD.test(after));
}

/**
 * The next place the person's last rename still has to be made, with no
 * model: the person changed the word `was` into `now` (both names), and
 * `was` is still in the file. Searched from the cursor on, then from the
 * top; `{from, to, insert, why}`, or null.
 */
export function renameJump(state, list) {
  const last = editsNow(state, list).pop();
  if (!last || !IDENT.test(last.was) || !IDENT.test(last.now)) return null;
  const text = state.doc.toString();
  const head = state.selection.main.head;
  const find = (start, end) => {
    let i = text.indexOf(last.was, start);
    while (i !== -1 && i < end) {
      if (_wholeWordAt(text, i, last.was.length)) return i;
      i = text.indexOf(last.was, i + 1);
    }
    return -1;
  };
  let at = find(head, text.length);
  if (at === -1) at = find(0, head);
  if (at === -1) return null;
  return { from: at, to: at + last.was.length, insert: last.now, why: 'rename' };
}

/** What the model is sent for a next edit: the edits, and numbered lines around the cursor. */
export const WINDOW_LINES = 40;
export function nextContext(state, list) {
  const head = state.selection.main.head;
  const n = state.doc.lineAt(head).number;
  const first = Math.max(1, n - WINDOW_LINES);
  const last = Math.min(state.doc.lines, n + WINDOW_LINES);
  const lines = [];
  for (let i = first; i <= last; i += 1) lines.push(state.doc.line(i).text);
  return { first, cursor: n, lines, edits: editsNow(state, list) };
}

/**
 * The model's answer as a jump, only if it holds: `line` is in the window
 * sent, `find` is on that line as written, and the change changes something.
 */
export function jumpFromAnswer(state, ctx, answer) {
  if (!answer || typeof answer !== 'object') return null;
  const line = typeof answer.line === 'number' ? answer.line : NaN;
  const find = typeof answer.find === 'string' ? answer.find : '';
  const replace = typeof answer.replace === 'string' ? answer.replace : null;
  if (!Number.isInteger(line) || replace === null || !find || find === replace) return null;
  if (line < ctx.first || line >= ctx.first + ctx.lines.length || line > state.doc.lines) return null;
  const l = state.doc.line(line);
  const i = l.text.indexOf(find);
  if (i === -1) return null;
  return { from: l.from + i, to: l.from + i + find.length, insert: replace, why: 'model' };
}

/** The jump, or null. */
export function jumpAt(cm, state) {
  return state.field(kit(cm).jump, false) || null;
}

/**
 * What Tab does with a jump: away from it, move the cursor to it; at it,
 * make the change. Null when there is no jump.
 */
export function jumpSpec(cm, state) {
  const j = jumpAt(cm, state);
  if (!j) return null;
  const k = kit(cm);
  const r = state.selection.main;
  if (!(r.empty && r.head === j.from)) {
    return { selection: { anchor: j.from }, scrollIntoView: true, userEvent: 'select.jump' };
  }
  const spec = {
    changes: { from: j.from, to: j.to, insert: j.insert },
    selection: { anchor: j.from + j.insert.length },
    effects: k.setJump.of(null),
    userEvent: 'input.jump',
    scrollIntoView: true,
  };
  // The next place of the same rename is marked in the same step, so Tab,
  // Tab, Tab never waits for a pause (and never falls through to indenting).
  const after = state.update(spec).state;
  const next = renameJump(after, after.field(k.edits, false) || []);
  if (next) spec.effects = k.setJump.of(next);
  return spec;
}

/** The ghost at the cursor, or null. */
export function ghostAt(cm, state) {
  const g = state.field(kit(cm).ghost, false);
  return g && g.text && state.selection.main.empty && state.selection.main.head === g.pos ? g : null;
}

/** The transaction Tab makes: the ghost put in as the person's own typing. */
export function acceptSpec(cm, state) {
  const g = ghostAt(cm, state);
  if (!g) return null;
  return {
    changes: { from: g.pos, insert: g.text },
    selection: { anchor: g.pos + g.text.length },
    effects: kit(cm).setGhost.of(null),
    userEvent: 'input.complete',
    scrollIntoView: true,
  };
}

/** What is sent: the text before and after `pos`, nearest it. */
export function contextAt(state, pos) {
  return {
    prefix: state.sliceDoc(Math.max(0, pos - PREFIX_MAX), pos),
    suffix: state.sliceDoc(pos, Math.min(state.doc.length, pos + SUFFIX_MAX)),
  };
}

/** Did the person type this transaction (not a remote change, not an agent's)? */
export function typedByPerson(tr) {
  if (!tr.docChanged) return false;
  return !!(tr.isUserEvent('input') || tr.isUserEvent('delete')) && !tr.isUserEvent('input.complete');
}

/**
 * The asking, without the DOM. `deps`:
 *   `enabled()`  — is a model picked and completions on?
 *   `delay()`    — ms of quiet before asking;
 *   `ask(ctx, signal)` — resolves to the ghost text (or '');
 *   `show(pos, text)`  — put the ghost in the editor;
 *   `setTimeout`, `clearTimeout` (for tests).
 * `typed(state)` after each of the person's edits; `cancel()` on anything
 * else (a move, a blur, Escape).
 */
export function createScheduler(deps) {
  const st = deps.setTimeout || ((f, ms) => setTimeout(f, ms));
  const ct = deps.clearTimeout || ((t) => clearTimeout(t));
  let timer = null;
  let ctrl = null;
  let gen = 0;
  let asked = 0;

  function cancel() {
    gen += 1;
    if (timer !== null) { ct(timer); timer = null; }
    if (ctrl) { try { ctrl.abort(); } catch (_e) { /* already done */ } ctrl = null; }
  }

  function typed(state) {
    cancel();
    if (!deps.enabled()) return false;
    const r = state.selection.main;
    if (!r.empty) return false;
    const mine = gen;
    const pos = r.head;
    const ctx = contextAt(state, pos);
    if (!ctx.prefix.trim()) return false;
    timer = st(async () => {
      timer = null;
      if (mine !== gen) return;
      ctrl = typeof AbortController === 'function' ? new AbortController() : null;
      asked += 1;
      let text = '';
      try {
        text = await deps.ask(ctx, ctrl ? ctrl.signal : undefined);
      } catch (_e) {
        return;   // a failed completion shows nothing; the window says why once
      } finally {
        if (mine === gen) ctrl = null;
      }
      if (mine !== gen || !text) return;
      deps.show(pos, text);
    }, Math.max(0, Number(deps.delay()) || 0));
    return true;
  }

  return { typed, cancel, asked: () => asked, pending: () => timer !== null };
}

/**
 * The editor extension: the ghost, Tab and Escape, and the scheduler fed by
 * the person's typing. `deps` as `createScheduler`'s, without `show`, and
 * `announce(text)` (optional) to tell a screen reader what the ghost says.
 */
export function completeExtension(cm, deps) {
  const k = kit(cm);
  const plugin = cm.view.ViewPlugin.fromClass(class {
    constructor(view) {
      this.view = view;
      // `B2521`: the next edit, guessed after the same pause, here first and
      // from the model only when nothing here fits.
      this.next = createScheduler({
        enabled: () => (deps.nextEnabled ? deps.nextEnabled() : deps.enabled()),
        delay: deps.delay,
        setTimeout: deps.setTimeout, clearTimeout: deps.clearTimeout,
        ask: async (_ctx, signal) => {
          const st = this.view.state;
          const list = st.field(k.edits);
          const local = renameJump(st, list);
          if (local) return local;
          if (!deps.askNext || !editsNow(st, list).length) return null;
          const ctx = nextContext(st, list);
          const answer = await deps.askNext(ctx, signal);
          return jumpFromAnswer(this.view.state, ctx, answer);
        },
        show: (pos, j) => {
          const v = this.view;
          if (v.state.selection.main.head !== pos || !v.state.selection.main.empty) return;
          v.dispatch({ effects: k.setJump.of(j) });
          // A screen reader hears where the next edit is and what it makes.
          if (deps.announceJump) deps.announceJump(v.state.doc.lineAt(j.from).number, j.insert);
        },
      });
      this.sched = createScheduler({
        ...deps,
        show: (pos, text) => {
          const v = this.view;
          if (v.state.selection.main.head !== pos || !v.state.selection.main.empty) return;
          v.dispatch({ effects: k.setGhost.of({ pos, text }) });
          // `B2337`: the ghost is drawn, not read; a screen reader hears it here.
          if (deps.announce) deps.announce(text);
        },
      });
    }
    update(u) {
      if (u.transactions.some(typedByPerson)) this.sched.typed(u.state);
      else if (u.docChanged || u.selectionSet || (u.focusChanged && !u.view.hasFocus)) this.sched.cancel();
      const made = u.transactions.some((tr) => typedByPerson(tr) || tr.isUserEvent('input.complete') || tr.isUserEvent('input.jump'));
      const chained = u.transactions.some((tr) => tr.isUserEvent('input.jump')) && u.state.field(k.jump);
      if (chained) {
        // A jump made marked the next one itself; a screen reader hears where.
        this.next.cancel();
        const j = u.state.field(k.jump);
        if (deps.announceJump) deps.announceJump(u.state.doc.lineAt(j.from).number, j.insert);
      } else if (made) {
        // After the person's typing, a suggestion put in or a jump made, the
        // next place is looked for at the next pause.
        this.next.typed(u.state);
      } else if (u.transactions.some((tr) => tr.isUserEvent('select.jump'))) {
        // Moving to the jump keeps it, and asks nothing new.
      } else if (u.selectionSet || (u.focusChanged && !u.view.hasFocus)) {
        this.next.cancel();
      }
    }
    destroy() { this.sched.cancel(); this.next.cancel(); }
  });
  const keys = cm.state.Prec.highest(cm.view.keymap.of([
    { key: 'Tab', run: (view) => {
      const spec = acceptSpec(cm, view.state) || jumpSpec(cm, view.state);
      if (!spec) return false;
      view.dispatch(spec);
      return true;
    } },
    { key: 'Escape', run: (view) => {
      if (ghostAt(cm, view.state)) { view.dispatch({ effects: k.setGhost.of(null) }); return true; }
      if (jumpAt(cm, view.state)) { view.dispatch({ effects: k.setJump.of(null) }); return true; }
      return false;
    } },
  ]));
  return [k.extension, plugin, keys];
}

export default {
  kit, ghostAt, acceptSpec, contextAt, typedByPerson, createScheduler, completeExtension, PREFIX_MAX, SUFFIX_MAX,
  wordAround, noteEdit, editsNow, renameJump, nextContext, jumpFromAnswer, jumpAt, jumpSpec, EDITS_KEPT, WINDOW_LINES,
};
