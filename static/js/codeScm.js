// SPDX-License-Identifier: AGPL-3.0-or-later
// The Code window's Source Control view (`code-ide` P5, `B2324`): the
// project's changed files, staged and not; each file's hunks, staged,
// unstaged or discarded one at a time; a commit of what is staged, under the
// person's own name; and the repository's worktrees.
//
// Everything is `/api/code/git/*` (`src/code_git.py`), run in the person's
// workstation as them. A hunk is sent back by the id the server gave it, not
// as patch text: the server reads the diff again and applies that hunk, or
// says the file changed since. Discarding cannot be undone by git, so it asks.

function _el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = text;
  return e;
}

const WORDS = { M: 'Changed', A: 'Added', D: 'Deleted', R: 'Renamed', C: 'Copied', T: 'Type changed', U: 'Conflict', '?': 'New, not tracked' };

/** The two lists the view shows: `{staged, changes}`, each `[{path, code, word, conflict}]`. */
export function groupFiles(files) {
  const staged = [];
  const changes = [];
  for (const f of files || []) {
    if (f.conflict) {
      changes.push({ path: f.path, code: 'U', word: WORDS.U, conflict: true });
      continue;
    }
    if (f.staged) staged.push({ path: f.path, code: f.staged, word: WORDS[f.staged] || 'Changed', from: f.from || null });
    if (f.untracked) changes.push({ path: f.path, code: 'U', word: WORDS['?'], untracked: true });
    else if (f.unstaged) changes.push({ path: f.path, code: f.unstaged, word: WORDS[f.unstaged] || 'Changed' });
  }
  return { staged, changes };
}

/** A hunk's lines as rows to draw: `[{kind: 'add'|'del'|'ctx'|'note', text}]`. */
export function hunkRows(hunk, most = 400) {
  const rows = [];
  for (const line of (hunk && hunk.lines) || []) {
    if (rows.length >= most) { rows.push({ kind: 'note', text: `… ${hunk.lines.length - most} more lines` }); break; }
    const c = line[0];
    if (c === '+') rows.push({ kind: 'add', text: line.slice(1) });
    else if (c === '-') rows.push({ kind: 'del', text: line.slice(1) });
    else if (c === '\\') rows.push({ kind: 'note', text: line.slice(1).trim() });
    else rows.push({ kind: 'ctx', text: line.slice(1) });
  }
  return rows;
}

/** "main ↑2 ↓1", or "main", or "detached". */
export function branchLabel(st) {
  if (!st || !st.repo) return '';
  const name = st.branch || 'detached';
  const ab = [st.ahead ? `↑${st.ahead}` : '', st.behind ? `↓${st.behind}` : ''].filter(Boolean).join(' ');
  return ab ? `${name} ${ab}` : name;
}

/**
 * opts: `api`, `project()`, `btn(text, fn, cls)`, `ibtn(icon, label, fn, cls)`,
 * `status(text, tone)`, `confirm({title, text, yes})` → Promise<boolean>,
 * `ask({title, text, fields})` → Promise<values|null>, `open(path)`,
 * `indexChanged(paths|null)` (a base the gutter compares against moved),
 * `filesChanged(paths|null)` (files on disk changed: a discard),
 * `onCount(n)` (the changed files, for the tab's badge), `onState(st)` (the
 * repository's state as read, for the status bar's branch).
 */
