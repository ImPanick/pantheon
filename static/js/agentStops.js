// SPDX-License-Identifier: AGPL-3.0-or-later
// agentStops.js — the line that says why the agent stopped itself, and (`B915`,
// at the end of this file) the turn's other notes: the step limit and its
// Continue offer, the tool budget, the teacher's takeover, the skill notes, and
// (`B921`) a compaction of the turn's context.
//
// `P4-10`. Two guards in the agent loop end work the model did not end: the
// loop-breaker (the same call over and over) and the unkept-promise stop (it
// kept writing "Let me check the logs" and never made the call). Both used to
// reach the page as one fixed sentence in brackets —
// `[Agent guard: The loop-breaker detected repeated tool calls …]` — which said
// neither which tool, nor how often, nor what the model kept promising.
//
// And the sentence did not stay. It was appended to the round's own bubble:
// the next `agent_step` finalizes that bubble, and a round that wrote nothing —
// which is exactly what a loop-breaker round is — is hidden with everything in
// it; the unkept-promise stop ends the stream, and the end-of-stream render
// replaces the bubble's body. `rounds_exhausted` in `chat.js` found the same
// thing and says so beside its own note. So the line flashed and was gone, and
// after a reload it had never existed.
//
// Now: the server composes the words once (`src/agent_stops.py`) and saves the
// same event with the reply (`agent_stops` on the metrics envelope). This
// module is the one place that draws them, for the live stream and for history
// replay alike, always as a sibling in the chat history and never inside a
// message bubble. Everything is set through `textContent`: the headline quotes
// the model's own words and the argument excerpt is a command line, and neither
// may become markup.
//
// No imports on purpose: it is loaded by `chat.js` and `chatRenderer.js`, and
// the test sandboxes that copy either of those copy this too.

/** The two stream events that mean "a guard stopped this turn". */
export const AGENT_STOP_TYPES = Object.freeze(['loop_breaker_triggered', 'intent_nudge_exhausted']);

/** Said when the arguments were withheld. One reason exists: see
 *  `safe_arguments` in `src/agent_stops.py`. */
export const ARGUMENTS_WITHHELD_TEXT = 'Its arguments are not shown here because they may hold a credential.';

export function isAgentStop(event) {
  return !!event && AGENT_STOP_TYPES.includes(event.type);
}

/** The headline for `event`. An event saved before `P4-10` carries only the
 *  old fixed `message`, and that is still better than nothing. */
export function agentStopHeadline(event) {
  const message = event && typeof event.message === 'string' ? event.message.trim() : '';
  if (message) return message;
  return event && event.type === 'intent_nudge_exhausted'
    ? 'Stopped: it said it would act and did not make a call.'
    : 'Stopped: it kept repeating the same tool calls.';
}

/** Build the line. Returns the node; the caller decides where it goes. */
export function agentStopNode(doc, event) {
  const d = doc || (typeof document !== 'undefined' ? document : null);
  if (!d || !isAgentStop(event)) return null;
  const node = d.createElement('div');
  node.className = 'agent-stop';
  node.setAttribute('role', 'note');
  if (event.kind) node.dataset.stopKind = String(event.kind);
  if (Number.isInteger(Number(event.round)) && Number(event.round) >= 1) {
    node.dataset.round = String(Number(event.round));
  }

  const head = d.createElement('div');
  head.className = 'agent-stop-headline';
  head.textContent = agentStopHeadline(event);
  node.appendChild(head);

  if (event.arguments_state === 'shown' && typeof event.arguments === 'string' && event.arguments) {
    const args = d.createElement('code');
    args.className = 'agent-stop-args';
    args.textContent = event.arguments;
    node.appendChild(args);
  } else if (event.arguments_state === 'withheld') {
    const withheld = d.createElement('div');
    withheld.className = 'agent-stop-withheld';
    withheld.textContent = ARGUMENTS_WITHHELD_TEXT;
    node.appendChild(withheld);
  }

  const next = typeof event.next === 'string' ? event.next.trim() : '';
  if (next) {
    const hint = d.createElement('div');
    hint.className = 'agent-stop-next';
    hint.textContent = next;
    node.appendChild(hint);
  }
  return node;
}

/**
 * Draw `event` at the end of `box` (the `#chat-history` element) and return
 * the line, or `null` when there is nothing to draw.
 *
 * The one entry point. The live stream calls it from its SSE branch, history
 * replay calls it after the round the stop happened in, and a resumed stream
 * (`P4-24`) should call it for the same two event types rather than drawing a
 * third version.
 */
