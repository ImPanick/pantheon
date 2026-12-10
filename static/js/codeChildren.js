// SPDX-License-Identifier: AGPL-3.0-or-later
//
// The Code chat's child sessions (`code-ide` P9, `B2329`).
//
// When the agent hands part of its work to a child session (the `subtask`
// tool: `explore` reads, `general` edits and runs), the child runs in the
// background in a chat of its own, on Apollo's fleet engine
// (`src/code_children.py`). This strip under the chat's log says where each
// stands, opens its chat in a new tab, and, when reports are in and the
// agent is idle, offers to hand them over: the reports reach the agent at its
// next turn, once each, so the button only starts that turn. Nothing is sent
// without the press.
//
// `code-ide` P10 (`B2330`): a `review` child is the reviewer the chat starts
// after a message that changed files. Its row says its verdict, and
// `onDone(kid)` tells the chat when a child it watched finishes, so the chat
// can hand a "changes" verdict back to the agent.

const AGENT_WORDS = Object.freeze({ general: 'General', explore: 'Explore', review: 'Review' });
const VERDICT_WORDS = Object.freeze({ pass: 'passed', changes: 'asks for changes' });
const OPEN_STATES = new Set(['working', 'waiting']);
const POLL_MS = 4000;

/** One child in words, for its row. Pure, so a test can read it. */
export function childLine(kid) {
  const k = kid || {};
  const who = AGENT_WORDS[k.agent] || String(k.agent_name || '').trim() || 'Child';   // P11: a saved agent by its name
  const what = String(k.description || k.title || '').trim() || 'a sub-task';
  const state = String(k.state_words || k.state || '').trim();
  let tail = '';
  if (k.agent === 'review' && k.state === 'done' && VERDICT_WORDS[k.verdict]) tail = `: ${VERDICT_WORDS[k.verdict]}`;
  else if (k.state === 'needs_you' && k.question) tail = `: ${k.question}`;
  else if (k.state === 'done' && k.outcome) tail = `: ${k.outcome}`;
  return `${who} · ${what} — ${state}${tail}`;
}

/** Whether any child is still running. */
export function anyOpen(kids) {
  return (kids || []).some((k) => OPEN_STATES.has(String((k || {}).state || '')));
}

/** The hand-over button's words for `n` waiting reports, or '' for none. */
export function reportsWords(n) {
  const count = Number(n) || 0;
  if (count <= 0) return '';
  return count === 1 ? 'Hand the report to the agent' : `Hand ${count} reports to the agent`;
}

/** The message the hand-over sends: the reports themselves come with the turn. */
export const HAND_OVER_MESSAGE = 'Your sub-tasks reported back. Read their reports and carry on.';

/** The message that hands a "changes" verdict back to the agent; the report comes with the turn. */
export const REVIEW_MESSAGE = 'The reviewer asked for changes. Read its report, make the changes it asks for that are right, and say which you left and why.';

/**
 * Which watched children have just finished: `open` is the set of ids seen
 * running (or watched) and is updated in place. Pure but for that set, so a
 * test can read it.
 */
export function landedNow(open, kids) {
  const out = [];
  for (const k of kids || []) {
    const id = String((k || {}).id || '');
    if (!id) continue;
    if (OPEN_STATES.has(String(k.state || ''))) open.add(id);
    else if (open.has(id) && k.state === 'done') { open.delete(id); out.push(k); }
  }
  return out;
}

/** A chat's own address in the app, for a child's "Open its chat". */
export function chatHref(id) {
  const sid = String(id || '').trim();
  return sid ? `/#${encodeURIComponent(sid)}` : '';
}

function _el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

/**
 * The strip. `api(url)` is the window's fetch; `session()` the chat's id now;
 * `busy()` whether a turn is running; `handOver(text)` sends a message.
 * Answers `{ node, refresh, stop }`.
 */
export function childStrip({ api, session, busy, handOver, onDone }) {
  const node = _el('div', 'cde-chat-kids');
  node.hidden = true;
  node.setAttribute('role', 'region');   // `B2522`: a name needs a role to be read
  node.setAttribute('aria-label', 'Sub-tasks');
  let timer = 0;
  let gen = 0;
  let open = new Set();     // children seen running, whose finish `onDone` hears
  let openFor = '';

  function paint(data) {
    const kids = (data && Array.isArray(data.children)) ? data.children : [];
    const reports = Number(data && data.reports) || 0;
    node.textContent = '';
    if (!kids.length && !reports) { node.hidden = true; return; }
    node.hidden = false;
    const list = _el('ul', 'cde-chat-kids-list');
    kids.slice(-8).forEach((kid) => {
      const row = _el('li', `cde-chat-kid is-${String(kid.state || '')}`);
      row.appendChild(_el('span', 'cde-chat-kid-text', childLine(kid)));
      const href = chatHref(kid.chat);
      if (href) {
        const a = _el('a', 'cde-chat-kid-open', 'Open its chat');
        a.href = href;
        a.target = '_blank';
        a.rel = 'noopener';
        row.appendChild(a);
      }
      list.appendChild(row);
    });
    node.appendChild(list);
    const words = reportsWords(reports);
    if (words && !busy()) {
      const btn = _el('button', 'cde-btn cde-chat-kids-hand', words);
      btn.type = 'button';
      btn.addEventListener('click', () => { btn.disabled = true; handOver(HAND_OVER_MESSAGE); });
      node.appendChild(btn);
    }
  }

  async function refresh() {
    clearTimeout(timer);
    const sid = session();
    const mine = ++gen;
    if (!sid) { paint(null); return; }
    let data = null;
    try {
      data = await api(`/api/code/children?session=${encodeURIComponent(sid)}`);
    } catch (_) {
      data = null;   // a chat with no children, or one gone: nothing to show
    }
    if (mine !== gen) return;
    if (openFor !== sid) { open = new Set(); openFor = sid; }
    const landed = data ? landedNow(open, data.children) : [];
    paint(data);
    if (onDone) for (const kid of landed) { try { onDone(kid); } catch (_) { /* the strip still paints */ } }
    if (data && anyOpen(data.children)) timer = setTimeout(refresh, POLL_MS);
  }

  function stop() { clearTimeout(timer); gen += 1; }

  /** Hear when child `id` finishes, even if it finishes before a poll sees it run. */
  function watch(id) {
    const sid = session();
    if (openFor !== sid) { open = new Set(); openFor = sid; }
    if (id) open.add(String(id));
  }

  return { node, refresh, stop, watch };
}

export default { childStrip, childLine, anyOpen, reportsWords, chatHref, landedNow, HAND_OVER_MESSAGE, REVIEW_MESSAGE };
