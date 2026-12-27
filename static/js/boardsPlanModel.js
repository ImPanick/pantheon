// SPDX-License-Identifier: AGPL-3.0-or-later
//
// boardsPlanModel.js — how a board's plan is drawn, without a DOM (`B2710`).
//
// The owner, 2026-12-24, passing on a buddy's list (Agile, Waterfall, Stories,
// Calendar, Epic, Sprint): "make something meaningful in Pantheon for it...
// Im not super versed in this so idk what all of these are". So each word is
// something the board does (`src/boards/planning.py`), and the place a person
// meets it says what it is in plain words (`TERMS`).
//
// Here: those words, the plan's sections, an epic's and a sprint's progress in
// words, the timeline's bars, the month's weeks with what falls in them, and
// where a dragged card's dates go. `boardsPlan.js` draws it, `boardsView.js`
// is the board it is part of. Days are 'YYYY-MM-DD', read in UTC, as a card's
// due date is.

/** The three ways a board is worked: value, name, and what it means. */
export const METHODS = [
  ['flow', 'Flow', 'Cards move across as they are ready. Best when work arrives all the time.'],
  ['agile', 'Agile', 'Work in short sprints, usually two weeks. Look at what got done, then pick the next set.'],
  ['waterfall', 'Waterfall', 'Plan it all up front, then finish each phase before the next one opens.'],
];

export const TERMS = {
  epic: 'An epic is a goal too big for one card, like "People can sign in". It holds the stories that get you there, and its progress is theirs.',
  story: 'A story is one small piece someone can use, said from their side: who wants what, and why. It should fit in a day or two.',
  sprint: 'A sprint is a fixed stretch of time to finish a chosen set of cards. One runs at a time. What is left at the end moves to the next.',
  phase: 'A phase is one step of the plan, in order. The next one opens when every card in this one is done.',
  points: 'Points say how big a card is, not how many hours. 1 is tiny, 3 is a normal day, 8 is big enough to split. They are optional.',
  backlog: 'The backlog is everything you might do next. Nothing here has been promised yet.',
  burndown: 'What is left in the sprint, day by day. The dashed line is an even pace to zero.',
};

/** The question each "?" asks, for a reader who hears it. */
export const ASKS = {
  epic: 'What is an epic?', story: 'What is a story?', sprint: 'What is a sprint?', phase: 'What is a phase?',
  points: 'What are points?', backlog: 'What is the backlog?', burndown: 'What does this chart show?',
};

/** Sizes offered for a card. A number the board already holds is kept beside them. */
export const POINTS = [1, 2, 3, 5, 8, 13];
export const SPRINT_LENGTHS = [[7, '1 week'], [14, '2 weeks'], [21, '3 weeks'], [28, '4 weeks']];
export const EPIC_WORDS = {
  draft: 'Plan waiting for you', planning: 'Being planned', empty: 'No stories yet', todo: 'Not started',
  doing: 'Under way', finished: 'All stories done', done: 'Closed',
};

const DAY = 86400000;
const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];

// ── days ────────────────────────────────────────────────────────────────────

export const toDay = (v) => {
  const t = Date.parse(String(v || '').slice(0, 10));
  return Number.isFinite(t) ? t : null;
};
export const ymd = (t) => new Date(t).toISOString().slice(0, 10);
export const todayYmd = (now = Date.now()) => ymd(now);
/** "Dec 24", with the year when it isn't this one. */
export function dayWords(v, now = Date.now()) {
  const t = toDay(v);
  if (t === null) return '';
  const d = new Date(t);
  const words = `${MONTHS[d.getUTCMonth()].slice(0, 3)} ${d.getUTCDate()}`;
  return d.getUTCFullYear() === new Date(now).getUTCFullYear() ? words : `${words}, ${d.getUTCFullYear()}`;
}

const _n = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

// ── the board's way of working ──────────────────────────────────────────────

export const methodOf = (view) => (view && METHODS.some(([v]) => v === view.method) ? view.method : 'flow');
/** "sprint", "phase", or '' on a Flow board. */
export const stageWord = (view) => ({ agile: 'sprint', waterfall: 'phase' }[methodOf(view)] || '');
export const stagesOf = (view) => (view && view.stages) || [];
export const running = (view) => stagesOf(view).find((s) => s.state === 'active') || null;
export const nextPlanned = (view) => stagesOf(view).find((s) => s.state === 'planned') || null;
export const isEpic = (card) => !!card && card.kind === 'epic';
export const stageOf = (card, view) => stagesOf(view).find((s) => s.id === (card && card.stage_id)) || null;