export function renderAgentStop(box, event) {
  if (!box || typeof box.appendChild !== 'function') return null;
  const node = agentStopNode(box.ownerDocument || (typeof document !== 'undefined' ? document : null), event);
  if (!node) return null;
  box.appendChild(node);
  return node;
}

// ── `B915` · The turn's other notes ──────────────────────────────────────────
//
// Six more events draw a line into the history beside the reply, as siblings
// and never inside a bubble, for the reason above: the step limit and its
// Continue offer (`rounds_exhausted`), the tool budget (`budget_exceeded`), the
// teacher taking over (`teacher_takeover`), and what became of a skill
// (`skill_saved`, `escalation_failed`, `skill_save_failed`). Each was drawn by
// its own arm in `chat.js` and saved nowhere, so any reload dropped them — and
// Continue ▸ went with its note, so a run that hit the step limit could not be
// continued from the button after a reload; a resumed stream, which ends in a
// reload, drew two of them and lost those at its end. The route saves them now
// (`agent_notes`, collected by `AgentNotes` in `src/agent_stops.py`), and this
// is the one place that draws them: the live stream, a resumed one and history
// replay. Every word is set through `textContent` — a skill's name, a teacher's
// model and the reason a student failed (which can quote a tool's output) are
// all somebody else's text — where the three teacher arms used `innerHTML`.

/** The events drawn here. `AGENT_NOTE_TYPES` in `src/agent_stops.py` is the
 *  server's copy, and a test holds the two equal. */
export const AGENT_NOTE_TYPES = Object.freeze(['rounds_exhausted', 'budget_exceeded',
  'teacher_takeover', 'skill_saved', 'escalation_failed', 'skill_save_failed',
  // `B921`. The turn's context summarised to fit (`P4-13`'s event). Live it is
  // a toast (`chat.js`), which a reload cannot redraw; the route saves it with
  // the reply now, and the reload draws it as a line where it happened.
  'compacted',
  // `B1326`. A registered MCP server that is not answering, said in the chat
  // before the turn's first step — the model is told in its prompt (`B1307`),
  // and this is the person's half.
  'mcp_unavailable',
  // `B2241`. A reply the reasoning cache gave in the model's place: said beside
  // it, with what each step of the entry did, live and after a reload.
  'reasoning_cache',
  // `B2760`. The job was asked for in the VM: it is worked on its screen, and
  // this is the way to watch it; or why it can't be done there.
  'vm_work',
  // `B3011`. A message typed to an agent that was for Apollo: who has it now,
  // and the way to take it back or to pass it on.
  'apollo_passback']);

// ── `B3011` · a message passed on to Apollo ─────────────────────────────────
//
// One line for every place a person types to an agent: a turn of a chat, live
// and after a reload; a word to a run that is working; a goal's own chat; an
// answer box; the Code window. What it says is read from the server's record
// (`GET /api/apollo/passbacks`), so a note drawn from an old reply says what is
// true now, and its buttons go where that leaves them. No names are markup.

/** What the line says, and the presses it offers. */
export function passbackWords(event) {
  const agent = String((event && event.agent) || 'the agent');
  const part = event && event.part === 'part';
  const state = String((event && event.state) || '');
  if (event && event.side === 'apollo') {
    return state === 'taken_back'
      ? { text: `You took this back from Apollo. ${_cap(agent)} has it.`, acts: [] }
      : { text: part ? `You said this to ${agent}, who passed Apollo's part on.` : `You said this to ${agent}, who passed it on.`, acts: ['back'] };
  }
  switch (state) {
    case 'offered': return { text: 'Was this for Apollo?', acts: ['pass'] };
    case 'waiting': return { text: part ? 'Apollo is busy and takes its part next.' : 'Apollo is busy and takes this next.', acts: ['back'] };
    case 'with_apollo': return { text: part ? 'Apollo has its part of this.' : 'Passed on to Apollo.', acts: ['open', 'back'] };
    case 'taken_back': return { text: part ? 'Taken back from Apollo.' : `Taken back. ${_cap(agent)} has it.`, acts: [] };
    default: return { text: `Not passed on to Apollo. ${String((event && event.why) || '')}`.trim(), acts: ['pass'] };
  }
}

