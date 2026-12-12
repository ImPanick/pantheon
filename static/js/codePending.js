// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Accept or deny what an agent wrote, in the editor (`code-ide` P14, `B2334`).
//
// A file an agent changed has a base on the server (`src/code_pending.py`):
// the text as the person last accepted it. The editor shows the difference
// inline, hunk by hunk, on CodeMirror's own unified merge view: the agent's
// removed lines struck through in red above its added lines in green, with
// Accept and Deny on each.
//
//   * Accept moves the hunk into the base; the window saves the new base.
//   * Deny never deletes. It asks "What's wrong with it?", and then:
//       - Send to the agent: the reason and the lines go to the agent that
//         wrote them, through the Code chat; the hunk stays pending, and the
//         agent's revision shows in its place.
//       - I'll fix it myself: the lines are kept (accepted) and go on the
//         person's own list; the agent is told every turn to leave them.
//       - Put the old lines back: the one choice that removes the agent's
//         lines, and never the default.
//
// What the person types outside a hunk is folded into the base as they type
// (`foldSpecs`), so it never shows as the agent's change; a change that came
// from an agent or the workstation (annotated `notTyped`) is not.

/** Keys, as CodeMirror names them. */
export const KEYS = {
  accept: 'Mod-Alt-y',
  deny: 'Mod-Alt-n',
  next: 'Alt-F5',
  previous: 'Shift-Alt-F5',
};

let _kit = null;

/**
 * The pieces every editor shares, made once for the bundle: `notTyped` (an
 * annotation for a change that isn't the person's own typing), `comp` (the
 * compartment the merge view lives in), `fold` (the transaction extender that
 * folds typing into the base), `mine` (the person's own lines, marked).
 */
export function kit(cm) {
  if (_kit && _kit.cm === cm) return _kit;
  const { Annotation, Compartment, EditorState, StateField, StateEffect, RangeSet } = cm.state;
  const { Decoration, EditorView } = cm.view;
  const notTyped = Annotation.define();
  const fromServer = Annotation.define();
  const comp = new Compartment();
  const fold = EditorState.transactionExtender.of((tr) => {
    if (!tr.docChanged || tr.annotation(notTyped)) return null;
    const got = cm.merge.getChunks(tr.startState);
    if (!got) return null;
    const specs = foldSpecs(got.chunks, tr.changes);
    if (!specs.length) return null;
    const orig = cm.merge.getOriginalDoc(tr.startState);
    const changes = cm.state.ChangeSet.of(specs, orig.length);
    return { effects: cm.merge.originalDocChangeEffect(tr.startState, changes) };
  });
  const setMine = StateEffect.define();
  const mineField = StateField.define({
    create: () => Decoration.none,
    update(deco, tr) {
      for (const e of tr.effects) {
        if (e.is(setMine)) {
          const out = [];
          for (const r of e.value) {
            for (let n = r.fromLine; n <= r.toLine && n <= tr.state.doc.lines; n += 1) {
              out.push(Decoration.line({ class: 'cde-mine-line', attributes: { title: 'Yours to fix: the agent leaves these lines alone' } })
                .range(tr.state.doc.line(n).from));
            }
          }
          return RangeSet.of(out, true);
        }
      }
      return tr.docChanged ? deco.map(tr.changes) : deco;
    },
    provide: (f) => EditorView.decorations.from(f),
  });
  _kit = { cm, notTyped, fromServer, comp, fold, setMine, mineField };
  return _kit;
}

/**
 * The person's typing, `changes` (a ChangeSet on the document the chunks
 * describe), as changes to the base: each change that touches no chunk, at
 * the same place in the base. A change inside an agent's hunk stays part of
 * that hunk. Returns `[{from, to, insert}]` on the base.
 */
export function foldSpecs(chunks, changes) {
  const out = [];
  changes.iterChanges((fromA, toA, _fromB, _toB, inserted) => {
    for (const c of chunks) {
      if (fromA === toA) {
        // An insertion: inside a hunk's lines, or where one removed lines.
        if ((fromA >= c.fromB && fromA < c.toB) || (c.fromB === c.toB && fromA === c.fromB)) return;
      } else if (fromA < c.toB && toA > c.fromB) {
        return;
      }
    }
    out.push({ from: toBase(chunks, fromA), to: toBase(chunks, toA), insert: inserted.toString() });
  });
  return out;
}

/** A position outside every chunk, in the base. */
export function toBase(chunks, pos) {
  let delta = 0;
  for (const c of chunks) {
    if (c.toB <= pos) delta += (c.toB - c.fromB) - (c.toA - c.fromA);
    else break;
  }
  return Math.max(0, pos - delta);
}

