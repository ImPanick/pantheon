// SPDX-License-Identifier: AGPL-3.0-or-later
//
// noteEditor.js — a note's text, written in the documents' Visual editor
// (`B2490`, the notes part of the document editor rebuild).
//
// The note form keeps its textarea. It is still what the form reads and
// writes: Save, the draft autosave, the hashtag pull-out, switching between
// Note and Todo. `attachNoteEditor` puts the Visual editor (`mdLiveEditor.js`,
// the one the documents window uses) beside it and keeps the two the same
// with the same `mirrorTextarea` the documents window uses, so headings,
// bold, lists, task boxes, tables, formulas and diagrams look like themselves
// while the person writes, and what is saved is the text they typed.
//
// The editor loads on the first note opened. Until it has, and if it ever
// fails to load, the textarea is there and works as it always did.
//
// The two helpers at the end are the client half of refusing a stale save:
// `noteBase` is what the form saw when it opened, sent with the save; and
// `draftFromSave` turns a refused save back into the draft the form restores.
//
// No static imports, so the tests load this file under node as it ships.

/** The class on the editor's box, and on the textarea it stands in for. */
export const NOTE_LIVE_CLASS = 'note-md-live';
export const NOTE_MIRRORED_CLASS = 'note-form-content--live';

let _loading = null;

function _load() {
  if (!_loading) {
    _loading = (async () => {
      const mod = await import('./mdLiveEditor.js');
      const cm = await mod.loadCM();
      return { mod, cm };
    })().catch((e) => { _loading = null; throw e; });
  }
  return _loading;
}

/**
 * The editor's look inside a note: the note's own size and padding, not the
 * document page's (no 78-character column, no half a screen of room after
 * the last line), and growing with its text.
 */
export function noteTheme(cm) {
  const { EditorView } = cm.view;
  return cm.state.Prec.high(EditorView.theme({
    '&': { height: 'auto', fontSize: 'inherit', backgroundColor: 'transparent' },
    '.cm-scroller': { fontFamily: 'inherit', lineHeight: '1.55', overflow: 'visible' },
    '.cm-content': { padding: '6px 0', maxWidth: 'none', minHeight: '5.5em' },
    '.cm-line': { padding: '0' },
    '.cm-gutters': { display: 'none' },
  }));
}

/**
 * Put the Visual editor in place of `textarea` (a `.note-form-content`).
 * `draw(kind, text, el)` draws tables, formulas, diagrams and pictures
 * (`markdown.js` `drawLiveBlock`). Resolves to the editor, or to null when
 * the textarea left the page before the editor was ready or the editor did
 * not load; the textarea then stays as it is.
 */
export async function attachNoteEditor(textarea, { draw = null } = {}) {
  if (!textarea || textarea._noteLive) return textarea?._noteLive || null;
  let loaded;
  try {
    loaded = await _load();
  } catch (e) {
    console.warn('The note editor did not load; the plain text box stays:', e);
    return null;
  }
  if (!textarea.isConnected || textarea._noteLive) return textarea._noteLive || null;
  const { mod, cm } = loaded;
  const host = textarea.ownerDocument.createElement('div');
  host.className = NOTE_LIVE_CLASS;
  textarea.insertAdjacentElement('afterend', host);
  const hadFocus = textarea.ownerDocument.activeElement === textarea;
  const selStart = textarea.selectionStart;
  const selEnd = textarea.selectionEnd;
  let mirror = null;
  const live = mod.createMdLiveEditor(cm, host, {
    text: textarea.value,
    onChange: (text) => mirror && mirror.fromEditor(text),
    onSelection: (anchor, head) => mirror && mirror.selectionFromEditor(anchor, head),
    blocks: draw ? mod.liveBlocks(draw) : null,
    extensions: [
      cm.view.placeholder(textarea.getAttribute('placeholder') || ''),
      noteTheme(cm),
    ],
  });
  mirror = mod.mirrorTextarea(textarea, live, { isOn: () => host.isConnected });
  textarea.classList.add(NOTE_MIRRORED_CLASS);
  textarea._noteLive = live;
  if (hadFocus) {
    live.select(selStart ?? 0, selEnd ?? selStart ?? 0);
    live.focus();
  }
  return live;
}

/**
 * What the form saw when it opened, from the note as the list has it: the
 * three things the form writes over (title, text, the list's items as text
 * and tick). Sent with a save as `base`; the server refuses the save when
 * the note no longer matches it (`src/note_edits.py`).
 */
export function noteBase(note) {
  if (!note || !note.id) return null;
  const items = Array.isArray(note.items)
    ? note.items.map((it) => ({ text: String(it?.text ?? ''), done: !!it?.done }))
    : [];
  return { title: String(note.title ?? ''), content: String(note.content ?? ''), items };
}

/**
 * A refused save, as the draft the form restores (`_applyDraftToNote` in
 * `notes.js`): the person's own title, text, items and settings, kept so
 * that opening the note again shows them, ready to save over the newer copy.
 */
export function draftFromSave(payload, now = Date.now()) {
  const d = { _ts: now };
  for (const k of ['note_type', 'color', 'title', 'label', 'due_date', 'repeat', 'content', 'items']) {
    if (payload && payload[k] !== undefined) d[k] = payload[k];
  }
  if (d.color === null || d.color === undefined) d.color = '';
  return d;
}

/**
 * `B2491`. Who replaced a kept version, in the History list's words. A
 * version is the state an edit replaced, so it is named for that edit.
 */
export function versionWho(source) {
  if (source === 'agent') return "Before the assistant's edit";
  if (source === 'restore') return 'Before a version was put back';
  return 'Before your edit';
}

/** One line of a kept version for the History list: its title, then its text or its first items. */
export function versionPreview(v, max = 140) {
  if (!v) return '';
  const parts = [];
  const title = String(v.title ?? '').trim();
  if (title) parts.push(title);
  const text = String(v.content ?? '').replace(/\s+/g, ' ').trim();
  if (text) parts.push(text);
  else if (Array.isArray(v.items) && v.items.length) {
    parts.push(v.items.map((it) => `${it?.done ? '\u2611' : '\u2610'} ${String(it?.text ?? '').trim()}`).join('  '));
  }
  const line = parts.join(' \u00b7 ') || '(empty)';
  return line.length > max ? line.slice(0, max - 1).trimEnd() + '\u2026' : line;
}

/**
 * `B2492`. A note shared with you, said in a line: whose it is and what you
 * may do with it. The server decides; this only says it.
 */
export function sharedLine(note) {
  const s = (note && note.shared) || {};
  const who = String(s.owner || 'Someone');
  return s.role === 'editor' ? `Shared by ${who} \u00b7 you can edit it` : `Shared by ${who} \u00b7 you can read it`;
}

/**
 * What saving a shared note sends: its words only (the server refuses an
 * invitee anything else), and the copy the dialog opened as `base`, so a
 * change made meanwhile is not written over unseen.
 */
export function sharedSavePayload(opened, edited) {
  const out = { id: opened.id, title: String(edited.title ?? '').trim() };
  if (Array.isArray(opened.items) && opened.items.length) {
    out.items = (edited.items || []).map((it) => ({ text: String(it?.text ?? ''), done: !!it?.done }))
      .filter((it) => it.text.trim() || it.done);
  } else {
    out.content = String(edited.content ?? '');
  }
  return { payload: out, base: noteBase(opened) };
}

export default { attachNoteEditor, noteTheme, noteBase, draftFromSave, versionWho, versionPreview, sharedLine, sharedSavePayload, NOTE_LIVE_CLASS, NOTE_MIRRORED_CLASS };