/** The board's epics, open ones first, each with its progress. */
export function epics(view) {
  const all = ((view && view.cards) || []).filter((c) => isEpic(c) && !c.archived);
  const shut = (c) => (c.epic && c.epic.state === 'done' ? 1 : 0);
  return all.sort((a, b) => (shut(a) - shut(b)) || (a.number - b.number));
}

export function epicOf(card, view) {
  if (!card || !card.parent_id) return null;
  return ((view && view.cards) || []).find((c) => c.id === card.parent_id && isEpic(c)) || null;
}

/** How far along a sum is (`{total, done, points, points_done, unit}`): the
 *  share done, measured in points when it has them, and both in words. */
export function sum(s) {
  if (!s || !s.total) return { share: 0, words: 'No cards yet', points: '' };
  const pts = s.unit === 'points';
  const share = pts ? s.points_done / s.points : s.done / s.total;
  return {
    share: Math.max(0, Math.min(1, share || 0)),
    words: `${s.done} of ${_n(s.total, 'card')} done`,
    points: pts ? `${s.points_done} of ${_n(s.points, 'point')}` : '',
  };
}

/** What an epic says under its name. */
export function epicWords(e) {
  if (!e) return '';
  if (!e.total || e.state === 'planning') return EPIC_WORDS[e.state] || '';
  const stories = e.state === 'draft' ? `${_n(e.total, 'story', 'stories')} planned` : `${e.done} of ${_n(e.total, 'story', 'stories')} done`;
  return e.state === 'todo' || e.state === 'doing' ? stories : `${EPIC_WORDS[e.state]} · ${stories}`;
}

/** When a sprint or phase runs, in words. */
export function whenWords(s, now = Date.now()) {
  if (!s) return '';
  const span = s.from === s.to ? dayWords(s.from, now) : `${dayWords(s.from, now)} to ${dayWords(s.to, now)}`;
  if (s.state === 'done') return `Finished ${dayWords(s.to, now)}`;
  if (s.state !== 'active') return span;
  if (s.late_days) return `${_n(s.late_days, 'day')} over`;
  if (s.days_left === 0) return 'Last day today';
  return `${_n(s.days_left, 'day')} left`;
}

/** The line over the columns: what is running, how far along it is, what to
 *  press next, and a word when something is off. Null on a Flow board. */
export function nowLine(view, now = Date.now()) {
  const word = stageWord(view);
  if (!word) return null;
  const run = running(view);
  const next = nextPlanned(view);
  if (run) {
    const got = sum(run);
    const allDone = run.total > 0 && run.done === run.total;
    const after = word === 'phase' && next ? ` and open ${next.name}` : '';
    let note = '';
    if (allDone) note = `Everything in ${run.name} is done.`;
    else if (run.late_days && word === 'sprint') note = `${run.name} is over. Finish it and the rest moves to the next one.`;
    const last = stagesOf(view)[stagesOf(view).length - 1];
    if (!note && last && last.slip_days > 0) note = `${last.name} now ends ${dayWords(last.to, now)}, ${_n(last.slip_days, 'day')} later than planned.`;
    return {
      stage: run, title: run.name, goal: run.goal || '', when: whenWords(run, now), late: !!run.late_days, sum: got, note,
      // A phase closes only when its cards are done; a sprint can be finished any day.
      act: word === 'sprint' || allDone || !run.total ? { do: 'finish', words: `Finish ${run.name}${after}` } : null,
      ready: allDone || (word === 'sprint' && !!run.late_days),
    };
  }
  if (next) {
    const first = !stagesOf(view).some((s) => s.state === 'done');
    return {
      stage: next, title: next.name, goal: next.goal || '', when: `Planned, ${whenWords(next, now)}`, late: false, sum: sum(next),
      note: next.total ? '' : `Put cards in ${next.name} from the plan, then start it.`,
      act: next.total || word === 'phase' ? { do: 'start', words: first && word === 'phase' ? `Start the plan with ${next.name}` : `Start ${next.name}` } : { do: 'plan', words: 'Open the plan' },
      ready: false,
    };
  }
  return { stage: null, title: `Every ${word} is finished`, goal: '', when: '', late: false, sum: sum(null), note: '', act: { do: 'plan', words: 'Plan what is next' }, ready: false };
}

// ── the plan's sections ─────────────────────────────────────────────────────

const _byRank = (a, b) => (a.rank - b.rank) || (a.number - b.number);
const _kind = (card, view) => card.column || (((view && view.columns) || []).find((c) => c.id === card.column_id) || {}).kind || '';

/** The plan as sections of cards, top to bottom. Agile and Waterfall: what is
 *  running, what is planned, then the backlog (cards in none that aren't done),
 *  then what is finished. Flow: one section an epic, then the cards in none.
 *  `into` is what dropping a card on the section changes. */
