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
    out.push({ role: m.role, text, n: m.role === 'user' ? n : 0 });
  }
  return out;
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

export default {
  REF_MAX_LINES, REF_MAX, parseRefs, escapePath, selectionRef, refAt, snippet, withReferences, bangCommand,
  intentOf, commandAt, commandsFor, modelFor, toolLine, turnsOf, cutBefore, markFor, applyDecisions, checkpointLabel,
  teamOptions, changedBy,
};
