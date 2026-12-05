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
  k = { ghost, setGhost, extension: [ghost, deco] };
  _kits.set(cm, k);
  return k;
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
    }
    destroy() { this.sched.cancel(); }
  });
  const keys = cm.state.Prec.highest(cm.view.keymap.of([
    { key: 'Tab', run: (view) => {
      const spec = acceptSpec(cm, view.state);
      if (!spec) return false;
      view.dispatch(spec);
      return true;
    } },
    { key: 'Escape', run: (view) => {
      if (!ghostAt(cm, view.state)) return false;
      view.dispatch({ effects: k.setGhost.of(null) });
      return true;
    } },
  ]));
  return [k.extension, plugin, keys];
}

export default { kit, ghostAt, acceptSpec, contextAt, typedByPerson, createScheduler, completeExtension, PREFIX_MAX, SUFFIX_MAX };
