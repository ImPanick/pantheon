// SPDX-License-Identifier: AGPL-3.0-or-later
//
// apolloDeckModel.js — what Apollo's deck says, worked out from what
// `/api/apollo/*` answers, with no DOM and no fetch, so node can drive it.
//
// The deck (`apolloDeck.js`) is Apollo's page: the goals rail, the board of
// the open goal (its plan, who is on it, the handoffs between them), Needs you,
// and home. These functions only decide what goes where and in which words;
// every sentence the server wrote stays text.

import { teamLine, teamRole, tokens, dotOf, budgetLine } from './apolloPaneModel.js';

const ORDER = { needs_you: 0, working: 1, waiting: 2, done: 3 };

/** A goal is a task with no parent: delegates sit on their goal's board. */
export function goalsOf(tasks) {
  return (Array.isArray(tasks) ? tasks : []).filter((t) => t && !t.parent_id);
}

/** The rail: open goals first (needs you, then working, then waiting), newest
 *  touched first within each; finished goals after, `doneLimit` of them. */
export function railRows(tasks, { doneLimit = 5 } = {}) {
  const goals = goalsOf(tasks);
  const newest = (a, b) => String(b.updated_at || b.created_at || '').localeCompare(String(a.updated_at || a.created_at || ''));
  const open = goals.filter((t) => t.state !== 'done')
    .sort((a, b) => (ORDER[a.state] ?? 9) - (ORDER[b.state] ?? 9) || newest(a, b));
  const done = goals.filter((t) => t.state === 'done').sort(newest);
  return { open, done: done.slice(0, doneLimit), moreDone: Math.max(0, done.length - doneLimit) };
}

/** Where a task is, in words. A Working task whose lead's run is parked on a
 *  card, in line, or put off for room says that instead of Working (`run`, as
 *  the task routes answer it), so a goal that waits on the person never looks
 *  like one that is being worked on. */
export function runWords(task) {
  const t = task || {};
  const words = dotOf(t.state).words;
  if (t.state !== 'working') return words;
  const at = t.run && t.run.status;
  if (at === 'asking') return 'Waiting for your OK';
  if (at === 'deferred') return 'Waiting for room';
  if (at === 'queued') return 'In line';
  return words;
}

/** One rail card's lines: the goal, its state, who leads it and its spend.
 *  The spend is every token its team's runs counted, on any model
 *  (`team_tokens`, the number its board shows), its lead's own where the
 *  server says only that (`progress`), and what it was charged on paid models
 *  otherwise. */
export function cardOf(task) {
  const t = task || {};
  const dot = { ...dotOf(t.state), words: runWords(t) };
  const lead = t.lead_name || (t.lead_agent ? t.lead_agent : 'Apollo');
  const spent = Number(t.team_tokens) || Number(t.progress && t.progress.tokens) || Number(t.spent_tokens) || 0;
  return {
    id: t.id, title: t.title || '', dot,
    lead: `Led by ${lead}`,
    spend: spent ? `${tokens(spent)} tokens` : '',
    line: t.state === 'needs_you' ? (t.question || '') : (t.state === 'done' ? (t.outcome || '') : (t.next_step || '')),
  };
}

/** The lead's own plan as a checklist: the steps it wrote with `update_plan`
 *  and which it has ticked (`progress.plan`). */
export function planTicks(task) {
  const p = (task && task.progress) || {};
  const steps = (Array.isArray(p.plan) ? p.plan : [])
    .map((s) => ({ text: String((s && s.text) || ''), done: !!(s && s.done) })).filter((s) => s.text);
  const done = steps.filter((s) => s.done).length;
  return { steps, done, of: steps.length, words: steps.length ? `${done} of ${steps.length} done` : '' };
}

/** Every token the goal's runs have counted, on any model and across its
 *  team. `live` is an open run (`GET /tasks/{id}/run`): what it has streamed
 *  since its last count rides on top while it goes. */
export function tokensUsed(task, team, live) {
  const t = task || {};
  const counted = Number(team && team.tokens) || Number(t.progress && t.progress.tokens) || 0;
  const going = live && (live.status === 'going' || live.status === 'asking');
  return counted + (going ? Number(live.streamed_tokens) || 0 : 0);
}

/** The board's spend line: the tokens used so far, then what paid models were
 *  charged against the budget. `floor` is what the board last showed for this
 *  goal: a count read a moment before the run's own never takes it back down. */