/** The chunk at `pos` (or the cursor), or null. */
export function chunkAt(cm, state, pos) {
  const got = cm.merge.getChunks(state);
  if (!got) return null;
  const at = pos == null ? state.selection.main.head : pos;
  return got.chunks.find((c) => c.fromB <= at && c.endB >= at) || null;
}

/** A chunk's lines in the file now, `{from, to}` (1-based), and what it removed. */
export function chunkLines(cm, state, chunk) {
  const doc = state.doc;
  const a = doc.lineAt(Math.min(chunk.fromB, doc.length)).number;
  const last = Math.max(chunk.fromB, Math.min(chunk.toB, doc.length) - 1);
  const b = chunk.toB > chunk.fromB ? doc.lineAt(Math.min(last, doc.length)).number : a;
  const orig = cm.merge.getOriginalDoc(state);
  const removed = chunk.toA > chunk.fromA ? orig.sliceString(chunk.fromA, Math.min(chunk.toA, orig.length)) : '';
  return { from: a, to: b, added: chunk.toB > chunk.fromB, removed };
}

/** The transaction that accepts `chunk`: its text goes into the base. */
export function acceptSpec(cm, state, chunk) {
  const orig = cm.merge.getOriginalDoc(state);
  let insert = state.sliceDoc(chunk.fromB, Math.max(chunk.fromB, chunk.toB - 1));
  if (chunk.fromB !== chunk.toB && chunk.toA <= orig.length) insert += state.lineBreak;
  const changes = cm.state.ChangeSet.of({ from: chunk.fromA, to: Math.min(orig.length, chunk.toA), insert }, orig.length);
  return { effects: cm.merge.updateOriginalDoc.of({ doc: changes.apply(orig), changes }), userEvent: 'accept' };
}

/** The transaction that puts the old lines back in place of `chunk`. */
export function revertSpec(cm, state, chunk) {
  const orig = cm.merge.getOriginalDoc(state);
  let insert = orig.sliceString(chunk.fromA, Math.max(chunk.fromA, chunk.toA - 1));
  if (chunk.fromA !== chunk.toA && chunk.toB <= state.doc.length) insert += state.lineBreak;
  return { changes: { from: chunk.fromB, to: Math.min(state.doc.length, chunk.toB), insert }, userEvent: 'revert' };
}

/** Every chunk's text accepted: the base becomes the file now. */
export function acceptAllSpec(cm, state) {
  const orig = cm.merge.getOriginalDoc(state);
  const changes = cm.state.ChangeSet.of({ from: 0, to: orig.length, insert: state.doc.toString() }, orig.length);
  return { effects: cm.merge.updateOriginalDoc.of({ doc: changes.apply(orig), changes }), userEvent: 'accept' };
}

/** How many hunks wait in `state`; 0 without a merge view. */
export function count(cm, state) {
  const got = cm.merge.getChunks(state);
  return got ? got.chunks.length : 0;
}

/** `B2527`. How many lines a chunk's range in `doc` covers (`from`..`to`,
 *  whole lines, `to` past the last line break). */
function _span(doc, from, to) {
  if (to <= from) return 0;
  const first = doc.lineAt(Math.min(from, doc.length)).number;
  const last = doc.lineAt(Math.max(from, Math.min(to, doc.length) - 1)).number;
  return last - first + 1;
}

/**
 * `B2527`. The lines a pending file's change removes and adds, as its editor
 * holds it: `{ removed, added }`, summed over the merge view's hunks, so an
 * accepted hunk leaves the count as it leaves the view. `null` off the merge
 * view. The owner, 2026-12-12: *"we should display "-23 / +459" for lines
 * removed and lines added"*.
 */
export function lineCounts(cm, state) {
  const got = cm.merge.getChunks(state);
  if (!got) return null;
  const orig = cm.merge.getOriginalDoc(state);
  let removed = 0;
  let added = 0;
  for (const c of got.chunks) {
    removed += _span(orig, c.fromA, c.toA);
    added += _span(state.doc, c.fromB, c.toB);
  }
  return { removed, added };
}

/** `B2527`. A count as the tree and the tabs show it: `-23 / +459`. */
export function countLabel(c) {
  return c ? `-${c.removed || 0} / +${c.added || 0}` : '';
}

/**
 * `B2527`. Every folder above a pending file, with its files' counts summed:
 * `counts` maps a project-relative path to `{ removed, added }`; the result
 * maps each ancestor folder (`src`, `src/app`) the same way. A folder shows
 * its sum while it is closed; open, its files show their own.
 */
