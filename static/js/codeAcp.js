// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Outside agents in the Code window (`code-ide` P9, `B2329`).
//
// OpenCode, Claude Agent, Codex, Goose, Gemini CLI or OpenHands, run in the
// person's workstation, in the open project, over the Agent Client Protocol
// (`src/code_acp.py`). They are picked in the Code chat's agent menu, under
// "In your workstation". Their file access and every permission they ask for
// go to the person's own gate; what the gate holds is Pantheon's own approval
// card here (`renderAskUserCard`), with its three answers and, where the
// person's rung keeps rules, its "stop asking" chooser. A checkpoint is taken
// before each message, so its changes can be undone from the Changes view.

const POLL_MS = 20000;
export const ACP_PREFIX = 'acp:';

function _el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null && text !== '') node.textContent = String(text);
  return node;
}

/** Whether a value of the agent menu names an outside agent. */
export function isAcpValue(value) {
  return String(value || '').startsWith(ACP_PREFIX);
}

/** The outside agents for the agent menu: those the workstation has, then the
 *  rest, which say how to add them and cannot be picked. Pure. */
export function acpOptions(list) {
  const out = [];
  for (const a of Array.isArray(list) ? list : []) {
    if (!a || !a.id || !a.name) continue;
    out.push({
      value: ACP_PREFIX + a.id,
      label: a.found ? a.name : `${a.name} (not installed)`,
      disabled: !a.found,
      title: a.found
        ? `${a.name}, in your workstation. Its file changes and the steps it asks about wait for your approval, as Pantheon’s agent’s do.`
        : `Your workstation has no ${a.name}. Run ${a.install} in the terminal to add it.`,
    });
  }
  return out.sort((x, y) => Number(x.disabled) - Number(y.disabled));
}

/**
 * The log as the person reads it, from the session's events. Pure, so a test
 * can read it: consecutive text of one kind is one item, a tool call is one
 * item that its updates change, a plan replaces the last plan.
 */
export function foldEvents(events, into) {
  const items = into ? into.items : [];
  const tools = into ? into.tools : new Map();
  for (const e of Array.isArray(events) ? events : []) {
    if (!e || typeof e !== 'object') continue;
    const last = items[items.length - 1];
    if (e.type === 'text') {
      const kind = e.role === 'user' ? 'user' : e.role === 'thought' ? 'thought' : 'agent';
      if (kind !== 'user' && last && last.kind === kind) last.text += e.text;
      else items.push({ kind, text: String(e.text || '') });
    } else if (e.type === 'tool') {
      const known = e.id && tools.get(e.id);
      if (known) {
        for (const k of ['title', 'kind', 'status', 'paths']) if (e[k] !== undefined) known[k] = e[k];
      } else {
        const item = { kind: 'tool', id: e.id || '', title: e.title || 'A step', tool: e.kind || '', status: e.status || 'pending', paths: e.paths || [] };
        items.push(item);
        if (e.id) tools.set(e.id, item);
      }
    } else if (e.type === 'plan') {
      const at = items.findIndex((i) => i.kind === 'plan');
      if (at >= 0) items.splice(at, 1);
      items.push({ kind: 'plan', entries: Array.isArray(e.entries) ? e.entries : [] });
    } else if (e.type === 'ask') {
      items.push({ kind: 'ask', ask: e.ask || {}, answer: '' });
    } else if (e.type === 'answered') {
      const it = items.find((i) => i.kind === 'ask' && i.ask && i.ask.id === e.id);
      if (it) it.answer = e.answer || 'cancelled';
    } else if (e.type === 'refused') {
      items.push({ kind: 'note', tone: 'refused', text: `Not allowed: ${e.title || 'a step'}. ${e.text || ''}`.trim() });
    } else if (e.type === 'wrote') {
      items.push({ kind: 'note', tone: 'wrote', text: `Wrote ${e.path}` });
    } else if (e.type === 'error') {
      items.push({ kind: 'note', tone: 'error', text: String(e.text || '') });
    } else if (e.type === 'ended') {
      items.push({ kind: 'note', tone: 'ended', text: String(e.text || '') });
    } else if (e.type === 'ready') {
      items.push({ kind: 'note', tone: 'ready', text: `${e.name} is ready in this project.` });
    }
  }
  return { items, tools };
}

/** The words for how a card was answered. */
export function answerWords(answer) {
  return {
    allow: 'Allowed once',
    allow_turn: 'Allowed for this task',
    allow_session: 'Allowed for this chat',
    reject: 'Not allowed',
    cancelled: 'Withdrawn',
  }[answer] || '';
}

