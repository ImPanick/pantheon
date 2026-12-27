// SPDX-License-Identifier: AGPL-3.0-or-later
// The Code window's agent (`code-ide` P4, `B2323`): a chat docked beside the
// editors, bound to the open project.
//
// It is the product's own chat, not a second one: every turn is a
// `POST /api/chat_stream` with the project as the turn's `workspace`, so the
// agent's tools run in the person's workstation in that folder, under the
// same approvals, plan mode, model routing and reasoning levels as the main
// chat. What the Code chat adds:
//
//   * Plan / Build — Plan sends `plan_mode`, the server's read-only mode.
//   * `@path#L10-40` — the lines, read from the project, go with the message;
//     "Ask about the selection" writes the reference for the editor's
//     selection. Typing `@` offers the project's files.
//   * `!command` runs in the terminal in front; `/btw …` asks a side question
//     that stays out of this chat; `/undo` and `/redo`.
//   * A checkpoint mark before each message (`/api/code/checkpoints`), and the
//     agent's own checkpoints around each write (`workstation_tools`), so a
//     message can be undone, redone, or gone back to — the files, the chat,
//     or both — and the review pane can show what a run changed.
//   * A queue: words sent while a run works steer it when the run can take
//     them, and wait for the run to end when it cannot.
//   * A reviewer (`code-ide` P10, `B2330`): after a message that changed
//     files, a review child reads the change and gives a verdict before the
//     work counts as done. "Changes" goes back to the agent, twice at most
//     per message of the person's; then the person decides.
//   * The agent's next step (`B2435`): each reply ends with the move it
//     recommends, offered under the box — Tab puts it in, Enter sends it.
//   * Until done (`B2435`): "continue until complete" in a message, or the
//     Until done tick, sends the run on by itself each time it stops short —
//     the step limit, a dropped connection, a reply that is not the end —
//     until the agent says the work is done, asks the person something, or
//     two runs in a row get nothing done. Before each message the chat's
//     context is measured against the model's window and, at 70%, compacted
//     first, with the wait said; the meter in the bar shows where it stands.
//   * Lanes (`B2438`): the window can hold several of these at once, one per
//     chat, each running on its own (`codeLanes.js`). A lane past the first
//     (`opts.lane`) keeps its chat to itself rather than the project's
//     current one, and an undo leaves what the other lanes' chats wrote.
//   * Reply to a highlighted part (`B2437`), as the main chat does: select
//     words in a message and Reply puts them in this chat's own tray, so the
//     next message carries them; Fork copies the chat through that exchange
//     into a new chat that opens with the words waiting.
//
// The chats are kept per project in this browser (`CHATS_LS`); each is an
// ordinary chat of the person's, in their chat list too.

import uiModule from './ui.js';
import markdownModule from './markdown.js';
import { renderAskUserCard } from './chatRenderer.js?v=20261009census';
import { sseEvents, approvalOf } from './apolloPaneModel.js';
import * as M from './codeChatModel.js';
import { childStrip, REVIEW_MESSAGE } from './codeChildren.js';
import { changedLine } from './codePending.js';
import { acpView, acpOptions, isAcpValue, loadAcpAgents, ACP_PREFIX } from './codeAcp.js';
import { compactionNoticeText, passbackNode } from './agentStops.js';
import { createQuoteTray, createQuoteBar, afterTake, cleanQuote, withQuotes, splitQuotes, queueLabel, renderQuoteCards } from './replyQuotes.js';

const CHATS_LS = 'pantheon-code-chats:';
const PLAN_LS = 'pantheon-code-plan';
const MODEL_LS = 'pantheon-code-model';
const EFFORT_LS = 'pantheon-code-effort';
const WIDTH_LS = 'pantheon-code-chat-w';
const AGENT_LS = 'pantheon-code-agent:';
const REDO_SS = 'pantheon-code-redo:';
const REVIEW_LS = 'pantheon-code-review';
const UNTIL_LS = 'pantheon-code-until-done';   // `B2435`
const INPUT_HINT = 'Ask or tell the agent. @file#L10-20 adds lines, !cmd runs in the terminal, /btw asks aside.';
// `B2330`: how many times a "changes" verdict goes back to the agent per
// message of the person's, as Apollo's fleet allows (`fleet.REVIEW_ROUNDS`).
const REVIEW_ROUNDS = 2;
const MIN_W = 260;

function _el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null && text !== '') e.textContent = String(text);
  return e;
}

function _ls(key, fallback) {
  try { const v = localStorage.getItem(key); return v === null ? fallback : JSON.parse(v); } catch (_) { return fallback; }
}
function _lsSet(key, value) {
  try { localStorage.setItem(key, JSON.stringify(value)); } catch (_) { /* a private window keeps no choice; the chat still works */ }
}

let _chatN = 0;   // `B2522`: ids for each chat's suggestion list

/**
 * opts: `api`, `project()`, `ibtn(icon, label, fn)`, `btn(text, fn, cls)`,
 * `status(text, tone)`, `choose({title, text, buttons})` → Promise<id|null>,
 * `files()` → Promise<string[]> (the project's files, for `@`),
 * `readFile(path)` → Promise<string>, `selection()` → `{path, from, to}` or
 * null, `runInTerminal(cmd)`, `review(baseId, words)`, `filesChanged()`,
 * `open(path, line)`, `onShown(shown)`.
 */