function _cap(name) { return name.charAt(0).toUpperCase() + name.slice(1); }

const PASSBACK_LABELS = { open: 'Open Apollo', back: 'Take it back', pass: 'Pass it on' };
const PASSBACK_POLL_MS = 4000;
let _passbackDue = null;      // notes drawn since the last ask, by id

/** Build the line. `node` is the element to fill, when the caller has one. */
export function passbackNode(doc, event, { node } = {}) {
  const d = doc || (typeof document !== 'undefined' ? document : null);
  if (!d || !event) return null;
  const el = node || d.createElement('div');
  el.setAttribute('role', 'note');
  el.className = 'apollo-passback-note';
  if (event.id) el.setAttribute('data-passback', String(event.id));
  const draw = (now) => {
    const { text, acts } = passbackWords(now);
    el.setAttribute('data-state', String(now.state || ''));
    el.textContent = '';
    el.appendChild(textPart(d, 'span', text));
    if (!now.id) return;
    acts.forEach((act) => {
      if (act === 'open' && !now.session) return;
      const b = textPart(d, 'button', PASSBACK_LABELS[act], { cls: 'agent-thread-ws-door' });
      b.type = 'button';
      b.addEventListener('click', () => {
        if (act === 'open') { _passbackSay(d, 'open', now); return undefined; }
        el.querySelectorAll('button').forEach((x) => { x.disabled = true; });
        return _passbackPress(now.id, act).then((out) => {
          el._passback({ ...out, side: now.side });
          _passbackSay(d, act, out);
        }, (err) => {
          draw(now);
          el.appendChild(textPart(d, 'span', err.message, { cls: 'apollo-passback-why' }));
        });
      });
      el.appendChild(b);
    });
    if (now.state === 'taken_back' && now.back === '' && now.why) {
      el.appendChild(textPart(d, 'span', now.why, { cls: 'apollo-passback-why' }));
    }
  };
  el._passback = (now) => { event = { ...event, ...now }; draw(event); _passbackWatch(el, event); };
  el._passback({});
  return el;
}

/** Draw what a route said about words typed in a box (`handed`): the line,
 *  after `anchor`, in the place of the one before it. Null when it said
 *  nothing, or when there is no page. */
export function passbackAfter(anchor, handed) {
  if (!anchor || !anchor.parentNode || !handed) return null;
  const was = anchor.nextElementSibling;
  if (was && was.classList.contains('apollo-passback-note')) was.remove();
  const node = passbackNode(anchor.ownerDocument, handed);
  anchor.after(node);
  return node;
}

function _passbackPress(id, act) {
  const at = encodeURIComponent(id);
  return fetch(act === 'pass' ? `/api/apollo/passbacks/${at}/pass` : `/api/apollo/passbacks/${at}/back`,
    { method: 'POST', credentials: 'same-origin' })
    .then((res) => res.json().catch(() => ({})).then((data) => {
      if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'That did not go through. Try again.');
      return data;
    }));
}

/** Tell the page: whoever shows one of the two chats draws it again. */
function _passbackSay(d, act, detail) {
  try { d.dispatchEvent(new CustomEvent('pantheon:passback', { detail: { ...detail, act } })); } catch (_) { /* no page */ }
}

/** Ask the server what became of the ones on the page, together, once each;
 *  one that waits for Apollo is asked again until it is there. */
function _passbackWatch(el, event) {
  if (!event.id || typeof fetch !== 'function' || el._passbackAsked === event.state) return;
  el._passbackAsked = event.state;
  const ask = () => {
    if (!_passbackDue) {
      _passbackDue = new Map();
      setTimeout(_passbackAsk, 60);
    }
    const id = String(event.id);
    _passbackDue.set(id, (_passbackDue.get(id) || []).concat(el));
  };
  if (event.state === 'waiting') {
    setTimeout(() => { el._passbackAsked = ''; if (el.isConnected) ask(); }, PASSBACK_POLL_MS);
  } else ask();
}

function _passbackAsk() {
  const due = _passbackDue;
  _passbackDue = null;
  if (!due || !due.size) return;
  fetch(`/api/apollo/passbacks?ids=${encodeURIComponent([...due.keys()].join(','))}`, { credentials: 'same-origin' })
    .then((res) => (res.ok ? res.json() : { passbacks: [] }))
    .then((data) => (data.passbacks || []).forEach((now) => (due.get(now.id) || []).forEach((el) => el._passback(now))))
    .catch(() => { /* drawn as it was saved */ });
}

