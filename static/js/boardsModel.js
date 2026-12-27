// SPDX-License-Identifier: AGPL-3.0-or-later
//
// boardsModel.js — Pantheon Boards' pure half (`B2465`).
//
// What the board view draws, worked out without a DOM so node can check it:
// the route of the page of its own, the cards of each column in order with a
// filter applied, a card's state in words and in a lamp, where a dropped card
// lands, what a person may do on a board, and the waits of the live feed.
// `boardsView.js` owns the DOM; `boardsPage.js` the address.
//
// The owner, 2026-12-10, on the board's task list: "heavy inspiration from
// your own taskboard here... to include the "ALL | Suggested | Scheduled" for
// the Apollo taskboard. I want to also have the progress circle indicative of
// the current progress of the tasker.. etc." So a board shows All its cards,
// the Suggested ones (put forward by Apollo or an agent, not started by
// anyone) or the Scheduled ones (with a due date, soonest first), as columns
// or as a list, and every card wears a ring filled by its finished steps.

/** The six columns a board starts with, in order. */
export const COLUMN_KINDS = ['inbox', 'backlog', 'ready', 'in_progress', 'review', 'done'];
export const AUTOPILOT = [
  ['off', 'Off', 'People start every card.'],
  ['suggest', 'Suggest', 'Apollo sorts the Inbox and proposes a lead; you start each card.'],
  ['auto', 'Auto', 'Apollo hands Ready cards to goals itself.'],
];
export const PRIORITIES = ['none', 'low', 'medium', 'high', 'urgent'];
export const KINDS = ['task', 'bug', 'feature', 'chore', 'idea', 'research', 'seo', 'crm', 'ops', 'docs', 'story', 'epic'];   // the last two `B2710`
export const ROLES = ['viewer', 'commenter', 'editor', 'admin'];   // commenter `B2556`
/** What a board shows: every card, the suggested ones, or the scheduled ones. */
export const SHOWS = [
  ['all', 'All', 'Every card on the board.'],
  ['suggested', 'Suggested', 'Cards Apollo or an agent put forward that nobody has started.'],
  ['scheduled', 'Scheduled', 'Cards with a due date, soonest first.'],
  // `B2712`: only on a board worked in sprints or phases (`boardsPlanModel.js`).
  ['stage', 'Running', 'Cards in the sprint or phase that is running.'],
];
/** How the board is laid out: columns, a list, its plan, or a month (`B2712`). */
export const LAYOUTS = ['columns', 'list', 'plan', 'calendar'];

// ── the page's address ──────────────────────────────────────────────────────

export const ROUTE_PREFIX = '#/boards';

export function isBoardsRoute(hash) {
  const h = String(hash || '');
  return h === ROUTE_PREFIX || h.startsWith(`${ROUTE_PREFIX}/`);
}

/** `{board, card}` from `#/boards/<board>/<KEY-N>`, or null off the route. */
export function parseRoute(hash) {
  if (!isBoardsRoute(hash)) return null;
  const parts = String(hash).slice(ROUTE_PREFIX.length + 1).split('/').filter(Boolean);
  let board = '';
  let card = '';
  try {
    board = parts[0] ? decodeURIComponent(parts[0]) : '';
    card = parts[1] ? decodeURIComponent(parts[1]) : '';
  } catch (_e) {
    return { board: '', card: '' };
  }
  const safe = (s) => (/^[A-Za-z0-9-]{1,64}$/.test(s) ? s : '');
  return { board: safe(board), card: safe(card) };
}

export function routeFor(board = '', card = '') {
  if (!board) return ROUTE_PREFIX;
  return `${ROUTE_PREFIX}/${encodeURIComponent(board)}${card ? `/${encodeURIComponent(card)}` : ''}`;
}

// ── who may do what ─────────────────────────────────────────────────────────

const RANK = { viewer: 0, commenter: 1, editor: 2, admin: 3, owner: 4 };

export function may(role, need) {
  return (RANK[role] ?? -1) >= (RANK[need] ?? 99);
}

// ── columns and cards ───────────────────────────────────────────────────────

/** A filter's words matched against a card's ref, title, labels, kind and
 *  priority; `@me` keeps the cards assigned to `me`, `!` the ones waiting on a
 *  person. Every word must match. */
export function matches(card, filter, me = '') {
  const words = String(filter || '').toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return true;
  const hay = [card.ref, card.title, card.kind, card.priority, ...(card.labels || []), card.delegate || '']
    .join(' ').toLowerCase();
  return words.every((w) => {
    if (w === '@me') return !!me && card.assignee === me;
    if (w === '!') return waitsOnMe(card);
    if (w.startsWith('#')) return (card.labels || []).some((l) => l.toLowerCase() === w.slice(1));
    return hay.includes(w);
  });
}