export function spendLine(task, team, live, floor = 0) {
  const used = Math.max(Number(floor) || 0, tokensUsed(task, team, live));
  return `${used ? `${tokens(used)} tokens so far` : 'No tokens yet'}. ${budgetLine(task || {})}`;
}

/** Whose run the board follows under *On it now*: the member handed the work
 *  last that is working (the lead itself while it works alone). */
export function followed(team) {
  const members = team && Array.isArray(team.members) ? team.members : [];
  const working = members.filter((m) => m && m.id && m.state === 'working');
  const m = working[working.length - 1];
  return m ? { id: m.id, owner: m.lead_name || m.lead || 'Apollo' } : null;
}

const FLEET_WORDS = {
  roster: 'Looked at who could help', delegate: 'Handed part of it on', ask: 'Asked a teammate',
  review: 'Sent it for review', report: 'Reported up', escalate: 'Raised it to you',
  propose_agent: 'Proposed a new agent',
};

/** One step of a run in plain words. Apollo's own tools read as what they
 *  did; a command, a path or an address is shown as it is. */
export function stepWords(tool, detail) {
  const what = String(detail || '');
  if (tool === 'update_plan') return { tool: 'plan', detail: 'Updated its plan' };
  if (tool === 'fleet') {
    const m = /"action"\s*:\s*"([a-z_]+)"/.exec(what);
    return { tool: 'team', detail: (m && FLEET_WORDS[m[1]]) || 'Worked with its team' };
  }
  return { tool: String(tool || ''), detail: what };
}

/** The open run, for *On it now*: where it is, the model's last words, and
 *  the last few steps it took, newest last. Empty for a task with no run. */
export function liveNow(live, { steps = 5 } = {}) {
  const r = live || {};
  const words = { going: 'Working', queued: 'In line', asking: 'Waiting for your OK', deferred: 'Waiting for room' }[r.status] || '';
  const said = String(r.saying || '').replace(/\s+/g, ' ').trim();
  const rows = (Array.isArray(r.steps) ? r.steps : []).filter((s) => s && s.tool).slice(-steps).map((s) => ({
    ...stepWords(String(s.tool), s.detail),
    status: String(s.status || ''),
    output: String(s.output || ''),
  }));
  return {
    status: r.status || 'none', words,
    note: (r.status === 'asking' || r.status === 'deferred') ? String(r.words || '') : '',
    thinking: !!r.thinking && !said,
    saying: said.length > 240 ? `…${said.slice(-240)}` : said,
    model: r.model || '',
    steps: rows,
  };
}

/** An approval a lead waits on, in plain words: who asks, to do what, and the
 *  exact thing (the command, the file, the message) the card holds. */
export function approvalWords(a) {
  const x = a || {};
  const tool = String(x.tool || 'an action');
  const verb = {
    bash: 'run this command', python: 'run this code', write_file: 'write this file',
    edit_file: 'change this file', apply_patch: 'change these files', computer: 'do this on the screen',
    send_email: 'send this email', web_fetch: 'open this address',
  }[tool] || `use ${tool}`;
  return {
    ask: `${x.lead || 'The lead'} wants your OK to ${verb}.`,
    detail: String(x.detail || ''),
    why: String(x.why || ''),
  };
}

/** One press, one request. While `act` is on its way every button in `held`
 *  waits (disabled, and `aria-busy` for a screen reader), the pressed one
 *  (`on`) reads `words` when given, and a press that arrives meanwhile does
 *  nothing. Start pressed twice started two runs of the same lead, and Stop
 *  then reached one of them. Used by the board and the pane for the presses
 *  that send a request about a goal: Start, Stop, Mark done, Allow, Deny. */
export async function pressOnce(held, act, { on = null, words = '' } = {}) {
  const buttons = Array.from(held || []).filter(Boolean);
  if (buttons.some((b) => b.disabled)) return false;
  const was = on ? on.textContent : '';
  for (const b of buttons) {
    b.disabled = true;
    b.setAttribute('aria-busy', 'true');
  }
  if (on && words) on.textContent = words;
  try {
    await act();
  } finally {
    for (const b of buttons) {
      b.disabled = false;
      b.setAttribute('aria-busy', 'false');
    }
    if (on && words && on.textContent === words) on.textContent = was;
  }
  return true;
}

