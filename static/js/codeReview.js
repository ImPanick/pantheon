// SPDX-License-Identifier: AGPL-3.0-or-later
// The Code window's review pane (`code-ide` P4, `B2323`): every file the
// project changed since a checkpoint — the agent's run, by default — side by
// side or unified, each hunk kept or undone, each file marked reviewed.
//
// The checkpoints are `src/code_checkpoints.py`'s, read through
// `/api/code/checkpoints*`. Nothing here writes a file without the person
// pressing for it: undoing hunks saves the file (`POST /api/code/file`, with
// the fingerprint it had when the pane read it, so a file that changed again
// is not overwritten), and a file the run made or removed goes back through
// a restore of that one path, which records the files as they were first.

import * as M from './codeChatModel.js';
import * as PD from './codePending.js';

const REVIEWED_SS = 'pantheon-code-reviewed:';

function _el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = text;
  return e;
}

const STATUS = { M: 'Changed', A: 'New', D: 'Removed', T: 'Changed type' };

/**
 * opts: `cm` (the CodeMirror bundle), `E` (codeEditor.js), `api`,
 * `project()`, `btn(text, fn, cls)`, `ibtn(icon, label, fn)`, `status(text,
 * tone)`, `confirm({title, text, yes})` → Promise<boolean>, `onSaved(path)`
 * (a file the pane wrote, for an open editor to reload), `open(path, line)`,
 * `pending` (`code-ide` P14: `state()` → `{files: Map, mine, asks}`,
 * `accept(paths)`, `deny(path)`, `clearMine(ids)`), the agents' changes that
 * wait for the person's Accept or Deny, listed above the checkpoint's files.
 */