/** The kind of the column a card stands in (`inbox` … `done`). */
export function columnOf(card, view) {
  if (card && card.column) return card.column;
  const col = ((view && view.columns) || []).find((c) => c.id === (card && card.column_id));
  return (col && col.kind) || '';
}

/** Whether a card started: a goal holds it (open or done) or it has moved
 *  past Ready. */
function _started(card, kind) {
  return !!(card.goal && card.goal.state) || ['in_progress', 'review', 'done'].includes(kind);
}

/** Suggested: Apollo or an agent put it forward and nobody has started it —
 *  a lead proposed for the person's press, or a card an agent, an issue, a
 *  plan or QA filed that still waits in Inbox, Backlog or Ready. */
export function suggested(card, view) {
  if (!card || card.archived) return false;
  const kind = columnOf(card, view);
  if (_started(card, kind)) return false;
  if (card.proposal) return true;
  return !!card.source && card.source !== 'person' && ['inbox', 'backlog', 'ready'].includes(kind);
}

/** Scheduled: it has a due date and is not done. */
export function scheduled(card, view) {
  return !!(card && !card.archived && card.due) && columnOf(card, view) !== 'done';
}

/** Whether the card is in the sprint or phase that is running (`B2712`). */
export function inRunning(card, view) {
  const run = ((view && view.stages) || []).find((s) => s.state === 'active');
  return !!(run && card && card.stage_id === run.id);
}

/** A card the columns and the list show: not archived, and not an epic, which
 *  is worked through its stories and lives in the plan (`B2712`). */
const _live = (c) => !c.archived && c.kind !== 'epic';

/** Whether `card` belongs in what the board shows (`all`, `suggested`, `scheduled`). */
export function shows(card, show, view) {
  if (show === 'suggested') return suggested(card, view);
  if (show === 'scheduled') return scheduled(card, view);
  if (show === 'stage') return inRunning(card, view);
  return true;
}

/** How many live cards each of All, Suggested and Scheduled holds. */
export function showCounts(view) {
  const live = ((view && view.cards) || []).filter(_live);
  return {
    all: live.length,
    suggested: live.filter((c) => suggested(c, view)).length,
    scheduled: live.filter((c) => scheduled(c, view)).length,
    stage: live.filter((c) => inRunning(c, view)).length,
  };
}

/** `[{column, cards, over}]` in the board's column order, each column's cards
 *  by rank, filtered and cut to what the board shows; `over` is true when a
 *  WIP limit is passed. */
export function lanes(view, filter = '', me = '', show = 'all') {
  const cols = (view && view.columns) || [];
  const cards = ((view && view.cards) || []).filter((c) => _live(c) && matches(c, filter, me) && shows(c, show, view));
  const by = new Map(cols.map((c) => [c.id, []]));
  for (const c of cards) if (by.has(c.column_id)) by.get(c.column_id).push(c);
  return cols.map((col) => {
    const list = by.get(col.id).sort((a, b) => (a.rank - b.rank) || (a.number - b.number));
    const live = ((view && view.cards) || []).filter((c) => c.column_id === col.id && _live(c)).length;
    return { column: col, cards: list, count: live, over: !!col.wip_limit && live > col.wip_limit };
  });
}

/** Where a card dropped above `beforeId` in a column lands: `{before}` or, at
 *  the end, `{after}` the last card; `{}` for an empty column. The dragged
 *  card itself is never its own neighbour. */
export function dropPlace(cardsInColumn, draggedId, beforeId) {
  const rest = (cardsInColumn || []).filter((c) => c.id !== draggedId);
  if (beforeId && rest.some((c) => c.id === beforeId)) return { before: beforeId };
  if (rest.length) return { after: rest[rest.length - 1].id };
  return {};
}

// ── a card's state ──────────────────────────────────────────────────────────

const LAMPS = {
  stuck: ['is-stuck', 'Stuck: no progress lately'],
  working: ['is-working', 'Apollo is working on it'],
  needs_you: ['is-needs', 'Needs you'],
  waiting: ['is-waiting', 'Waiting'],
  done: ['is-done', 'Done'],
};

