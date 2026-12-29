// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/tasks/scheduleKinds.js
//
// `B3021`. One form for everything the scheduler runs. A prompt, a research
// question and an action were made in the Tasks form; an agent in the Agents
// hall; a workflow in the Workbench; Apollo's briefings and check-ins in
// Apollo's pane. All of them end up on one scheduler. The last three are kinds
// of the Tasks form now (`taskFields.js`, `moreKinds`), and each is drawn by
// the module that already owned it: the summon form (`agentsWindow.js`), the
// workflow API (`workflowApi.js`) and the check-ins (`apolloPane.js`). There is
// no second copy of any of their rules here, and their own pages still work.

import { toolShown } from '../ui_visibility.js';

const _icon = (inner) => '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" '
  + `stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-1px;margin-right:4px;" aria-hidden="true">${inner}</svg>`;
const AGENT_ICON = _icon('<rect x="4" y="8" width="16" height="12" rx="3"/><path d="M12 4v4"/><path d="M9 13h.01M15 13h.01"/>');
const FLOW_ICON = _icon('<rect x="3" y="3" width="7" height="6" rx="1.5"/><rect x="14" y="15" width="7" height="6" rx="1.5"/><path d="M6.5 9v5a3 3 0 0 0 3 3H14"/>');
const CHECK_ICON = _icon('<circle cx="12" cy="12" r="4"/><path d="M12 3v2M12 19v2M3 12h2M19 12h2"/>');

/** How many agents the picker shows before the person types. */
export const PICK_MAX = 8;

function _el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text) n.textContent = text;
  return n;
}

function _field(label, input) {
  const wrap = _el('label', 'task-form-label task-more-field');
  wrap.appendChild(_el('span', '', label));
  input.classList.add('task-form-input');
  wrap.appendChild(input);
  return wrap;
}

function _btn(text, onClick, main = false) {
  const b = _el('button', `memory-toolbar-btn${main ? ' active' : ''}`, text);
  b.type = 'button';
  b.addEventListener('click', onClick);
  return b;
}

const _zone = () => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || undefined; } catch (_) { return undefined; } };

/** An agent on its own schedule: find one, fill in what it asks for, summon. */
function mountAgent(host, { say, done, cancel, load }) {
  let alive = true;
  let data = null;
  host.textContent = 'Loading the agents…';
  const say_ = _el('p', 'task-more-say');
  say_.setAttribute('role', 'status');
  const told = (text, { error = false } = {}) => {
    say_.textContent = text || '';
    say_.classList.toggle('task-more-refused', !!error);
  };

  function pick(mods) {
    host.replaceChildren();
    const find = _el('input');
    find.type = 'search';
    find.placeholder = 'What should it do? e.g. invoices, backups, sales';
    const list = _el('ul', 'task-more-agents');
    const draw = () => {
      list.replaceChildren();
      const found = mods.win.filterAgents(data.agents || [], find.value, '');
      for (const a of found.slice(0, PICK_MAX)) {
        const li = _el('li');
        const b = _el('button', 'task-more-agent');
        b.type = 'button';
        b.append(_el('span', 'task-more-agent-name', a.name), _el('span', 'task-more-agent-tag', a.tagline));
        b.addEventListener('click', () => { chosen(mods, a.id); });
        li.appendChild(b);
        list.appendChild(li);
      }
      if (!found.length) list.appendChild(_el('li', 'task-form-hint', 'No agent matches. Try another word, or open Agents to make one.'));
      else if (found.length > PICK_MAX) list.appendChild(_el('li', 'task-form-hint', `${found.length - PICK_MAX} more. Type to narrow it down.`));
    };
    find.addEventListener('input', draw);
    const row = _el('div', 'task-form-actions');
    row.append(_btn('Cancel', cancel));
    host.append(_field('Which agent', find), list, say_, row);
    draw();
  }

  async function chosen(mods, id) {
    told('');
    const res = await mods.api.getAgent(id);
    if (!alive) return;
    if (!res.ok) { told(res.refusal.sentence, { error: true }); return; }
    const a = res.data;
    host.replaceChildren();
    const head = _el('div', 'task-more-agent-head');
    head.append(_el('strong', '', a.name), _el('span', 'task-form-hint', a.tagline));
    if (a.starts_on) head.appendChild(_el('span', 'task-form-hint', `Starts on ${a.starts_on}.`));
    const may = _el('details', 'task-more-may');
    may.append(_el('summary', '', 'What it may do'), mods.win.whatItMayDo(a));
    // The agent's own page says this in full; here, enough not to be surprised.
    const lacks = (a.lacking || []).length || ((a.needs_check && a.needs_check.short) || []).length;
    if (lacks) head.appendChild(_el('span', 'task-form-hint task-more-lacks', 'Your account or your model is missing something it uses, so it may not finish every step. Read about it below.'));
    const form = mods.win.buildSummonForm(a, {
      projects: data.projects || [], alive: () => alive, say: told,
      summoned: (hire) => { say(`${hire.name} is summoned.${hire.starts_on ? ` It starts on ${hire.starts_on}.` : ''}`); done(); },
      tried: (hire) => { say(`Trying ${hire.name} once. Its report comes here when it finishes.`); done(); },
    });
    const row = _el('div', 'task-form-actions');
    row.append(_btn('Another agent', () => pick(mods)),
      _btn('Read about it', () => mods.win.openAgents({ agent: a.id })));
    host.append(head, may, form, say_, row);
  }

  load.agents().then(async (mods) => {
    const res = await mods.api.listAgents();
    if (!alive) return;
    if (!res.ok) { host.textContent = res.refusal.sentence; return; }
    data = res.data;
    pick(mods);
  }).catch(() => { if (alive) host.textContent = 'The agents did not load. Reload the page and try again.'; });
  return { destroy() { alive = false; } };
}