/**
 * `P4-13` / `B921`. What a `compacted` event says, in the trim notice's words:
 * *Context compacted — older messages summarized (9/42 messages kept, 81,400 →
 * 12,200 tokens)*. The figures are read out of `data`, where the event puts
 * them; with none, or with none that shrank, it is the bare sentence, never a
 * `0/0` that would read as a measurement. The live toast and the saved line
 * both say it through here, so the two cannot drift.
 */
export function compactionNoticeText(event) {
  const cd = (event && event.data) || {};
  const cBefore = Number(cd.messages_before || 0);
  const cAfter = Number(cd.messages_after || 0);
  const tBefore = Number(cd.tokens_before || 0);
  const tAfter = Number(cd.tokens_after || 0);
  const parts = [];
  if (cBefore && cAfter && cBefore > cAfter) {
    parts.push(`${cAfter}/${cBefore} messages kept`);
  }
  if (tBefore && tAfter && tBefore > tAfter) {
    parts.push(`${tBefore.toLocaleString()} → ${tAfter.toLocaleString()} tokens`);
  }
  const cDetail = parts.length ? ` (${parts.join(', ')})` : '';
  return `Context compacted — older messages summarized${cDetail}`;
}

/**
 * `B953`. The `compacted` event a saved reply's record says happened, or
 * `null`. `P4-13` saves a chat turn's compaction on its record —
 * `context_compacted` and, when it was measured, the messages and tokens
 * before and after (`compaction_metric_figures`, `src/context_compactor.py`) —
 * and nothing drew it: the live toast said it and a reload said nothing. An
 * agent turn's is saved as a note (`B921`); a chat reply is one bubble and has
 * no notes, so this is read off its record, in the event's own shape, and drawn
 * through `renderAgentNote` in the words the toast used.
 */
export function compactionFromRecord(record) {
  if (!record || record.context_compacted !== true) return null;
  const data = {};
  for (const [key, saved] of [['messages_before', 'context_messages_before_compact'],
    ['messages_after', 'context_messages_after_compact'],
    ['tokens_before', 'context_tokens_before_compact'],
    ['tokens_after', 'context_tokens_after_compact']]) {
    const value = Number(record[saved]);
    if (record[saved] != null && Number.isFinite(value)) data[key] = value;
  }
  return { type: 'compacted', data };
}

/**
 * `B1033`. What a `context_trimmed` event says — the live toast's words and the
 * saved line's: *Context trimmed for this model (9/12 messages sent)*. The
 * counts are read out of `data`, where the event puts them; with none, or none
 * that shrank, it is the bare sentence, as `compactionNoticeText` is. The two
 * shaping steps are said by two builders side by side, so neither drifts.
 */
export function trimNoticeText(event) {
  const d = (event && event.data) || {};
  const before = Number(d.messages_before || 0);
  const after = Number(d.messages_after || 0);
  const detail = before && after && before > after ? ` (${after}/${before} messages sent)` : '';
  // `B1572` (`D-2026-10-29-01` §4: "name the cut"). What the trim left out
  // that the person relies on, in the server's words (`TRIM_LEFT_OUT`,
  // `src/context_compactor.py`): *— left out to fit: your saved memory and the
  // middle of your message*.
  const left = Array.isArray(d.left_out) ? d.left_out.map(String).filter(Boolean) : [];
  const cut = left.length
    ? ' — left out to fit: ' + (left.length > 1
      ? left.slice(0, -1).join(', ') + ' and ' + left[left.length - 1]
      : left[0])
    : '';
  return `Context trimmed for this model${detail}${cut}`;
}

/**
 * `B1033`. The `context_trimmed` event a saved reply's record says happened, or
 * `null`. `P4-13` saves `context_trimmed` and its four figures on the record of
 * every trimmed turn (`_apply_shaping_metrics`, `routes/chat_routes.py`), chat
 * and agent alike; the live stream said it as a toast and nothing read the
 * record, so a reload never said the model had been sent part of the chat —
 * `B953`'s split, for the other shaping step. In the event's own shape, so the
 * line is drawn by `agentNoteNode` in the toast's words.
 */
