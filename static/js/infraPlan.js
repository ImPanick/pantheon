// SPDX-License-Identifier: AGPL-3.0-or-later
//
// `B2727`. Apollo's plan for a change to the infrastructure, as a card and as
// marks on the drawing: every step with the way back beside it, what will be
// new, and what each step answered once it ran. The approval card in a chat,
// Apollo's pane and the Network page all draw it from here, so the yes is for
// the same words everywhere. Text nodes only: it is a consent card.

import { jobBox } from './hostJob.js';

/** A plan's state, as a person reads it. */
export const STATE_WORDS = {
  waiting: 'Waiting for your yes', running: 'Running now', done: 'Done', put_back: 'Put back',
  failed: 'Not all put back', stopped: 'Stopped partway',
};
const STEP_WORDS = {
  running: 'running', done: 'done', failed: 'failed', unknown: 'not known if it ran', put_back: 'put back by the machine itself',
};

const BACK_WORDS = {
  done: 'put back', running: 'being put back', failed: 'could not be put back', unknown: 'not known if it was put back',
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
  // `B3061`. Its job runs on its machine now, whatever became of the chat that asked for it.
  if (r.live) return { state: 'running', word: r.live.stopping ? 'stopping' : r.live.back ? 'being put back' : r.live.asks ? 'waits for an answer' : 'running' };
  if (r.back) return { state: r.back === 'done' ? 'back' : r.back === 'running' ? 'running' : 'failed', word: BACK_WORDS[r.back] || BACK_WORDS.failed };
  return { state: r.state === 'done' ? 'done' : r.state === 'running' ? 'running' : 'failed', word: STEP_WORDS[r.state] || r.state };
}

/** `B2921`. How far one machine of many is: its steps, then its checks. */
function eachState(plan, name, lot, per) {
  const states = Array.from({ length: per }, (_, i) => stepState(plan, lot * per + i + 1)).filter(Boolean);
  if (!states.length) return null;
  const checks = _list(plan.results).filter((r) => r.check && (r.lot == null ? r.check === name : r.lot === lot));
  const off = states.find((s) => ['failed', 'back'].includes(s.state));
  if (off) return states.some((s) => s.state === 'back') ? { state: 'back', word: 'failed, and put back' } : { state: 'failed', word: 'failed' };
  if (checks.some((r) => !r.ok && r.state !== 'running')) return { state: 'failed', word: 'its check failed' };
  if (states.length < per || states.some((s) => s.state === 'running') || !checks.length || checks.some((r) => r.state === 'running')) return { state: 'running', word: 'running' };
  return { state: 'done', word: 'done and checked' };
}

/** Whether what is done is the very same on each, so once says it all: this is what a yes is for. */
function _sameOnEach(steps, per) {
  const told = (s) => JSON.stringify([s.command, s.undo, s.where, s.note, s.tag, s.why, _list(s.paths)]);
  return steps.every((s, i) => told(s) === told(steps[i % per]));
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
    if (_list(c.touches).length) box.appendChild(_el('p', 'infra-plan-line', `Can go down with it: ${c.touches.join(', ')}. What of these answers now must still answer after it.`));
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
  // `B2921`. The same on each: what is done is drawn once, and how far it is, per machine.
  const each = _list(card.each);
  const per = each.length ? card.steps.length / each.length : 0;
  const once = each.length > 0 && _sameOnEach(card.steps, per);
  if (each.length) {
    const all = _el('ul', 'infra-plan-each');
    each.forEach((name, lot) => {
      const mine = eachState(plan, name, lot, per);
      const li = _el('li', mine ? `infra-plan-${mine.state}` : '', name);
      if (mine) li.appendChild(_el('span', 'infra-plan-state', mine.word));
      all.appendChild(li);
    });
    box.append(_el('p', 'infra-plan-line', `On each of these ${each.length}, one after the other:`), all);
  }
  const steps = _el('ol', 'infra-plan-steps');
  _list(card.steps).forEach((s, i) => {
    if (once && i >= per) return;
    const got = once ? null : stepState(plan, i + 1);
    const li = _el('li', `infra-plan-step${got ? ` infra-plan-${got.state}` : ''}`);
    const head = _el('div', 'infra-plan-h');
    head.appendChild(_el('span', 'infra-plan-n', i + 1));
    const on = _el(pick && s.id && !once ? 'button' : 'strong', 'infra-plan-on', once ? 'Each' : s.on);
    if (pick && s.id && !once) {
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
    const mine = _list(plan.results).filter((r) => r.step && (once ? (r.step - 1) % per === i : r.step === i + 1));
    mine.filter((r) => r.live).forEach((r) => li.appendChild(jobBox(r.live)));
    const said = mine.pop();
    if (said && said.said && said.said !== 'done') {
      const more = _el('details', 'infra-plan-said');
      more.append(_el('summary', '', once ? `What ${said.on} answered` : 'What it answered'), _el('pre', '', said.said));
      li.appendChild(more);
    }
    steps.appendChild(li);
  });
  box.appendChild(steps);
  const line = (label, words) => { if (words) box.appendChild(_el('p', 'infra-plan-line', `${label}${words}`)); };
  line('New on your map: ', _list(card.adds).map((a) => `${a.name}${a.inside_name ? ` in ${a.inside_name}` : ''}${a.says ? ` (${a.says})` : ''}`).join(', '));
  const checks = _list(plan.results).filter((r) => r.check);
  if (checks.length) checks.forEach((r) => line('Check: ', `${r.check} ${r.state === 'running' ? 'is being looked at' : r.ok ? 'is good' : 'is not'}. ${r.said || ''}`));
  else if (once) line('Then its check, before the next: ', _list(card.checks).slice(0, card.checks.length / each.length).map((c) => c.replace(each[0], 'it')).join(', '));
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
