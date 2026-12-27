// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Parallel attempts (`code-ide` P41, `B2652`–`B2654`): the Attempts tab. One
 * task goes to two to four agents, each on the model picked for it and each
 * in a git worktree of its own; they run on the server, so closing the window
 * stops nothing. The tab shows the attempts side by side (the agent's state,
 * the files its change touches, its tests), one attempt's change hunk by
 * hunk, and takes the whole change of one, or the hunks ticked from several,
 * into the project after a checkpoint. An attempt can be published as a
 * branch and a draft pull request, and the set has a card on the project's
 * board. The server side is `src/code_attempts.py`, under `/api/code/attempts`.
 */

const POLL_MS = 5000;
const BUSY = new Set(['working', 'queued', 'running', 'starting', 'ready']);

/** "+12 −3 in 4 files" for an attempt's change. */
export function sizeOf(a) {
  if (a.error) return a.error;
  if (!a.file_count) return 'No change yet';
  return `+${a.added} −${a.removed} in ${a.file_count} file${a.file_count === 1 ? '' : 's'}`;
}

/** "12 passed, 1 failed" for an attempt's tests, or what stopped them. */
export function testsOf(a) {
  const t = a.tests;
  if (!t) return 'Tests not run';
  if (t.error) return t.error;
  const c = t.counts || {};
  const bits = [`${c.passed || 0} passed`];
  if (c.failed) bits.push(`${c.failed} failed`);
  if (c.skipped) bits.push(`${c.skipped} skipped`);
  return bits.join(', ');
}

/** The picks the take route wants: `{n: null}` for a whole attempt, `{n: [ids]}` for hunks. */
export function picksFrom(ticked, whole) {
  const out = {};
  if (whole != null) { out[String(whole)] = null; return out; }
  for (const [n, ids] of Object.entries(ticked || {})) {
    const list = [...ids];
    if (list.length) out[String(n)] = list;
  }
  return out;
}

