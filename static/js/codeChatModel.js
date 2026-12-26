// SPDX-License-Identifier: AGPL-3.0-or-later
// The Code chat's reasoning, with no page in it (`code-ide` P4, `B2323`):
// what a typed message means before it is sent, what a stream event says,
// and how the review pane turns hunk decisions into the text it saves.
// `codeChat.js` and `codeReview.js` draw; this decides, and is tested under
// node (`tests/test_the_code_chat_reads_references_and_reviews_hunks_js.py`).

/** The biggest slice of a file one `@path#L…` reference sends, in lines. A
 *  bigger range is cut here and the message says so. */
export const REF_MAX_LINES = 400;
/** How many references one message expands; more stay as written. */
export const REF_MAX = 12;

// `@path`, `@path#L10`, `@path#L10-40` (and `#L10-L40`, VS Code's way). A
// path is anything up to whitespace that is not an e-mail address: the `@`
// must start the message or follow a space or an opening bracket. A space or a
// backslash in a path is written with a backslash before it (`escapePath`).
const REF = /(^|[\s([{])@((?:[^\s#@`'"<>()\\]|\\[ \\])+?)(?:#L(\d+)(?:-L?(\d+))?)?(?=$|[\s,;:!?)\]}]|\.(?:\s|$))/g;

/** The `@` references in a message: `[{ raw, path, start, end, index }]`,
 *  `start`/`end` 1-based lines (null for the whole file), the range put the
 *  right way round. A path that climbs out (`..`) or is absolute is left out:
 *  a reference is to a file of the open project. */
export function parseRefs(text) {
  const out = [];
  const s = String(text || '');
  REF.lastIndex = 0;
  let m;
  while ((m = REF.exec(s)) && out.length < REF_MAX) {
    const path = m[2].replace(/\\([ \\])/g, '$1').replace(/^\.\//, '');
    if (!path || path.startsWith('/') || path.split('/').includes('..')) continue;
    let start = m[3] ? Number(m[3]) : null;
    let end = m[4] ? Number(m[4]) : start;
    if (start !== null && end !== null && end < start) [start, end] = [end, start];
    const raw = m[0].slice(m[1].length);
    out.push({ raw, path, start, end, index: m.index + m[1].length });
  }
  return out;
}

/** A path as a reference writes it: a backslash and a space each with a
 *  backslash before it, so `parseRefs` reads the same path back. */
export function escapePath(path) {
  return String(path || '').replace(/[\\ ]/g, (c) => `\\${c}`);
}

/** The reference a selection is: `@path#L10-40`, or `#L10` for one line. */
export function selectionRef(path, fromLine, toLine) {
  const p = escapePath(path);
  if (!fromLine) return `@${p}`;
  const a = Math.min(fromLine, toLine || fromLine);
  const b = Math.max(fromLine, toLine || fromLine);
  return a === b ? `@${p}#L${a}` : `@${p}#L${a}-${b}`;
}

/** The `@` word the caret is in while typing, for completion:
 *  `{ from, to, query }` (`from` is the `@`), or null. */
export function refAt(text, caret) {
  const s = String(text || '');
  const at = Math.max(0, Math.min(Number(caret) || 0, s.length));
  let i = at - 1;
  while (i >= 0 && !/\s/.test(s[i]) && s[i] !== '@') i -= 1;
  if (i < 0 || s[i] !== '@') return null;
  if (i > 0 && !/[\s([{]/.test(s[i - 1])) return null;
  let j = at;
  while (j < s.length && !/\s/.test(s[j])) j += 1;
  return { from: i, to: j, query: s.slice(i + 1, at).replace(/#.*$/, '') };
}

const FENCE_LANG = {
  py: 'python', js: 'javascript', mjs: 'javascript', ts: 'typescript', tsx: 'tsx', jsx: 'jsx',
  rs: 'rust', go: 'go', java: 'java', c: 'c', h: 'c', cpp: 'cpp', cc: 'cpp', hpp: 'cpp',
  cs: 'csharp', rb: 'ruby', php: 'php', sh: 'bash', bash: 'bash', zsh: 'bash', ps1: 'powershell',
  json: 'json', yml: 'yaml', yaml: 'yaml', toml: 'toml', md: 'markdown', html: 'html',
  css: 'css', sql: 'sql', kt: 'kotlin', swift: 'swift', lua: 'lua', r: 'r', xml: 'xml',
};

function _fence(text) {
  // A fence longer than any run of backticks inside, so the file cannot end it.
  let longest = 2;
  for (const run of String(text).match(/`+/g) || []) longest = Math.max(longest, run.length);
  return '`'.repeat(longest + 1);
}

/** One reference's block for the message: the lines it names, numbered as
 *  the file numbers them, under a line saying which file and which lines.
 *  `fileText` is the whole file. Returns `{ block, start, end, cut }`. */
export function snippet(ref, fileText) {
  const lines = String(fileText ?? '').split('\n');
  if (lines.length > 1 && lines[lines.length - 1] === '') lines.pop();
  const total = lines.length;
  let start = ref.start ? Math.max(1, Math.min(ref.start, total)) : 1;
  let end = ref.start ? Math.max(start, Math.min(ref.end || ref.start, total)) : total;
  let cut = false;
  if (end - start + 1 > REF_MAX_LINES) { end = start + REF_MAX_LINES - 1; cut = true; }
  const body = lines.slice(start - 1, end).join('\n');
  const ext = String(ref.path).toLowerCase().split('.').pop();
  const fence = _fence(body);
  const where = ref.start || cut ? `${ref.path}, lines ${start}-${end} of ${total}` : `${ref.path} (${total} lines)`;
  const note = cut ? ` — cut at ${REF_MAX_LINES} lines` : '';
  return { block: `${where}${note}:\n${fence}${FENCE_LANG[ext] || ''}\n${body}\n${fence}`, start, end, cut };
}

/** The message the model is sent: what was typed, then each reference's
 *  block. `blocks` are `snippet(...).block`s, or a sentence for a file that
 *  could not be read. */
export function withReferences(text, blocks) {
  const extra = (blocks || []).filter(Boolean);
  if (!extra.length) return String(text || '');
  return `${String(text || '').trimEnd()}\n\nReferenced from the open project:\n\n${extra.join('\n\n')}`;
}

/** `!command` runs in the active terminal instead of going to the model.
 *  Returns the command, or null. `!!` at the start is a message that begins
 *  with one `!`. */
export function bangCommand(text) {
  const s = String(text || '');
  if (!s.startsWith('!') || s.startsWith('!!')) return null;
  const cmd = s.slice(1).trim();
  return cmd || null;
}

/** What a message is: `{ kind: 'shell', command }`, `{ kind: 'side', text }`
 *  for `/btw …` (a side question that stays out of the chat), `{ kind:
 *  'undo' }` / `redo`, or `{ kind: 'message', text }`. */
export function intentOf(text) {
  const s = String(text || '');
  const cmd = bangCommand(s);
  if (cmd) return { kind: 'shell', command: cmd };
  const t = s.trim();
  if (/^\/btw(\s|$)/i.test(t)) return { kind: 'side', text: t.slice(4).trim() };
  if (/^\/undo$/i.test(t)) return { kind: 'undo' };
  if (/^\/redo$/i.test(t)) return { kind: 'redo' };
  // `B2324`: a project's, the person's, a skill's, Pantheon's or an MCP
  // server's command. `//text` sends `/text` as it is.
  const cm = COMMAND.exec(t);
  if (cm) return { kind: 'command', name: cm[1], args: (cm[2] || '').trim(), text: t };
  if (s.startsWith('//')) return { kind: 'message', text: s.slice(1) };
  return { kind: 'message', text: s.startsWith('!!') ? s.slice(1) : s };
}

const COMMAND = /^\/([A-Za-z0-9][A-Za-z0-9._:-]{0,63})(?:\s+([\s\S]*))?$/;

/** The command name being typed: the message starts with `/` and the caret
 *  is still in its first word. `{ query, to }`, or null. */
export function commandAt(text, caret) {
  const s = String(text || '');
  const at = Math.max(0, Math.min(Number(caret) || 0, s.length));
  if (!s.startsWith('/') || s.startsWith('//')) return null;
  const head = s.slice(0, at);
  if (/\s/.test(head)) return null;
  let to = at;
  while (to < s.length && !/\s/.test(s[to])) to += 1;
  return { query: head.slice(1), to };
}

/** The commands to offer for `query`: names starting with it first, then
 *  names holding it, then descriptions holding it; ten at most. */
export function commandsFor(list, query) {
  const q = String(query || '').toLowerCase();
  const scored = [];
  for (const c of Array.isArray(list) ? list : []) {
    const name = String(c.name || '').toLowerCase();
    const desc = String(c.description || '').toLowerCase();
    let score = -1;
    if (!q) score = 1;
    else if (name.startsWith(q)) score = 3;
    else if (name.includes(q)) score = 2;
    else if (desc.includes(q)) score = 1;
    if (score >= 0) scored.push({ c, score });
  }
  scored.sort((a, b) => b.score - a.score || String(a.c.name).localeCompare(String(b.c.name)));
  return scored.slice(0, 10).map((x) => x.c);
}

/** The model a command names (`provider/model` as OpenCode writes it, or the
 *  bare id) among the chat's models, or null. */
export function modelFor(models, want) {
  const w = String(want || '').trim();
  if (!w) return null;
  const list = Array.isArray(models) ? models : [];
  return list.find((m) => m.model === w)
    || list.find((m) => w.endsWith(`/${m.model}`) || String(m.model).endsWith(`/${w}`))
    || null;
}

/** The agent picker's options (`B2324`): Pantheon's own agent first, then
 *  the project's and the person's agents from Markdown, a subagent marked as
 *  one. Each is `{ value, label, title }`; `value` is the chat's `agent`. */
export function agentOptions(list) {
  const out = [{ value: '', label: 'Pantheon’s agent', title: 'No project agent: Pantheon’s own, with every tool you allow' }];
  for (const a of Array.isArray(list) ? list : []) {
    if (!a || !a.id || !a.name) continue;
    const kind = a.mode === 'subagent' ? ' (subagent)' : '';
    const where = a.source === 'user' ? 'yours' : 'this project’s';
    const tools = Array.isArray(a.tools) ? `only ${a.tools.join(', ') || 'no tools'}` : '';
    const denied = Array.isArray(a.denied) && a.denied.length ? `not ${a.denied.join(', ')}` : '';
    const limits = [tools, denied].filter(Boolean).join('; ');
    out.push({
      value: a.id,
      label: `${a.name}${kind}`,
      title: [`${a.name}, ${where}${a.description ? `: ${a.description}` : ''}`, limits && `Tools: ${limits}.`, a.model && `Model: ${a.model}.`]
        .filter(Boolean).join(' '),
    });
  }
  return out;
}

/** `code-ide` P11 (`B2331`). The picker's groups beyond the project's own
 *  agents: the person's saved agents (the agents hall's, approved ones
 *  only, as `/api/code/agents` lists them) and the leads of their open
 *  Apollo goals. Each group is `{ label, options }`, each option as
 *  `agentOptions` makes them; an empty group is left out. */
export function teamOptions(saved, leads) {
  const groups = [];
  const savedOpts = (Array.isArray(saved) ? saved : [])
    .filter((a) => a && a.id && a.name)
    .map((a) => ({ value: a.id, label: a.name, title: `${a.name}, one of your saved agents${a.tagline ? `: ${a.tagline}` : ''}. Its own tools and steps, never more than this chat holds.` }));
  if (savedOpts.length) groups.push({ label: 'Your saved agents', options: savedOpts });
  const leadOpts = (Array.isArray(leads) ? leads : [])
    .filter((a) => a && a.id && a.name)
    .map((a) => ({ value: a.id, label: `${a.name}${a.goal_title ? ` (${a.goal_title})` : ''}`, title: `Apollo’s lead for “${a.goal_title || 'a goal'}”. Its tools, never more than this chat holds; outside your workstation each run, write or site it reaches asks first.` }));
  if (leadOpts.length) groups.push({ label: 'Apollo’s goal leads', options: leadOpts });
  return groups;
}

/** The words for who changed a file, in the reload line: "Apollo's lead
 *  (Cart fixer) changed cart.py". Without a name, the workstation did. */
export function changedBy(name, file) {
  return name ? `${name} changed ${file}` : `${file} changed in your workstation`;
}

/** One line for the log from a stream event, or null for an event the log
 *  does not show. */
export function toolLine(ev) {
  if (!ev || typeof ev !== 'object') return null;
  const tool = String(ev.tool || ev.name || '');
  if (ev.type === 'tool_start' && tool) {
    const what = String(ev.command || ev.path || '').split('\n')[0].trim();
    return { id: ev.id || ev.tool_call_id || '', tool, text: what ? `${tool}: ${what.slice(0, 160)}` : tool, state: 'running' };
  }
  if (ev.type === 'tool_output' && tool) {
    const failed = (ev.exit_code !== undefined && ev.exit_code !== null && Number(ev.exit_code) !== 0)
      || ev.status === 'error' || ev.status === 'failed';
    return { id: ev.id || ev.tool_call_id || '', tool, state: failed ? 'failed' : 'done' };
  }
  if (ev.type === 'tool_blocked' && tool) {
    return { id: ev.id || ev.tool_call_id || '', tool, text: `${tool} was not run: ${String(ev.reason || ev.error || 'blocked')}`, state: 'failed' };
  }
  return null;
}

/** The chat's messages to draw, from `GET /api/history/{sid}`:
 *  `[{ role, text, n }]`, where `n` numbers the person's messages from 1 —
 *  the number their checkpoint mark carries and a revert names. Hidden rows
 *  (a compaction) are left out, as the history route leaves them out. */
export function turnsOf(history) {
  const out = [];
  let n = 0;
  for (const m of Array.isArray(history) ? history : []) {
    if (!m || (m.metadata && m.metadata.hidden)) continue;
    if (m.role !== 'user' && m.role !== 'assistant') continue;
    const text = typeof m.content === 'string' ? m.content
      : Array.isArray(m.content) ? m.content.map((p) => (p && p.text) || '').join('') : '';
    if (m.role === 'user') n += 1;
    const turn = { role: m.role, text, n: m.role === 'user' ? n : 0 };
    // `B2437`: the row's id, which a fork through it names.
    const id = m.metadata && m.metadata._db_id;
    if (id) turn.id = String(id);
    const passback = ((m.metadata && m.metadata.agent_notes) || []).find((x) => x && x.type === 'apollo_passback');
    if (passback) turn.passback = passback;              // `B3011`
    // `B2435`: a run that went on by itself and a compaction are drawn as a
    // quiet line, not as a message the person wrote or a reply. Still counted,
    // so the numbers stay the checkpoints' numbers.
    if (m.role === 'user' && isContinuation(text)) turn.note = 'continued';
    if (m.role === 'assistant' && m.metadata && m.metadata.compacted) turn.note = 'compacted';
    out.push(turn);
  }
  return out;
}

/** `B2437`. The row a highlight-fork from turn `at` goes through, as the main
 *  chat's (`replyQuotes.forkTarget`): the last reply before the person's next
 *  message, starting at that turn, so a highlight in a reply forks through it
 *  and one in the person's own message through the reply that answered it.
 *  Its id, or '' when there is no saved reply there yet. */
export function forkThrough(turns, at) {
  const list = Array.isArray(turns) ? turns : [];
  const i0 = Number(at);
  if (!Number.isInteger(i0) || i0 < 0 || i0 >= list.length) return '';
  let id = list[i0].role === 'assistant' ? (list[i0].id || '') : '';
  for (let i = i0 + 1; i < list.length; i += 1) {
    if (list[i].role === 'user') break;
    if (list[i].role === 'assistant' && list[i].id) id = list[i].id;
  }
  return id;
}

/** The body for `POST /api/session/{sid}/truncate` that cuts the chat back
 *  to before the person's message `n` of `total`: the server finds it by
 *  counting back from the newest and checks its words. */
export function cutBefore(n, total, text) {
  return { from_user_message: { index_from_end: total - n, text: String(text || '').slice(0, 400) } };
}

/** The checkpoint a chat's message `n` started from, among the rows of
 *  `GET /api/code/checkpoints?session=` (newest first), or null. */
export function markFor(rows, n) {
  return (rows || []).find((r) => r.when === 'message' && String(r.message) === String(n)) || null;
}

/** The text a file is saved with after the review pane's decisions: the
 *  agent's version (`after`) with every rejected chunk put back as it was in
 *  `before`. `chunks` are `@codemirror/merge`'s `Chunk.build(before, after)`;
 *  `rejected` is a Set of their indexes. */
export function applyDecisions(before, after, chunks, rejected) {
  const a = String(before ?? '');
  let b = String(after ?? '');
  const list = [...(chunks || [])].map((c, i) => ({ c, i })).filter(({ i }) => rejected && rejected.has(i));
  // From the end, so earlier positions stay right.
  list.sort((x, y) => y.c.fromB - x.c.fromB);
  for (const { c } of list) {
    const fromB = Math.min(c.fromB, b.length);
    const toB = Math.min(c.toB, b.length);
    const fromA = Math.min(c.fromA, a.length);
    const toA = Math.min(c.toA, a.length);
    b = b.slice(0, fromB) + a.slice(fromA, toA) + b.slice(toB);
  }
  return b;
}

/** A short label for a checkpoint row, for the review pane's "since" list. */
export function checkpointLabel(row, words) {
  if (!row) return '';
  const when = row.at ? new Date(row.at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '';
  if (row.when === 'message') {
    const said = words && words[row.message] ? `: ${String(words[row.message]).slice(0, 48)}` : '';
    return `Before message ${row.message}${said} (${when})`;
  }
  if (row.when === 'revert') return `Before going back to message ${row.message} (${when})`;
  if (row.when === 'restore') return `Before a restore (${when})`;
  if (row.when === 'manual') return `Saved by you${row.tool && row.tool !== 'saved by you' ? `: ${row.tool}` : ''} (${when})`;
  const who = row.agent_name && row.agent ? ` by ${row.agent_name}` : '';
  return `${row.when === 'after' ? 'After' : 'Before'} ${row.tool || 'a tool'}${who} (${when})`;
}

/* ── `B2435` · the next step, and running until the work is done ── */

/** What the agent recommends doing next, from the last `Next step:` line of a
 *  reply (the line `_workspace_coding_rules` asks every workspace turn to end
 *  with): `{ text, done }`, where `done` is the agent saying the task is
 *  complete (`Next step: none`). Null when the reply names none. */
export function nextStepOf(reply) {
  const lines = String(reply || '').split('\n');
  for (let i = lines.length - 1; i >= 0; i -= 1) {
    const m = /^\s*(?:[-*>]\s*)?(?:\*\*|__)?\s*next\s+step\s*(?:\*\*|__)?\s*[:\-–—]\s*(?:\*\*|__)?\s*(.*)$/i.exec(lines[i]);
    if (!m) continue;
    let text = m[1].replace(/(\*\*|__)\s*$/, '').trim();
    text = text.replace(/^[`"“'‘]+|[`"”'’]+$/g, '').trim();
    if (!text) return null;
    if (/^(none|nothing|n\/a|no further steps?|done|complete|completed)\b[.!]?$/i.test(text)) return { text: '', done: true };
    return { text: text.slice(0, 600), done: false };
  }
  return null;
}

/** Whether a message asks the agent to keep going until the work is done:
 *  "continue until complete", "keep going until it's done", "run until
 *  finished", "until done". */
export function untilDone(text) {
  return /\b(?:continue|keep\s+(?:going|working|at\s+it)|carry\s+on|push\s+on|go|run|work)\b[^.!?\n]{0,40}?\buntil\s+(?:it(?:'|’)?s\s+|it\s+is\s+|everything\s+is\s+|the\s+(?:task|work|job)\s+is\s+|you(?:'|’)?re\s+|you\s+are\s+)?(?:fully\s+|completely\s+)?(?:complete|completed|done|finished)\b/i.test(String(text || ''));
}

/** The message that sends a run on after it stopped short of done. It starts
 *  with `UNTIL_DONE_MARK`, which is how the chat knows it again. */
export const UNTIL_DONE_MARK = 'Continue until the task is complete.';
export const UNTIL_DONE_PROMPT = `${UNTIL_DONE_MARK} Pick up exactly where you left off and do not `
  + 'repeat work that is already done. Do not stop to offer a next step you could take yourself: take it. '
  + 'Ask the person only when you truly cannot go on without them. When everything asked for is done '
  + 'and checked, say so and end with "Next step: none".';

/** `B2446`: in Plan mode, Until done plans until the plan is final, then
 *  stops for the person; this sends a planning run on. */
export const UNTIL_PLAN_MARK = 'Continue until the plan is final.';
export const UNTIL_PLAN_PROMPT = `${UNTIL_PLAN_MARK} You are in plan mode: read and investigate, `
  + 'change nothing. Pick up where you left off. When the plan is complete, give it whole under a '
  + 'heading "Plan" as numbered steps, and end with "Next step: none".';

/** `B2446`: what "I've reviewed the plan and concur" sends, in Build. */
export const PLAN_GO_PROMPT = "I've reviewed the plan and concur. Execute the plan to completion. "
  + 'Then stand up a mock deployment in the VM, inspect it visually, and run QA on it there. For any '
  + 'imperfection or error you find, go back, patch it, and run the mock deployment and QA again until '
  + 'it is clean. Ask me first only before a step that is destructive or that shifts the design; '
  + 'otherwise keep going.';

/** `B2465`: the line under a plan filed on the project's board. */
export function planBoardLine(got) {
  const cards = (got && got.cards) || [];
  if (!cards.length) return '';
  const refs = cards.map((c) => c.ref).join(', ');
  return cards.length === 1 ? `On the board as ${refs}.` : `On the board as ${cards.length} cards: ${refs}.`;
}

/** `B2465`: the go-ahead, naming the plan's cards when they're on a board, so
 *  the build ticks each step on its card as it goes. */
export function planGoPrompt(refs) {
  const list = (refs || []).filter(Boolean);
  if (!list.length) return PLAN_GO_PROMPT;
  return `${PLAN_GO_PROMPT} The plan is on the board as ${list.join(', ')}: as you finish each step, `
    + 'tick it on its card with the `board` tool (action tick), and move a card to review when all '
    + 'its steps are done.';
}

/** Whether a message is one that `UNTIL_DONE_PROMPT` or `UNTIL_PLAN_PROMPT` sent. */
export function isContinuation(text) {
  const t = String(text || '').trim();
  return t.startsWith(UNTIL_DONE_MARK) || t.startsWith(UNTIL_PLAN_MARK);
}

/** `B2446`: whether a reply written in Plan mode holds a finished plan: two
 *  or more numbered steps, and either a heading or line naming the plan, or
 *  a next step that is none or is to carry the plan out. */
export function planReady(text, step = null) {
  const t = String(text || '');
  const steps = (t.match(/^\s*\d+[.)]\s+\S/gm) || []).length;
  if (steps < 2) return false;
  if (/^\s*(?:#{1,4}\s*|\*\*|__)?[^\n]{0,40}\bplan\b[^\n]{0,40}(?:\*\*|__|:)?\s*$/im.test(t)) return true;
  if (step && step.done) return true;
  return !!(step && /\b(?:implement|execute|build|apply|carry\s+out|start\s+(?:on|with)|proceed|switch\s+to\s+build|approve)\b/i.test(step.text || ''));
}

/** How many runs in a row "until done" sends before it stops and says so. */
export const UNTIL_DONE_MAX_RUNS = 60;
/** Runs in a row with nothing done (no tool ran, or the server stopped a
 *  loop) before "until done" decides the agent cannot go on. */
export const UNTIL_DONE_IDLE = 2;

/** The server's stops that mean the agent was going round in circles. */
const STUCK_STOPS = new Set(['loop_breaker_triggered', 'intent_nudge_exhausted', 'fabricated_retrieval']);
/** The server's stops that mean the run was cut short with work left. */
const CUT_STOPS = new Set(['rounds_exhausted', 'budget_exceeded']);

/** After one run of "until done", whether to send another.
 *  `end`: what `_stream` saw — `{ ok, done, stop, tools, error }` (`done`
 *  is the stream's `[DONE]`; without it the connection was lost);
 *  `step`: `nextStepOf` the reply; `stopped`: the person pressed Stop;
 *  `asked`: a question or approval waits for them; `idle`: runs in a row
 *  with nothing done before this one; `runs`: runs sent so far.
 *  Gives `{ go, resume, idle, why, complete }`: `resume` is to reattach to a
 *  run the server is still doing rather than start another. */
export function shouldContinue({ end = {}, step = null, stopped = false, asked = false, idle = 0, runs = 0, max = UNTIL_DONE_MAX_RUNS, planned = false } = {}) {
  if (stopped) return { go: false, why: 'you stopped it' };
  if (end.handed) return { go: false, why: 'that message went to Apollo' };   // `B3011`
  // `B2446`: in Plan mode a finished plan ends the chain; the person decides.
  if (planned && end.ok && end.done && !CUT_STOPS.has(end.stop)) return { go: false, planned: true, why: 'the plan is ready for you' };
  if (asked) return { go: false, why: 'the agent is waiting on your answer' };
  if (!end.ok) return { go: false, why: end.error ? `the run failed: ${end.error}` : 'the run failed' };
  if (!end.done) return { go: true, resume: true, idle, why: 'the connection dropped; picking the run back up' };
  if (runs >= max) return { go: false, why: `it ran ${max} times in a row without saying it was done` };
  const cut = CUT_STOPS.has(end.stop);
  if (step && step.done && !cut) return { go: false, complete: true, why: 'the agent says the task is complete' };
  if (end.error && !cut) return { go: false, why: `the run failed: ${end.error}` };
  const progressed = Number(end.tools || 0) > 0 && !STUCK_STOPS.has(end.stop);
  const nextIdle = progressed ? 0 : idle + 1;
  if (nextIdle >= UNTIL_DONE_IDLE) return { go: false, idle: nextIdle, why: `${UNTIL_DONE_IDLE} runs in a row got nothing done` };
  return { go: true, idle: nextIdle, why: cut ? 'it hit the step limit with work left' : 'the work is not done yet' };
}

/* ── `B2435` · how full the chat's context is ── */

/** Context use at or over this share of the model's window is compacted
 *  before the next message goes (the server's own `should_compact`). */
export const AUTO_COMPACT_AT = 70;

/** `GET /api/session/{sid}/context?mode=agent` as the meter draws it:
 *  `{ pct, used, window, known }`, measured against the window the next
 *  request is held to — the model's own window, or the agent's input budget
 *  when that is smaller. The system prompt and tools count (`breakdown`). */
export function contextOf(got) {
  if (!got || typeof got !== 'object') return null;
  const b = got.breakdown && typeof got.breakdown === 'object' ? got.breakdown : {};
  const window = Number(got.window_tokens || got.context_length || 0);
  const used = Math.max(Number(got.used_tokens || 0), Number(b.used_tokens || 0));
  let pct = Number(b.context_percent ?? got.context_percent ?? 0);
  if (!Number.isFinite(pct)) pct = 0;
  return { pct: Math.max(0, Math.min(100, pct)), used, window, known: got.window_known !== false };
}

/** Whether to compact before the next message: the chat is at or over
 *  `at`% of its window, and has grown since a compaction that found too
 *  little to cut (`floor`, in tokens). */
export function needsCompact(ctx, { at = AUTO_COMPACT_AT, floor = 0 } = {}) {
  if (!ctx || !ctx.window) return false;
  return ctx.pct >= at && ctx.used > floor;
}

/** One line for the meter's title. */
export function contextLine(ctx) {
  if (!ctx || !ctx.window) return 'Context use is not known yet.';
  const n = (x) => Number(x).toLocaleString();
  const of = ctx.known ? 'the model’s window' : 'the window Pantheon assumes (the model server did not say)';
  return `${n(ctx.used)} of ${n(ctx.window)} tokens (${ctx.pct}% of ${of}). At ${AUTO_COMPACT_AT}% it is compacted before the next message. Click to compact now.`;
}

/** What a compaction did, from `POST /api/session/{sid}/compact`. */
export function compactedLine(got) {
  if (!got || typeof got !== 'object') return 'Context compacted.';
  const parts = [];
  if (Number(got.summarized)) parts.push(`${got.summarized} older messages summarized, ${Number(got.kept || 0)} kept`);
  if (got.before != null && got.after != null) parts.push(`${got.before}% → ${got.after}% of the window`);
  return parts.length ? `Context compacted: ${parts.join(', ')}.` : 'Context compacted.';
}

/* ── `B2540` · after a run: what the queue does, and Stop ── */

/** What happens to the messages waiting in the queue when a run ends.
 *  `stopped`: the person pressed Stop during it. `asked`: the agent is waiting
 *  on their answer. `steered`: a Steer stopped the run to put a waiting
 *  message in now. Gives `{ send }`: the index of the message to send now, or
 *  -1 to leave the queue for the person. A Stop is the person's word that the
 *  work stops: nothing waiting goes out behind it on its own, unless the Stop
 *  was a Steer's, which sends the one it was for. */
export function afterRunQueue({ queued = 0, stopped = false, asked = false, steered = false } = {}) {
  if (!queued) return { send: -1 };
  if (steered) return { send: 0 };
  if (stopped || asked) return { send: -1 };
  return { send: 0 };
}

/** The queue with message `i` taken out, and that message. */
export function queueTake(queue, i) {
  const q = Array.isArray(queue) ? queue.slice() : [];
  if (!(i >= 0 && i < q.length)) return { queue: q, item: null };
  const [item] = q.splice(i, 1);
  return { queue: q, item };
}

/** The queue with message `i` put first, for a Steer that has to stop the
 *  run to get it in. */
export function queueFirst(queue, i) {
  const { queue: rest, item } = queueTake(queue, i);
  return item == null ? rest : [item, ...rest];
}

/** The queue with message `i` reading `text`; an edit to nothing deletes it. */
export function queueEdit(queue, i, text) {
  const q = Array.isArray(queue) ? queue.slice() : [];
  if (!(i >= 0 && i < q.length)) return q;
  const t = String(text == null ? '' : text);
  if (!t.trim()) q.splice(i, 1);
  else q[i] = t;
  return q;
}

/** `B2541`: whether to ask the chat's model for the next step
 *  (`POST /api/chat/next-step`, the main chat's own), because the reply wrote
 *  none. Only when the newest turn is the agent's finished reply, nothing is
 *  running, nothing waits on the person, and the reply neither named a step
 *  nor said the work is done. */
export function wantsNextStep({ step = null, busy = false, asked = false, turns = [] } = {}) {
  if (busy || asked || step) return false;
  const last = Array.isArray(turns) && turns.length ? turns[turns.length - 1] : null;
  return !!(last && last.role === 'assistant' && !last.note && String(last.text || '').trim());
}

export default {
  REF_MAX_LINES, REF_MAX, parseRefs, escapePath, selectionRef, refAt, snippet, withReferences, bangCommand,
  intentOf, commandAt, commandsFor, modelFor, toolLine, turnsOf, cutBefore, markFor, applyDecisions, checkpointLabel,
  teamOptions, changedBy, nextStepOf, untilDone, UNTIL_DONE_MARK, UNTIL_DONE_PROMPT, isContinuation,
  UNTIL_PLAN_MARK, UNTIL_PLAN_PROMPT, PLAN_GO_PROMPT, planReady, planBoardLine, planGoPrompt,
  UNTIL_DONE_MAX_RUNS, UNTIL_DONE_IDLE, shouldContinue, AUTO_COMPACT_AT, contextOf, needsCompact, contextLine,
  compactedLine, afterRunQueue, queueTake, queueFirst, queueEdit, wantsNextStep,
};