export function createReviewPane(opts) {
  const { cm, E, api } = opts;
  const node = _el('section', 'cde-review');
  node.hidden = true;
  node.setAttribute('aria-label', 'Review changes');
  const head = _el('div', 'cde-review-head');
  head.appendChild(_el('h5', 'cde-review-t', 'Review changes'));
  const since = _el('select', 'cde-input cde-review-since');
  since.setAttribute('aria-label', 'Changes since');
  const mode = opts.btn('Split', () => { _split = !_split; mode.textContent = _split ? 'Unified' : 'Split'; _drawFile(); });
  mode.title = 'Side by side, or one column';
  const undoAll = opts.btn('Undo all', () => _undoAll(), 'cde-btn-danger');
  undoAll.title = 'Put every file back as it was at the checkpoint';
  const close = opts.ibtn('x', 'Close the review', () => hide());
  head.append(since, mode, undoAll, close);
  const body = _el('div', 'cde-review-body');
  const list = _el('ul', 'cde-review-files');
  list.setAttribute('aria-label', 'Changed files');
  const view = _el('div', 'cde-review-view');
  body.append(list, view);
  const empty = _el('p', 'cde-review-empty', '');
  // `code-ide` P10 (`B2330`): the app's page as the agent sees it in the
  // workstation's browser, above the changes that made it.
  const page = _el('figure', 'cde-review-page');
  page.hidden = true;
  // `code-ide` P14 (`B2334`): what waits for the person, and their own lines.
  const pend = _el('div', 'cde-review-pending');
  pend.hidden = true;
  node.append(head, pend, page, body, empty);

  let _rows = [];          // checkpoints, newest first
  let _base = '';
  let _files = [];         // { path, status, before, after, binary, too_big, chunks, rejected, sha }
  let _at = -1;            // the file shown
  let _split = false;
  let _mv = null;          // the CodeMirror view(s) shown
  let _gen = 0;
  let _words = {};         // message number -> what the person said, for labels
  // `code-ide` P26 (`B2440`): the pane's files that waited for Accept while it
  // was open; one that no longer waits was accepted, and is marked so.
  let _waited = new Set();
  let _acceptedHere = false;   // an Accept pressed in the pane, which closes it once nothing here waits
  const settledNote = _el('p', 'cde-review-settled', 'Every change here is accepted.');
  settledNote.hidden = true;
  node.insertBefore(settledNote, page);
  let _markSig = '';

  function _pendingPaths() {
    const p = opts.pending;
    return p ? new Set(p.state().files.keys()) : new Set();
  }
  function _noteWaited() {
    const now = _pendingPaths();
    for (const f of _files) if (now.has(f.path)) _waited.add(f.path);
    return now;
  }
  function _marks() {
    return PD.reviewMarks(_files.map((f) => f.path), _pendingPaths(), _waited);
  }
  function _accept(paths) {
    _acceptedHere = true;
    opts.pending.accept(paths);
  }

  since.addEventListener('change', () => { _base = since.value; _load(); });

  function _reviewedKey() { return `${REVIEWED_SS}${opts.project()}:${_base}`; }
  function _reviewed() {
    try { return new Set(JSON.parse(sessionStorage.getItem(_reviewedKey()) || '[]')); } catch (_) { return new Set(); }
  }
  function _markReviewed(path, on) {
    const s = _reviewed();
    if (on) s.add(path); else s.delete(path);
    try { sessionStorage.setItem(_reviewedKey(), JSON.stringify([...s])); } catch (_) { /* a private window keeps no marks; the list still works */ }
  }

  function _destroyView() {
    if (_mv) { _mv.destroy(); _mv = null; }
    view.textContent = '';
  }

  async function _load() {
    const g = ++_gen;
    _destroyView();
    list.textContent = '';
    empty.textContent = 'Reading the changes…';
    empty.hidden = false;
    let got;
    try {
      got = await api('/api/code/checkpoints/diff', { method: 'POST', body: { project: opts.project(), base: _base } });
    } catch (e) {
      if (g !== _gen) return;
      empty.textContent = e.message;
      return;
    }
    if (g !== _gen) return;
    const T = (s) => cm.state.Text.of(String(s).split(/\r\n|\r|\n/));
    _files = (got.files || []).map((f) => {
      const text = typeof f.before === 'string' && typeof f.after === 'string';
      const chunks = text && f.status === 'M' ? cm.merge.Chunk.build(T(f.before), T(f.after)) : [];
      return { ...f, text, chunks, rejected: new Set() };
    });
    _waited = new Set();
    _acceptedHere = false;
    _noteWaited();
    _markSig = JSON.stringify(_marks());
    empty.hidden = !!_files.length;
    empty.textContent = _files.length ? '' : 'Nothing changed since then.';
    undoAll.disabled = !_files.length;
    _drawPending();
    _drawList();
    _at = _files.length ? 0 : -1;
    _drawFile();
  }

  function _drawList() {
    list.textContent = '';
    const done = _reviewed();
    const marks = _marks();
    _files.forEach((f, i) => {
      const li = _el('li', `cde-review-file${i === _at ? ' is-on' : ''}`);
      // Accepted is reviewed: the tick follows, so nothing accepted reads as still open.
      if (marks[f.path] === 'accepted' && !done.has(f.path)) { _markReviewed(f.path, true); done.add(f.path); }
      const pick = _el('button', 'cde-review-pick');
      pick.type = 'button';
      const st = _el('span', `cde-review-st cde-review-st-${f.status}`, f.status);
      // `B2522`: the letter is read as its word.
      st.setAttribute('role', 'img');
      st.setAttribute('aria-label', STATUS[f.status] || 'Changed');
      pick.appendChild(st);
      pick.appendChild(_el('span', 'cde-review-path', f.path));
      if (f.rejected.size) pick.appendChild(_el('span', 'cde-review-undone', `${f.rejected.size} undone`));
      // `code-ide` P11 (`B2331`): the agents whose tools wrote it, from their checkpoints.
      const by = Array.isArray(f.by) ? f.by.filter(Boolean) : [];
      if (by.length) pick.appendChild(_el('span', 'cde-review-by', `by ${by.join(', ')}`));
      if (marks[f.path] === 'accepted') pick.appendChild(_el('span', 'cde-review-mark cde-review-mark-ok', 'Accepted'));
      else if (marks[f.path] === 'waits') pick.appendChild(_el('span', 'cde-review-mark', 'Waits for you'));
      li.classList.toggle('is-accepted', marks[f.path] === 'accepted');
      pick.title = `${STATUS[f.status] || 'Changed'}: ${f.path}${by.length ? `, by ${by.join(', ')}` : ''}`;
      pick.addEventListener('click', () => { _at = i; _drawList(); _drawFile(); });
      const tick = _el('input', 'cde-review-tick');
      tick.type = 'checkbox';
      tick.checked = done.has(f.path);
      tick.title = 'Mark reviewed';
      tick.setAttribute('aria-label', `Mark ${f.path} reviewed`);
      tick.addEventListener('change', () => { _markReviewed(f.path, tick.checked); li.classList.toggle('is-done', tick.checked); });
      li.classList.toggle('is-done', tick.checked);
      li.append(tick, pick);
      list.appendChild(li);
    });
  }

  /** "Accept these": the pending files among the checkpoint's (one message's). */
  const acceptThese = opts.btn('Accept these', () => {
    const p = opts.pending;
    if (p) _accept(_files.map((f) => f.path).filter((path) => p.state().files.has(path)));
  });
  acceptThese.title = 'Accept every change in these files that still waits for you';
  acceptThese.hidden = true;
  head.insertBefore(acceptThese, undoAll);

  function _drawPending() {
    const p = opts.pending;
    pend.textContent = '';
    if (!p) { pend.hidden = true; return; }
    const st = p.state();
    const files = [...st.files.values()];
    const mine = st.mine || [];
    const shown = new Set(_files.map((f) => f.path));
    const these = files.filter((f) => shown.has(f.path)).length;
    settledNote.hidden = !(_files.length && PD.reviewSettled([...shown], _pendingPaths(), _waited));
    acceptThese.hidden = !these;
    acceptThese.textContent = these ? `Accept these (${these})` : 'Accept these';
    pend.hidden = !files.length && !mine.length;
    if (pend.hidden) return;
    if (files.length) {
      const top = _el('div', 'cde-review-pend-head');
      top.appendChild(_el('h6', 'cde-review-pend-t', files.length === 1 ? '1 file waits for you' : `${files.length} files wait for you`));
      const all = opts.btn('Accept all', () => _accept(files.map((f) => f.path)), 'cde-btn-primary');
      all.title = 'Accept every pending change in every file';
      top.appendChild(all);
      pend.appendChild(top);
      const ul = _el('ul', 'cde-review-pend-list');
      ul.setAttribute('aria-label', 'Changes waiting for you');
      for (const f of files) {
        const li = _el('li', 'cde-review-pend-row');
        const name = _el('button', 'cde-review-pick');
        name.type = 'button';
        name.appendChild(_el('span', 'cde-review-path', f.path));
        const by = (f.by || []).filter(Boolean);
        if (by.length) name.appendChild(_el('span', 'cde-review-by', `by ${by.join(', ')}`));
        name.title = `Open ${f.path} to accept or deny each change`;
        name.addEventListener('click', () => opts.open(f.path, 1));
        li.appendChild(name);
        // A denial the agent hasn't answered with a new write yet.
        const asked = (st.asks || []).filter((a) => a.path === f.path && a.at > (f.last || 0)).slice(-1)[0];
        if (asked) li.appendChild(_el('span', 'cde-review-asked', `Sent back: ${asked.reason}`));
        const ok = opts.btn('Accept', () => _accept([f.path]));
        ok.title = `Accept every change in ${f.path}`;
        const no = opts.btn('Deny…', () => p.deny(f.path));
        no.title = `Say what's wrong with the changes in ${f.path}; nothing is removed unless you choose to`;
        li.append(ok, no);
        ul.appendChild(li);
      }
      pend.appendChild(ul);
    }
    if (mine.length) {
      pend.appendChild(_el('h6', 'cde-review-pend-t', 'Yours to fix'));
      const ul = _el('ul', 'cde-review-pend-list');
      ul.setAttribute('aria-label', 'Lines you are fixing yourself');
      for (const r of mine) {
        const li = _el('li', 'cde-review-pend-row cde-review-mine');
        const at = r.from === r.to ? `line ${r.from}` : `lines ${r.from}–${r.to}`;
        const name = _el('button', 'cde-review-pick');
        name.type = 'button';
        name.appendChild(_el('span', 'cde-review-path', `${r.path}, ${at}`));
        if (r.note) name.appendChild(_el('span', 'cde-review-by', r.note));
        name.title = 'Open these lines. Editing them clears this entry; the agent leaves them alone until then.';
        name.addEventListener('click', () => opts.open(r.path, r.from));
        const clear = opts.btn('Clear', () => p.clearMine([r.id]));
        clear.title = 'Take this off your list; the agent may change these lines again';
        li.append(name, clear);
        ul.appendChild(li);
      }
      pend.appendChild(ul);
    }
  }

  function _drawFile() {
    _destroyView();
    const f = _files[_at];
    if (!f) return;
    const bar = _el('div', 'cde-review-bar');
    bar.appendChild(_el('span', 'cde-review-name', f.path));
    const openBtn = opts.btn('Open', () => opts.open(f.path, 1));
    bar.appendChild(openBtn);
    view.appendChild(bar);
    if (_marks()[f.path] === 'accepted') {
      // Accepted: the change is shown as it stands, with nothing left to decide.
      bar.appendChild(_el('span', 'cde-review-mark cde-review-mark-ok', 'Accepted'));
      if (f.text) _show(f.before || '', f.status === 'D' ? '' : f.after, f.path);
      return;
    }
    if (!f.text || f.status !== 'M') {
      const why = f.binary ? 'This file is not text, so it is not shown.'
        : f.too_big ? 'This file is too big to show here.'
          : f.status === 'A' ? 'The run made this file.'
            : f.status === 'D' ? 'The run removed this file.' : 'This file changed.';
      view.appendChild(_el('p', 'cde-review-note', why));
      const back = opts.btn(f.status === 'A' ? 'Remove it' : 'Put it back', () => _restorePaths([f.path]), 'cde-btn-danger');
      view.appendChild(back);
      if (f.text && f.status === 'A') _show('', f.after, f.path);
      if (f.text && f.status === 'D') _show(f.before, '', f.path);
      return;
    }
    const hunks = _el('div', 'cde-review-hunks');
    f.chunks.forEach((c, i) => {
      const line = cm.state.Text.of(String(f.after).split(/\r\n|\r|\n/)).lineAt(Math.min(c.fromB, f.after.length)).number;
      const chip = _el('button', `cde-hunk${f.rejected.has(i) ? ' is-undone' : ''}`);
      chip.type = 'button';
      chip.textContent = f.rejected.has(i) ? `Hunk ${i + 1} at line ${line}: undone` : `Hunk ${i + 1} at line ${line}: kept`;
      chip.title = f.rejected.has(i) ? 'Keep the change' : 'Undo the change';
      chip.setAttribute('aria-pressed', String(f.rejected.has(i)));
      chip.addEventListener('click', () => {
        if (f.rejected.has(i)) f.rejected.delete(i); else f.rejected.add(i);
        _drawList();
        _drawFile();
      });
      hunks.appendChild(chip);
    });
    view.appendChild(hunks);
    const save = opts.btn(f.rejected.size ? `Save with ${f.rejected.size} undone` : 'Nothing undone', () => _saveFile(f), 'cde-btn-primary');
    save.disabled = !f.rejected.size;
    bar.appendChild(save);
    // What the file will be: the agent's text with the undone hunks put back.
    _show(f.before, M.applyDecisions(f.before, f.after, f.chunks, f.rejected), f.path);
  }

  function _show(before, after, path) {
    const host = _el('div', 'cde-review-ed');
    view.appendChild(host);
    const lang = E.languageFor(cm, path).extension;
    const ro = [cm.state.EditorState.readOnly.of(true), cm.view.EditorView.editable.of(false)];
    const common = [E.pantheonTheme(cm), lang, cm.view.lineNumbers(), cm.view.EditorView.lineWrapping, ...ro];
    if (_split) {
      _mv = new cm.merge.MergeView({
        a: { doc: before, extensions: common },
        b: { doc: after, extensions: common },
        parent: host,
        highlightChanges: true,
        gutter: true,
        collapseUnchanged: { margin: 3, minSize: 6 },
      });
    } else {
      _mv = new cm.view.EditorView({
        doc: after,
        parent: host,
        extensions: [...common, cm.merge.unifiedMergeView({ original: before, mergeControls: false, highlightChanges: true, gutter: true, collapseUnchanged: { margin: 3, minSize: 6 } })],
      });
    }
  }

  async function _saveFile(f) {
    const text = M.applyDecisions(f.before, f.after, f.chunks, f.rejected);
    try {
      const now = await api(`/api/code/file?project=${encodeURIComponent(opts.project())}&path=${encodeURIComponent(f.path)}`);
      if (now.binary || typeof now.text !== 'string') throw new Error('The file is no longer text.');
      if (now.text !== f.after) {
        opts.status(`${f.path} changed again since the review read it. Reload the review first.`, 'warn');
        return;
      }
      await api('/api/code/file', { method: 'POST', body: { project: opts.project(), path: f.path, text, base: now.sha256 } });
    } catch (e) {
      opts.status(e.message, 'error');
      return;
    }
    opts.status(`Saved ${f.path} with ${f.rejected.size} change${f.rejected.size === 1 ? '' : 's'} undone`, 'ok');
    opts.onSaved(f.path);
    await _load();
  }

  async function _restorePaths(paths) {
    const ok = await opts.confirm({
      title: paths.length === 1 ? `Undo ${paths[0]}?` : `Undo ${paths.length} files?`,
      text: 'The files go back as they were at the checkpoint. The files as they are now are recorded first, so this can be undone too.',
      yes: 'Undo',
    });
    if (!ok) return;
    try {
      await api('/api/code/checkpoints/restore', { method: 'POST', body: { project: opts.project(), to: _base, paths } });
    } catch (e) {
      opts.status(e.message, 'error');
      return;
    }
    for (const p of paths) opts.onSaved(p);
    opts.status(paths.length === 1 ? `Put back ${paths[0]}` : `Put back ${paths.length} files`, 'ok');
    await _refreshRows(_base);
  }

  function _undoAll() {
    if (_files.length) _restorePaths(_files.map((f) => f.path));
  }

  async function _refreshRows(keep) {
    try {
      const got = await api(`/api/code/checkpoints?project=${encodeURIComponent(opts.project())}`);
      _rows = got.checkpoints || [];
    } catch (e) {
      _rows = [];
      opts.status(e.message, 'error');
    }
    since.textContent = '';
    for (const r of _rows) {
      if (r.when === 'after') continue;   // the same files as the next "before"
      const o = _el('option', '', M.checkpointLabel(r, _words));
      o.value = r.id;
      since.appendChild(o);
    }
    if (keep && _rows.some((r) => r.id === keep)) since.value = keep;
    _base = since.value;
    if (_base) await _load();
    else {
      _destroyView();
      list.textContent = '';
      empty.hidden = false;
      empty.textContent = 'No checkpoints yet. One is recorded each time the agent is about to change this project.';
    }
  }

  /** Show the pane: changes since checkpoint `base`, or the newest one the
   *  list offers. `words` labels a chat's messages by what was said. */
  async function show(base = '', words = {}) {
    _words = words || {};
    node.hidden = false;
    opts.onShown(true);
    _drawPending();
    await _refreshRows(base);
  }

  /** Show the workstation browser's page (`/api/code/try/page`'s answer)
   *  above the changes; `null` takes it away. */
  function showPage(shot) {
    page.textContent = '';
    page.hidden = !(shot && shot.data_b64);
    if (page.hidden) return;
    const img = _el('img', 'cde-review-page-img');
    img.src = `data:${/^image\/(png|jpeg|webp)$/.test(shot.mime) ? shot.mime : 'image/png'};base64,${shot.data_b64}`;
    img.alt = `The page in the workstation's browser${shot.title ? `: ${shot.title}` : ''}`;
    const cap = _el('figcaption', 'cde-review-page-cap', shot.url || shot.title || 'The page');
    cap.appendChild(opts.ibtn('x', 'Hide the page', () => showPage(null)));
    page.append(img, cap);
  }

  function hide() {
    ++_gen;
    _destroyView();
    node.hidden = true;
    opts.onShown(false);
  }

  /** The pending list changed (`code-ide` P14): what was accepted is marked,
   *  and an Accept pressed here that leaves nothing here waiting closes the
   *  pane, since the review is done (`code-ide` P26, `B2440`). */
  function pendingChanged() {
    if (node.hidden) return;
    const now = _noteWaited();
    if (_acceptedHere && _files.length && PD.reviewSettled(_files.map((f) => f.path), now, _waited)
        && ![...now].length) {
      const n = _files.filter((f) => _waited.has(f.path)).length;
      hide();
      opts.status(n === 1 ? 'Accepted. Nothing waits for you.' : `Accepted all ${n} files. Nothing waits for you.`, 'ok');
      return;
    }
    _drawPending();
    // The list and the file are drawn again only when a mark changed, so a
    // poll of the list never resets the diff being read.
    const sig = JSON.stringify(_marks());
    if (sig === _markSig) return;
    _markSig = sig;
    _drawList();
    _drawFile();
  }

  return { node, show, hide, pendingChanged, showPage, isShown: () => !node.hidden, destroy: () => { hide(); node.remove(); } };
}

export default { createReviewPane };