export function trimFromRecord(record) {
  if (!record || record.context_trimmed !== true) return null;
  const data = {};
  for (const [key, saved] of [['messages_before', 'context_messages_before_trim'],
    ['messages_after', 'context_messages_after_trim'],
    ['tokens_before', 'context_tokens_before_trim'],
    ['tokens_after', 'context_tokens_after_trim']]) {
    const value = Number(record[saved]);
    if (record[saved] != null && Number.isFinite(value)) data[key] = value;
  }
  // `B1572`: and what it left out, which the record keeps beside the figures.
  if (Array.isArray(record.context_trim_left_out) && record.context_trim_left_out.length) {
    data.left_out = record.context_trim_left_out.slice();
  }
  return { type: 'context_trimmed', data };
}

/** `B1033`. Lines `agentNoteNode` draws that are never saved as a turn's note:
 *  a trim is on the reply's record and read from there (`trimFromRecord`), and
 *  a compare pane draws it from its stream. Kept out of `AGENT_NOTE_TYPES`,
 *  which is the server's list of what `AgentNotes` saves. */
const RECORD_LINE_TYPES = Object.freeze(['context_trimmed']);

/** What Continue ▸ asks for after the step limit. */
export const STEP_LIMIT_CONTINUE_PROMPT = 'You hit the step limit before finishing — the task is not '
  + 'complete. Continue from exactly where you left off and keep going until it is done. Do NOT '
  + 'repeat work already done.';

export function isAgentNote(event) {
  return !!event && AGENT_NOTE_TYPES.includes(event.type);
}

function textPart(d, tag, text, { cls = '', opacity = '' } = {}) {
  const n = d.createElement(tag);
  if (cls) n.className = cls;
  if (opacity) n.style.opacity = opacity;
  n.textContent = text;
  return n;
}

function words(d, text) {
  return d.createTextNode(text);
}

/**
 * Continue ▸ after the step limit: the note goes, the next send is a
 * continuation of `reply` (the turn's first bubble), its prompt is hidden, and
 * it is sent. Through `window.chatModule`, which owns the send, as the history
 * renderer's own Continue already goes (`chatRenderer.js`). `B941`: it carries
 * the run's steps on (`{ steps: true }`) — the continuation stays where it is
 * drawn and the server joins the two replies — where a stopped reply's
 * Continue merges its text into the bubble it stopped in.
 */
function continueAfterStepLimit(d, note, reply) {
  note.remove();
  const chat = (typeof window !== 'undefined' && window.chatModule) || null;
  const target = typeof reply === 'function' ? reply() : reply;
  if (chat) {
    if (typeof chat.setHideUserBubble === 'function') chat.setHideUserBubble();
    if (typeof chat.setPendingContinue === 'function') chat.setPendingContinue(target || null, { steps: true });
  }
  const input = d.getElementById('message');
  if (input) {
    input.value = STEP_LIMIT_CONTINUE_PROMPT;
    const send = d.querySelector('.send-btn');
    if (send) send.click();
  }
}

/** The small muted line the tool budget's note is, and a compaction's. */
const QUIET_NOTE_STYLE = 'font-size:11px;opacity:0.6;font-style:italic;padding:4px 8px;margin:4px 0;';

/** Build the note for `event`, or `null` for anything else. `opts.reply` is the
 *  turn's first bubble (or a function returning it), for Continue ▸. */