export function sections(view, keep = () => true) {
  const live = ((view && view.cards) || []).filter((c) => !c.archived && !isEpic(c) && keep(c)).sort(_byRank);
  const out = [];
  if (stageWord(view)) {
    const known = new Set(stagesOf(view).map((s) => s.id));
    const at = (s) => ({ id: s.id, kind: 'stage', stage: s, title: s.name, cards: live.filter((c) => c.stage_id === s.id), into: s.state === 'done' ? null : { stage_id: s.id } });
    out.push(...stagesOf(view).filter((s) => s.state !== 'done').map(at));
    out.push({ id: 'backlog', kind: 'backlog', stage: null, title: stageWord(view) === 'phase' ? 'Not in a phase' : 'Backlog', cards: live.filter((c) => !known.has(c.stage_id) && _kind(c, view) !== 'done'), into: { stage_id: null } });
    out.push(...stagesOf(view).filter((s) => s.state === 'done').map(at).reverse());
    return out;
  }
  const es = epics(view);
  const ids = new Set(es.map((e) => e.id));
  for (const e of es) out.push({ id: e.id, kind: 'epic', epic: e, title: e.title, cards: live.filter((c) => c.parent_id === e.id), into: { parent_id: e.id } });
  out.push({ id: 'loose', kind: 'loose', title: es.length ? 'Not in an epic' : 'Cards', cards: live.filter((c) => !ids.has(c.parent_id) && _kind(c, view) !== 'done'), into: { parent_id: null } });
  return out;
}

/** A word when a planned sprint holds more than the board usually finishes. */
export function paceNote(stage, view) {
  const p = view && view.pace;
  if (!p || !stage || !stage.over_pace) return '';
  const usual = stage.unit === 'points' ? _n(p.points, 'point') : _n(p.cards, 'card');
  return `More than usual: this board finishes about ${usual} a sprint.`;
}

/** Each sprint or phase as a bar on one line of days: `{from, to, today, rows}`,
 *  with `left` and `width` in percent. Null when there is nothing to compare. */
export function timeline(view, now = Date.now()) {
  const rows = stagesOf(view);
  if (rows.length < 2) return null;
  const first = Math.min(...rows.map((s) => toDay(s.from)));
  const last = Math.max(...rows.map((s) => toDay(s.to))) + DAY;
  const all = Math.max(DAY, last - first);
  const pct = (t) => Math.round(((t - first) / all) * 10000) / 100;
  const today = toDay(todayYmd(now));
  return {
    from: ymd(first), to: ymd(last - DAY),
    today: today >= first && today < last ? pct(today) : null,
    rows: rows.map((s) => ({ stage: s, left: pct(toDay(s.from)), width: Math.max(0.8, pct(toDay(s.to) + DAY) - pct(toDay(s.from))) })),
  };
}

/** The burndown's points in a `w` by `h` box: what was left each day (`line`),
 *  an even pace to zero (`even`), and the last day's own point. Null until a
 *  second day exists, since one point is no line. */
export function burndown(stage, w = 240, h = 64) {
  const pts = (stage && stage.burn) || [];
  if (pts.length < 2) return null;
  const from = toDay(stage.from);
  const span = Math.max(1, (toDay(stage.to) - from) / DAY);
  const unit = stage.unit === 'points' ? stage.points : stage.total;
  const top = Math.max(1, unit, ...pts.map((p) => p.left));
  const x = (d) => Math.round((((toDay(d) - from) / DAY) / span) * w * 10) / 10;
  const y = (v) => Math.round((h - (v / top) * h) * 10) / 10;
  const line = pts.map((p) => ({ x: x(p.day), y: y(p.left), day: p.day, left: p.left }));
  return { line, even: [{ x: 0, y: y(unit) }, { x: w, y: h }], last: line[line.length - 1], unit: stage.unit };
}

// ── the month ───────────────────────────────────────────────────────────────

/** `{year, month}` moved by `by` months (`month` 0 to 11). */
export function stepMonth({ year, month }, by) {
  const d = new Date(Date.UTC(year, month + by, 1));
  return { year: d.getUTCFullYear(), month: d.getUTCMonth() };
}
export const monthOf = (v) => ({ year: Number(String(v).slice(0, 4)), month: Number(String(v).slice(5, 7)) - 1 });
export const monthWords = ({ year, month }) => `${MONTHS[month]} ${year}`;

/** What the calendar shows: the sprints or phases, then the cards that have a
 *  due day (from their start, when they have one). */
