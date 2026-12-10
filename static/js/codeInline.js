// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Ctrl+K: edit the picked lines in place (`code-ide` P15, `B2335`).
//
// The person picks lines (or puts the cursor where new code should go),
// presses Ctrl+K (Ctrl+Alt+K in every keymap) and says what should change. The
// model they picked in the Code chat writes the new lines (`/api/code/inline`),
// and they go into the file as a pending change over the lines as they were,
// with the same Accept and Deny as an agent's: nothing the model wrote counts
// as accepted until the person accepts it, and a Deny's reason goes back to the
// model, which tries again on the same lines.
//
// This module is the box and the transactions; the window makes the calls.

import { kit } from './codePending.js';

/** How much of the file around the lines goes with them, each side. */
export const AROUND = 6000;

/**
 * The part Ctrl+K edits: the selection widened to whole lines, or, with no
 * selection, the cursor (new code goes there). `{from, to, empty}`.
 */
export function pickRange(state) {
  const r = state.selection.main;
  if (r.empty) return { from: r.head, to: r.head, empty: true };
  const doc = state.doc;
  const a = doc.lineAt(r.from);
  // A selection ending at the start of a line does not take that line.
  const endPos = r.to > r.from && doc.lineAt(r.to).from === r.to ? r.to - 1 : r.to;
  const b = doc.lineAt(Math.max(r.from, endPos));
  return { from: a.from, to: b.to, empty: false };
}

/** What the model is sent: the part, and the file around it. */
export function context(state, range) {
  return {
    text: state.sliceDoc(range.from, range.to),
    before: state.sliceDoc(Math.max(0, range.from - AROUND), range.from),
    after: state.sliceDoc(range.to, Math.min(state.doc.length, range.to + AROUND)),
  };
}

/**
 * Where the part is now: the doc may have moved on while the model worked.
 * `was` is the part's text when it was sent. Returns `{from, to}` or null when
 * the part was changed meanwhile.
 */
export function findAgain(state, range, was) {
  if (state.sliceDoc(range.from, range.to) === was) return { from: range.from, to: range.to };
  if (!was) return null;   // an insertion point that moved can't be told from a new one
  const doc = state.doc.toString();
  const near = doc.indexOf(was, Math.max(0, range.from - AROUND));
  if (near < 0 || doc.indexOf(was, near + 1) >= 0) return null;
  return { from: near, to: near + was.length };
}

/**
 * The transaction that puts the model's text in. It is marked as not typed,
 * so it stays a pending change until the person accepts it.
 */
export function applySpec(cm, range, text) {
  return {
    changes: { from: range.from, to: range.to, insert: text },
    annotations: [kit(cm).notTyped.of(true)],
    selection: { anchor: range.from },
    scrollIntoView: true,
  };
}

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
 * The Ctrl+K box. `at` is `{left, top}` in the page, drawn in `host`;
 * `model` names the model; `lines` says which lines; `on.send(ask)` returns a
 * Promise, and the box closes when it resolves. Escape closes it.
 */
export function openAskBox({ at, model, lines, host, on }) {
  const prev = document.querySelector('.cde-ask');
  if (prev) prev.remove();
  const box = document.createElement('div');
  box.className = 'cde-deny cde-ask';
  box.setAttribute('role', 'dialog');
  box.setAttribute('aria-label', 'Edit with the model');
  const title = document.createElement('p');
  title.className = 'cde-deny-t';
  title.textContent = lines;
  const input = document.createElement('textarea');
  input.className = 'cde-input cde-deny-why';
  input.rows = 2;
  input.placeholder = 'What should change? (Enter to send, Shift+Enter for a new line)';
  input.setAttribute('aria-label', 'What should change?');
  const row = document.createElement('div');
  row.className = 'cde-deny-row';
  const send = document.createElement('button');
  send.type = 'button';
  send.className = 'cde-btn cde-btn-primary';
  send.textContent = `Edit with ${model}`;
  send.disabled = true;
  const cancel = document.createElement('button');
  cancel.type = 'button';
  cancel.className = 'cde-btn';
  cancel.textContent = 'Cancel';
  row.append(send, cancel);
  const note = document.createElement('p');
  note.className = 'cde-deny-note';
  note.setAttribute('aria-live', 'polite');
  box.append(title, input, row, note);
  const parent = host || document.body;
  parent.appendChild(box);
  const w = box.offsetWidth || 360;
  const h = box.offsetHeight || 140;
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
  async function run() {
    const ask = input.value.trim();
    if (busy || !ask) return;
    busy = true;
    note.textContent = `${model} is writing…`;
    note.classList.add('cde-ask-wait');
    send.setAttribute('aria-busy', 'true');
    input.readOnly = true;
    try {
      await on.send(ask);
      close();
    } catch (e) {
      note.classList.remove('cde-ask-wait');
      note.textContent = e && e.message ? e.message : String(e);
    } finally {
      busy = false;
      input.readOnly = false;
      send.removeAttribute('aria-busy');
    }
  }
  input.addEventListener('input', () => { send.disabled = !input.value.trim(); });
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); }
    else if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); run(); }
  });
  send.addEventListener('click', run);
  cancel.addEventListener('click', close);
  setTimeout(() => document.addEventListener('mousedown', outside, true), 0);
  return { close, node: box };
}

export default { AROUND, pickRange, context, findAgain, applySpec, openAskBox };
