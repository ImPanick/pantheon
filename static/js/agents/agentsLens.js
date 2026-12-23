// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/agents/agentsLens.js
//
// `B2700`–`B2703`. How the Agents hall is looked at: the sorts, the groupings,
// the quick filters and the hire strip's order, all read off fields the hall
// already carries (`routes/agent_routes.py` `list_agents`, `Manifest.to_public`,
// `hires.hire_to_dict`). Nothing here asks the server anything and nothing here
// invents a field: a sort by fit reads the fit badge the server measured, a
// sort by caution reads the agent's own effects table, *Recently run* reads
// this person's hires' last runs.
//
// The owner, 2026-12-23: *"Sorting through the Agents in Pantheon is kind of a
// pain at times, give us different sort options as well, not just per category
// etc.. Be creative."*
//
// Fast with the whole shipped hall (259 agents and counting): every fact a
// sort, a group or a filter reads is worked out once per answer from the
// server (`indexAgents`), so a keystroke in the search box or a change of sort
// compares precomputed numbers and strings and never re-reads an agent.
//
// Pure: no DOM. `agentsWindow.js` draws the menus and calls these.

/** What an effect weighs when the agent may do it without asking. The keys are
 *  `ToolEffect`'s values (`src/tool_capabilities.py`), as `EFFECT_WORDS` is.
 *  Heavier is further from the person's hand: deleting, acting outside
 *  Pantheon and changing settings most, reading least. */
export const EFFECT_WEIGHT = {
  destructive: 5, external_side_effect: 5, admin_change: 5,
  execute_code: 4, network_egress: 3, write_private: 3,
  write_workspace: 2, read_private: 2, ui_side_effect: 1,
  read_workspace: 1, read_public: 1, brokered_network_read: 1, user_interaction: 0,
};

/** The fit badge's order, best first (`src/agents/fit.py` `WORDS`). */
const FIT_RANK = { 'runs-well': 0, 'runs-slowly': 1, 'not-measured': 2, 'needs-bigger': 3 };

const SCHEDULED = new Set(['daily', 'weekly', 'cron']);

export const DEPARTMENT_LABELS = {
  management: 'Management', engineering: 'Engineering', qa: 'QA', ai: 'AI', devops: 'DevOps',
  security: 'Security', data: 'Data', design: 'Design', product: 'Product', marketing: 'Marketing',
  sales: 'Sales', support: 'Support', finance: 'Finance', 'legal-people': 'Legal & People',
  operations: 'Operations',
};

/** The sorts, in the menu's order. `hint` is the line under each, so a person
 *  can tell what a sort does before picking it (`Law 15`). */
export const SORTS = [
  { id: 'hall', label: 'Hall order', hint: 'The order the hall comes in' },
  { id: 'name', label: 'Name, A to Z', hint: 'Alphabetical' },
  { id: 'name-desc', label: 'Name, Z to A', hint: 'Reverse alphabetical' },
  { id: 'newest', label: 'Newest arrivals', hint: 'Latest release wave first' },
  { id: 'starred', label: 'Starred first', hint: 'The hall’s picks on top' },
  { id: 'fit', label: 'Best fit for your model', hint: 'Measured to run well on your model first' },
  { id: 'recent', label: 'Recently run', hint: 'Your agents’ latest runs first' },
  { id: 'summoned', label: 'Summoned first', hint: 'The ones you already have on top' },
  { id: 'cautious', label: 'Most cautious first', hint: 'Does the least without asking you' },
  { id: 'handsoff', label: 'Most hands-off first', hint: 'Does the most without asking you' },
  { id: 'quick', label: 'Quickest runs', hint: 'Shortest time limit per run first' },
  { id: 'toolkit', label: 'Biggest toolkit', hint: 'Most tools first' },
  { id: 'shuffle', label: 'Shuffle', hint: 'A fresh random order to browse' },
];

export const GROUPS = [
  { id: 'section', label: 'Section', hint: 'The hall’s own sections' },
  { id: 'family', label: 'Family', hint: 'Everyday, Knowledge, Engineering, Business' },
  { id: 'department', label: 'Department', hint: 'The desk it would sit at' },
  { id: 'role', label: 'Role', hint: 'Leads, workers and reviewers' },
  { id: 'start', label: 'How it starts', hint: 'Schedule, event, webhook or by hand' },
  { id: 'power', label: 'What it does on its own', hint: 'Grouped by its boldest step without asking' },
  { id: 'fit', label: 'Fit on your model', hint: 'What was measured on your model' },
  { id: 'status', label: 'Summoned or not', hint: 'Yours apart from the rest' },
  { id: 'source', label: 'Where it came from', hint: 'Shipped, made here, your group’s or yours' },
  { id: 'letter', label: 'First letter', hint: 'A to Z, like an index' },
  { id: 'none', label: 'No groups', hint: 'One list' },
];

