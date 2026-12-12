// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Who is working where (`code-ide` P11, `B2331`): the strip under the Code
// window's status line. Each agent at work in the project gets a chip (the
// Code chat's agent, its sub-tasks, an outside agent in the workstation, the
// leads of Apollo goals bound to the project) with what it is doing; a file an
// agent wrote in the last few seconds gets a badge on its tab, and the reload
// line names the agent. Everything comes from `/api/code/presence`, which
// reads the project's checkpoints and the person's own rows; nothing here
// writes but the goal binding, which the person picks.
//
// No server string is parsed as HTML: text goes in as `textContent`.

/** How often the strip is read while the window shows a project, in ms. */
export const POLL_MS = 5000;

const KIND_WORDS = { writer: 'Writing', subtask: 'Sub-task', lead: 'Apollo', outside: 'In your workstation' };

/** The chips for a `/api/code/presence` answer: `{ name, doing, kind, active,
 *  title }` each, the ones at work first. An agent that only wrote a while
 *  ago is left out once something else is at work. */
export function stripItems(got) {
  const rows = (got && Array.isArray(got.working) ? got.working : []).filter((w) => w && w.name);
  const busy = rows.some((w) => w.active);
  const out = [];
  // `B2565`: the other people with a file of a shared project open, first.
  for (const p of (got && Array.isArray(got.people) ? got.people : [])) {
    if (!p || !p.name || p.you) continue;
    const files = Array.isArray(p.files) ? p.files.map(String) : [];
    const doing = files.length ? `has ${files[0]} open${files.length > 1 ? ` and ${files.length - 1} more` : ''}` : '';
    out.push({ name: String(p.name), doing, kind: 'person', active: true,
      title: `Person: ${p.name}${doing ? `, ${doing}` : ''}` });
  }
  for (const w of rows) {
    if (w.kind === 'writer' && !w.active && busy) continue;
    const doing = String(w.doing || '').trim();
    const state = w.state && w.kind !== 'writer' ? ` (${w.state})` : '';
    out.push({
      name: String(w.name),
      doing,
      kind: String(w.kind || ''),
      active: !!w.active,
      title: `${KIND_WORDS[w.kind] || 'Agent'}: ${w.name}${doing ? `, ${doing}` : ''}${state}`,
    });
  }
  out.sort((a, b) => Number(b.active) - Number(a.active) || Number(b.kind === 'person') - Number(a.kind === 'person'));
  return out;
}

/** The agent that just wrote `path`, or ''. */
export function writerOf(got, path) {
  const w = got && got.writing;
  return (w && typeof w === 'object' && typeof w[path] === 'string') ? w[path] : '';
}

/**
 * The strip. `opts`: `api(path, init)`, `project()`, `onChange(got)` (called
 * after each read, so the window can badge its tabs), `status(text, tone)`,
 * `dialog(spec)` (the window's own dialog).
 */