/** A goal's row under Apollo's line about it in the thread: who leads it,
 *  where it is, and how far its plan has got. */
export function lineRow(task) {
  const t = task || {};
  const ticks = planTicks(t);
  return {
    id: t.id, dot: dotOf(t.state),
    words: [t.lead_name || 'Apollo', runWords(t), ticks.words].filter(Boolean).join(' · '),
    label: `Open the goal: ${t.title || ''}`,
  };
}

/** The plan on the board: the goal and every delegate under it, in order,
 *  each as a step with its owner, its role, its state and its depth. */
export function planSteps(team) {
  const members = team && Array.isArray(team.members) ? team.members : [];
  return members.map((m) => {
    const ticks = planTicks(m);
    return {
      id: m.id, title: m.title || '', depth: Number(m.depth) || 0,
      owner: m.lead_name || m.lead || 'Apollo', role: teamRole(m), dot: dotOf(m.state),
      plan: ticks.words,
    };
  });
}

/** The handoffs on the board, newest last: who handed what to whom, asked,
 *  reviewed, reported or escalated, in one line each. */
export function handoffs(team, { limit = 30 } = {}) {
  const members = team && Array.isArray(team.members) ? team.members : [];
  const names = {};
  for (const m of members) if (m.lead && m.lead_name) names[m.lead] = m.lead_name;
  const msgs = team && Array.isArray(team.messages) ? team.messages : [];
  return msgs.slice(-limit).map((m) => ({ id: m.id, kind: m.kind, at: m.at, line: teamLine(m, names) }));
}

/** Who is on the goal right now: each member that is working, once per agent. */
export function runningNow(team) {
  const seen = new Set();
  const out = [];
  for (const s of planSteps(team)) {
    if (s.dot.words !== 'Working' || seen.has(s.owner)) continue;
    seen.add(s.owner);
    out.push({ owner: s.owner, on: s.title });
  }
  return out;
}

/** Home: what moved since the person last looked, what is running, what
 *  needs them and what has been spent, from the task list and the approvals. */
export function home(tasks, approvals, sinceIso) {
  const all = Array.isArray(tasks) ? tasks : [];
  const since = String(sinceIso || '');
  const moved = since
    ? all.filter((t) => String(t.updated_at || '') > since)
      .sort((a, b) => String(b.updated_at || '').localeCompare(String(a.updated_at || '')))
    : [];
  const running = goalsOf(all).filter((t) => t.state === 'working');
  const needs = all.filter((t) => t.state === 'needs_you').length + (Array.isArray(approvals) ? approvals.length : 0);
  const spent = all.reduce((n, t) => n + (Number(t.spent_tokens) || 0), 0);
  return {
    moved: moved.map((t) => ({ id: t.id, title: t.title, words: dotOf(t.state).words })),
    running: running.map((t) => ({ id: t.id, title: t.title, lead: t.lead_name || t.lead_agent || 'Apollo' })),
    needs,
    spent: spent ? `${tokens(spent)} tokens on paid models` : 'Nothing spent on paid models',
    headline: needs ? `${needs} ${needs === 1 ? 'thing needs' : 'things need'} you`
      : running.length ? `${running.length} ${running.length === 1 ? 'goal' : 'goals'} running, nothing needs you`
        : 'Nothing running. Give Apollo a goal.',
  };
}

/** The control pane's Chats: the person's other chats, as the sidebar lists
 *  them (not archived, not Apollo's own, not a Nobody chat), favourites first
 *  and then the most recently active, `limit` of them. `incognito(id)` says
 *  whether a chat is a Nobody chat the sidebar leaves out. */
export function chatRows(sessions, currentId, { limit = 6, incognito = () => false } = {}) {
  const rows = (Array.isArray(sessions) ? sessions : []).filter((s) => s && s.id
    && s.id !== currentId && !s.archived && s.folder !== 'Assistant' && !incognito(s.id)
    && !['Nobody', 'Incognito'].includes(String(s.name || '').trim()));
  const when = (s) => String(s.last_message_at || s.updated_at || s.created_at || '');
  rows.sort((a, b) => (Number(!!b.is_important) - Number(!!a.is_important)) || when(b).localeCompare(when(a)));
  return {
    rows: rows.slice(0, limit).map((s) => ({ id: s.id, name: String(s.name || '').trim() || 'Untitled chat', pinned: !!s.is_important })),
    more: Math.max(0, rows.length - limit),
  };
}