export function createScmPane(opts) {
  const { api } = opts;
  const node = _el('div', 'cde-scm');
  node.hidden = true;
  const bar = _el('div', 'cde-files-bar cde-scm-bar');
  const branch = _el('span', 'cde-scm-branch', '');
  branch.title = 'The branch this project is on, and how far it is ahead of or behind its upstream';
  bar.appendChild(branch);
  bar.appendChild(opts.ibtn('refresh', 'Read the changes again', () => refresh()));
  const form = _el('form', 'cde-scm-commit');
  const message = _el('textarea', 'cde-input cde-scm-message');
  message.rows = 2;
  message.placeholder = 'Message (Ctrl+Enter commits what is staged)';
  message.setAttribute('aria-label', 'Commit message');
  const amendLabel = _el('label', 'cde-check');
  const amend = _el('input');
  amend.type = 'checkbox';
  amendLabel.append(amend, _el('span', '', 'Amend the last commit'));
  const commitBtn = _el('button', 'cde-btn cde-btn-primary', 'Commit');
  commitBtn.type = 'submit';
  const formActs = _el('div', 'cde-search-acts');
  formActs.append(amendLabel, commitBtn);
  form.append(message, formActs);
  // `B2522`: not a live region (it is redrawn after every save); a change in
  // the count is said instead, in `_draw`.
  const lists = _el('div', 'cde-scm-lists');
  const trees = _el('details', 'cde-scm-worktrees');
  const treesSum = _el('summary', '', 'Worktrees');
  trees.appendChild(treesSum);
  const treesList = _el('ul', 'cde-scm-wt');
  trees.appendChild(treesList);
  trees.appendChild(opts.btn('New worktree…', () => _newWorktree()));
  trees.addEventListener('toggle', () => { if (trees.open) _loadWorktrees(); });
  node.append(bar, form, lists, trees);

  let _st = null;
  let _busy = false;
  const _open = new Set();       // files whose hunks are shown, `staged:path` or `changes:path`
  const _hunks = new Map();      // path → {staged, unstaged}
  let _timer = null;

  form.addEventListener('submit', (e) => { e.preventDefault(); _commit(); });
  message.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); _commit(); }
  });

  let _gen = 0;
  async function refresh() {
    const project = opts.project();
    const gen = ++_gen;
    if (!project) { _st = null; _hunks.clear(); _open.clear(); _draw(); return; }
    let st;
    try {
      st = await api(`/api/code/git/status?project=${encodeURIComponent(project)}`);
    } catch (e) {
      st = { repo: false, files: [], error: e.message };
    }
    // `B2442`: an answer for a project left meanwhile, or overtaken by a
    // newer read, never replaces the list.
    if (gen !== _gen || project !== opts.project()) return;
    _st = st;
    for (const key of [..._open]) {
      const path = key.slice(key.indexOf(':') + 1);
      if (!_st.files || !_st.files.some((f) => f.path === path)) { _open.delete(key); _hunks.delete(path); }
    }
    await Promise.all([...new Set([..._open].map((k) => k.slice(k.indexOf(':') + 1)))].map(_loadHunks));
    _draw();
  }

  /** A file changed somewhere: read the changes again, at most every second. */
  function changed() {
    clearTimeout(_timer);
    _timer = setTimeout(() => { if (!node.hidden || opts.onCount) refresh(); }, 1000);
  }

  async function _loadHunks(path) {
    try {
      _hunks.set(path, await api(`/api/code/git/hunks?project=${encodeURIComponent(opts.project())}&path=${encodeURIComponent(path)}`));
    } catch (e) {
      _hunks.set(path, { staged: [], unstaged: [], error: e.message });
    }
  }

  let _countSaid = null;
  function _draw() {
    // `B2522`: the focused row's button keeps focus across the redraw.
    const had = lists.contains(document.activeElement) ? document.activeElement.dataset.focus : '';
    _drawLists();
    if (had) {
      const again = [...lists.querySelectorAll('[data-focus]')].find((b) => b.dataset.focus === had);
      const near = again || lists.querySelector('[data-focus]');
      if (near) near.focus();
    }
    const n = _st && _st.repo ? (_st.files || []).length : null;
    if (n !== null && _countSaid !== null && n !== _countSaid && opts.announce) {
      opts.announce(`${n} changed ${n === 1 ? 'file' : 'files'}`);
    }
    _countSaid = n;
  }

  function _drawLists() {
    lists.textContent = '';
    const st = _st;
    branch.textContent = branchLabel(st);
    form.hidden = !st || !st.repo;
    trees.hidden = !st || !st.repo;
    if (opts.onCount) opts.onCount(st && st.repo ? (st.files || []).length : 0);
    if (opts.onState) opts.onState(st);
    if (!opts.project()) { lists.appendChild(_el('p', 'cde-results-h', 'Open a project first.')); return; }
    if (!st) return;
    if (st.error) { lists.appendChild(_el('p', 'cde-results-note', st.error)); return; }
    if (!st.repo) { lists.appendChild(_el('p', 'cde-results-h', 'This project is not in a git repository. git init in the terminal makes one.')); return; }
    const { staged, changes } = groupFiles(st.files);
    if (!staged.length && !changes.length) lists.appendChild(_el('p', 'cde-results-h', 'No changes. The working tree matches the last commit.'));
    if (staged.length) lists.appendChild(_section('Staged changes', 'staged', staged));
    if (changes.length) lists.appendChild(_section('Changes', 'changes', changes));
    if (st.truncated) lists.appendChild(_el('p', 'cde-results-note', 'More files changed than are listed here.'));
  }

  function _section(title, which, items) {
    const box = _el('section', 'cde-scm-sec');
    const head = _el('div', 'cde-scm-head');
    head.appendChild(_el('h6', 'cde-scm-t', `${title} (${items.length})`));
    if (which === 'staged') {
      head.appendChild(opts.ibtn('minus', 'Unstage all', () => _files(items.map((i) => i.path), 'unstage')));
    } else {
      const tracked = items.filter((i) => !i.untracked && !i.conflict).map((i) => i.path);
      if (tracked.length) head.appendChild(opts.ibtn('undo', 'Discard all changes to tracked files', () => _discard(tracked)));
      head.appendChild(opts.ibtn('plus', 'Stage all', () => _files(items.map((i) => i.path), 'stage')));
    }
    box.appendChild(head);
    const ul = _el('ul', 'cde-scm-files');
    for (const item of items) ul.appendChild(_fileRow(which, item));
    box.appendChild(ul);
    return box;
  }

  function _fileRow(which, item) {
    const li = _el('li', 'cde-scm-file');
    const key = `${which}:${item.path}`;
    const row = _el('div', 'cde-scm-row');
    const toggle = _el('button', 'cde-scm-toggle');
    toggle.type = 'button';
    toggle.dataset.focus = `${key}:toggle`;
    toggle.setAttribute('aria-expanded', String(_open.has(key)));
    toggle.title = item.untracked ? 'A new file: stage it to see it as a change' : 'Show the changes, hunk by hunk';
    const slash = item.path.lastIndexOf('/');
    toggle.append(
      _el('span', 'cde-scm-name', item.path.slice(slash + 1)),
      _el('span', 'cde-scm-dir', slash > 0 ? item.path.slice(0, slash) : ''),
    );
    toggle.addEventListener('click', async () => {
      if (item.untracked) { opts.open(item.path); return; }
      if (_open.has(key)) _open.delete(key);
      else { _open.add(key); await _loadHunks(item.path); }
      _draw();
    });
    const code = _el('span', `cde-scm-code cde-scm-${item.code === 'U' && item.untracked ? 'new' : item.code}`, item.untracked ? 'U' : item.code);
    code.title = item.from ? `${item.word} from ${item.from}` : item.word;
    // `B2522`: the letter is read as its word.
    code.setAttribute('aria-label', code.title);
    code.setAttribute('role', 'img');
    row.append(toggle, code);
    // Each button names its file, so a list of buttons tells them apart.
    const act = (icon, label, run, id) => {
      const b = opts.ibtn(icon, `${label}: ${item.path}`, run);
      b.title = label;
      b.dataset.focus = `${key}:${id}`;
      return b;
    };
    row.appendChild(act('file', 'Open the file', () => opts.open(item.path), 'open'));
    if (which === 'staged') row.appendChild(act('minus', 'Unstage', () => _files([item.path], 'unstage'), 'unstage'));
    else {
      if (!item.untracked && !item.conflict) row.appendChild(act('undo', 'Discard the changes', () => _discard([item.path]), 'discard'));
      row.appendChild(act('plus', 'Stage', () => _files([item.path], 'stage'), 'stage'));
    }
    li.appendChild(row);
    if (_open.has(key)) li.appendChild(_hunkList(which, item.path));
    return li;
  }

  function _hunkList(which, path) {
    const box = _el('div', 'cde-scm-hunks');
    const h = _hunks.get(path);
    if (!h) return box;
    if (h.error) { box.appendChild(_el('p', 'cde-results-note', h.error)); return box; }
    const list = which === 'staged' ? h.staged : h.unstaged;
    if (!list.length) { box.appendChild(_el('p', 'cde-results-h', 'No text changes (a mode or a binary file).')); return box; }
    for (const hunk of list) {
      const hb = _el('div', 'cde-scm-hunk');
      const hh = _el('div', 'cde-scm-hunk-h');
      const at = _el('button', 'cde-scm-at', `Line ${hunk.new_start}`);
      at.type = 'button';
      at.title = 'Go to this change';
      at.addEventListener('click', () => opts.open(path, hunk.new_start));
      hh.appendChild(at);
      if (which === 'staged') hh.appendChild(opts.btn('Unstage', () => _hunk(path, hunk, 'unstage')));
      else {
        hh.appendChild(opts.btn('Discard', () => _hunk(path, hunk, 'discard'), 'cde-btn-danger'));
        hh.appendChild(opts.btn('Stage', () => _hunk(path, hunk, 'stage')));
      }
      hb.appendChild(hh);
      const pre = _el('pre', 'cde-scm-diff');
      for (const r of hunkRows(hunk)) {
        const line = _el('span', `cde-scm-l cde-scm-${r.kind}`, (r.kind === 'add' ? '+' : r.kind === 'del' ? '-' : ' ') + r.text);
        pre.appendChild(line);
      }
      hb.appendChild(pre);
      box.appendChild(hb);
    }
    return box;
  }

  async function _run(fn, done) {
    if (_busy) return;
    _busy = true;
    try {
      await fn();
      if (done) opts.status(done, 'ok');
    } catch (e) {
      opts.status(e.message, 'error');
    } finally {
      _busy = false;
    }
  }

  async function _files(paths, op) {
    await _run(async () => {
      _st = await api('/api/code/git/files', { method: 'POST', body: { project: opts.project(), paths, op } });
      for (const p of paths) { _open.delete(`staged:${p}`); _open.delete(`changes:${p}`); _hunks.delete(p); }
      _draw();
      opts.indexChanged(paths);
      if (op === 'discard') opts.filesChanged(paths);
    }, op === 'stage' ? `Staged ${paths.length === 1 ? paths[0] : `${paths.length} files`}`
      : op === 'unstage' ? `Unstaged ${paths.length === 1 ? paths[0] : `${paths.length} files`}`
        : `Discarded the changes to ${paths.length === 1 ? paths[0] : `${paths.length} files`}`);
  }

  async function _discard(paths) {
    const one = paths.length === 1;
    const yes = await opts.confirm({
      title: one ? `Discard the changes to ${paths[0]}?` : `Discard the changes to ${paths.length} files?`,
      text: 'The file goes back to what is staged, or to the last commit. git cannot undo this.',
      yes: 'Discard',
    });
    if (yes) await _files(paths, 'discard');
  }

  async function _hunk(path, hunk, op) {
    if (op === 'discard') {
      const yes = await opts.confirm({
        title: `Discard this change to ${path}?`,
        text: `The lines at line ${hunk.new_start} go back to what is staged. git cannot undo this.`,
        yes: 'Discard',
      });
      if (!yes) return;
    }
    await _run(async () => {
      const got = await api('/api/code/git/hunk', { method: 'POST', body: { project: opts.project(), path, id: hunk.id, op } });
      _hunks.set(path, got);
      opts.indexChanged([path]);
      if (op === 'discard') opts.filesChanged([path]);
      await refresh();
    }, op === 'stage' ? 'Staged the change' : op === 'unstage' ? 'Unstaged the change' : 'Discarded the change');
  }

  async function _commit() {
    const text = message.value.trim();
    if (!text) { opts.status('Write a commit message first: what changed and why.', 'warn'); message.focus(); return; }
    await _run(async () => {
      const got = await api('/api/code/git/commit', { method: 'POST', body: { project: opts.project(), message: text, amend: amend.checked } });
      _st = got;
      message.value = '';
      amend.checked = false;
      _open.clear();
      _hunks.clear();
      _draw();
      opts.indexChanged(null);
      opts.status(`Committed ${got.committed}`, 'ok');
    });
  }

  async function _loadWorktrees() {
    treesList.textContent = '';
    try {
      const got = await api(`/api/code/git/worktrees?project=${encodeURIComponent(opts.project())}`);
      for (const w of got.worktrees || []) {
        const li = _el('li', 'cde-scm-wt-row');
        const name = _el('button', 'cde-scm-toggle');
        name.type = 'button';
        name.title = 'Open this worktree as the project';
        name.append(_el('span', 'cde-scm-name', w.path.slice(w.path.lastIndexOf('/') + 1)),
          _el('span', 'cde-scm-dir', w.branch || (w.detached ? `detached at ${w.head}` : '')));
        name.addEventListener('click', () => opts.openProject && opts.openProject(w.path));
        li.appendChild(name);
        if (w.path !== (_st && _st.top)) li.appendChild(opts.ibtn('trash', 'Remove this worktree (git refuses one with changes)', () => _removeWorktree(w.path)));
        treesList.appendChild(li);
      }
    } catch (e) {
      treesList.appendChild(_el('li', 'cde-results-note', e.message));
    }
  }

  async function _newWorktree() {
    const top = (_st && _st.top) || opts.project();
    const parent = top.slice(0, top.lastIndexOf('/')) || '/';
    const base = top.slice(top.lastIndexOf('/') + 1);
    const values = await opts.ask({
      title: 'New worktree',
      text: 'A second checkout of this repository in its own folder, on its own branch, beside this one.',
      fields: [
        { name: 'branch', label: 'New branch', value: '', placeholder: 'fix/footer' },
        { name: 'folder', label: 'Folder', value: `${parent}/${base}-wt`, placeholder: `${parent}/${base}-fix` },
      ],
    });
    if (!values) return;
    const branchName = values.branch.trim();
    await _run(async () => {
      await api('/api/code/git/worktree', {
        method: 'POST',
        body: { project: opts.project(), op: 'add', folder: values.folder.trim(), branch: branchName || null, create: !!branchName },
      });
      await _loadWorktrees();
    }, 'Worktree made');
  }

  async function _removeWorktree(path) {
    const yes = await opts.confirm({
      title: `Remove the worktree ${path}?`,
      text: 'Its folder is deleted. Its branch and commits stay in the repository. git refuses a worktree with uncommitted changes.',
      yes: 'Remove',
    });
    if (!yes) return;
    await _run(async () => {
      await api('/api/code/git/worktree', { method: 'POST', body: { project: opts.project(), op: 'remove', folder: path } });
      await _loadWorktrees();
    }, 'Worktree removed');
  }

  function show() { node.hidden = false; refresh(); }
  function hide() { node.hidden = true; }

  return { node, show, hide, refresh, changed, isShown: () => !node.hidden };
}

export default { createScmPane, groupFiles, hunkRows, branchLabel };
