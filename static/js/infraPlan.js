// SPDX-License-Identifier: AGPL-3.0-or-later
//
// `B2727`. Apollo's plan for a change to the infrastructure, as a card and as
// marks on the drawing: every step with the way back beside it, what will be
// new, and what each step answered once it ran. The approval card in a chat,
// Apollo's pane and the Network page all draw it from here, so the yes is for
// the same words everywhere. Text nodes only: it is a consent card.

/** A plan's state, as a person reads it. */
export const STATE_WORDS = {
  waiting: 'Waiting for your yes', running: 'Running now', done: 'Done', put_back: 'Put back',
  failed: 'Not all put back', stopped: 'Stopped partway',
};
const STEP_WORDS = {
  running: 'running', done: 'done', failed: 'failed', unknown: 'not known if it ran', put_back: 'put back by the machine itself',
};

function _el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null && text !== '') n.textContent = String(text);
  return n;
}

const _list = (v) => (Array.isArray(v) ? v : []);
export const isPlan = (summary) => !!summary && summary.kind === 'infra_plan';

/** What a step's row says after it ran: `{state, word}`, or null before it. */
export function stepState(plan, n) {
  const r = _list(plan && plan.results).find((x) => x.step === n);
  if (!r) return null;
  if (r.back) return { state: r.back === 'done' ? 'back' : 'failed', word: r.back === 'done' ? 'put back' : 'could not be put back' };
  return { state: r.state === 'done' ? 'done' : r.state === 'running' ? 'running' : 'failed', word: STEP_WORDS[r.state] || r.state };
}

/** The plan as a card. `plan` is `{card, results?}`; a chat's approval has only
 *  its card. `pick(id)`, when given, is pressed on a step's thing. */
export function planCard(plan, { pick = null } = {}) {
  const card = plan.card || {};
  const box = _el('div', 'infra-plan');
  // `B2788`. What the person drew, that this is for.
  if (card.drawing) {
    const { says, touches, by_hand: byHand } = card.drawing;
    const part = (label, items, cls = '') => {
      if (!_list(items).length) return;
      const wrap = _el('div', `infra-plan-line${cls}`, label);
      const all = _el('ul', 'infra-zone-differs');
      items.forEach((words) => all.appendChild(_el('li', '', words)));
      wrap.appendChild(all);
      box.appendChild(wrap);
    };
    part('What you drew', says);
    part('What hangs on what this changes', _list(touches).length ? [touches.join(', ')] : []);
    part('Yours to do by hand, after it', byHand, ' infra-plan-note');
  }
  // `B2796`. Typed on a console: what can go down with it, and what was tested.
  if (card.console) {
    const c = card.console;
    box.appendChild(_el('p', 'infra-plan-line infra-plan-note', c.lead));
    if (_list(c.touches).length) box.appendChild(_el('p', 'infra-plan-line', `Can go down with it: ${c.touches.join(', ')}. Each is looked at before and after.`));
    if (_list(c.proof).length) {
      const wrap = _el('div', 'infra-plan-line', 'Rehearsed on the spare');
      const all = _el('ul', 'infra-zone-differs');
      c.proof.forEach((words) => all.appendChild(_el('li', '', words)));
      wrap.appendChild(all);
      box.appendChild(wrap);
    }
  }
  if (card.problem) box.appendChild(_el('p', 'infra-plan-problem', card.problem));
  if (card.root) box.appendChild(_el('p', 'infra-plan-line infra-plan-note', card.root));
  const steps = _el('ol', 'infra-plan-steps');
  _list(card.steps).forEach((s, i) => {
    const got = stepState(plan, i + 1);
    const li = _el('li', `infra-plan-step${got ? ` infra-plan-${got.state}` : ''}`);
    const head = _el('div', 'infra-plan-h');
    head.appendChild(_el('span', 'infra-plan-n', i + 1));
    const on = _el(pick && s.id ? 'button' : 'strong', 'infra-plan-on', s.on);
    if (pick && s.id) {
      on.type = 'button';
      on.addEventListener('click', () => pick(s.id));
    }
    head.append(on, _el('span', 'infra-plan-why', s.why));
    if (s.tag === 'destructive') head.appendChild(_el('span', 'infra-plan-tag', 'deletes or overwrites'));
    if (got) head.appendChild(_el('span', 'infra-plan-state', got.word));
    li.append(head, _el('code', 'infra-plan-do', s.command));
    if (s.where) li.appendChild(_el('p', 'infra-plan-line', s.where));
    if (s.undo) {
      const back = _el('p', 'infra-plan-line', 'Way back: ');
      back.appendChild(_el('code', '', s.undo));
      li.appendChild(back);
    }
    // `B2787`. What it opens between the zones the person drew.
    _list(s.paths).forEach((words) => li.appendChild(_el('p', 'infra-plan-line infra-plan-path', words)));
    if (s.note) li.appendChild(_el('p', 'infra-plan-line infra-plan-note', s.note));
    const said = _list(plan.results).find((r) => r.step === i + 1);
    if (said && said.said && said.said !== 'done') {
      const more = _el('details', 'infra-plan-said');
      more.append(_el('summary', '', 'What it answered'), _el('pre', '', said.said));
      li.appendChild(more);
    }
    steps.appendChild(li);
  });
  box.appendChild(steps);
  const line = (label, words) => { if (words) box.appendChild(_el('p', 'infra-plan-line', `${label}${words}`)); };
  line('New on your map: ', _list(card.adds).map((a) => `${a.name}${a.inside_name ? ` in ${a.inside_name}` : ''}${a.says ? ` (${a.says})` : ''}`).join(', '));
  const checks = _list(plan.results).filter((r) => r.check);
  if (checks.length) checks.forEach((r) => line('Check: ', `${r.check} ${r.state === 'running' ? 'is being looked at' : r.ok ? 'is good' : 'is not'}. ${r.said || ''}`));
  else line('Then the check: ', _list(card.checks).join(', '));
  line('Signs in with ', _list(card.logins).map((l) => `“${l}”`).join(', '));
  if (!plan.results || !plan.results.length) line('', card.back);
  return box;
}

/** What the drawing shows for a plan that waits or runs: the things it will add,
 *  as ghosts, and the numbers of its steps on what they change. */
export function overlay(entries, plan) {
  if (!plan || !['waiting', 'running'].includes(plan.state)) return entries;
  const card = plan.card || {};
  const on = new Map();
  _list(card.steps).forEach((s, i) => { if (s.id) on.set(s.id, [...(on.get(s.id) || []), i + 1]); });
  const mark = (e) => {
    const steps = on.get(e.id);
    if (!steps) return e;
    const states = steps.map((n) => (stepState(plan, n) || {}).state);
    const now = states.includes('failed') ? 'failed' : states.includes('running') ? 'running' : states.every((s) => s === 'done') ? 'done' : '';
    return { ...e, touch: steps.join(' '), touch_state: now };
  };
  const ghosts = _list(card.adds).map((a) => {
    const inside = a.inside_name ? [a.inside_name] : [];
    return { id: a.id, name: a.name, address: '', at: a.at || '', port: a.port || null, inside: a.inside || null,
      inside_names: inside, links: [], shown_kind: a.kind || 'service', seen: null, login: null, network: null, ghost: true };
  });
  return [...entries, ...ghosts].map(mark);
}

export default { planCard, overlay, stepState, isPlan, STATE_WORDS };