export function createPresence(opts) {
  const node = document.createElement('div');
  node.className = 'cde-presence';
  node.setAttribute('role', 'region');   // `B2522`: a name needs a role to be read
  node.setAttribute('aria-label', 'Who is working in this project');
  node.hidden = true;
  const chips = document.createElement('ul');
  chips.className = 'cde-presence-list';
  const goalBtn = document.createElement('button');
  goalBtn.type = 'button';
  goalBtn.className = 'cde-btn cde-presence-goal';
  goalBtn.textContent = 'Bring a goal here';
  goalBtn.title = 'Bind one of your Apollo goals to this project: its leads work here, and every change they make can be reviewed and undone';
  goalBtn.addEventListener('click', () => _bind());
  node.append(chips, goalBtn);

  let _got = { working: [], writing: {} };
  let _gen = 0;
  let _timer = 0;

  function _paint() {
    chips.textContent = '';
    for (const it of stripItems(_got)) {
      const li = document.createElement('li');
      li.className = `cde-presence-chip cde-presence-${it.kind}${it.active ? ' is-active' : ''}`;
      li.title = it.title;
      const dot = document.createElement('span');
      dot.className = 'cde-presence-dot';
      const name = document.createElement('span');
      name.className = 'cde-presence-name';
      name.textContent = it.name;
      const doing = document.createElement('span');
      doing.className = 'cde-presence-doing';
      doing.textContent = it.doing;
      li.append(dot, name, doing);
      chips.appendChild(li);
    }
    node.hidden = !opts.project();
  }

  async function refresh() {
    const project = opts.project();
    if (!project) { _got = { working: [], writing: {} }; _paint(); return _got; }
    try {
      const got = await opts.api(`/api/code/presence?project=${encodeURIComponent(project)}`);
      if (project !== opts.project()) return _got;
      _got = got || { working: [], writing: {} };
    } catch (_e) {
      return _got;   // nothing to show is the same as before: the strip keeps its last answer
    }
    _paint();
    opts.onChange(_got);
    return _got;
  }

  function start() {
    stop();
    const gen = ++_gen;
    const tick = async () => {
      if (gen !== _gen) return;
      if (!document.hidden) await refresh();
      if (gen === _gen) _timer = setTimeout(tick, POLL_MS);
    };
    tick();
  }

  function stop() {
    ++_gen;
    clearTimeout(_timer);
    _timer = 0;
  }

  async function _bind() {
    const project = opts.project();
    if (!project) return;
    let got;
    try {
      got = await opts.api(`/api/code/goals?project=${encodeURIComponent(project)}`);
    } catch (e) {
      opts.status(e.message, 'error');
      return;
    }
    const pick = document.createElement('select');
    pick.className = 'cde-input';
    pick.setAttribute('aria-label', 'Goal');
    for (const g of got.open || []) {
      const o = document.createElement('option');
      o.value = g.goal;
      o.textContent = g.title;
      pick.appendChild(o);
    }
    const bound = got.bound || [];
    const unbind = document.createElement('ul');
    unbind.className = 'cde-presence-bound';
    for (const g of bound) {
      const li = document.createElement('li');
      li.textContent = `${g.title} (${g.state_words})`;
      const x = document.createElement('button');
      x.type = 'button';
      x.className = 'cde-btn';
      x.textContent = 'Let go';
      x.addEventListener('click', async () => {
        try {
          await opts.api('/api/code/goals/unbind', { method: 'POST', body: { goal: g.goal } });
          li.remove();
          opts.status(`“${g.title}” no longer works in this project.`, 'ok');
          refresh();
        } catch (e) { opts.status(e.message, 'error'); }
      });
      li.appendChild(x);
      unbind.appendChild(li);
    }
    const box = document.createElement('div');
    if (bound.length) box.appendChild(unbind);
    if ((got.open || []).length) box.appendChild(pick);
    const choice = await opts.dialog({
      title: 'Bring a goal here',
      text: (got.open || []).length
        ? 'Its lead and teammates work in this project from their next run. Each change they make is a checkpoint you can review and undo here.'
        : 'You have no open Apollo goal to bring here. Ask Apollo for one first.',
      node: box,
      buttons: (got.open || []).length
        ? [{ id: 'bind', label: 'Bring it here', primary: true }, { id: 'cancel', label: 'Cancel' }]
        : [{ id: 'cancel', label: 'Close' }],
    });
    if (!choice || choice.button !== 'bind' || !pick.value) return;
    try {
      const done = await opts.api('/api/code/goals/bind', { method: 'POST', body: { goal: pick.value, project } });
      opts.status(`“${done.title}” now works in this project.`, 'ok');
      refresh();
    } catch (e) {
      opts.status(e.message, 'error');
    }
  }

  return {
    node,
    refresh,
    start,
    stop,
    writer: (path) => writerOf(_got, path),
    destroy: () => { stop(); node.remove(); },
  };
}

export default { createPresence, stripItems, writerOf, POLL_MS };
