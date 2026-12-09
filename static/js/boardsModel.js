// SPDX-License-Identifier: AGPL-3.0-or-later
//
// boardsModel.js — Pantheon Boards' pure half (`B2465`).
//
// What the board view draws, worked out without a DOM so node can check it:
// the route of the page of its own, the cards of each column in order with a
// filter applied, a card's state in words and in a lamp, where a dropped card
// lands, what a person may do on a board, and the waits of the live feed.
// `boardsView.js` owns the DOM; `boardsPage.js` the address.

/** The six columns a board starts with, in order. */
export const COLUMN_KINDS = ['inbox', 'backlog', 'ready', 'in_progress', 'review', 'done'];
export const AUTOPILOT = [
  ['off', 'Off', 'People start every card.'],
  ['suggest', 'Suggest', 'Apollo sorts the Inbox and proposes a lead; you start each card.'],
  ['auto', 'Auto', 'Apollo hands Ready cards to goals itself.'],
];
export const PRIORITIES = ['none', 'low', 'medium', 'high', 'urgent'];
export const KINDS = ['task', 'bug', 'feature', 'chore', 'idea', 'research', 'seo', 'crm', 'ops', 'docs'];
export const ROLES = ['viewer', 'editor', 'admin'];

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

const RANK = { viewer: 0, editor: 1, admin: 2, owner: 3 };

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

/** `[{column, cards, over}]` in the board's column order, each column's cards
 *  by rank, filtered; `over` is true when a WIP limit is passed. */
export function lanes(view, filter = '', me = '') {
  const cols = (view && view.columns) || [];
  const cards = ((view && view.cards) || []).filter((c) => !c.archived && matches(c, filter, me));
  const by = new Map(cols.map((c) => [c.id, []]));
  for (const c of cards) if (by.has(c.column_id)) by.get(c.column_id).push(c);
  return cols.map((col) => {
    const list = by.get(col.id).sort((a, b) => (a.rank - b.rank) || (a.number - b.number));
    const live = ((view && view.cards) || []).filter((c) => c.column_id === col.id && !c.archived).length;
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
  COLUMN_KINDS, AUTOPILOT, PRIORITIES, KINDS, ROLES, ROUTE_PREFIX, isBoardsRoute, parseRoute, routeFor,
  may, matches, lanes, dropPlace, lamp, waitsOnMe, bump, checklist, holder, initials, actions, nextWait, touches, boardLine,
};