export function agentNoteNode(doc, event, opts = {}) {
  const d = doc || (typeof document !== 'undefined' ? document : null);
  if (!d || !(isAgentNote(event) || (!!event && RECORD_LINE_TYPES.includes(event.type)))) return null;
  const node = d.createElement('div');
  node.setAttribute('role', 'note');
  switch (event.type) {
    case 'rounds_exhausted': {
      node.className = 'stopped-indicator rounds-exhausted';
      node.appendChild(textPart(d, 'span', `Reached the ${event.rounds || ''}-step limit — not finished.`,
        { cls: 'rounds-exhausted-label' }));
      const btn = d.createElement('button');
      btn.className = 'continue-btn';
      btn.title = 'Continue the task';
      btn.textContent = 'Continue ▸';
      btn.addEventListener('click', () => continueAfterStepLimit(d, node, opts.reply));
      node.appendChild(btn);
      return node;
    }
    case 'budget_exceeded':
      node.className = 'budget-exceeded-note';
      node.style.cssText = QUIET_NOTE_STYLE;
      node.textContent = `Tool budget reached (${event.used}/${event.limit} calls). Agent stopped.`;
      return node;
    case 'compacted':   // `B921`: the tool budget's quiet line, in the toast's words
      node.className = 'context-compacted-note';
      node.style.cssText = QUIET_NOTE_STYLE;
      node.textContent = compactionNoticeText(event);
      return node;
    case 'context_trimmed':   // `B1033`: the compaction line's twin, in the toast's words
      node.className = 'context-trimmed-note';
      node.style.cssText = QUIET_NOTE_STYLE;
      node.textContent = trimNoticeText(event);
      return node;
    case 'teacher_takeover': {
      node.className = 'teacher-takeover-banner';
      node.style.cssText = 'margin:10px 0;padding:8px 12px;border-left:3px solid #c08a3e;background:rgba(192,138,62,0.08);font-size:12px;color:var(--fg);border-radius:4px;';
      node.appendChild(textPart(d, 'strong', 'Teacher takeover:'));
      node.appendChild(words(d, ' escalating to '));
      node.appendChild(textPart(d, 'code', String(event.teacher_model || 'teacher')));
      if (event.student_failure) {
        node.appendChild(words(d, ' — '));
        node.appendChild(textPart(d, 'span', String(event.student_failure), { opacity: '0.7' }));
      }
      return node;
    }
    case 'skill_saved':
      node.className = 'skill-saved-note';
      node.style.cssText = 'margin:6px 0;padding:6px 10px;border-left:3px solid #4a8a4a;background:rgba(74,138,74,0.07);font-size:12px;color:var(--fg);border-radius:4px;';
      node.appendChild(textPart(d, 'strong', 'Skill learned:'));
      node.appendChild(words(d, ' '));
      node.appendChild(textPart(d, 'code', String(event.name || '')));
      if (event.category) {
        node.appendChild(words(d, ' '));
        node.appendChild(textPart(d, 'span', `[${event.category}]`, { opacity: '0.6' }));
      }
      return node;
    case 'mcp_unavailable': {
      // `B1326`. Which server, why — the server's own words, as Settings
      // shows them — and where to look. Text nodes only: a name and an error
      // are the operator's and the server's, not markup.
      node.className = 'mcp-unavailable-note';
      node.style.cssText = 'margin:6px 0;padding:6px 10px;border-left:3px solid #c08a3e;background:rgba(192,138,62,0.08);font-size:12px;color:var(--fg);border-radius:4px;';
      const servers = Array.isArray(event.servers) ? event.servers : [];
      node.appendChild(textPart(d, 'strong',
        servers.length > 1 ? 'MCP servers not answering:' : 'MCP server not answering:'));
      servers.forEach((srv, i) => {
        node.appendChild(words(d, i ? '; ' : ' '));
        node.appendChild(textPart(d, 'code', String((srv && srv.name) || 'MCP server')));
        if (srv && srv.reason) {
          node.appendChild(words(d, ' — '));
          node.appendChild(textPart(d, 'span', String(srv.reason)));
        }
      });
      node.appendChild(words(d, servers.length > 1
        ? '. Their tools are not in this chat; the Workbench\u2019s MCP & Integrations room shows them.'
        : '. Its tools are not in this chat; the Workbench\u2019s MCP & Integrations room shows it.'));
      return node;
    }
    case 'apollo_passback':
      return passbackNode(d, event, { node });
    case 'vm_work': {
      // `B2760`. The sentence is the server's (`vm_request.SAID`, or what stands
      // in the way). The button is a door like a card's: `workstationScreen.js`
      // answers every `[data-open-workstation-screen]`.
      const state = String(event.state || 'watch');
      node.className = 'vm-work-note';
      node.setAttribute('data-state', state);
      node.appendChild(textPart(d, 'span', String(event.text || 'Working in the VM.')));
      if (state === 'watch' || state === 'asks') {
        const watch = textPart(d, 'button', 'Watch in the VM', { cls: 'agent-thread-ws-door' });
        watch.type = 'button';
        watch.setAttribute('data-open-workstation-screen', '');
        watch.title = 'Watch the VM\u2019s screen, or take it over';
        node.appendChild(watch);
      }
      return node;
    }
    case 'reasoning_cache': {
      // `B2241`. The entry's own sentence about what it answers, and its
      // narration, all model-written: text nodes only.
      node.className = 'reasoning-cache-note';
      node.style.cssText = QUIET_NOTE_STYLE;
      node.appendChild(textPart(d, 'span', 'Answered from the reasoning cache, without the model'));
      if (event.applies_when) {
        node.appendChild(words(d, ': '));
        node.appendChild(textPart(d, 'span', String(event.applies_when), { opacity: '0.75' }));
      }
      const steps = Array.isArray(event.narration) ? event.narration : [];
      if (steps.length) {
        const more = d.createElement('details');
        more.appendChild(textPart(d, 'summary', 'What it did'));
        const list = d.createElement('ol');
        steps.forEach((step) => list.appendChild(textPart(d, 'li', String(step))));
        more.appendChild(list);
        node.appendChild(more);
      }
      // `B2242`. The way to the Cache page, where the entry can be seen and
      // forgotten. Settings is fetched on the press, not imported: this module
      // is loaded into small sandboxes by tests.
      const manage = d.createElement('button');
      manage.type = 'button';
      manage.className = 'reasoning-cache-manage';
      manage.textContent = 'What the cache keeps';
      manage.style.cssText = 'margin-left:6px;padding:0;border:0;background:none;color:var(--link-fg, var(--accent));text-decoration:underline;cursor:pointer;font:inherit;';
      manage.addEventListener('click', () => {
        import('./settings.js?v=20261009census').then((mod) => {
          const open = (mod && mod.open) || (mod && mod.default && mod.default.open);
          if (!open) return;
          open('reasoning-cache');
          requestAnimationFrame(() => {
            const list = d.getElementById('set-rcEntries');
            if (list) list.scrollIntoView({ block: 'center' });
          });
        }).catch(() => {});
      });
      node.appendChild(manage);
      return node;
    }
    default:   // escalation_failed, skill_save_failed
      node.className = 'escalation-failed-note';
      node.style.cssText = 'margin:6px 0;padding:6px 10px;border-left:3px solid #8a4a4a;background:rgba(138,74,74,0.07);font-size:12px;color:var(--fg);border-radius:4px;';
      node.appendChild(textPart(d, 'strong',
        event.type === 'escalation_failed' ? 'Teacher could not solve it:' : 'Skill not saved:'));
      node.appendChild(words(d, ' '));
      node.appendChild(textPart(d, 'span', String(event.reason || ''), { opacity: '0.75' }));
      return node;
  }
}