/** The quick filters. Ticked ones all have to hold (AND). `excludes` names the
 *  one that cannot hold beside it, so ticking one unticks the other. */
export const FACETS = [
  { id: 'summoned', label: 'Summoned by you', excludes: 'unsummoned', test: (f) => f.hired },
  { id: 'unsummoned', label: 'Not summoned yet', excludes: 'summoned', test: (f) => !f.hired },
  { id: 'starred', label: 'Starred', test: (f) => f.starred },
  { id: 'made', label: 'Made here', test: (f) => f.source !== 'shipped' },
  { id: 'auto', label: 'Runs on its own', test: (f) => f.start !== 'hand' },
  { id: 'fits', label: 'Fits your model', test: (f) => f.fits },
  { id: 'gentle', label: 'Only reads without asking', test: (f) => f.powerTier === 0 },
];

/** The hire strip's orders. `added` is the server's (`created_at`). */
export const HIRE_SORTS = [
  { id: 'added', label: 'First summoned', hint: 'The order you summoned them in' },
  { id: 'newest', label: 'Last summoned', hint: 'Your newest first' },
  { id: 'attention', label: 'Needs you first', hint: 'Waiting on you, then on, then paused' },
  { id: 'recent', label: 'Recently run', hint: 'Latest run first' },
  { id: 'next', label: 'Next to run', hint: 'Soonest scheduled run first' },
  { id: 'name', label: 'Name, A to Z', hint: 'Alphabetical' },
];

export const DEFAULT_LENS = Object.freeze({
  sort: 'hall', group: 'section', view: 'cards', facets: [], hireSort: 'added',
});

// ── facts ───────────────────────────────────────────────────────────────────

function _ms(iso) {
  if (!iso) return 0;
  const t = Date.parse(iso);
  return Number.isNaN(t) ? 0 : t;
}

/** How an agent starts, in one word: the first trigger that is not *by hand*. */
export function startKind(triggers) {
  let kind = 'hand';
  for (const t of triggers || []) {
    const on = t && t.on;
    if (SCHEDULED.has(on)) return 'schedule';
    if (on === 'event') kind = 'event';
    else if (on === 'webhook' && kind === 'hand') kind = 'webhook';
  }
  return kind;
}

/** The boldest step it takes without asking: 0 only reads, 1 writes, 2 runs
 *  commands or reaches other machines, 3 acts outside Pantheon, changes
 *  settings or deletes. Read off the agent's own table, where silence asks
 *  (`hires.manifest_effects`' cautious default). */
export function powerOf(effects) {
  let score = 0;
  let asks = 0;
  let allowed = 0;
  let tier = 0;
  for (const [effect, rule] of Object.entries(effects || {})) {
    if (rule === 'ask') { asks += 1; continue; }
    if (rule !== 'allow') continue;
    allowed += 1;
    score += EFFECT_WEIGHT[effect] ?? 1;
    if (effect === 'destructive' || effect === 'external_side_effect' || effect === 'admin_change') tier = 3;
    else if ((effect === 'execute_code' || effect === 'network_egress') && tier < 2) tier = 2;
    else if ((effect === 'write_workspace' || effect === 'write_private' || effect === 'ui_side_effect') && tier < 1) tier = 1;
  }
  return { score, asks, allowed, tier };
}

/** Every fact a sort, a group or a filter reads, worked out once per agent. */
export function agentFacts(agent, { order = 0, family = '', hire = null, hired = false } = {}) {
  const a = agent || {};
  const power = powerOf(a.effects);
  const short = (a.needs_check && a.needs_check.short) || [];
  const badge = (a.fit && a.fit.badge) || 'not-measured';
  const name = String(a.name || a.id || '');
  const first = name.trim().charAt(0).toUpperCase();
  return {
    order,
    name: name.toLowerCase(),
    letter: /[A-Z]/.test(first) ? first : '#',
    hay: [a.name, a.tagline, a.section_label, a.department, a.role, a.starts_on,
      (a.tools || []).join(' '), (a.skills || []).join(' ')].join(' ').toLowerCase(),
    starred: !!a.starred,
    source: a.source || 'shipped',
    wave: Number(a.wave) || 0,
    fitBadge: badge,
    fitRank: (FIT_RANK[badge] ?? 2) + (short.length ? 0.5 : 0),
    fits: !short.length && badge !== 'needs-bigger',
    start: startKind(a.triggers),
    power: power.score,
    asks: power.asks,
    allowed: power.allowed,
    powerTier: power.tier,
    tools: (a.tools || []).length,
    minutes: Number((a.budget || {}).max_minutes) || 10,
    department: a.department || '',
    role: a.role || 'worker',
    family,
    hired,
    lastRun: hire && hire.last_run ? _ms(hire.last_run.started_at) : 0,
  };
}