/** The lamp on a card: its goal's state when it has one, else its flag. */
export function lamp(card) {
  const g = card && card.goal;
  // Stuck is the board's own word about a goal that still reads Working.
  if (card && card.flag === 'stuck') return { cls: LAMPS.stuck[0], words: LAMPS.stuck[1] };
  const state = (g && g.state) || (card && card.flag) || '';
  const hit = LAMPS[state === 'done' ? 'done' : state];
  if (!hit) return null;
  return { cls: hit[0], words: (g && g.state_words) || hit[1] };
}

/** Whether the card waits on a person: its goal asks, it is stuck, or
 *  Apollo proposed a lead and it waits for the press that starts it. */
export function waitsOnMe(card) {
  if (!card) return false;
  if (card.flag === 'needs_you' || card.flag === 'stuck') return true;
  const open = card.goal && card.goal.state !== 'done';
  return !!card.proposal && !open && card.column !== 'done';
}

/** A priority one step up (`step` 1) or down (-1), held at the ends. */
export function bump(priority, step = 1) {
  const i = Math.max(0, PRIORITIES.indexOf(priority || 'none'));
  return PRIORITIES[Math.min(PRIORITIES.length - 1, Math.max(0, i + (step < 0 ? -1 : 1)))];
}

/** "2/5" for a checklist, with the share done for its bar. */
export function checklist(card) {
  const all = (card && card.acceptance) || [];
  if (!all.length) return null;
  const done = all.filter((a) => a.done).length;
  return { done, total: all.length, share: done / all.length, text: `${done}/${all.length}` };
}

// ── a card's progress, in a ring ────────────────────────────────────────────

/** A card's steps: its goal's plan while a goal holds it and kept one, else
 *  its own checklist. */
export function stepsOf(card) {
  const g = card && card.goal;
  if (g && (g.steps || []).length) return g.steps;
  return (card && card.acceptance) || [];
}

/** The ring on a card: how far along it is and what it waits on.
 *  `share` is finished steps over all of them (Review and Done read full; a
 *  card working with no steps reads null, drawn as a short arc); `tone` is
 *  `done`, `review`, `needs`, `stuck`, `working`, `waiting` or `idle`; `words`
 *  its state in words; `next` the next step, the goal's question first. */
export function progress(card, view) {
  const kind = columnOf(card, view);
  const steps = stepsOf(card);
  const done = steps.filter((s) => s.done).length;
  const total = steps.length;
  let share = total ? done / total : 0;
  const g = (card && card.goal) || null;
  const state = (g && g.state) || '';
  let tone = 'idle';
  let words = 'Idle';
  if (kind === 'done' || state === 'done') { tone = 'done'; words = 'Done'; share = 1; }
  else if (kind === 'review') { tone = 'review'; words = 'Ready for review'; share = 1; }
  else if (card && card.flag === 'stuck') { tone = 'stuck'; words = 'Stuck'; }
  else if (state === 'needs_you' || (card && card.flag === 'needs_you')) { tone = 'needs'; words = 'Needs input'; }
  else if (waitsOnMe(card)) { tone = 'needs'; words = 'Proposed'; }
  else if (state === 'working' || (card && card.flag === 'working')) {
    tone = 'working'; words = 'Working';
    if (!total) share = null;
  } else if (state === 'waiting' || (card && card.flag === 'waiting')) { tone = 'waiting'; words = 'Waiting'; }
  const open = steps.find((s) => !s.done);
  let next = '';
  if (g && state === 'needs_you' && g.question) next = g.question;
  else if (g && g.next_step && tone !== 'done') next = g.next_step;
  else if (open && tone !== 'done') next = open.text;
  else if (card && card.proposal && card.proposal.why) next = card.proposal.why;
  return { share, tone, words, next, done, total, dotted: tone === 'idle' && !done };
}

/** The steps a drawer shows: the finished ones before the first open step
 *  fold into one "N earlier steps" line when there are two or more of them. */
export function foldSteps(steps) {
  const all = steps || [];
  const first = all.findIndex((s) => !s.done);
  const lead = first < 0 ? all.length : first;
  if (lead < 2) return { earlier: 0, shown: all.map((s, i) => ({ ...s, current: i === first })) };
  return { earlier: lead, shown: all.slice(lead).map((s, i) => ({ ...s, current: i === 0 && first >= 0 })) };
}

/** How long ago, short: "now", "5m", "6h", "3d", "2w". */
export function ago(iso, now = Date.now()) {
  const t = Date.parse(iso || '');
  if (!Number.isFinite(t)) return '';
  const s = Math.max(0, (now - t) / 1000);
  if (s < 60) return 'now';
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  if (s < 86400) return `${Math.floor(s / 3600)}h`;
  if (s < 86400 * 14) return `${Math.floor(s / 86400)}d`;
  return `${Math.floor(s / (86400 * 7))}w`;
}