export function dated(view, keep = () => true) {
  const out = stagesOf(view).map((s) => ({ kind: s.kind, id: s.id, title: s.name, from: s.from, to: s.to, state: s.state, stage: s }));
  for (const c of (view && view.cards) || []) {
    const to = String(c.due || '').slice(0, 10);
    if (!to || c.archived || !keep(c)) continue;
    const start = String(c.starts || '').slice(0, 10);
    out.push({ kind: isEpic(c) ? 'epic' : 'card', id: c.id, title: c.title, ref: c.ref, from: start && start < to ? start : to, to, state: _kind(c, view) === 'done' ? 'done' : 'open', card: c });
  }
  return out;
}

/** The month as weeks. Each week has its seven days and `bars`: what falls in
 *  it, with the first column (1 to 7), how many days, and a row (`slot`) no
 *  two that overlap share. `more` counts, by day, what is past `rows`. */
export function weeks(items, { year, month }, { sunday = true, rows = 4, now = Date.now() } = {}) {
  const first = Date.UTC(year, month, 1);
  const lead = (new Date(first).getUTCDay() + (sunday ? 0 : 6)) % 7;
  const days = new Date(Date.UTC(year, month + 1, 0)).getUTCDate();
  const count = Math.ceil((lead + days) / 7);
  const today = todayYmd(now);
  const rank = { sprint: 0, phase: 0, epic: 1, card: 2 };
  const out = [];
  for (let w = 0; w < count; w += 1) {
    const start = first + (w * 7 - lead) * DAY;
    const end = start + 6 * DAY;
    const week = { days: [], bars: [], more: {} };
    for (let i = 0; i < 7; i += 1) {
      const t = start + i * DAY;
      week.days.push({ day: ymd(t), n: new Date(t).getUTCDate(), inside: new Date(t).getUTCMonth() === month, today: ymd(t) === today });
    }
    const taken = [];
    const here = items.filter((x) => toDay(x.from) <= end && toDay(x.to) >= start)
      .sort((a, b) => (rank[a.kind] - rank[b.kind]) || (toDay(a.from) - toDay(b.from)) || (toDay(b.to) - toDay(a.to)) || String(a.title).localeCompare(String(b.title)));
    for (const x of here) {
      const a = Math.max(0, Math.round((toDay(x.from) - start) / DAY));
      const z = Math.min(6, Math.round((toDay(x.to) - start) / DAY));
      let slot = 0;
      while ((taken[slot] || []).some(([p, q]) => a <= q && z >= p)) slot += 1;
      (taken[slot] = taken[slot] || []).push([a, z]);
      const bar = { ...x, col: a + 1, span: z - a + 1, slot, starts: toDay(x.from) >= start, ends: toDay(x.to) <= end, late: x.state === 'open' && x.to < today };
      if (slot < rows) week.bars.push(bar);
      else for (let i = a; i <= z; i += 1) week.more[week.days[i].day] = (week.more[week.days[i].day] || 0) + 1;
    }
    week.slots = Math.min(rows, taken.length);
    out.push(week);
  }
  return out;
}

/** Where a card's dates go when it is put on `day`: it is due then, and a card
 *  that takes several days keeps its length. */
export function moveDates(card, day) {
  const to = toDay(day);
  const due = toDay(card && card.due);
  const start = toDay(card && card.starts);
  if (to === null) return null;
  if (start === null || due === null || start >= due) return { due: ymd(to) };
  return { due: ymd(to), starts: ymd(to - (due - start)) };
}

// ── a story in its usual words ──────────────────────────────────────────────

const _tidy = (s) => String(s || '').trim().replace(/\s+/g, ' ').replace(/[.,;]+$/, '');

/** "As a member, I want to sign in, so that my chats are mine." */
export function storyWords({ who = '', want = '', so = '' } = {}) {
  const w = _tidy(want).replace(/^I want /i, '');
  if (!w) return '';
  const p = _tidy(who).replace(/^as\s+/i, '');
  const s = _tidy(so).replace(/^so that /i, '');
  return `${p ? `As ${p}, ` : ''}I want ${w}${s ? `, so that ${s}` : ''}.`;
}

/** Story titles typed one a line, bullets and blank lines dropped. */
export const lines = (text) => String(text || '').split('\n').map((l) => l.replace(/^\s*(?:[-*•]|\d+[.)])\s+/, '').trim()).filter(Boolean);

export default {
  METHODS, TERMS, ASKS, POINTS, SPRINT_LENGTHS, EPIC_WORDS, toDay, ymd, todayYmd, dayWords, methodOf, stageWord, stagesOf, running,
  nextPlanned, isEpic, stageOf, epics, epicOf, sum, epicWords, whenWords, nowLine, sections, paceNote, timeline, burndown,
  stepMonth, monthOf, monthWords, dated, weeks, moveDates, storyWords, lines,
};