export function folderCounts(counts) {
  const out = new Map();
  for (const [path, c] of counts) {
    const parts = String(path).split('/');
    for (let i = 1; i < parts.length; i += 1) {
      const dir = parts.slice(0, i).join('/');
      const sum = out.get(dir) || { removed: 0, added: 0 };
      sum.removed += c.removed || 0;
      sum.added += c.added || 0;
      out.set(dir, sum);
    }
  }
  return out;
}

/**
 * The person's own lines in `text`, as line ranges to mark: each entry of
 * `mine` for `path` whose text is still in the file, nearest its line.
 */
export function mineRanges(text, mine, path) {
  const out = [];
  const lines = text.split('\n');
  for (const r of mine || []) {
    if (r.path !== path || !r.text) continue;
    const want = String(r.text).split('\n');
    let best = -1;
    for (let i = 0; i + want.length <= lines.length; i += 1) {
      let ok = true;
      for (let k = 0; k < want.length && ok; k += 1) ok = lines[i + k] === want[k];
      if (ok && (best < 0 || Math.abs(i + 1 - r.from) < Math.abs(best + 1 - r.from))) best = i;
    }
    if (best >= 0) out.push({ id: r.id, fromLine: best + 1, toLine: best + want.length });
  }
  return out;
}

/* ── accepted means done (`code-ide` P26, `B2440`) ── */

/**
 * A guard for reading the pending list: a read that started before an accept
 * (or any other change the window made to the list) answers with the list as
 * it was, and would put accepted files back. `begin()` before the read,
 * `fresh(token)` after it; `bump()` on every change the window makes.
 */
export function loadGuard() {
  let rev = 0;
  return {
    begin: () => rev,
    bump: () => { rev += 1; },
    fresh: (token) => token === rev,
  };
}

/**
 * The review pane's mark for each of its `paths`: `waits` (in `pending`, a
 * Set), `accepted` (it waited, in `waited`, and no longer does) or `changed`
 * (a change that never waited: binary, too big, or the person's own).
 */
export function reviewMarks(paths, pending, waited) {
  const out = {};
  for (const p of paths) out[p] = pending.has(p) ? 'waits' : (waited.has(p) ? 'accepted' : 'changed');
  return out;
}

/** Whether nothing the pane shows waits any more, and something was accepted. */
export function reviewSettled(paths, pending, waited) {
  return !paths.some((p) => pending.has(p)) && paths.some((p) => waited.has(p));
}

/** The chat's line under a message that changed `n` files, `waiting` of them pending. */
export function changedLine(n, waiting) {
  const files = `${n} file${n === 1 ? '' : 's'} changed`;
  if (!waiting) return `${files}, all accepted`;
  if (waiting === n) return `${files}, waiting for you`;
  return `${files}, ${waiting} wait${waiting === 1 ? 's' : ''} for you`;
}

/**
 * The extension a pending file's editors carry: the unified merge view over
 * `base`, the folding of typing, and the keys. `controls(type, action)` draws
 * a hunk's buttons; `keys` is `{accept(view), deny(view)}`.
 */
export function mergeExtension(cm, base, { controls, keys }) {
  const k = kit(cm);
  const keymap = cm.view.keymap.of([
    { key: KEYS.accept, run: (view) => keys.accept(view) },
    { key: KEYS.deny, run: (view) => keys.deny(view) },
    { key: KEYS.next, run: cm.merge.goToNextChunk },
    { key: KEYS.previous, run: cm.merge.goToPreviousChunk },
  ]);
  return [
    cm.merge.unifiedMergeView({
      original: base,
      mergeControls: controls,
      highlightChanges: true,
      gutter: true,
      syntaxHighlightDeletions: true,
    }),
    k.fold,
    cm.state.Prec.high(keymap),
  ];
}

/* ───────────── the Deny box (in the page) ───────────── */

/** `B2522`: Tab and Shift+Tab go round the box's own controls. */
function _trapTab(box, e) {
  if (e.key !== 'Tab') return;
  const f = [...box.querySelectorAll('button, input, textarea, select, [tabindex="0"]')]
    .filter((x) => !x.disabled && x.getClientRects().length > 0);
  if (!f.length) return;
  const i = f.indexOf(document.activeElement);
  if (e.shiftKey && i <= 0) { e.preventDefault(); f[f.length - 1].focus(); }
  else if (!e.shiftKey && (i === f.length - 1 || i === -1)) { e.preventDefault(); f[0].focus(); }
}