/** Pantheon's card answers, as the outside agent's session takes them. */
const _ANSWER_OF = Object.freeze({ approve_task: 'allow_turn', approve: 'allow_session', deny: 'reject' });

/** The session's answer for a decision on Pantheon's card, or '' for none. */
export function answerOf(decision) {
  return _ANSWER_OF[String(decision || '').toLowerCase()] || '';
}

/**
 * An outside agent's question as Pantheon's own approval card draws it: the
 * gate's sentence as the reason, the step it was judged as (tool and sealed
 * content) as the action, and Pantheon's three answers. Pure.
 */
export function askPayload(ask, agentName) {
  const a = ask || {};
  const who = String(agentName || 'The outside agent');
  return {
    kind: 'tool_approval',
    approval_id: String(a.id || ''),
    question: `${who}: ${a.title || 'a step waits for you'}`,
    description: String(a.sentence || ''),
    options: [
      { label: 'Allow for this task', value: 'approve_task' },
      { label: 'Allow for this chat', value: 'approve' },
      { label: 'Deny', value: 'deny' },
    ],
    action: {
      tool: String(a.tool || a.kind || 'step'),
      content: String(a.content || a.detail || ''),
      workspace: a.workspace || null,
    },
  };
}

/**
 * The view. `api(url, init)` is the window's fetch; `project()` the open
 * folder; `status(text, tone)`; `filesChanged()` after the agent writes;
 * `onState(state)` when it starts or stops working.
 * Answers `{ node, use(agentId), send(text), cancel(), stop(), busy(), active() }`.
 */