/** `id → facts` for the hall, from one answer of `GET /api/agents`. The hire a
 *  fact reads is this person's own, as **Summoned** on a card is. */
export function indexAgents(data) {
  const d = data || {};
  const family = new Map((d.sections || []).map((s) => [s.id, s.family || '']));
  const mine = new Map();
  for (const h of d.hires || []) {
    if (h.owner !== d.me) continue;
    const had = mine.get(h.agent_id);
    // Two hires of one agent: the one that ran last speaks for it.
    if (!had || _ms(h.last_run && h.last_run.started_at) > _ms(had.last_run && had.last_run.started_at)) {
      mine.set(h.agent_id, h);
    }
  }
  const out = new Map();
  (d.agents || []).forEach((a, i) => {
    out.set(a.id, agentFacts(a, {
      order: i, family: family.get(a.section) || '', hire: mine.get(a.id) || null, hired: mine.has(a.id),
    }));
  });
  return out;
}

function _facts(index, a, i) {
  return (index && index.get(a.id)) || agentFacts(a, { order: i });
}

// ── finding, sorting, grouping ──────────────────────────────────────────────

/** Which agents a search, a section chip and the quick filters leave, in the
 *  order they came. Every word of the search has to appear somewhere in the
 *  agent's name, tagline, section, department, role, schedule, tools or skills. */
export function findAgents(agents, { query = '', section = '', facets = [], index = null } = {}) {
  const words = String(query || '').trim().toLowerCase().split(/\s+/).filter(Boolean);
  const tests = (facets || []).map((id) => FACETS.find((f) => f.id === id)).filter(Boolean);
  return (agents || []).filter((a, i) => {
    if (section && a.section !== section) return false;
    if (!words.length && !tests.length) return true;
    const f = _facts(index, a, i);
    for (const w of words) if (!f.hay.includes(w)) return false;
    for (const t of tests) if (!t.test(f)) return false;
    return true;
  });
}

/** A seeded shuffle key, so *Shuffle* holds still until it is pressed again. */
function _mix(seed, n) {
  let x = (seed ^ (n * 0x9e3779b1)) >>> 0;
  x ^= x >>> 16; x = Math.imul(x, 0x85ebca6b) >>> 0;
  x ^= x >>> 13; x = Math.imul(x, 0xc2b2ae35) >>> 0;
  x ^= x >>> 16;
  return x >>> 0;
}

const _BY = {
  hall: () => 0,
  name: (a, b) => a.name.localeCompare(b.name),
  'name-desc': (a, b) => b.name.localeCompare(a.name),
  newest: (a, b) => b.wave - a.wave,
  starred: (a, b) => Number(b.starred) - Number(a.starred),
  fit: (a, b) => a.fitRank - b.fitRank,
  recent: (a, b) => b.lastRun - a.lastRun || Number(b.hired) - Number(a.hired),
  summoned: (a, b) => Number(b.hired) - Number(a.hired),
  cautious: (a, b) => a.power - b.power || b.asks - a.asks,
  handsoff: (a, b) => b.power - a.power || a.asks - b.asks,
  quick: (a, b) => a.minutes - b.minutes,
  toolkit: (a, b) => b.tools - a.tools,
};

/** The agents in a sort's order; a tie keeps the hall's order. Returns a new
 *  array and leaves the one given as it was. */
export function sortAgents(agents, sortId, { index = null, seed = 1 } = {}) {
  const rows = (agents || []).map((a, i) => ({ a, f: _facts(index, a, i) }));
  if (sortId === 'shuffle') {
    rows.forEach((r) => { r.k = _mix(seed, r.f.order + 1); });
    rows.sort((x, y) => x.k - y.k || x.f.order - y.f.order);
  } else {
    const by = _BY[sortId] || _BY.hall;
    rows.sort((x, y) => by(x.f, y.f) || x.f.order - y.f.order);
  }
  return rows.map((r) => r.a);
}

const START_GROUPS = [
  ['schedule', 'On a schedule'], ['event', 'When something happens'],
  ['webhook', 'From a webhook'], ['hand', 'When you run it'],
];
const POWER_GROUPS = [
  [0, 'Only reads without asking'], [1, 'Writes without asking'],
  [2, 'Runs commands without asking'], [3, 'Acts outside Pantheon or deletes without asking'],
];
const ROLE_GROUPS = [['lead', 'Leads'], ['worker', 'Workers'], ['reviewer', 'Reviewers']];
const SOURCE_GROUPS = [
  ['own', 'Yours'], ['group', 'From your group'], ['platform', 'Made here'], ['shipped', 'Shipped with Pantheon'],
];
const FIT_GROUPS = [
  ['runs-well', 'Runs well'], ['runs-slowly', 'Runs, slowly'],
  ['not-measured', 'Not measured'], ['needs-bigger', 'Needs a bigger model'],
];