/**
 * Draw `event` at the end of `box` (the `#chat-history` element) and return the
 * note, or `null` when there is nothing to draw. One Continue at a time: a
 * later step limit takes an earlier one's box away first, as the live arm
 * always did, so a reloaded history keeps only the last.
 */
export function renderAgentNote(box, event, opts = {}) {
  if (!box || typeof box.appendChild !== 'function') return null;
  const node = agentNoteNode(box.ownerDocument || (typeof document !== 'undefined' ? document : null),
    event, opts);
  if (!node) return null;
  if (event.type === 'rounds_exhausted' && typeof box.querySelectorAll === 'function') {
    Array.from(box.querySelectorAll('.rounds-exhausted')).forEach((old) => old.remove());
  }
  box.appendChild(node);
  return node;
}

/**
 * A later message withdraws a step limit's Continue offer: the note stays, its
 * button goes. Continue carries on the conversation's latest reply — the
 * server merges the last two — so offered from an earlier turn it would merge
 * the wrong ones; and once the offer is saved, a reload would put it back under
 * every turn that ever hit the limit. Called where a user message is drawn,
 * live and on reload alike (`addMessage`). Returns how many it withdrew.
 */
export function withdrawContinueOffers(root) {
  if (!root || typeof root.querySelectorAll !== 'function') return 0;
  let withdrawn = 0;
  for (const note of Array.from(root.querySelectorAll('.rounds-exhausted'))) {
    for (const btn of Array.from(note.querySelectorAll('.continue-btn'))) {
      btn.remove();
      withdrawn += 1;
    }
  }
  return withdrawn;
}

export default {
  AGENT_STOP_TYPES, ARGUMENTS_WITHHELD_TEXT,
  isAgentStop, agentStopHeadline, agentStopNode, renderAgentStop,
  AGENT_NOTE_TYPES, STEP_LIMIT_CONTINUE_PROMPT,
  isAgentNote, agentNoteNode, renderAgentNote, withdrawContinueOffers,
  compactionNoticeText, compactionFromRecord, trimNoticeText, trimFromRecord,
};