export function createCodeChat(opts) {
  const node = _el('aside', 'cde-chat');
  node.hidden = true;
  node.setAttribute('aria-label', 'Agent');
  const grip = _el('div', 'cde-chat-grip');
  grip.setAttribute('role', 'separator');
  grip.setAttribute('aria-orientation', 'vertical');
  grip.setAttribute('aria-label', 'Resize the agent panel');
  grip.tabIndex = 0;

  const head = _el('div', 'cde-chat-head');
  const pick = _el('select', 'cde-input cde-chat-pick');
  pick.setAttribute('aria-label', 'Chat');
  const seg = _el('div', 'cde-seg');
  seg.setAttribute('role', 'radiogroup');
  seg.setAttribute('aria-label', 'Plan or build');
  const planBtn = _el('button', 'cde-seg-b', 'Plan');
  const buildBtn = _el('button', 'cde-seg-b', 'Build');
  planBtn.title = 'Plan: the agent reads and plans, and changes nothing';
  buildBtn.title = 'Build: the agent can change the project, with your approvals';
  for (const b of [planBtn, buildBtn]) { b.type = 'button'; b.setAttribute('role', 'radio'); seg.appendChild(b); }
  const undoBtn = opts.ibtn('undo', 'Undo the last message’s file changes (/undo)', () => undo());
  const redoBtn = opts.ibtn('redo', 'Redo what Undo put back (/redo)', () => redo());
  const reviewBtn = opts.ibtn('review', 'Review the changes', () => _openReview());
  const hideBtn = opts.ibtn('x', 'Hide the agent', () => hide());
  head.append(pick, seg, undoBtn, redoBtn, reviewBtn, hideBtn);

  const route = _el('div', 'cde-chat-route');
  const modelSel = _el('select', 'cde-input cde-chat-model');
  modelSel.setAttribute('aria-label', 'Model');
  const effortSel = _el('select', 'cde-input cde-chat-effort');
  effortSel.setAttribute('aria-label', 'Reasoning');
  effortSel.hidden = true;
  // `B2324`: the project's own agents, from its Markdown agent files.
  const agentSel = _el('select', 'cde-input cde-chat-agent');
  agentSel.setAttribute('aria-label', 'Agent');
  agentSel.hidden = true;
  // `B2330`: review each change before it counts as done.
  const reviewTick = _el('label', 'cde-check cde-chat-autoreview');
  const reviewBox = _el('input');
  reviewBox.type = 'checkbox';
  reviewTick.title = 'After a message changes files, a reviewer reads the change and gives a verdict; changes it asks for go back to the agent';
  reviewTick.append(reviewBox, _el('span', '', 'Review changes'));
  // `B2435`: every message runs until the work is done.
  const untilTick = _el('label', 'cde-check cde-chat-untildone');
  const untilBox = _el('input');
  untilBox.type = 'checkbox';
  untilTick.title = 'Each message keeps going by itself until the agent says the work is done, asks you something, or gets stuck. Writing "continue until complete" does the same for one message.';
  untilTick.append(untilBox, _el('span', '', 'Until done'));
  // `B2435`: how full the chat's context is, against the model's window.
  const ctxMeter = _el('button', 'cde-chat-ctx');
  ctxMeter.type = 'button';
  ctxMeter.hidden = true;
  const ctxBar = _el('span', 'cde-chat-ctx-bar');
  const ctxFill = _el('span', 'cde-chat-ctx-fill');
  ctxBar.appendChild(ctxFill);
  const ctxText = _el('span', 'cde-chat-ctx-t', '');
  ctxMeter.append(ctxBar, ctxText);
  route.append(agentSel, modelSel, effortSel, reviewTick, untilTick, ctxMeter);
  // `B2510`: whether the picked model has to unload another first on a local
  // model server (`GET /api/chat/model-room`). Pantheon unloads it itself when
  // the first message reaches the server; this says so beforehand.
  const roomNote = _el('p', 'cde-chat-note cde-chat-room');
  roomNote.hidden = true;
  roomNote.setAttribute('role', 'status');
  route.appendChild(roomNote);

  const log = _el('div', 'cde-chat-log');
  log.setAttribute('role', 'log');
  log.setAttribute('aria-live', 'polite');
  const ask = _el('div', 'cde-chat-ask');
  const changes = _el('div', 'cde-chat-changes');
  changes.hidden = true;
  // `B2446`: a finished plan waits here for the person's go-ahead before the
  // chat leaves Plan mode; Until done never carries a plan into Build alone.
  const planGate = _el('div', 'cde-chat-plan-gate');
  planGate.hidden = true;
  planGate.setAttribute('role', 'group');
  planGate.setAttribute('aria-label', 'The plan is ready');
  const queued = _el('div', 'cde-chat-queued');
  queued.hidden = true;

  const form = _el('form', 'cde-chat-form');
  const complete = _el('ul', 'cde-chat-complete');
  complete.setAttribute('role', 'listbox');
  complete.setAttribute('aria-label', 'Suggestions');
  _chatN += 1;
  complete.id = `cde-chat-complete-${_chatN}`;
  complete.hidden = true;
  const input = _el('textarea', 'cde-input cde-chat-input');
  // `B2522`: the box says when it has suggestions, and which one is picked.
  input.setAttribute('aria-controls', complete.id);
  input.setAttribute('aria-autocomplete', 'list');
  input.setAttribute('aria-expanded', 'false');
  input.rows = 3;
  input.placeholder = INPUT_HINT;
  input.setAttribute('aria-label', 'Message the agent');
  input.spellcheck = true;
  const row = _el('div', 'cde-chat-row');
  const selBtn = opts.btn('Ask about selection', () => askAboutSelection());
  selBtn.title = 'Add the editor’s selection as a reference (Ctrl+L)';
  const grow = _el('span', 'cde-bar-grow');
  const stopBtn = opts.btn('Stop', () => stop(), 'cde-btn-danger');
  stopBtn.hidden = true;
  const sendBtn = opts.btn('Send', () => form.requestSubmit(), 'cde-btn-primary');
  sendBtn.type = 'submit';
  row.append(selBtn, grow, stopBtn, sendBtn);
  // `B2435`: the agent's recommended next step, one Tab away.
  const nextRow = _el('button', 'cde-chat-next');
  nextRow.type = 'button';
  nextRow.hidden = true;
  const nextText = _el('span', 'cde-chat-next-t', '');
  nextRow.append(_el('span', 'cde-chat-next-k', 'Next'), nextText, _el('kbd', 'cde-chat-next-key', 'Tab'));
  nextRow.addEventListener('click', () => _takeNext());
  // `B2437`: the passages this chat's next message replies to.
  const quoteBox = _el('div', 'reply-quotes cde-chat-quotes');
  quoteBox.hidden = true;
  quoteBox.setAttribute('aria-label', 'Replying to');
  const quotes = createQuoteTray({ tray: quoteBox, input });
  form.append(complete, nextRow, quoteBox, input, row);
  // `B2329`: the chat's child sessions, where each stands.
  const kids = childStrip({
    api: (url) => opts.api(url),
    session: () => _sid,
    busy: () => _busy,
    handOver: (text) => _send(text, text),
    onDone: (kid) => _reviewed(kid),
  });
  // `B2329`: an outside agent (OpenCode, Claude Agent, …) in the workstation,
  // picked in the agent menu; it takes the log's place while it is picked.
  const outside = acpView({
    api: (url, init) => opts.api(url, init),
    project: () => _project,
    status: (t, tone) => opts.status(t, tone),
    filesChanged: (paths) => opts.filesChanged(paths),
    drawCard: renderAskUserCard,   // Pantheon's own approval card, for the outside agent's questions too
    onState: (state) => { stopBtn.hidden = state !== 'working'; },
    handed: (words, handed) => _drawHanded(words, handed),
  });
  node.append(head, route, log, outside.node, ask, planGate, changes, kids.node, queued, form, grip);  // last, so the positioned grip paints above the rest without a z-index

  let _project = '';
  let _sid = '';
  let _planFiled = '';     // `B2465`: the chat and plan text last filed on the board
  let _planCards = [];      // and the cards it made, for the go-ahead to name
  let _turns = [];          // M.turnsOf(history)
  let _busy = false;
  let _runId = '';
  let _queue = [];
  let _models = [];         // { endpoint_id, url, model, label }
  let _plan = !!_ls(PLAN_LS, false);
  let _gen = 0;
  let _completeAt = -1;
  let _completeItems = [];
  let _completeKind = '';        // 'file' (an @ reference) or 'command' (a /name)
  // `B2324`: the project's slash commands, read when `/` is typed, kept 30 s.
  let _commands = { project: '', at: 0, list: [] };
  // A command's own model and agent, for the one message it sends.
  let _routeOnce = null;
  let _agentOnce = '';
  let _agents = [];         // the project's agents, as /api/code/agents lists them
  let _lastMark = '';       // the checkpoint the newest message started from
  // `B2330`: the reviewer.
  let _autoReview = _ls(REVIEW_LS, true) !== false;
  let _reviewBase = '';     // the mark the person's newest message started from
  let _askText = '';        // that message, for the reviewer's brief
  let _rounds = 0;          // "changes" handed back since that message
  let _byReview = false;    // the message going out is the reviewer's hand-back
  reviewBox.checked = _autoReview;
  reviewBox.addEventListener('change', () => { _autoReview = reviewBox.checked; _lsSet(REVIEW_LS, _autoReview); });
  // `B2435`: the next step, and runs that go on until the work is done.
  let _next = null;         // M.nextStepOf(the newest reply)
  let _untilAlways = _ls(UNTIL_LS, false) === true;
  let _chain = { on: false, runs: 0, idle: 0, base: '' };
  let _continuing = false;  // the message going out is the chain's own
  let _pageWrote = false;   // and not a word of it is the person's (`B3010`)
  let _stopAsked = false;   // the person pressed Stop during this chain
  // `B2540`: a Stop asked for during this run, before or after its stream
  // started; a Steer that stopped the run to send a waiting message now; and a
  // queue that a Stop, or an edit in progress, holds for the person.
  let _stopPending = false;
  let _steerAfterStop = false;
  let _queueHeld = false;
  let _editingAt = -1;
  let _editDraft = '';      // the words in the edit box, kept across a repaint
  let _repainting = false;
  let _suggested = null;    // `B2541`: { sid, after, text }, the model's step for the newest reply
  let _drainOwed = false;
  let _nextAsk = 0;         // `B2541`: the newest next-step request, so an older answer is dropped
  let _lastEnd = null;      // what the newest run's stream ended with
  let _ctx = null;          // M.contextOf(the chat's context)
  let _compactFloor = 0;    // tokens a compaction found too little to cut at
  let _compacting = false;
  untilBox.checked = _untilAlways;
  untilBox.addEventListener('change', () => {
    _untilAlways = untilBox.checked;
    _lsSet(UNTIL_LS, _untilAlways);
    if (!_untilAlways && _chain.on && !_busy) _chain.on = false;
  });
  ctxMeter.addEventListener('click', () => { if (!_busy) _compactNow(); });

  let width = Number(_ls(WIDTH_LS, 380)) || 380;
  node.style.setProperty('--cde-chat-w', `${Math.max(MIN_W, width)}px`);

  function _paintPlan() {
    planBtn.classList.toggle('is-on', _plan);
    buildBtn.classList.toggle('is-on', !_plan);
    planBtn.setAttribute('aria-checked', String(_plan));
    buildBtn.setAttribute('aria-checked', String(!_plan));
    node.classList.toggle('cde-chat-planning', _plan);
  }
  planBtn.addEventListener('click', () => { _plan = true; _lsSet(PLAN_LS, true); _paintPlan(); _paintGate(); });
  buildBtn.addEventListener('click', () => { _plan = false; _lsSet(PLAN_LS, false); _paintPlan(); _paintGate(); });
  _paintPlan();

  // `B2446`: the two answers to a finished plan.
  planGate.append(
    _el('span', 'cde-chat-plan-gate-t', 'The plan is ready.'),
    opts.btn("I've reviewed the plan and concur", () => _approvePlan(), 'cde-btn-primary'),
    opts.btn('Make changes', () => _revisePlan()),
  );

  /** Show the plan gate when Plan mode's newest reply is a finished plan. */
  function _paintGate() {
    const show = _plan && !_busy && M.planReady(_replyOf(_turns), _stepOf(_turns));
    planGate.hidden = !show;
    if (show) {
      nextRow.hidden = true;
      _filePlan();
    }
    return show;
  }

  // `B2465`: a finished plan is also filed on the project's board, one card
  // per part of it (`src/boards/plans.py`); filing it again after changes
  // updates the same cards.
  async function _filePlan() {
    const text = _replyOf(_turns);
    const key = `${_sid}\n${text}`;
    if (!_sid || !_project || !text || key === _planFiled) return;
    _planFiled = key;
    const sid = _sid;
    try {
      const got = await opts.api('/api/boards/plans', { method: 'POST', body: {
        project: _project, session: sid, text, title: _chatTitle() } });
      if (sid !== _sid) return;
      _planCards = (got.cards || []).map((c) => c.ref);
      const line = M.planBoardLine(got);
      if (line && got.key) _sayBoard(line, got.key, _planCards[0]);
    } catch (_) {
      // Boards are off here, or the plan had no steps to file: it stays in the chat.
      _planCards = [];
    }
  }

  function _chatTitle() {
    const ch = _sid && _chats().list.find((x) => x.id === _sid);
    return (ch && ch.name) || '';
  }

  /** The note under the plan, its words a link to the first card. */
  function _sayBoard(line, key, ref) {
    const p = _el('p', 'cde-chat-note cde-chat-plan-board');
    const a = _el('a', 'cde-chat-plan-board-link', line);
    a.href = `#/boards/${encodeURIComponent(key)}/${encodeURIComponent(ref || '')}`;
    p.append(a);
    log.appendChild(p);
    log.scrollTop = log.scrollHeight;
  }

  /** The person concurs: Build mode, and the plan runs to the end. */
  async function _approvePlan() {
    if (_busy) return;
    planGate.hidden = true;
    _plan = false;
    _lsSet(PLAN_LS, false);
    _paintPlan();
    _chain = { on: true, runs: 0, idle: 0, base: '' };
    _stopAsked = false;
    let refs = [];
    if (_planCards.length) {
      try {
        const go = await opts.api('/api/boards/plans/go', { method: 'POST', body: { project: _project, session: _sid } });
        refs = go.cards || [];
      } catch (_) {
        // The cards stay where they are; the build runs all the same.
        refs = [];
      }
    }
    await _send(M.planGoPrompt(refs));
  }

  /** The person wants changes: stay in Plan, and wait for their words. */
  function _revisePlan() {
    planGate.hidden = true;
    _say('Still planning. Say what to change, and the revised plan comes back here for your go-ahead.', 'cde-chat-plan-held');
    input.focus();
  }

  /* ── chats, per project ── */

  function _chats() { return _ls(CHATS_LS + _project, { current: '', list: [] }); }
  function _saveChats(c) { _lsSet(CHATS_LS + _project, c); }

  function _paintPick() {
    const c = _chats();
    pick.textContent = '';
    for (const ch of c.list) {
      const o = _el('option', '', ch.name || 'Chat');
      o.value = ch.id;
      pick.appendChild(o);
    }
    const fresh = _el('option', '', 'New chat');
    fresh.value = '';
    pick.appendChild(fresh);
    pick.value = _sid;
    pick.disabled = !_project;
    _tell();
  }
  /** `B2438`: a chat open in another lane is gone to there, not opened twice. */
  function _pickChat(sid) {
    if (sid && opts.claimChat && !opts.claimChat(sid)) { pick.value = _sid; return; }
    _switchTo(sid);
  }
  pick.addEventListener('change', () => { _pickChat(pick.value); });
  // `code-ide` P18: drawn at once, so the menu says "New chat" before a
  // project opens rather than showing an empty box.
  _paintPick();

  /** `B2438`: the lanes' strip hears of a new chat, title or run. */
  function _tell() {
    if (opts.onState) { try { opts.onState(); } catch (_) { /* the strip repaints next time */ } }
  }

  async function _switchTo(sid) {
    const c = _chats();
    if (!opts.lane) c.current = sid;
    _saveChats(c);
    _sid = sid;
    _planCards = [];
    _queue = [];
    _paintQueue();
    quotes.clear();
    changes.hidden = true;
    ask.textContent = '';
    _paintPick();
    await _reload();
    kids.refresh();
  }

  async function _newSession(name, words) {
    const m = _route();
    if (!m) throw new Error('Pick a model for the agent first.');
    const fd = new FormData();
    fd.append('name', name);
    fd.append('endpoint_url', m.url || '');
    fd.append('model', m.model || '');
    fd.append('skip_validation', 'true');
    if (m.endpoint_id) fd.append('endpoint_id', m.endpoint_id);
    const res = await fetch('/api/session', { method: 'POST', credentials: 'same-origin', body: fd });
    let out = null;
    try { out = await res.json(); } catch (_) { out = null; }
    if (!res.ok || !out || !out.id) {
      const d = out && out.detail;
      throw new Error(typeof d === 'string' ? d : 'A chat could not be started.');
    }
    if (words) {
      const c = _chats();
      c.list = [{ id: out.id, name: words }, ...c.list.filter((x) => x.id !== out.id)].slice(0, 30);
      if (!opts.lane) c.current = out.id;
      _saveChats(c);
    }
    return out.id;
  }

  /* ── models ── */

  function _route() {
    if (_routeOnce) return _routeOnce;
    // A picked agent's own model, when it is one of the person's.
    const agent = _agents.find((a) => a.id === agentSel.value);
    const own = agent && agent.model ? M.modelFor(_models, agent.model) : null;
    if (own) return own;
    const v = modelSel.value;
    return _models.find((m) => `${m.endpoint_id}|${m.model}` === v) || null;
  }

  async function _loadModels() {
    let got;
    try { got = await opts.api('/api/models'); } catch (e) { opts.status(e.message, 'error'); return; }
    _models = [];
    for (const it of (got && got.items) || []) {
      if (it.offline) continue;
      for (const id of it.models || []) {
        _models.push({ endpoint_id: it.endpoint_id || '', url: it.url || '', model: id, label: `${it.endpoint_name || 'Models'} · ${id}` });
      }
    }
    modelSel.textContent = '';
    // `code-ide` P18: the closed menu shows the model, not its server. With
    // the server first ("192.168.1.71:1234 · qwen…"), a 380px column cut the
    // label to the address; the server is the group each model sits under.
    const groups = new Map();
    for (const m of _models) {
      const where = m.label.slice(0, m.label.length - m.model.length - 3) || 'Models';
      let g = groups.get(where);
      if (!g) {
        g = _el('optgroup');
        g.label = where;
        groups.set(where, g);
        modelSel.appendChild(g);
      }
      const o = _el('option', '', m.model);
      o.value = `${m.endpoint_id}|${m.model}`;
      o.title = m.label;
      g.appendChild(o);
    }
    const saved = _ls(MODEL_LS, null);
    if (saved && _models.some((m) => `${m.endpoint_id}|${m.model}` === saved)) modelSel.value = saved;
    if (!_models.length) {
      const o = _el('option', '', 'No model is reachable');
      o.value = '';
      modelSel.appendChild(o);
    }
    await _loadEffort();
    _loadRoom();
    if (_agents.length) _paintAgent();
  }

  async function _loadEffort() {
    const m = _route();
    effortSel.textContent = '';
    effortSel.hidden = true;
    if (!m) return;
    let got;
    try {
      got = await opts.api(`/api/chat/reasoning-effort?model=${encodeURIComponent(m.model)}&endpoint_id=${encodeURIComponent(m.endpoint_id)}&endpoint_url=${encodeURIComponent(m.url)}`);
    } catch (_) { return; }   // no selector is the same as a model that takes none
    if (!got || !got.supported || !Array.isArray(got.levels) || !got.levels.length) return;
    const auto = _el('option', '', 'Reasoning: default');
    auto.value = '';
    effortSel.appendChild(auto);
    for (const l of got.levels) {
      const o = _el('option', '', `Reasoning: ${l.label}`);
      o.value = l.id;
      if (l.how) o.title = l.how;
      effortSel.appendChild(o);
    }
    const saved = _ls(EFFORT_LS, '');
    if ([...effortSel.options].some((o) => o.value === saved)) effortSel.value = saved;
    effortSel.hidden = false;
  }

  async function _loadRoom() {
    const m = _route();
    roomNote.hidden = true;
    roomNote.textContent = '';
    if (!m) return;
    let got;
    try {
      got = await opts.api(`/api/chat/model-room?model=${encodeURIComponent(m.model)}&endpoint_id=${encodeURIComponent(m.endpoint_id)}&endpoint_url=${encodeURIComponent(m.url)}`);
    } catch (_) { return; }   // nothing read is nothing to say
    if (_route() !== m || !got || !got.say) return;
    roomNote.textContent = got.say;
    roomNote.hidden = false;
  }

  modelSel.addEventListener('change', () => { _lsSet(MODEL_LS, modelSel.value); _loadEffort(); _loadRoom(); });
  effortSel.addEventListener('change', () => { _lsSet(EFFORT_LS, effortSel.value); });

  /* ── the log ── */

  function _drawTurn(t, total, at = null) {
    // `B2435`: a run the chat sent on by itself, and a compaction, are lines.
    if (t.note === 'continued') return _el('p', 'cde-chat-note cde-chat-cont', `Kept going until done (message ${t.n})`);
    if (t.note === 'compacted') return _el('p', 'cde-chat-note cde-chat-compacted', String(t.text || '').replace(/\*\*/g, ''));
    const b = _el('div', `cde-msg cde-msg-${t.role}`);
    if (at != null) b.dataset.turn = String(at);
    if (t.role === 'user') {
      const top = _el('div', 'cde-msg-top');
      top.appendChild(_el('span', 'cde-msg-who', `You · ${t.n}`));
      const back = opts.ibtn('undo', 'Go back to before this message', () => _revertTo(t.n, total, t.text));
      back.classList.add('cde-msg-back');
      top.appendChild(back);
      b.appendChild(top);
      // What was typed, without the referenced blocks the message carried.
      const shown = String(t.text).split('\n\nReferenced from the open project:\n\n')[0];
      // `B2437`: the passages it replied to, as cards above the words.
      const split = splitQuotes(shown);
      if (split.quotes.length) b.appendChild(renderQuoteCards(split.quotes));
      if (!split.quotes.length || split.body.trim()) b.appendChild(_el('p', 'cde-msg-t', split.body));
    } else {
      const body = _el('div', 'cde-msg-t cde-md');
      body.innerHTML = markdownModule.mdToHtml(t.text || '');
      b.appendChild(body);
      if (t.passback) b.appendChild(passbackNode(document, t.passback));   // `B3011`
    }
    return b;
  }

  function _drawAll() {
    log.textContent = '';
    const total = _turns.filter((t) => t.role === 'user').length;
    if (!_turns.length) {
      log.appendChild(_el('p', 'cde-chat-empty', _project
        ? 'The agent works in this project. Plan to think it through first; Build to change files, with your approvals.'
        : 'Open a project to talk to the agent about it.'));
    }
    _turns.forEach((t, i) => log.appendChild(_drawTurn(t, total, i)));
    log.scrollTop = log.scrollHeight;
    undoBtn.disabled = !total;
    redoBtn.disabled = !_redoStack().length;
  }

  async function _reload() {
    const g = ++_gen;
    if (!_sid) { _turns = []; _drawAll(); _paintNext(null); _measure(); return; }
    try {
      const got = await opts.api(`/api/history/${encodeURIComponent(_sid)}?limit=100`);
      if (g !== _gen) return;
      _turns = M.turnsOf((got && got.history) || []);
    } catch (e) {
      if (g !== _gen) return;
      if (e.status === 404) {
        // The chat was deleted elsewhere: forget it here too.
        const c = _chats();
        c.list = c.list.filter((x) => x.id !== _sid);
        c.current = '';
        _saveChats(c);
        _sid = '';
        _paintPick();
      } else {
        opts.status(e.message, 'error');
      }
      _turns = [];
    }
    _drawAll();
    // `B2435`: the meter and the next step follow the chat on screen.
    if (!_busy) { _paintNext(_stepOf(_turns)); _paintGate(); }
    _measure();
  }

  /** The newest reply's text, or ''. */
  function _replyOf(turns) {
    const reply = [...turns].reverse().find((t) => t.role === 'assistant' && !t.note);
    return reply ? reply.text : '';
  }

  /** The newest reply's next step (`B2435`). */
  function _stepOf(turns) {
    const text = _replyOf(turns);
    return text ? M.nextStepOf(text) : null;
  }

  function _say(text, cls = '') {
    const p = _el('p', `cde-chat-note ${cls}`.trim(), text);
    log.appendChild(p);
    log.scrollTop = log.scrollHeight;
    return p;
  }

  /* ── sending ── */

  function _form(extra) {
    const fd = new FormData();
    fd.append('session', _sid);
    fd.append('mode', 'agent');
    if (_pageWrote) fd.append('by_page', 'true');
    _pageWrote = false;
    fd.append('surface', 'code');   // `B3010`: whom these words are said to
    fd.append('workspace', _project);
    if (_plan) fd.append('plan_mode', 'true');
    const m = _route();
    if (m) {
      fd.append('selected_model', m.model);
      if (m.endpoint_id) fd.append('selected_endpoint_id', m.endpoint_id);
      if (m.url) fd.append('selected_endpoint_url', m.url);
    }
    if (!effortSel.hidden && effortSel.value) fd.append('reasoning_effort', effortSel.value);
    const agent = _agentOnce || agentSel.value;
    if (agent) fd.append('agent', agent);
    for (const [k, v] of Object.entries(extra)) fd.append(k, v);
    return fd;
  }

  /** Send one turn, or (`resume`) reattach to the run the server is still
   *  doing for this chat, and draw it as it comes. `_lastEnd` is left saying
   *  how it ended (`B2435`): `{ ok, done, stop, tools, error }`, where `done`
   *  is the stream's own `[DONE]` — without it the connection was lost. */
  async function _stream(fd, how = {}) {
    // `B2522`: the log is busy while the reply streams, so a screen reader
    // reads the finished reply once, not every repaint of it.
    log.setAttribute('aria-busy', 'true');
    try {
      return await _streamOnce(fd, how);
    } finally {
      log.removeAttribute('aria-busy');
    }
  }

  async function _streamOnce(fd, { into, resume = false } = {}) {
    const end = { ok: false, done: false, stop: '', tools: 0, error: '' };
    _lastEnd = end;
    const live = into || _el('div', 'cde-msg cde-msg-assistant cde-msg-live');
    const words = _el('div', 'cde-msg-t cde-md', '');
    const tools = _el('ul', 'cde-tools');
    live.append(tools, words);
    if (!into) log.appendChild(live);
    words.textContent = resume ? 'Picking the run back up…' : 'Working…';
    log.scrollTop = log.scrollHeight;
    _runId = '';   // `B2540`: a Stop before this run answers must not aim at the last one
    let res;
    try {
      res = resume
        ? await fetch(`/api/chat/resume/${encodeURIComponent(_sid)}`, { credentials: 'same-origin' })
        : await fetch('/api/chat_stream', { method: 'POST', credentials: 'same-origin', body: fd });
    } catch (e) {
      // The network, not the server: nothing reached it, or nothing came back.
      words.textContent = `The agent could not be reached (${e.message}).`;
      live.classList.add('cde-msg-failed');
      end.error = 'the agent could not be reached';
      return null;
    }
    if (resume && res.status === 404) {
      // The run finished while the connection was down: its reply is saved.
      live.remove();
      Object.assign(end, { ok: true, done: true, tools: 1 });
      return null;
    }
    if (!res.ok) {
      let why = `The agent could not take that (${res.status}).`;
      try { const d = (await res.json()).detail; if (typeof d === 'string') why = d; } catch (_) { /* the status says enough */ }
      words.textContent = why;
      live.classList.add('cde-msg-failed');
      end.error = why;
      return null;
    }
    end.ok = true;
    _runId = res.headers.get('X-Pantheon-Run-Id') || '';
    // `B2540`: Stop was pressed before the run existed (compacting, the
    // checkpoint, the request on its way): it is stopped as it starts.
    if (_stopPending) _postStop();
    let text = '';
    let approval = null;
    let raw = null;
    let failed = '';
    let paint = 0;
    const lines = new Map();
    // `B2435`: what the server says about the run itself, in the tool list.
    const note = (t, state = 'done') => {
      const li = _el('li', 'cde-tool cde-tool-note', t);
      li.dataset.state = state;
      tools.appendChild(li);
      log.scrollTop = log.scrollHeight;
    };
    const draw = () => {
      paint = 0;
      words.innerHTML = markdownModule.mdToHtml(text || '');
      log.scrollTop = log.scrollHeight;
    };
    const take = (ev) => {
      if (typeof ev.delta === 'string') {
        text += ev.delta;
        if (!paint) paint = requestAnimationFrame(draw);
      }
      const line = M.toolLine(ev);
      if (line) {
        const key = line.id || `${line.tool}#${lines.size}`;
        let li = (line.id && lines.get(key)) || null;
        if (!li && ev.type !== 'tool_output') {
          li = _el('li', 'cde-tool');
          lines.set(key, li);
          tools.appendChild(li);
        }
        if (!li) li = [...lines.values()].reverse().find((x) => x.dataset.tool === line.tool && x.dataset.state === 'running') || null;
        if (li) {
          if (line.text) li.textContent = line.text;
          li.dataset.tool = line.tool;
          li.dataset.state = line.state;
        }
      }
      if (ev.type === 'ask_user') raw = ev.data;
      approval = approvalOf(ev) || approval;
      if (ev.error && typeof ev.error === 'string' && !ev.type) failed = ev.error;
      if (ev.type === 'tool_start') end.tools += 1;
      if (ev.type === 'apollo_passback' && ev.side === 'agent' && ev.round !== 0) end.handed = true;
      if (ev.type === 'apollo_passback') live.appendChild(passbackNode(document, ev));   // `B3011`
      if (ev.type === 'compacted') note(`${compactionNoticeText(ev)}; carrying on`);
      if (ev.type === 'rounds_exhausted') { end.stop = ev.type; note('Stopped at the step limit with work left', 'running'); }
      if (ev.type === 'budget_exceeded') { end.stop = ev.type; note('Stopped at the tool budget with work left', 'running'); }
      if (ev.type === 'loop_breaker_triggered' || ev.type === 'intent_nudge_exhausted' || ev.type === 'fabricated_retrieval') end.stop = ev.type;
    };
    const sawDone = (chunk) => { if (/(^|\n)data: \[DONE\][ \t\r]*\n/.test(chunk)) end.done = true; };
    const reader = res.body && res.body.getReader ? res.body.getReader() : null;
    if (reader) {
      const dec = new TextDecoder();
      let buf = '';
      try {
        for (;;) {
          const { value, done } = await reader.read();
          if (done) break;
          buf += dec.decode(value, { stream: true });
          sawDone(buf);
          const { events, rest } = sseEvents(buf);
          buf = rest;
          events.forEach(take);
        }
      } catch (_) { /* the connection dropped: `end.done` stays false */ }
      sawDone(`${buf}\n`);
      sseEvents(`${buf}\n`).events.forEach(take);
    } else {
      const all = `${await res.text()}\n`;
      sawDone(all);
      sseEvents(all).events.forEach(take);
    }
    if (failed) end.error = failed;
    if (paint) cancelAnimationFrame(paint);
    draw();
    if (!text && !approval) words.textContent = failed || (lines.size ? '' : 'No answer came back.');
    live.classList.remove('cde-msg-live');
    _runId = '';
    return approval ? (raw || approval) : null;
  }

  function _drawAsk(payload) {
    ask.textContent = '';
    if (!payload) return;
    // `B2526`: the brief card, Yes / No and the file it names; the change
    // itself is reviewed in the diff, not printed into the pane.
    renderAskUserCard(payload, {
      root: ask,
      brief: true,
      onSubmit: (d) => {
        if (d && d.kind === 'tool_approval' && d.approval_id) {
          _answer(d.approval_id, d.decision);
          return true;
        }
        if (d && d.text) { _send(d.text); return true; }
        return false;
      },
    });
  }

  async function _answer(approvalId, decision) {
    if (_busy) return;
    _setBusy(true);
    try {
      const again = await _stream(_form({ message: '', tool_approval_id: approvalId, tool_approval_decision: decision }));
      _drawAsk(again);
    } catch (e) {
      opts.status(e.message, 'error');
    } finally {
      await _afterRun();
    }
  }

  function _setBusy(on) {
    _busy = on;
    stopBtn.hidden = !on;
    stopBtn.disabled = false;
    stopBtn.textContent = 'Stop';
    sendBtn.textContent = on ? 'Queue' : 'Send';
    node.classList.toggle('cde-chat-busy', on);
    _tell();
    _paintQueue();   // Steer while a run works, Send now when none does
  }

  /** `B2540`: each waiting message is its place, its words, and Steer (Send
   *  now when nothing runs), Edit and Delete. */
  function _paintQueue() {
    _repainting = true;   // a box taken off the page is not an edit finished
    queued.textContent = '';
    _repainting = false;
    queued.hidden = !_queue.length;
    queued.setAttribute('aria-label', 'Messages waiting to send');
    _queue.forEach((q, i) => {
      const r = _el('div', 'cde-chat-q');
      r.dataset.at = String(i);
      r.appendChild(_el('span', 'cde-chat-q-n', `${i + 1}.`));
      if (i === _editingAt) {
        const box = _el('textarea', 'cde-chat-q-edit');
        box.rows = 2;
        box.value = _editDraft;
        box.addEventListener('input', () => { _editDraft = box.value; });
        box.setAttribute('aria-label', `Edit waiting message ${i + 1}`);
        const done = (keep) => {
          if (_editingAt !== i) return;
          _editingAt = -1;
          if (keep) _queue = M.queueEdit(_queue, i, _editDraft);
          _paintQueue();
          _drainIfOwed();
        };
        box.addEventListener('keydown', (e) => {
          if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) { e.preventDefault(); done(true); }
          else if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); done(false); }
        });
        box.addEventListener('blur', () => { if (!_repainting) done(true); });
        r.appendChild(box);
        r.appendChild(opts.btn('Save', () => done(true), 'cde-chat-q-act'));
        queued.appendChild(r);
        requestAnimationFrame(() => { box.focus(); box.setSelectionRange(box.value.length, box.value.length); });
        return;
      }
      const t = _el('span', 'cde-chat-q-t', i === 0 ? `Next: ${queueLabel(q)}` : queueLabel(q));
      t.title = q;
      r.appendChild(t);
      const go = opts.btn(_busy ? 'Steer' : 'Send now', () => _steerQueued(i), 'cde-chat-q-act cde-chat-q-steer');
      go.title = _busy
        ? 'Stop the step the agent is on and send this message now'
        : 'Send this message now';
      r.appendChild(go);
      r.appendChild(opts.btn('Edit', () => { _editingAt = i; _editDraft = q; _paintQueue(); }, 'cde-chat-q-act'));
      r.appendChild(opts.ibtn('trash', `Delete waiting message ${i + 1}`, () => {
        if (_editingAt > i) _editingAt -= 1;
        _queue = M.queueTake(_queue, i).queue;
        _paintQueue();
      }, 'cde-chat-q-del'));
      queued.appendChild(r);
    });
  }

  /** `B2540`: a waiting message, now. With nothing running it is sent; with a
   *  run working, the run is stopped where it is (what it did so far is
   *  kept) and this message goes next. */
  async function _steerQueued(i) {
    const text = _queue[i];
    if (text == null) return;
    if (!_busy) {
      _queue = M.queueTake(_queue, i).queue;
      _queueHeld = false;
      _paintQueue();
      await _send(text);
      return;
    }
    _queue = M.queueFirst(_queue, i);
    _paintQueue();
    _steerAfterStop = true;
    _stopPending = true;
    stopBtn.disabled = true;
    stopBtn.textContent = 'Stopping…';
    _say(`Stopping the current step to send this now: ${queueLabel(_queue[0])}`, 'cde-chat-steered');
    await _postStop();
  }

  /** `B2540`: what a run that ended during an edit would have sent. */
  function _drainIfOwed() {
    if (!_drainOwed || _editingAt !== -1 || _busy || !_queue.length || ask.firstChild) return;
    _drainOwed = false;
    const next = _queue[0];
    _queue = _queue.slice(1);
    _paintQueue();
    _send(next);
  }

  /** `B3011`. Words typed while an agent works, that were or may have been
   *  for Apollo: said where they were typed, with the way to change it. */
  function _drawHanded(words, handed) {
    const into = outside.active() ? outside.node : log;
    if (handed.line) into.appendChild(_el('p', 'cde-chat-note cde-chat-steered', `${words}\n${handed.line}`));
    into.appendChild(passbackNode(document, handed));
    into.scrollTop = into.scrollHeight;
  }

  // Taken back or passed on by hand: the chat is read again, and a turn the
  // agent now does on it is picked up as one that went on without the page.
  document.addEventListener('pantheon:passback', (ev) => {
    const { act, from_session: from, back } = (ev && ev.detail) || {};
    if (act === 'open' || !_sid || from !== _sid || _busy) return;
    if (back === 'started') _pickUp(); else _reload();
  });

  async function _pickUp() {
    _setBusy(true);
    await _reload();
    try {
      _drawAsk(await _stream(null, { resume: true }));
    } finally {
      await _afterRun();
    }
  }

  async function _steer(words) {
    if (!_sid) return false;
    try {
      const res = await fetch(`/api/chat/steer/${encodeURIComponent(_sid)}`, {
        method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ text: words }),
      });
      if (!res.ok) return false;
      const out = await res.json().catch(() => ({}));
      if (out && out.handed) {
        _drawHanded(words, out.handed);
        if (out.handed.gone) return 'handed';
      }
      return !!(out && out.accepted);
    } catch (_) { return false; }
  }

  async function _expand(text) {
    // `B2437`: references in the words typed, not in a quoted passage.
    const refs = M.parseRefs(splitQuotes(text).body);
    const blocks = [];
    for (const r of refs) {
      try {
        blocks.push(M.snippet(r, await opts.readFile(r.path)).block);
      } catch (e) {
        blocks.push(`${r.path} could not be read: ${e.message}`);
      }
    }
    return M.withReferences(text, blocks);
  }

  /** `/name arguments`: the message the command makes, sent as the person's
   *  with the command's own model and agent for that one message. */
  async function _runCommand(intent) {
    let got;
    try {
      got = await opts.api('/api/code/commands/expand', { method: 'POST', body: { project: _project, name: intent.name, arguments: intent.args } });
    } catch (e) {
      opts.status(e.message, 'error');
      return;
    }
    const model = got.model ? M.modelFor(_models, got.model) : null;
    if (got.model && !model) opts.status(`/${got.name} asks for ${got.model}, which is not one of your models; the chat's own model answers.`, 'warn');
    _routeOnce = model;
    _agentOnce = got.agent || '';
    try {
      await _send(intent.text, got.text);
    } finally {
      _routeOnce = null;
      _agentOnce = '';
    }
  }

  async function _send(text, sent) {
    const intent = sent ? { kind: 'message', text } : M.intentOf(text);
    if (!_busy) _queueHeld = false;   // `B2540`: the person is sending again
    if (intent.kind === 'shell') {
      const ok = await opts.runInTerminal(intent.command);
      if (!ok) opts.status('No terminal could start for that command.', 'error');
      return;
    }
    if (intent.kind === 'undo') return undo();
    if (intent.kind === 'redo') return redo();
    if (intent.kind === 'side') return _side(intent.text);
    if (!_project) { opts.status('Open a project first: the agent works in its folder.', 'warn'); return; }
    if (outside.active()) {
      if (intent.kind === 'command') { opts.status('Slash commands are Pantheon’s agent’s; this outside agent takes plain messages.', 'warn'); return; }
      await outside.send(intent.text);
      return;
    }
    if (intent.kind === 'command') {
      if (_busy) { _queue.push(text); _paintQueue(); return; }
      return _runCommand(intent);
    }
    if (_busy) {
      const took = await _steer(intent.text);
      if (took === 'handed') return;
      if (took) { _say(`The agent takes that at its next step: ${intent.text}`, 'cde-chat-steered'); return; }
      _queue.push(intent.text);
      _paintQueue();
      return;
    }
    const own = _continuing;
    _continuing = false;
    // `B2437`: the person's own words, without the passages they reply to.
    const words = splitQuotes(intent.text).body;
    // `B2435`: a message of the person's starts a chain when it asks for one
    // (or Until done is ticked); one sent while a chain runs keeps it going.
    if (!own && !_chain.on) {
      _chain = { on: _untilAlways || M.untilDone(words), runs: 0, idle: 0, base: '' };
      _stopAsked = false;
    }
    if (_chain.on) _chain.runs += 1;
    _lastEnd = null;
    _setBusy(true);
    _paintNext(null);
    planGate.hidden = true;
    changes.hidden = true;
    try {
      if (!_sid) {
        _sid = await _newSession(`Code: ${(words || intent.text).slice(0, 48)}`, (words || intent.text).slice(0, 48));
        _paintPick();
      }
      if (_chain.on && !own) _offerAuto(_sid);
      // `B2435`: room first. A chat at 70% of the model's window is compacted
      // before the message goes, and the wait is said.
      await _compactIfFull();
      const n = _turns.filter((t) => t.role === 'user').length + 1;
      // The mark this message starts from: going back to it is going back
      // to before this message.
      _lastMark = '';
      try {
        const got = await opts.api('/api/code/checkpoints', { method: 'POST', body: { project: _project, session: _sid, message: n, label: (words || intent.text).slice(0, 60) } });
        _lastMark = (got && got.checkpoint && got.checkpoint.id) || '';
      } catch (e) {
        opts.status(`No checkpoint for this message (${e.message}), so it cannot be undone from here.`, 'warn');
      }
      if (_chain.on && !_chain.base) _chain.base = _lastMark;
      if (!_byReview && !own) { _reviewBase = _chain.base || _lastMark; _askText = intent.text; _rounds = 0; }
      // `B3010`. The page's own wording (a chain, a review, a project command)
      // is this agent's; only what the person typed may be for Apollo.
      _pageWrote = own || _byReview || (sent && sent !== intent.text);
      _byReview = false;
      const message = await _expand(sent || intent.text);
      // `B2540`: Stop was pressed while the message was being got ready.
      if (_stopPending) { _say('Stopped before the message went out.', 'cde-chat-chain-end'); return; }
      _turns.push({ role: 'user', text: intent.text, n });
      _drawAll();
      const approval = await _stream(_form({ message }));
      _drawAsk(approval);
    } catch (e) {
      opts.status(e.message, 'error');
    } finally {
      await _afterRun();
    }
  }

  async function _afterRun() {
    // `B2540`: a Stop is the person's word that the work stops. Nothing
    // waiting goes out behind it, no chain sends it on and no review starts;
    // a Steer's Stop sends the one message it was for.
    const stopped = _stopPending && !_steerAfterStop;
    const steered = _steerAfterStop;
    _stopPending = false;
    _steerAfterStop = false;
    _setBusy(false);
    kids.refresh();
    await _reload();
    opts.filesChanged();
    const step = _stepOf(_turns);
    if (!steered && _chain.on && await _keepGoing(step)) return;
    _paintNext(step, { ask: !stopped });
    _paintGate();
    const changed = await _showChanges();
    if (stopped) {
      _queueHeld = _queue.length > 0;
      _say(_queue.length
        ? `Stopped. ${_queue.length === 1 ? 'Your waiting message stays' : `Your ${_queue.length} waiting messages stay`} below: Send now, Edit or Delete.`
        : 'Stopped.', 'cde-chat-chain-end');
      return;
    }
    if (changed && _autoReview && !ask.firstChild && !_queue.length) await _startReview();
    const plan = M.afterRunQueue({ queued: _queue.length, stopped: _queueHeld, asked: !!ask.firstChild, steered });
    if (plan.send === -1) return;
    if (_editingAt !== -1) { _drainOwed = true; return; }
    const next = _queue[plan.send];
    _queue = M.queueTake(_queue, plan.send).queue;
    _paintQueue();
    await _send(next);
  }

  // `code-ide` P26 (`B2440`): the files the last message changed, and which
  // of them waited for the person's Accept, so the line says when they are
  // all accepted rather than reading as still under review.
  let _changed = [];
  let _waited = new Set();
  let _pendingNow = new Set();

  function _paintChanged() {
    const span = changes.querySelector('.cde-chat-changed');
    if (!span || !_changed.length) return;
    const waiting = _changed.filter((p) => _pendingNow.has(p)).length;
    const n = _changed.length;
    span.textContent = _waited.size ? changedLine(n, waiting) : `${n} file${n === 1 ? '' : 's'} changed`;
    span.classList.toggle('is-accepted', !!_waited.size && !waiting);
  }

  /** The window's pending list changed: `paths`, a Set of what waits now. */
  function pendingChanged(paths) {
    _pendingNow = paths instanceof Set ? paths : new Set(paths || []);
    for (const p of _changed) if (_pendingNow.has(p)) _waited.add(p);
    _paintChanged();
  }

  async function _showChanges() {
    changes.textContent = '';
    changes.hidden = true;
    _changed = [];
    _waited = new Set();
    // `B2435`: after a chain, everything it changed, from its first message.
    const base = _chain.base || _lastMark;
    if (!base || !_project) return 0;
    let got;
    try {
      got = await opts.api('/api/code/checkpoints/diff', { method: 'POST', body: { project: _project, base, names_only: true } });
    } catch (_) { return 0; }   // the line is a shortcut; Review still lists everything
    const n = ((got && got.files) || []).length;
    if (!n) return 0;
    _changed = (got.files || []).map((f) => f.path);
    _waited = new Set(_changed.filter((p) => _pendingNow.has(p)));
    changes.appendChild(_el('span', 'cde-chat-changed', ''));
    _paintChanged();
    changes.appendChild(opts.btn('Review', () => opts.review(base, _words())));
    changes.appendChild(opts.btn('Undo', () => undo()));
    changes.hidden = false;
    return n;
  }

  /* ── the reviewer (`B2330`) ── */

  /** Start a reviewer on everything changed since the person's message. */
  async function _startReview() {
    const base = _reviewBase || _lastMark;
    if (!base || !_sid || !_project || outside.active()) return;
    let got;
    try {
      got = await opts.api('/api/code/review', { method: 'POST', body: { session: _sid, project: _project, base, ask: _askText } });
    } catch (e) {
      if (!/already running|Nothing changed/.test(String(e.message))) opts.status(`No review this time: ${e.message}`, 'warn');
      return;
    }
    kids.watch(got && got.child);
    if (got && got.why) opts.status(`The reviewer can't start yet: ${got.why}`, 'warn');
    else opts.status('A reviewer is reading the change.');
    kids.refresh();
  }

  /** A child finished: a review's verdict passes, or goes back to the agent. */
  function _reviewed(kid) {
    if (!kid || kid.agent !== 'review') return;
    if (kid.verdict === 'pass') { opts.status('The reviewer passed the change.', 'ok'); return; }
    if (!_autoReview || _busy || outside.active()) {
      opts.status('The reviewer asked for changes. Its report goes to the agent with your next message.', 'warn');
      return;
    }
    if (_rounds >= REVIEW_ROUNDS) {
      opts.status(`The reviewer still asks for changes after ${REVIEW_ROUNDS} rounds. Read its report in its chat, then decide.`, 'warn');
      return;
    }
    _rounds += 1;
    _byReview = true;
    _send(REVIEW_MESSAGE, REVIEW_MESSAGE);
  }

  async function stop() {
    if (outside.active()) { await outside.cancel(); return; }
    _stopAsked = true;   // `B2435`: and no chain sends the run on
    if (!_busy) return;
    // `B2540`: the Stop holds until the run ends, whenever it was pressed:
    // before the run exists it is stopped as it starts (`_streamOnce`), and
    // nothing waiting in the queue goes out behind it (`_afterRun`).
    _stopPending = true;
    _steerAfterStop = false;
    stopBtn.disabled = true;
    stopBtn.textContent = 'Stopping…';
    await _postStop();
  }

  /** `B2540`: cancel the run in flight, which cancels its model call and any
   *  tool it is running (a workstation command is killed with its process
   *  group). Without the run's id there is nothing to aim at yet. */
  async function _postStop() {
    if (!_sid || !_runId) return false;
    try {
      const res = await fetch(`/api/chat/stop/${encodeURIComponent(_sid)}`, {
        method: 'POST', credentials: 'same-origin',
        headers: { 'X-Pantheon-Run-Id': _runId },
      });
      const out = res.ok ? await res.json().catch(() => ({})) : {};
      return !!(out && out.stopped);
    } catch (_) { return false; /* the stream ends when the run does */ }
  }

  /* ── `B2435` · the next step, until done, and the context ── */

  /** Offer the agent's recommended next step under the box, or none. */
  function _paintNext(step, { ask: askModel = false } = {}) {
    const ticket = ++_nextAsk;
    _showNext(step);
    // `B2541`: a reply that names no next step gets one from the chat's own
    // model, as the main chat's box does (`POST /api/chat/next-step`): asked
    // once, when a run ends, and kept for that reply.
    if (!M.wantsNextStep({ step, busy: _busy, asked: !!ask.firstChild, turns: _turns }) || !_sid) return;
    const after = _replyOf(_turns);
    if (_suggested && _suggested.sid === _sid && _suggested.after === after) {
      _showNext({ text: _suggested.text, done: false });
      return;
    }
    if (!askModel) return;
    const sid = _sid;
    opts.api('/api/chat/next-step', { method: 'POST', body: { session_id: sid } }).then((got) => {
      const text = String((got && got.suggestion) || '').trim();
      if (!text || ticket !== _nextAsk || sid !== _sid || _busy) return;
      _suggested = { sid, after, text };
      _showNext({ text, done: false });
    }).catch(() => { /* no suggestion: the box keeps its own hint */ });
  }

  function _showNext(step) {
    _next = step && !step.done && step.text ? step : null;
    nextRow.hidden = !_next;
    nextText.textContent = _next ? _next.text : '';
    nextRow.title = _next ? `${_next.text}\n\nTab puts it in the box, Enter sends it.` : '';
    input.placeholder = _next ? `Next: ${_next.text} (Tab, then Enter)` : INPUT_HINT;
  }

  function _takeNext() {
    if (!_next) return;
    input.value = _next.text;
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
  }

  /** The owner's Keystone run (2026-12-07): Until done stopped at "Allow
   *  this task to continue?" before the work began. He wants the Code chat to
   *  run on by itself and ask only before what can't be undone — which is this
   *  chat's Auto (`src/approval_mode.py`: everything runs, except a
   *  destructive step). Turning Auto on stays the person's act: when a chain
   *  starts in a chat that isn't on Auto, the server's own warning is offered
   *  once, with its two labels, and only Proceed sends it, with the warning's
   *  id. Nothing is offered to a person who may not use Auto. */
  const _autoOffered = new Set();
  async function _offerAuto(sid) {
    if (!sid || _autoOffered.has(sid)) return;
    _autoOffered.add(sid);
    let got;
    try { got = await opts.api(`/api/session/${encodeURIComponent(sid)}/approval-mode`); } catch (_) { return; }
    if (!got || got.auto || !got.may_set || !got.warning_id) return;
    const box = _el('div', 'cde-chat-note cde-chat-auto-offer');
    const go = _el('button', 'cde-btn', got.proceed_label || 'Proceed');
    const keep = _el('button', 'cde-btn', got.keep_asking_label || 'Keep asking');
    go.type = 'button';
    keep.type = 'button';
    box.append(_el('p', '', 'Until done asks you at each step this chat would ask. To run without asking, except a step that can’t be undone:'),
      _el('p', '', got.warning || ''), go, keep);
    log.appendChild(box);
    log.scrollTop = log.scrollHeight;
    keep.addEventListener('click', () => box.remove());
    go.addEventListener('click', async () => {
      go.disabled = true;
      try {
        await opts.api(`/api/session/${encodeURIComponent(sid)}/approval-mode`,
          { method: 'POST', body: { mode: 'auto', accept_warning: got.warning_id } });
        box.remove();
        _say('This chat now runs without asking, except a step that can’t be undone.', 'cde-chat-auto-on');
      } catch (e) {
        go.disabled = false;
        opts.status(e.message, 'error');
      }
    });
  }

  /** After a run in a chain: send it on, or end the chain and say why.
   *  True when another run went out (its own `_afterRun` carries on). */
  async function _keepGoing(step) {
    const verdict = M.shouldContinue({
      end: _lastEnd || {}, step, stopped: _stopAsked, asked: !!ask.firstChild,
      idle: _chain.idle, runs: _chain.runs,
      planned: _plan && M.planReady(_replyOf(_turns), step),
    });
    if (!verdict.go) {
      _chain.on = false;
      _paintNext(step, { ask: !_stopAsked });
      const runs = _chain.runs;
      // `B2446`: a finished plan stops the chain and waits for the person.
      if (verdict.planned) {
        _say(`The plan is ready after ${runs} run${runs === 1 ? '' : 's'}. Read it, then concur or ask for changes.`, 'cde-chat-chain-end');
        _paintGate();
        return false;
      }
      _say(verdict.complete
        ? `Done after ${runs} run${runs === 1 ? '' : 's'}: the agent says the task is complete.`
        : `Stopped after ${runs} run${runs === 1 ? '' : 's'}: ${verdict.why}.`, 'cde-chat-chain-end');
      return false;
    }
    _chain.idle = verdict.idle || 0;
    if (verdict.resume) {
      _chain.runs += 1;
      _setBusy(true);
      _say('The connection dropped. Picking the run back up…', 'cde-chat-wait');
      try {
        const approval = await _stream(null, { resume: true });
        _drawAsk(approval);
      } finally {
        await _afterRun();
      }
      return true;
    }
    // A message the person queued goes first, and the chain goes on after it.
    // `B2446`: Plan mode goes on planning, never building.
    const own = _plan ? M.UNTIL_PLAN_PROMPT : M.UNTIL_DONE_PROMPT;
    const next = _queue.length ? _queue.shift() : own;
    _paintQueue();
    _continuing = next === own;
    await _send(next);
    return true;
  }

  /** Measure the chat's context and draw the meter. */
  async function _measure() {
    if (!_sid) { _ctx = null; _paintMeter(); return null; }
    const sid = _sid;
    try {
      const got = await opts.api(`/api/session/${encodeURIComponent(sid)}/context?mode=agent`);
      if (sid !== _sid) return null;
      _ctx = M.contextOf(got);
    } catch (_) {
      _ctx = null;   // the meter is a reading; no reading, no meter
    }
    _paintMeter();
    return _ctx;
  }

  function _paintMeter() {
    ctxMeter.hidden = !_ctx || !_ctx.window;
    if (ctxMeter.hidden) return;
    const pct = Math.round(_ctx.pct);
    ctxFill.style.width = `${Math.max(2, pct)}%`;
    ctxText.textContent = _compacting ? 'Compacting…' : `${pct}%`;
    ctxMeter.dataset.level = pct >= M.AUTO_COMPACT_AT ? 'high' : pct >= 50 ? 'mid' : 'low';
    ctxMeter.classList.toggle('is-busy', _compacting);
    ctxMeter.title = _compacting ? 'Compacting the chat’s context; the next message waits for it.' : M.contextLine(_ctx);
    ctxMeter.setAttribute('aria-label', `Context ${pct}% used`);
  }

  /** Compact when the chat is at `M.AUTO_COMPACT_AT`% of its window. */
  async function _compactIfFull() {
    const ctx = await _measure();
    if (!M.needsCompact(ctx, { floor: _compactFloor })) return;
    await _compact('The chat’s context is getting full. Compacting it, then carrying on…');
  }

  async function _compactNow() {
    if (!_sid) return;
    _setBusy(true);
    try {
      await _compact('Compacting the chat’s context…', { quiet: false });
    } finally {
      _setBusy(false);
      await _reload();
      _measure();
    }
  }

  /** Summarise the chat's older messages and wait for it: a run that is
   *  still finishing is waited for (409), a chat too short is let be. */
  async function _compact(waitText, { quiet = true } = {}) {
    const sid = _sid;
    const line = _say(waitText, 'cde-chat-wait');
    _compacting = true;
    _paintMeter();
    try {
      for (let tries = 0; ; tries += 1) {
        try {
          const got = await opts.api(`/api/session/${encodeURIComponent(sid)}/compact?mode=agent`, { method: 'POST' });
          line.textContent = `${M.compactedLine(got)} Carrying on.`;
          _compactFloor = 0;
          return true;
        } catch (e) {
          if (e.status === 409 && tries < 40) { await new Promise((r) => setTimeout(r, 1500)); continue; }
          if (e.status === 400) {
            // Too little to cut: wait until the chat has grown before trying again.
            _compactFloor = Math.round(((_ctx && _ctx.used) || 0) * 1.2);
            if (quiet) line.remove(); else line.textContent = e.message;
            return false;
          }
          line.textContent = `The context could not be compacted (${e.message}). Carrying on as it is.`;
          return false;
        }
      }
    } finally {
      _compacting = false;
      await _measure();
    }
  }

  /* ── a side question ── */

  async function _side(question) {
    if (!question) { opts.status('Write the question after /btw.', 'warn'); return; }
    const key = `${CHATS_LS}${_project}:side`;
    let sid = _ls(key, '');
    const box = _el('div', 'cde-msg cde-msg-side');
    box.appendChild(_el('span', 'cde-msg-who', 'Aside (not in this chat)'));
    box.appendChild(_el('p', 'cde-msg-t', question));
    log.appendChild(box);
    try {
      if (!sid) {
        sid = await _newSession('Code: side questions', '');
        _lsSet(key, sid);
      }
      const fd = new FormData();
      fd.append('session', sid);
      fd.append('mode', 'chat');
      fd.append('message', question);
      const m = _route();
      if (m) {
        fd.append('selected_model', m.model);
        if (m.endpoint_id) fd.append('selected_endpoint_id', m.endpoint_id);
        if (m.url) fd.append('selected_endpoint_url', m.url);
      }
      await _stream(fd, { into: box });
    } catch (e) {
      box.appendChild(_el('p', 'cde-msg-t', e.message));
    }
  }

  /* ── undo, redo, go back ── */

  function _redoKey() { return `${REDO_SS}${_project}:${_sid}`; }
  function _redoStack() { try { return JSON.parse(sessionStorage.getItem(_redoKey()) || '[]'); } catch (_) { return []; } }
  function _setRedo(list) {
    try { sessionStorage.setItem(_redoKey(), JSON.stringify(list.slice(-20))); } catch (_) { /* no redo in a private window */ }
    redoBtn.disabled = !list.length;
  }

  async function _mark(n, session = _sid) {
    const got = await opts.api(`/api/code/checkpoints?project=${encodeURIComponent(_project)}&session=${encodeURIComponent(session)}`);
    return M.markFor((got && got.checkpoints) || [], n);
  }

  /** `B2438`: the project's chats open in the other lanes, whose files a
   *  restore here leaves as they are. */
  function _keep() {
    const others = (opts.otherSessions ? opts.otherSessions() : []).filter((x) => x && x !== _sid);
    return others.length ? { keep_sessions: others } : {};
  }

  function _sayKept(got) {
    const kept = (got && got.kept) || [];
    const shared = (got && got.shared) || [];
    if (kept.length) _say(`Left ${kept.length} file${kept.length === 1 ? '' : 's'} your other chats changed as ${kept.length === 1 ? 'it is' : 'they are'}.`, 'cde-chat-kept');
    if (shared.length) {
      _say(`Not put back, because another of your chats changed ${shared.length === 1 ? 'it' : 'them'} too: ${shared.slice(0, 6).join(', ')}${shared.length > 6 ? ', …' : ''}.`, 'cde-chat-kept');
    }
  }

  async function _filesBack(n, session = _sid) {
    const mark = await _mark(n, session);
    if (!mark) throw new Error(`There is no checkpoint from before message ${n}, so its files cannot be put back.`);
    const got = await opts.api('/api/code/checkpoints/restore', { method: 'POST', body: { project: _project, to: mark.id, session, revert_message: n, ..._keep() } });
    opts.filesChanged();
    _sayKept(got);
    return got;
  }

  /** Put back the files the newest message changed. The chat stays; Redo
   *  puts the files back as they were before Undo. */
  async function undo() {
    if (_busy) { opts.status('Stop the run first, or let it finish.', 'warn'); return; }
    // `B2441`: with an outside agent picked, Undo is its newest message's, from
    // its own marks; Pantheon's agent's mark would undo every change since.
    const acp = outside.active() ? outside.marks() : null;
    if (acp && acp.busy) { opts.status('Stop the outside agent first, or let it finish.', 'warn'); return; }
    const total = acp ? acp.turns : _turns.filter((t) => t.role === 'user').length;
    const session = acp ? acp.session : _sid;
    if (!total || !session) { if (acp) opts.status(`${acp.name || 'The outside agent'} has changed nothing here to undo.`); return; }
    try {
      const got = await _filesBack(total, session);
      _setRedo([..._redoStack(), got.undo]);
      _say(`Put the files back as they were before message ${total}. Redo brings the changes back.`);
      changes.hidden = true;
    } catch (e) {
      opts.status(e.message, 'error');
    }
  }

  async function redo() {
    const stack = _redoStack();
    const to = stack.pop();
    if (!to) return;
    try {
      const got = await opts.api('/api/code/checkpoints/restore', { method: 'POST', body: { project: _project, to, ..._keep() } });
      _sayKept(got);
      _setRedo(stack);
      opts.filesChanged();
      _say('Brought the changes back.');
    } catch (e) {
      opts.status(e.message, 'error');
    }
  }

  async function _revertTo(n, total, text) {
    if (_busy) { opts.status('Stop the run first, or let it finish.', 'warn'); return; }
    const how = await opts.choose({
      title: `Go back to before message ${n}?`,
      text: 'Files: the project’s files go back as they were. Chat: this message and everything after it leave the chat, and your message comes back to the box to edit. Both: both. The files as they are now are recorded first.',
      buttons: [
        { id: 'both', label: 'Files and chat', primary: true },
        { id: 'files', label: 'Files only' },
        { id: 'chat', label: 'Chat only' },
        { id: 'cancel', label: 'Not now' },
      ],
    });
    if (!how || how === 'cancel') return;
    try {
      if (how === 'files' || how === 'both') {
        const got = await _filesBack(n);
        _setRedo([..._redoStack(), got.undo]);
      }
      if (how === 'chat' || how === 'both') {
        await opts.api(`/api/session/${encodeURIComponent(_sid)}/truncate`, { method: 'POST', body: M.cutBefore(n, total, text) });
        input.value = String(text).split('\n\nReferenced from the open project:\n\n')[0];
        input.focus();
      }
    } catch (e) {
      opts.status(e.message, 'error');
    }
    changes.hidden = true;
    await _reload();
  }

  function _words() {
    const w = {};
    for (const t of _turns) if (t.role === 'user') w[t.n] = t.text;
    return w;
  }

  async function _openReview() {
    let base = _lastMark;
    if (!base && _sid) {
      const total = _turns.filter((t) => t.role === 'user').length;
      try { const m = total ? await _mark(total) : null; base = m ? m.id : ''; } catch (_) { base = ''; }
    }
    opts.review(base, _words());
  }

  /* ── references ── */

  /** Put the editor's selection in the message as `@path#Lx-y`. */
  function askAboutSelection() {
    const sel = opts.selection();
    if (!sel || !sel.path) { opts.status('Select some code in the editor first.', 'warn'); return; }
    show();
    const ref = M.selectionRef(sel.path, sel.from, sel.to);
    const at = input.selectionStart ?? input.value.length;
    const pre = input.value.slice(0, at);
    const gap = pre && !/\s$/.test(pre) ? ' ' : '';
    input.value = `${pre}${gap}${ref} ${input.value.slice(at)}`;
    const caret = pre.length + gap.length + ref.length + 1;
    input.focus();
    input.setSelectionRange(caret, caret);
  }

  /**
   * `code-ide` P7 (`B2327`): a failed test handed over from the Testing pane,
   * sent as the person's message — they asked for it by pressing the button.
   */
  function handOver(text) {
    const words = String(text || '').trim();
    if (!words) return;
    show();
    _send(words, words);
  }

  async function _loadCommands() {
    if (!_project) return [];
    if (_commands.project === _project && Date.now() - _commands.at < 30000) return _commands.list;
    try {
      const got = await opts.api(`/api/code/commands?project=${encodeURIComponent(_project)}`);
      _commands = { project: _project, at: Date.now(), list: (got && got.commands) || [] };
    } catch (e) {
      opts.status(`The project's commands could not be read: ${e.message}`, 'warn');
      _commands = { project: _project, at: Date.now(), list: [] };
    }
    return _commands.list;
  }

  async function _completeCommand(at) {
    const list = M.commandsFor(await _loadCommands(), at.query);
    if (M.commandAt(input.value, input.selectionStart) === null) { _closeComplete(); return; }
    complete.textContent = '';
    _completeItems = list;
    _completeKind = 'command';
    if (!list.length) { _closeComplete(); return; }
    _completeAt = 0;
    list.forEach((c, i) => {
      const li = _el('li', `cde-chat-opt${i === 0 ? ' is-on' : ''}`);
      li.setAttribute('role', 'option');
      li.append(_el('span', 'cde-chat-opt-name', `/${c.name}${c.argument_hint ? ` ${c.argument_hint}` : ''}`),
        _el('span', 'cde-chat-opt-note', c.description || c.source));
      li.addEventListener('mousedown', (e) => { e.preventDefault(); _takeComplete(i); });
      complete.appendChild(li);
    });
    complete.hidden = false;
    _syncComplete();
  }

  async function _complete() {
    const cmd = M.commandAt(input.value, input.selectionStart);
    if (cmd) { await _completeCommand(cmd); return; }
    const at = M.refAt(input.value, input.selectionStart);
    if (!at) { _closeComplete(); return; }
    _completeKind = 'file';
    let files = [];
    try { files = await opts.files(); } catch (_) { files = []; }
    const q = at.query.toLowerCase();
    _completeItems = files
      .map((f) => ({ f, s: q ? (f.toLowerCase().includes(q) ? 1000 - f.length : -1) : 0 }))
      .filter((x) => x.s >= 0)
      .sort((a, b) => b.s - a.s)
      .slice(0, 8)
      .map((x) => x.f);
    complete.textContent = '';
    if (!_completeItems.length) { _closeComplete(); return; }
    _completeAt = 0;
    _completeItems.forEach((f, i) => {
      const li = _el('li', `cde-chat-opt${i === 0 ? ' is-on' : ''}`, f);
      li.setAttribute('role', 'option');
      li.addEventListener('mousedown', (e) => { e.preventDefault(); _takeComplete(i); });
      complete.appendChild(li);
    });
    complete.hidden = false;
    _syncComplete();
  }

  function _closeComplete() { complete.hidden = true; _completeItems = []; _completeAt = -1; _completeKind = ''; _syncComplete(); }

  /** `B2522`: the suggestions' state, for a screen reader. */
  function _syncComplete() {
    const open = !complete.hidden && _completeItems.length > 0;
    input.setAttribute('aria-expanded', String(open));
    [...complete.children].forEach((li, i) => {
      li.id = `${complete.id}-${i}`;
      li.setAttribute('aria-selected', String(i === _completeAt));
      li.classList.toggle('is-on', i === _completeAt);
    });
    if (open && _completeAt >= 0) input.setAttribute('aria-activedescendant', `${complete.id}-${_completeAt}`);
    else input.removeAttribute('aria-activedescendant');
  }

  function _takeComplete(i) {
    if (_completeKind === 'command') {
      const c = _completeItems[i];
      const at = M.commandAt(input.value, input.selectionStart);
      if (!c || !at) { _closeComplete(); return; }
      const rest = input.value.slice(at.to).replace(/^\s+/, '');
      input.value = `/${c.name} ${rest}`;
      const caret = c.name.length + 2;
      input.setSelectionRange(caret, caret);
      _closeComplete();
      return;
    }
    const at = M.refAt(input.value, input.selectionStart);
    const f = _completeItems[i];
    if (!at || !f) { _closeComplete(); return; }
    const ref = `@${M.escapePath(f)}`;
    input.value = `${input.value.slice(0, at.from)}${ref} ${input.value.slice(at.to).replace(/^\s/, '')}`;
    const caret = at.from + ref.length + 1;
    input.setSelectionRange(caret, caret);
    _closeComplete();
  }

  input.addEventListener('input', () => { _complete(); });
  input.addEventListener('blur', () => setTimeout(_closeComplete, 120));
  input.addEventListener('keydown', (e) => {
    if (!complete.hidden && _completeItems.length) {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        _completeAt = (_completeAt + (e.key === 'ArrowDown' ? 1 : -1) + _completeItems.length) % _completeItems.length;
        _syncComplete();
        return;
      }
      if (e.key === 'Enter' || e.key === 'Tab') { e.preventDefault(); _takeComplete(_completeAt); return; }
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); _closeComplete(); return; }
    }
    // `B2435`: Tab in an empty box takes the agent's next step; Enter sends it.
    if (e.key === 'Tab' && !e.shiftKey && !e.altKey && !e.ctrlKey && !e.metaKey && _next && !input.value.trim()) {
      e.preventDefault();
      _takeNext();
      return;
    }
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      form.requestSubmit();
    }
  });
  form.addEventListener('submit', (e) => {
    e.preventDefault();
    const text = input.value;
    if (!text.trim() && !quotes.count()) return;
    // `B2437`: a message goes with the passages in the tray, as the main
    // chat's does; a command, `!cmd`, /undo or /btw leaves them waiting.
    const intent = M.intentOf(text);
    if (quotes.count() && intent.kind === 'message' && !outside.active()) {
      const folded = withQuotes(intent.text, quotes.list());
      quotes.clear();
      input.value = '';
      _closeComplete();
      _send(folded, folded);
      return;
    }
    if (!text.trim()) return;
    input.value = '';
    _closeComplete();
    _send(text);
  });

  /* ── reply to a highlighted part (`B2437`) ── */

  /** The message a selection sits wholly inside in this chat's log, or null. */
  function _quoteTarget(sel) {
    if (node.hidden || !sel || sel.isCollapsed || !sel.rangeCount) return null;
    const range = sel.getRangeAt(0);
    let el = range.commonAncestorContainer;
    if (el && el.nodeType !== 1) el = el.parentElement;
    if (!el || !el.closest || !log.contains(el)) return null;
    if (el.closest('textarea, input, [contenteditable="true"], .reply-quote-cards, .cde-tools')) return null;
    const msg = el.closest('.cde-msg');
    if (!msg || !msg.closest('.cde-chat-log') || msg.classList.contains('cde-msg-live')) return null;
    if (!el.closest('.cde-msg-t')) return null;
    const role = msg.classList.contains('cde-msg-user') ? 'user'
      : (msg.classList.contains('cde-msg-assistant') ? 'assistant' : null);
    if (!role) return null;
    const text = cleanQuote(sel.toString());
    if (!text) return null;
    return { role, text, at: Number(msg.dataset.turn), rect: range.getBoundingClientRect() };
  }

  /** Fork the chat through the highlight's exchange into a new chat of this
   *  project's, opened with the words in its tray. */
  async function _forkAt(target) {
    const through = M.forkThrough(_turns, target.at);
    if (!through || !_sid) return;
    let got;
    try {
      got = await opts.api(`/api/session/${encodeURIComponent(_sid)}/fork`, { method: 'POST', body: { through_msg_id: through } });
    } catch (e) {
      opts.status(`Could not fork this chat: ${e.message}`, 'error');
      return;
    }
    if (!got || !got.id) return;
    const c = _chats();
    c.list = [{ id: got.id, name: got.name || 'Fork' }, ...c.list.filter((x) => x.id !== got.id)];
    _saveChats(c);
    await _switchTo(got.id);
    quotes.add(target.role, target.text);
    afterTake(input);
    opts.status('Forked into a new chat; the highlighted words are waiting in its box.', 'ok');
  }

  createQuoteBar(document, {
    pick: _quoteTarget,
    onReply: (t) => { quotes.add(t.role, t.text); afterTake(input); },
    onFork: (t) => { _forkAt(t); },
    canFork: (t) => !_busy && !!M.forkThrough(_turns, t.at),
    scrollers: [log],
    forkTitle: 'Fork this chat here into a new chat and reply to this part',
  });

  /* ── the grip ── */

  grip.addEventListener('pointerdown', (e) => {
    e.preventDefault();
    const startX = e.clientX;
    const start = node.getBoundingClientRect().width;
    const move = (ev) => {
      width = Math.max(MIN_W, Math.min(window.innerWidth * 0.7, start + (startX - ev.clientX)));
      node.style.setProperty('--cde-chat-w', `${width}px`);
    };
    const up = () => {
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', up);
      _lsSet(WIDTH_LS, Math.round(width));
    };
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', up);
  });
  grip.addEventListener('keydown', (e) => {
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
    e.preventDefault();
    width = Math.max(MIN_W, width + (e.key === 'ArrowLeft' ? 24 : -24));
    node.style.setProperty('--cde-chat-w', `${width}px`);
    _lsSet(WIDTH_LS, Math.round(width));
  });

  /* ── the panel ── */

  let _modelsLoaded = false;
  function show() {
    if (!node.hidden) return;
    node.hidden = false;
    if (!_modelsLoaded) { _modelsLoaded = true; _loadModels(); }
    opts.onShown(true);
    requestAnimationFrame(() => input.focus());
  }
  function hide() {
    if (node.hidden) return;
    node.hidden = true;
    opts.onShown(false);
  }

  /** The window opened another project (or none). */
  async function setProject(project) {
    if (project === _project) return;
    _project = project || '';
    _queue = [];
    _paintQueue();
    quotes.clear();
    _lastMark = '';
    changes.hidden = true;
    ask.textContent = '';
    const c = _project ? _chats() : { current: '', list: [] };
    _sid = opts.lane ? '' : (c.current || '');
    _paintPick();
    kids.refresh();
    await outside.use('');
    _paintOutside(false);
    await Promise.all([_reload(), _loadAgents()]);
  }

  /** The project's agents into the picker; hidden when it has none. */
  async function _loadAgents() {
    const project = _project;
    _agents = [];
    agentSel.textContent = '';
    agentSel.hidden = true;
    if (!project) return;
    let got;
    try {
      got = await opts.api(`/api/code/agents?project=${encodeURIComponent(project)}`);
    } catch (_e) {
      return;   // no agents to pick: Pantheon's own answers, as before
    }
    if (project !== _project) return;   // another project opened meanwhile
    _agents = (got && got.agents) || [];
    // `code-ide` P11 (`B2331`): the person's saved agents and their goals' leads.
    const team = M.teamOptions(got && got.saved, got && got.leads);
    const outsiders = acpOptions(await loadAcpAgents(opts.api, project));
    if (project !== _project) return;
    if (!_agents.length && !outsiders.length && !team.length) return;
    for (const o of M.agentOptions(_agents)) {
      const el = _el('option', '', o.label);
      el.value = o.value;
      el.title = o.title;
      agentSel.appendChild(el);
    }
    for (const g of team) {
      const group = _el('optgroup');
      group.label = g.label;
      for (const o of g.options) {
        const el = _el('option', '', o.label);
        el.value = o.value;
        el.title = o.title;
        group.appendChild(el);
      }
      agentSel.appendChild(group);
    }
    if (outsiders.length) {
      const group = _el('optgroup');
      group.label = 'In your workstation';
      for (const o of outsiders) {
        const el = _el('option', '', o.label);
        el.value = o.value;
        el.title = o.title;
        el.disabled = o.disabled;
        group.appendChild(el);
      }
      agentSel.appendChild(group);
    }
    const saved = _ls(AGENT_LS + project, '');
    const known = _agents.some((a) => a.id === saved) || outsiders.some((o) => o.value === saved && !o.disabled)
      || team.some((g) => g.options.some((o) => o.value === saved));
    agentSel.value = known ? saved : '';
    agentSel.hidden = false;
    _paintAgent();
  }

  /** An outside agent takes the log's place, and needs no model of Pantheon's. */
  function _paintOutside(on) {
    for (const part of [log, ask, kids.node]) part.classList.toggle('cde-chat-off', on);
    modelSel.hidden = on;
    effortSel.classList.toggle('cde-chat-off', on);
    planBtn.disabled = on;
    buildBtn.disabled = on;
    node.classList.toggle('cde-chat-outside', on);
  }

  function _paintAgent() {
    const o = agentSel.selectedOptions[0];
    agentSel.title = o ? o.title : '';
    const outsider = isAcpValue(agentSel.value);
    _paintOutside(outsider);
    outside.use(outsider ? agentSel.value.slice(ACP_PREFIX.length) : '');
    const agent = _agents.find((a) => a.id === agentSel.value);
    const own = agent && agent.model ? M.modelFor(_models, agent.model) : null;
    modelSel.disabled = !!own;
    modelSel.title = own ? `${agent.name} uses ${own.model}` : '';
    return { agent, own };
  }
  agentSel.addEventListener('change', () => {
    if (_project) _lsSet(AGENT_LS + _project, agentSel.value);
    const { agent, own } = _paintAgent();
    _loadRoom();
    if (agent && agent.model && !own) opts.status(`${agent.name} asks for ${agent.model}, which is not one of your models; the chat's own model answers.`, 'warn');
  });

  return {
    node,
    show,
    hide,
    toggle: () => (node.hidden ? show() : hide()),
    isShown: () => !node.hidden,
    setProject,
    askAboutSelection,
    handOver,
    pendingChanged,
    /** The model this chat sends to, for Ctrl+K (`B2335`): `{endpoint_id, model, label}` or null. */
    model: () => _route(),
    // `code-ide` P16: the models the person can reach, for the completion picker.
    models: () => _models.map((m) => ({ ...m })),
    undo,
    redo,
    focus: () => input.focus(),
    // `B2441`: the sub-task strip stops too, or a reviewer finishing later
    // starts a turn in a chat that is gone.
    destroy: () => { ++_gen; outside.stop(); kids.stop(); node.remove(); },
    // `B2438`: what the lanes' strip shows and asks of each lane.
    session: () => _sid,
    project: () => _project,
    busy: () => _busy,
    title: () => _chatTitle() || (_sid ? 'Chat' : 'New chat'),
    openChat: (sid) => _switchTo(sid || ''),
    width: () => width,
    setWidth: (w) => { width = Math.max(MIN_W, Number(w) || width); node.style.setProperty('--cde-chat-w', `${width}px`); },
    mountStrip: (el) => { node.insertBefore(el, head); },
  };
}

export default { createCodeChat };