/**
 * Ask why a change is denied. `at` is `{left, top}` in the page, and the box
 * is drawn in `host` (the Code window; the page's body by default); `who` the
 * agent's name; `canKeep` whether "I'll fix it myself" applies (the hunk added
 * lines). `on.send(reason)`, `on.mine(reason)`, `on.revert()` each return a
 * Promise; the box closes when one succeeds. Escape or a click outside closes
 * it with nothing done.
 */
export function openDenyBox({ at, who, canKeep, lines, on, host }) {
  const prev = document.querySelector('.cde-deny');
  if (prev) prev.remove();
  const box = document.createElement('div');
  box.className = 'cde-deny';
  box.setAttribute('role', 'dialog');
  box.setAttribute('aria-label', 'Deny this change');
  const title = document.createElement('p');
  title.className = 'cde-deny-t';
  title.textContent = lines ? `What's wrong with it? ${lines}` : "What's wrong with it?";
  const input = document.createElement('textarea');
  input.className = 'cde-input cde-deny-why';
  input.rows = 3;
  input.placeholder = `Tell ${who || 'the agent'} why, and it revises these lines.`;
  input.setAttribute('aria-label', "What's wrong with it?");
  const row = document.createElement('div');
  row.className = 'cde-deny-row';
  const mk = (text, cls, hint) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = `cde-btn ${cls}`;
    b.textContent = text;
    if (hint) b.title = hint;
    return b;
  };
  const send = mk(`Send to ${who || 'the agent'}`, 'cde-btn-primary', 'The lines and your reason go to the agent; nothing is removed (Ctrl+Enter)');
  const mine = mk("I'll fix it myself", '', 'Keep the lines as they are; the agent leaves them to you');
  const back = mk('Put the old lines back', 'cde-btn-danger', 'Remove the agent’s lines and restore what was there');
  if (!canKeep) {
    mine.disabled = true;
    mine.title = 'This change only removed lines; there is nothing to keep for you.';
  }
  send.disabled = true;
  row.append(send, mine, back);
  const note = document.createElement('p');
  note.className = 'cde-deny-note';
  note.setAttribute('aria-live', 'polite');
  box.append(title, input, row, note);
  const parent = host || document.body;
  parent.appendChild(box);
  const w = box.offsetWidth || 360;
  const h = box.offsetHeight || 180;
  const r = host ? host.getBoundingClientRect() : { left: 0, top: 0, width: window.innerWidth, height: window.innerHeight };
  box.style.left = `${Math.max(8, Math.min(r.width - w - 8, at.left - r.left))}px`;
  box.style.top = `${Math.max(8, Math.min(r.height - h - 8, at.top - r.top))}px`;
  // `B2522`: focus goes back where it was (the editor) when the box closes.
  const returnTo = document.activeElement;
  box.setAttribute('aria-modal', 'true');
  box.addEventListener('keydown', (e) => _trapTab(box, e));
  input.focus();

  let busy = false;
  function close() {
    document.removeEventListener('mousedown', outside, true);
    const had = box.contains(document.activeElement) || document.activeElement === document.body;
    box.remove();
    if (had && returnTo && returnTo.isConnected && typeof returnTo.focus === 'function') returnTo.focus();
  }
  function outside(e) {
    if (!box.contains(e.target) && !busy) close();
  }
  async function run(fn) {
    if (busy) return;
    busy = true;
    note.textContent = '';
    for (const b of [send, mine, back]) b.setAttribute('aria-busy', 'true');
    try {
      await fn();
      close();
    } catch (e) {
      note.textContent = e && e.message ? e.message : String(e);
    } finally {
      busy = false;
      for (const b of [send, mine, back]) b.removeAttribute('aria-busy');
    }
  }
  input.addEventListener('input', () => { send.disabled = !input.value.trim(); });
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { e.preventDefault(); close(); }
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey) && input.value.trim()) { e.preventDefault(); run(() => on.send(input.value.trim())); }
  });
  box.addEventListener('keydown', (e) => { if (e.key === 'Escape') { e.preventDefault(); close(); } });
  send.addEventListener('click', () => run(() => on.send(input.value.trim())));
  mine.addEventListener('click', () => run(() => on.mine(input.value.trim())));
  back.addEventListener('click', () => run(() => on.revert()));
  setTimeout(() => document.addEventListener('mousedown', outside, true), 0);
  return { close, node: box };
}

export default {
  KEYS, kit, foldSpecs, toBase, chunkAt, chunkLines, acceptSpec, revertSpec, acceptAllSpec,
  count, mineRanges, mergeExtension, openDenyBox, loadGuard, reviewMarks, reviewSettled, changedLine,
};
