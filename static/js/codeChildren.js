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

const AGENT_WORDS = Object.freeze({ general: 'General', explore: 'Explore' });
const OPEN_STATES = new Set(['working', 'waiting']);
const POLL_MS = 4000;

/** One child in words, for its row. Pure, so a test can read it. */
export function childLine(kid) {
  const k = kid || {};
  const who = AGENT_WORDS[k.agent] || 'Child';
  const what = String(k.description || k.title || '').trim() || 'a sub-task';
  const state = String(k.state_words || k.state || '').trim();
  let tail = '';
  if (k.state === 'needs_you' && k.question) tail = `: ${k.question}`;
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
export function childStrip({ api, session, busy, handOver }) {
  const node = _el('div', 'cde-chat-kids');
  node.hidden = true;
  node.setAttribute('aria-label', 'Sub-tasks');
  let timer = 0;
  let gen = 0;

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
    paint(data);
    if (data && anyOpen(data.children)) timer = setTimeout(refresh, POLL_MS);
  }

  function stop() { clearTimeout(timer); gen += 1; }

  return { node, refresh, stop };
}

export default { childStrip, childLine, anyOpen, reportsWords, chatHref, HAND_OVER_MESSAGE };