export function acpView({ api, project, status, filesChanged, drawCard, onState = () => {}, handed = () => {} }) {
  const node = _el('div', 'cde-acp');
  node.hidden = true;
  node.setAttribute('role', 'log');
  node.setAttribute('aria-live', 'polite');
  // `B2522`: busy while the agent works, so its reply is read once it is done.
  const _said = (st) => {
    if (st === 'working') node.setAttribute('aria-busy', 'true');
    else node.removeAttribute('aria-busy');
    onState(st);
  };
  let _agent = '';
  let _sid = '';
  let _since = 0;
  let _state = '';
  let _gen = 0;
  let _model = foldEvents([]);
  let _turns = 0;
  let _name = '';
  const _cards = new Map();   // ask id -> its drawn card, kept across repaints

  function paint() {
    node.textContent = '';
    if (!_model.items.length) {
      node.appendChild(_el('p', 'cde-chat-empty', _sid ? 'Starting…' : 'Send a message to start the agent in this project.'));
    }
    for (const it of _model.items) node.appendChild(_item(it));
    node.scrollTop = node.scrollHeight;
  }

  function _item(it) {
    if (it.kind === 'user' || it.kind === 'agent' || it.kind === 'thought') {
      const b = _el('div', `cde-msg cde-msg-${it.kind === 'user' ? 'user' : 'assistant'}${it.kind === 'thought' ? ' cde-acp-thought' : ''}`);
      b.appendChild(_el('p', 'cde-msg-t', it.text));
      return b;
    }
    if (it.kind === 'tool') {
      const row = _el('div', `cde-acp-tool is-${it.status}`);
      row.appendChild(_el('span', 'cde-acp-tool-title', it.title));
      if (it.paths && it.paths.length) row.appendChild(_el('span', 'cde-acp-tool-paths', it.paths.join(', ')));
      row.appendChild(_el('span', 'cde-acp-tool-status', it.status.replace('_', ' ')));
      return row;
    }
    if (it.kind === 'plan') {
      const ul = _el('ul', 'cde-acp-plan');
      for (const e of it.entries) ul.appendChild(_el('li', `is-${e.status || 'pending'}`, e.content));
      return ul;
    }
    if (it.kind === 'ask') return _card(it);
    return _el('p', `cde-acp-note is-${it.tone}`, it.text);
  }

  function _card(it) {
    const a = it.ask || {};
    if (it.answer) {
      _cards.delete(a.id);
      const done = _el('div', 'cde-acp-asked');
      done.appendChild(_el('span', 'cde-acp-asked-title', a.title || 'A step'));
      done.appendChild(_el('span', `cde-acp-asked-answer is-${it.answer}`, answerWords(it.answer)));
      return done;
    }
    // One root per question, so Pantheon's card (which clears its root of
    // other cards) keeps to its own; drawn once, so a repaint does not undo a
    // choice the person is part-way through.
    if (_cards.has(a.id)) return _cards.get(a.id);
    const root = _el('div', 'cde-acp-ask');
    const sid = _sid;
    drawCard(askPayload(a, _name), {
      root,
      onSubmit: (d) => {
        const answer = d && d.kind === 'tool_approval' ? answerOf(d.decision) : '';
        if (!answer) return false;
        api('/api/code/acp/answer', { method: 'POST', body: { session: sid, ask: a.id, answer } })
          .catch((e) => {
            status(e.message, 'error');
            _cards.delete(a.id);
            paint();   // drawn again, so it can be answered again
          });
        return true;
      },
    });
    _cards.set(a.id, root);
    return root;
  }

  async function _poll(mine) {
    while (mine === _gen && _sid) {
      let got;
      try {
        got = await api(`/api/code/acp/poll?session=${encodeURIComponent(_sid)}&since=${_since}&wait_ms=${POLL_MS}`);
      } catch (e) {
        if (mine !== _gen) return;
        status(e.message, 'error');
        _sid = '';
        _state = 'ended';
        return;
      }
      if (mine !== _gen) return;
      const events = (got && got.events) || [];
      _model = foldEvents(events, _model);
      _since = (got && got.next) || _since;
      const was = _state;
      _state = (got && got.session && got.session.status) || _state;
      if (_state !== was) _said(_state);
      const ready = events.find((e) => e.type === 'ready');
      if (ready && ready.name) _name = ready.name;
      // `B2441`: the files it wrote, so the tree, Watch and the pending list follow them.
      const wrote = events.filter((e) => e.type === 'wrote' && e.path).map((e) => e.path);
      // `changed` (`B2943`): it changed files with its own tools that were on the list already.
      const more = events.some((e) => e.type === 'changed');
      if (more || events.some((e) => e.type === 'wrote')) filesChanged(!more && wrote.length ? wrote : null);
      if (events.length) paint();
      if (_state === 'ended') { _sid = ''; _said(''); return; }
    }
  }

  async function _start() {
    const got = await api('/api/code/acp/start', { method: 'POST', body: { project: project(), agent: _agent } });
    _sid = got.session.id;
    _state = got.session.status;
    _since = 0;
    _turns = 0;
    _name = (got.session && got.session.name) || '';
    _cards.clear();
    _model = foldEvents([]);
    const mine = ++_gen;
    _poll(mine);
  }

  /** Show this outside agent (or none, with ''). A different one stops the last. */
  async function use(agentId) {
    if (agentId === _agent) { node.hidden = !agentId; return; }
    await stop();
    _agent = agentId || '';
    _model = foldEvents([]);
    node.hidden = !_agent;
    paint();
  }

  async function send(text) {
    if (!_agent) return false;
    if (!_sid) {
      try { await _start(); } catch (e) { status(e.message, 'error'); return false; }
    }
    _turns += 1;
    try {
      await api('/api/code/checkpoints', { method: 'POST', body: { project: project(), session: `acp-${_sid}`, message: _turns, label: String(text).slice(0, 60) } });
    } catch (e) {
      status(`No checkpoint for this message (${e.message}), so it cannot be undone from here.`, 'warn');
    }
    try {
      const got = await api('/api/code/acp/prompt', { method: 'POST', body: { session: _sid, text } });
      if (got && got.handed) handed(text, got.handed);     // `B3011`
      if (got && got.handed && got.handed.gone) return true;
      _state = 'working';
      _said(_state);
    } catch (e) {
      status(e.message, 'error');
      return false;
    }
    return true;
  }

  async function cancel() {
    if (!_sid) return;
    try { await api('/api/code/acp/cancel', { method: 'POST', body: { session: _sid } }); } catch (e) { status(e.message, 'error'); }
  }

  async function stop() {
    const sid = _sid;
    ++_gen;
    _sid = '';
    _state = '';
    _said('');
    if (!sid) return;
    try { await api('/api/code/acp/stop', { method: 'POST', body: { session: sid } }); } catch (_) { /* gone already */ }
  }

  return {
    node,
    use,
    send,
    cancel,
    stop,
    busy: () => _state === 'working',
    active: () => !!_agent,
    agent: () => _agent,
    /** `B2441`: where this agent's own checkpoints are, for the chat's Undo. */
    marks: () => ({ session: _sid ? `acp-${_sid}` : '', turns: _sid ? _turns : 0, busy: _state === 'working', name: _name }),
  };
}

/** The outside agents the open project's workstation has, for the menu. */
export async function loadAcpAgents(api, project) {
  if (!project) return [];
  try {
    const got = await api(`/api/code/acp/agents?project=${encodeURIComponent(project)}`);
    return (got && got.agents) || [];
  } catch (_) {
    return [];   // no workstation, no outside agents: Pantheon's own still answers
  }
}

export default { acpView, acpOptions, foldEvents, answerWords, answerOf, askPayload, isAcpValue, loadAcpAgents, ACP_PREFIX };