/** Several steps with one start. Made switched off, and opened in the
 *  Workbench, which draws it. */
function mountWorkflow(host, { say, done, cancel, load, openWorkflow, describeWorkflow }) {
  let alive = true;
  const name = _el('input');
  name.type = 'text';
  name.maxLength = 120;
  name.placeholder = 'e.g. Morning inbox summary';
  const words = _el('textarea', 'task-form-textarea');
  words.rows = 4;
  words.placeholder = 'When it starts, and each thing it does. Leave it blank to draw the steps yourself.';
  const told = _el('p', 'task-more-say');
  told.setAttribute('role', 'status');
  const row = _el('div', 'task-form-actions');
  const go = _btn('Open in the Workbench', async () => {
    const text = words.value.trim();
    if (text) { done(); describeWorkflow(text); return; }
    if (!name.value.trim()) {
      told.textContent = 'Give it a name, or say what it should do.';
      told.classList.add('task-more-refused');
      name.focus();
      return;
    }
    go.disabled = true;
    try {
      const api = await load.workflows();
      const reply = await api.createWorkflow({ name: name.value.trim(), tz: _zone() });
      if (!alive) return;
      say('Made, and switched off until you turn it on.');
      done();
      openWorkflow(reply.workflow.id);
    } catch (err) {
      if (!alive) return;
      go.disabled = false;
      told.textContent = (err && (err.sentence || err.message)) || 'The workflow was not made. Try again in a moment.';
      told.classList.add('task-more-refused');
    }
  }, true);
  row.append(_btn('Cancel', cancel), go);
  host.append(_field('Name', name), _field('Or say what it should do', words),
    _el('p', 'task-form-hint', 'Nothing runs yet. You check each step there first.'), told, row);
  return { destroy() { alive = false; } };
}

/** Apollo's briefings, check-ins and quiet hours: saved as they are changed. */
function mountCheckins(host, { load }) {
  let handle = null;
  let alive = true;
  host.textContent = 'Loading…';
  load.apollo().then((m) => { if (alive) handle = m.mountRhythm(host); })
    .catch(() => { if (alive) host.textContent = 'Apollo’s check-ins did not load. Reload the page and try again.'; });
  return { destroy() { alive = false; if (handle) handle.destroy(); } };
}

const _load = {
  agents: async () => {
    const [win, api] = await Promise.all([import('../agents/agentsWindow.js'), import('../agents/agentsApi.js')]);
    return { win, api };
  },
  workflows: async () => (await import('../workbench/workflowApi.js')).createWorkflowApi(),
  apollo: () => import('../apolloPane.js'),
};

/**
 * The kinds the Tasks form offers beside Prompt, Research and Action, for the
 * tools this person has. `opts`: `say(text)`, `done()` after something was
 * made, `cancel()`, `openWorkflow(id)`, `describeWorkflow(text)`; `load` and
 * `shown` are the tests' hooks.
 */
export function scheduleKinds(opts = {}) {
  const shown = opts.shown || toolShown;
  const ctx = { say: () => {}, done: () => {}, cancel: () => {}, openWorkflow: () => {}, describeWorkflow: () => {}, load: _load, ...opts };
  return [
    { val: 'agent', tool: 'agents', label: 'Agent', icon: AGENT_ICON, mount: (h) => mountAgent(h, ctx) },
    { val: 'workflow', tool: 'workbench', label: 'Workflow', icon: FLOW_ICON, mount: (h) => mountWorkflow(h, ctx) },
    { val: 'checkins', tool: 'assistant', label: 'Check-ins', icon: CHECK_ICON, mount: (h) => mountCheckins(h, ctx) },
  ].filter((k) => shown(k.tool));
}

export default { scheduleKinds, PICK_MAX };