const _MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/** A due date in words against today: "Overdue 2d", "Today", "Tomorrow",
 *  "Dec 14"; `late` when it has passed. Dates are calendar days, read in UTC
 *  as the drawer's date field writes them. */
export function dueWords(iso, now = Date.now()) {
  const t = Date.parse(String(iso || '').slice(0, 10));
  if (!Number.isFinite(t)) return null;
  const d = new Date(now);
  const today = Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate());
  const days = Math.round((t - today) / 86400000);
  const at = new Date(t);
  if (days < 0) return { text: `Overdue ${-days}d`, late: true, days };
  if (days === 0) return { text: 'Today', late: false, days };
  if (days === 1) return { text: 'Tomorrow', late: false, days };
  return { text: `${_MONTHS[at.getUTCMonth()]} ${at.getUTCDate()}`, late: false, days };
}

/** The list of what the board shows, one row a card: Scheduled soonest due
 *  first; All and Suggested with what waits on the person first, then the
 *  most recently touched. */
export function rows(view, filter = '', me = '', show = 'all') {
  const cards = ((view && view.cards) || [])
    .filter((c) => _live(c) && matches(c, filter, me) && shows(c, show, view));
  const out = cards.map((c) => ({ card: c, column: columnOf(c, view), progress: progress(c, view) }));
  const touched = (r) => Date.parse(r.card.updated_at || r.card.created_at || '') || 0;
  if (show === 'scheduled') {
    out.sort((a, b) => (Date.parse(a.card.due) - Date.parse(b.card.due)) || (a.card.number - b.card.number));
  } else {
    out.sort((a, b) => (Number(waitsOnMe(b.card)) - Number(waitsOnMe(a.card)))
      || (Number(a.column === 'done') - Number(b.column === 'done'))
      || (touched(b) - touched(a)) || (a.card.number - b.card.number));
  }
  return out;
}

/** Who holds the card, in words: a person assignee, an agent, or a goal. */
export function holder(card) {
  if (!card) return '';
  if (card.goal) return card.goal.lead_agent ? `Led by ${card.goal.lead_agent}` : 'An Apollo goal';
  if (card.delegate) return `Held by ${card.delegate.replace(/^goal:/, 'goal ')}`;
  if (card.assignee) return card.assignee;
  return '';
}

/** Two letters for a holder's mark. */
export function initials(name) {
  const words = String(name || '').replace(/^(agent:|goal:)/, '').split(/[\s_\-.]+/).filter(Boolean);
  if (!words.length) return '';
  return (words.length > 1 ? words[0][0] + words[1][0] : words[0].slice(0, 2)).toUpperCase();
}

/** What a person can press on a card, given its column, its goal and their role. */
export function actions(card, role) {
  const out = [];
  if (!card || !may(role, 'editor')) return out;
  const g = card.goal;
  const open = g && g.state !== 'done';
  if (g && g.state === 'needs_you') out.push('answer');
  if (open) out.push('stop');
  if (!open && card.column !== 'done') out.push(card.proposal ? 'start' : 'delegate');
  return out;
}

// ── the live feed ───────────────────────────────────────────────────────────

/** How long to wait before watching again after a watch answered: at once
 *  after news, a short pause after a quiet answer, longer after a failure,
 *  growing to a minute. */
export function nextWait(result, failures = 0) {
  if (result === 'news') return 0;
  if (result === 'quiet') return 250;
  return Math.min(60000, 2000 * 2 ** Math.min(5, Math.max(0, failures)));
}

/** Whether a batch of events touches the card shown in the drawer. */
export function touches(events, cardId) {
  return !!cardId && (events || []).some((e) => e.card_id === cardId);
}

/** A board's line in a list: its key, name and what waits on the person. */
export function boardLine(b) {
  const n = Number(b && b.needs_you) || 0;
  return { key: b.key, name: b.name, needs: n, title: n ? `${b.name}: ${n} need${n === 1 ? 's' : ''} you` : b.name };
}

export default {
  COLUMN_KINDS, AUTOPILOT, PRIORITIES, KINDS, ROLES, SHOWS, LAYOUTS, ROUTE_PREFIX, isBoardsRoute, parseRoute, routeFor,
  may, matches, columnOf, suggested, scheduled, inRunning, shows, showCounts, lanes, stepsOf, progress, foldSteps, ago, dueWords, rows, dropPlace, lamp, waitsOnMe, bump, checklist, holder, initials, actions, nextWait, touches, boardLine,
};