export function createAttemptsView(opts) {
  const { api, ui, status } = opts;
  const { el, btn } = ui;
  const node = el('div', 'cde-att');
  node.setAttribute('role', 'region');
  node.setAttribute('aria-label', 'Attempts');
  let sets = [];
  let current = null;     // the set shown
  let shown = null;       // the attempt whose change is shown: {n, diff}
  const ticked = {};      // n -> Set of hunk ids
  let timer = null;
  let alive = true;

  async function load() {
    const project = opts.project();
    if (!project) { sets = []; paint(); return; }
    try {
      const got = await api(`/api/code/attempts?project=${encodeURIComponent(project)}`);
      sets = got.sets || [];
    } catch (e) {
      status(e.message, 'error');
    }
    if (current) current = sets.find((x) => x.id === current.id) || null;
    if (!current) current = sets[0] || null;
    paint();
    schedule();
  }

  function schedule() {
    clearTimeout(timer);
    timer = null;
    const busy = current && current.attempts.some((a) => BUSY.has(a.state));
    if (busy && alive && node.isConnected) timer = setTimeout(load, POLL_MS);
  }

  function paint() {
    node.textContent = '';
    const head = el('div', 'cde-att-head');
    head.appendChild(el('h3', 'cde-att-t', 'Attempts'));
    head.appendChild(btn('Try several ways…', () => start(), 'cde-btn-primary'));
    head.appendChild(btn('Check again', () => load()));
    node.appendChild(head);
    if (!opts.project()) { node.appendChild(el('p', 'cde-att-s', 'Open a project first.')); return; }
    if (!current) {
      node.appendChild(el('p', 'cde-att-s', 'Give one task to two to four agents, each on its own model and its own copy of the project, and keep the best result, or the best parts of several. They keep working with this window closed.'));
      return;
    }
    if (sets.length > 1) {
      const pick = el('select', 'cde-input cde-att-sets');
      pick.setAttribute('aria-label', 'Set of attempts');
      for (const x of sets) {
        const o = el('option', '', x.prompt.slice(0, 80));
        o.value = x.id;
        pick.appendChild(o);
      }
      pick.value = current.id;
      pick.addEventListener('change', () => { current = sets.find((x) => x.id === pick.value); shown = null; paint(); schedule(); });
      head.appendChild(pick);
    }
    node.appendChild(el('p', 'cde-att-task', current.prompt));
    const from = `From ${current.base_branch || 'the commit'} at ${String(current.base).slice(0, 8)}.`;
    node.appendChild(el('p', 'cde-att-s', current.dirty ? `${from} Changes you had not committed then are not in them.` : from));
    const row = el('div', 'cde-att-row');
    for (const a of current.attempts) row.appendChild(card(a));
    node.appendChild(row);
    const acts = el('div', 'cde-att-acts');
    const count = Object.values(ticked).reduce((s, ids) => s + ids.size, 0);
    const take = btn(count ? `Take ${count} ticked hunk${count === 1 ? '' : 's'}` : 'Take ticked hunks', () => takeTicked(), 'cde-btn-primary');
    take.disabled = !count;
    acts.appendChild(take);
    acts.appendChild(btn('Drop the whole set', () => dropAll(), 'cde-btn-danger'));
    node.appendChild(acts);
    if (shown) node.appendChild(diffView());
  }

  function card(a) {
    const box = el('div', `cde-att-card${shown && shown.n === a.n ? ' is-on' : ''}`);
    const top = el('div', 'cde-att-card-h');
    top.appendChild(el('span', 'cde-att-n', `Attempt ${a.n}`));
    top.appendChild(el('span', `cde-att-state is-${a.state}`, a.state_words || a.state));
    box.appendChild(top);
    box.appendChild(el('p', 'cde-att-model', a.model));
    if (a.question) box.appendChild(el('p', 'cde-att-q', a.question));
    box.appendChild(el('p', 'cde-att-size', sizeOf(a)));
    box.appendChild(el('p', `cde-att-tests${a.tests && a.tests.counts && a.tests.counts.failed ? ' is-bad' : ''}`, testsOf(a)));
    if (a.taken) box.appendChild(el('p', 'cde-att-taken', 'Taken into the project.'));
    if (a.published && a.published.url) {
      const link = el('a', 'cde-att-pr', `Draft pull request${a.published.number ? ` #${a.published.number}` : ''}`);
      link.href = a.published.url;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      box.appendChild(link);
    }
    const acts = el('div', 'cde-att-card-acts');
    acts.appendChild(btn('Show the change', () => show(a.n)));
    acts.appendChild(btn('Run its tests', () => test(a.n)));
    const all = btn('Take all of it', () => takeWhole(a), 'cde-btn-primary');
    all.disabled = !a.file_count;
    acts.appendChild(all);
    if (!a.published) acts.appendChild(btn('Draft pull request…', () => publish(a)));
    acts.appendChild(btn('Drop', () => drop(a), 'cde-btn-danger'));
    box.appendChild(acts);
    return box;
  }

  function diffView() {
    const wrap = el('div', 'cde-att-diff');
    wrap.appendChild(el('h4', 'cde-att-dt', `Attempt ${shown.n}'s change`));
    if (shown.truncated) wrap.appendChild(el('p', 'cde-att-s', 'This change is too large to show whole; its branch holds all of it.'));
    if (!shown.diff.length) wrap.appendChild(el('p', 'cde-att-s', 'No change yet.'));
    const mine = ticked[shown.n] || (ticked[shown.n] = new Set());
    for (const f of shown.diff) {
      const file = el('div', 'cde-att-file');
      const name = btn(f.path, () => opts.open(f.path), 'cde-att-path');
      name.title = `Open ${f.path} as it is in the project`;
      file.appendChild(name);
      if (f.binary) file.appendChild(el('p', 'cde-att-s', 'A binary file: take it with the whole attempt.'));
      for (const h of f.hunks) {
        const hunk = el('div', 'cde-att-hunk');
        const lab = el('label', 'cde-att-hh');
        const box = document.createElement('input');
        box.type = 'checkbox';
        box.checked = mine.has(h.id);
        box.addEventListener('change', () => { if (box.checked) mine.add(h.id); else mine.delete(h.id); paint(); });
        lab.append(box, el('code', '', h.header));
        hunk.appendChild(lab);
        const pre = el('pre', 'cde-att-lines');
        for (const line of h.lines.slice(0, 400)) {
          pre.appendChild(el('span', line[0] === '+' ? 'is-add' : line[0] === '-' ? 'is-del' : '', `${line}\n`));
        }
        if (h.lines.length > 400) pre.appendChild(el('span', 'cde-att-more', `${h.lines.length - 400} more lines\n`));
        hunk.appendChild(pre);
        file.appendChild(hunk);
      }
      wrap.appendChild(file);
    }
    return wrap;
  }

  async function show(n) {
    if (!current) return;
    try {
      const got = await api(`/api/code/attempts/diff?project=${encodeURIComponent(opts.project())}&set=${current.id}&n=${n}`);
      shown = { n, diff: got.diff || [], truncated: !!got.truncated };
      paint();
    } catch (e) { status(e.message, 'error'); }
  }

  async function test(n) {
    status(`Running attempt ${n}'s tests…`);
    try {
      await api('/api/code/attempts/test', { method: 'POST', body: { project: opts.project(), set: current.id, n } });
      status(`Attempt ${n}'s tests ran.`);
    } catch (e) { status(e.message, 'error'); }
    await load();
  }

  async function take(picks, words) {
    try {
      const got = await api('/api/code/attempts/take', { method: 'POST', body: { project: opts.project(), set: current.id, picks } });
      status(`${words} Undo takes it back out.`);
      for (const k of Object.keys(ticked)) ticked[k].clear();
      if (opts.changed) opts.changed(got);
    } catch (e) { status(e.message, 'error'); }
    await load();
  }

  async function takeWhole(a) {
    const ok = await opts.confirm({ title: `Take attempt ${a.n}'s whole change?`,
      text: `${sizeOf(a)}, applied to the project now. A checkpoint is kept first, so it can be undone.`, yes: 'Take it' });
    if (ok) await take(picksFrom(null, a.n), `Attempt ${a.n}'s change is in the project.`);
  }

  async function takeTicked() {
    const picks = picksFrom(ticked);
    if (!Object.keys(picks).length) return;
    await take(picks, 'The ticked hunks are in the project.');
  }

  async function publish(a) {
    const got = await opts.dialog({
      title: `Open a draft pull request for attempt ${a.n}?`,
      text: `Its change is committed on ${a.branch} with your Git name, the branch is pushed, and a draft pull request is opened into ${current.base_branch || 'the branch it started from'}.`,
      fields: [{ name: 'title', label: 'Title', value: current.prompt.split('\n')[0].slice(0, 70) }],
      buttons: [{ id: 'go', label: 'Push and open it', primary: true }, { id: 'no', label: 'Cancel' }],
    });
    if (!got || got.button !== 'go') return;
    status(`Pushing ${a.branch}…`);
    try {
      const done = await api('/api/code/attempts/publish', { method: 'POST', body: { project: opts.project(), set: current.id, n: a.n, title: got.values.title } });
      status(done.url ? `Draft pull request opened: ${done.url}` : 'Draft pull request opened.');
    } catch (e) { status(e.message, 'error'); }
    await load();
  }

  async function drop(a) {
    const ok = await opts.confirm({ title: `Drop attempt ${a.n}?`,
      text: a.published ? 'Its folder goes; its branch stays, since its pull request needs it.' : 'Its folder, its change and its branch go. This can\'t be undone.',
      yes: 'Drop it', danger: true });
    if (!ok) return;
    try { await api('/api/code/attempts/drop', { method: 'POST', body: { project: opts.project(), set: current.id, n: a.n } }); } catch (e) { status(e.message, 'error'); }
    if (shown && shown.n === a.n) shown = null;
    delete ticked[a.n];
    await load();
  }

  async function dropAll() {
    const ok = await opts.confirm({ title: 'Drop the whole set?', text: 'Every attempt\'s folder, change and branch go (a published one keeps its branch). This can\'t be undone.', yes: 'Drop them', danger: true });
    if (!ok) return;
    try { await api('/api/code/attempts/drop', { method: 'POST', body: { project: opts.project(), set: current.id } }); } catch (e) { status(e.message, 'error'); }
    current = null;
    shown = null;
    await load();
  }

  /** "Try several ways…": the task, and a model for each attempt. */
  async function start() {
    if (!opts.project()) { status('Open a project first.', 'error'); return; }
    const models = (opts.models() || []).filter((m) => m && m.model);
    if (!models.length) { status('Pick a model for the agent first.', 'error'); return; }
    const here = opts.model();
    const box = el('div', 'cde-att-start');
    const task = document.createElement('textarea');
    task.className = 'cde-input cde-att-task-in';
    task.rows = 5;
    task.placeholder = 'What the attempts are to do';
    task.setAttribute('aria-label', 'The task');
    box.appendChild(task);
    const picks = [];
    for (let i = 0; i < 4; i += 1) {
      const lab = el('label', 'cde-field');
      lab.appendChild(el('span', 'cde-field-l', `Attempt ${i + 1}`));
      const sel = el('select', 'cde-input');
      if (i >= 2) { const none = el('option', '', 'None'); none.value = ''; sel.appendChild(none); }
      for (const m of models) {
        const o = el('option', '', m.label || m.model);
        o.value = m.model;
        sel.appendChild(o);
      }
      // The chat's own model first, then the next one the person has.
      const first = (here && here.model) || models[0].model;
      const second = (models.find((m) => m.model !== first) || models[0]).model;
      sel.value = i === 0 ? first : i === 1 ? second : '';
      lab.appendChild(sel);
      box.appendChild(lab);
      picks.push(sel);
    }
    box.appendChild(el('p', 'cde-dialog-s', 'Each attempt works in its own git worktree beside the project, from your last commit, and keeps going if you close this window. Models billed by use are charged for each attempt.'));
    setTimeout(() => task.focus(), 0);
    const got = await opts.dialog({ title: 'Try several ways', node: box, wide: true,
      buttons: [{ id: 'go', label: 'Start the attempts', primary: true }, { id: 'no', label: 'Cancel' }] });
    if (!got || got.button !== 'go') return;
    const chosen = picks.map((s) => s.value).filter(Boolean);
    if (!task.value.trim()) { status('Say what the attempts are to do.', 'error'); return; }
    if (chosen.length < 2) { status('Pick a model for at least two attempts.', 'error'); return; }
    status('Starting the attempts…');
    try {
      const session = await opts.leadSession(task.value.trim());
      const res = await api('/api/code/attempts', { method: 'POST', body: { project: opts.project(), prompt: task.value.trim(), models: chosen, session } });
      current = res.set;
      shown = null;
      const off = (res.started || []).filter((x) => !x).length;
      status(off ? `${chosen.length - off} of ${chosen.length} attempts started; the others say why on their cards.` : `${chosen.length} attempts started.`);
    } catch (e) { status(e.message, 'error'); return; }
    await load();
  }

  return {
    node,
    load,
    start,
    dispose() { alive = false; clearTimeout(timer); },
  };
}