/** The groups a grouping makes of agents already sorted, each keeping that
 *  order; a group nobody is in is left out, so a heading never sits on
 *  nothing. `{id, label, agents}` each; `id` is the section's own id when
 *  grouped by section, so the hall's `data-section` keeps meaning a section. */
export function groupAgents(agents, groupId, { sections = [], families = [], index = null } = {}) {
  const list = agents || [];
  const known = new Map(list.map((a, i) => [a, _facts(index, a, i)]));
  const facts = (a) => known.get(a);
  const bucket = (keyOf, order) => {
    const by = new Map(order.map(([k, label]) => [String(k), { id: String(k), label, agents: [] }]));
    for (const a of list) {
      const k = String(keyOf(a));
      if (!by.has(k)) by.set(k, { id: k, label: k, agents: [] });
      by.get(k).agents.push(a);
    }
    return [...by.values()].filter((g) => g.agents.length);
  };
  switch (groupId) {
    case 'none':
      return list.length ? [{ id: 'all', label: 'All agents', agents: list }] : [];
    case 'family':
      return bucket((a) => facts(a).family || 'other',
        [...(families || []).map((f) => [f.id, f.label]), ['other', 'Other']]);
    case 'department':
      return bucket((a) => facts(a).department || 'none',
        [...Object.entries(DEPARTMENT_LABELS), ['none', 'No department']]);
    case 'role': return bucket((a) => facts(a).role, ROLE_GROUPS);
    case 'start': return bucket((a) => facts(a).start, START_GROUPS);
    case 'power': return bucket((a) => facts(a).powerTier, POWER_GROUPS);
    case 'fit': return bucket((a) => facts(a).fitBadge, FIT_GROUPS);
    case 'source': return bucket((a) => facts(a).source, SOURCE_GROUPS);
    case 'status':
      return bucket((a) => (facts(a).hired ? 'yes' : 'no'), [['yes', 'Summoned'], ['no', 'Not summoned yet']]);
    case 'letter': {
      const letters = [...'ABCDEFGHIJKLMNOPQRSTUVWXYZ', '#'].map((c) => [c, c]);
      return bucket((a) => facts(a).letter, letters);
    }
    default: {
      const out = [];
      const by = new Map((sections || []).map((s) => [s.id, { ...s, agents: [] }]));
      for (const a of list) { const g = by.get(a.section); if (g) g.agents.push(a); }
      for (const g of by.values()) if (g.agents.length) out.push(g);
      return out;
    }
  }
}

/** The hire strip in an order. The server's own (`created_at`) is `added`. */
export function sortHires(hires, sortId) {
  const rows = (hires || []).map((h, i) => ({ h, i }));
  const rank = (h) => (h.attention || h.status === 'attention' ? 0
    : h.status === 'trial' ? 1 : h.status === 'on' ? 2 : 3);
  const next = (h) => _ms(h.next_run) || Number.MAX_SAFE_INTEGER;
  const last = (h) => _ms(h.last_run && h.last_run.started_at);
  const by = {
    newest: (x, y) => y.i - x.i,
    attention: (x, y) => rank(x.h) - rank(y.h),
    recent: (x, y) => last(y.h) - last(x.h),
    next: (x, y) => next(x.h) - next(y.h),
    name: (x, y) => String(x.h.name || '').toLowerCase().localeCompare(String(y.h.name || '').toLowerCase()),
  }[sortId];
  if (by) rows.sort((x, y) => by(x, y) || x.i - y.i);
  return rows.map((r) => r.h);
}

/** A stored lens, held to the menus' own ids: a value that names no sort,
 *  grouping or filter (an older build's, or one typed by hand) falls back. */
export function cleanLens(raw) {
  const r = raw && typeof raw === 'object' ? raw : {};
  const has = (list, id) => list.some((x) => x.id === id);
  const facets = Array.isArray(r.facets) ? r.facets.filter((id) => has(FACETS, id)) : [];
  return {
    sort: has(SORTS, r.sort) ? r.sort : DEFAULT_LENS.sort,
    group: has(GROUPS, r.group) ? r.group : DEFAULT_LENS.group,
    view: r.view === 'list' ? 'list' : 'cards',
    facets: [...new Set(facets)],
    hireSort: has(HIRE_SORTS, r.hireSort) ? r.hireSort : DEFAULT_LENS.hireSort,
  };
}

/** Ticks or unticks a quick filter, unticking the one it cannot hold beside. */
export function toggleFacet(facets, id) {
  const on = new Set(facets || []);
  if (on.has(id)) { on.delete(id); return [...on]; }
  const f = FACETS.find((x) => x.id === id);
  if (!f) return [...on];
  if (f.excludes) on.delete(f.excludes);
  on.add(id);
  return FACETS.map((x) => x.id).filter((x) => on.has(x));
}
