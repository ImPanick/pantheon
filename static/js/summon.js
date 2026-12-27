// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/summon.js
//
// `P24-26`. Summon an agent into a chat. The composer's + menu has *Agents ›*
// (Agent mode only, like Workspace); its submenu lists the hall — the agents
// this person has summoned to work for them first, then every agent,
// searchable (`composerMenu.js`, `P25-01`) — and the one picked shows as a
// chip beside the Workspace pill.
// While the chip is there each Agent-mode send carries `agent=<id>`, and the
// server narrows the turn to that agent's runbook, tools and effects table
// (`src/agents/summon.py`). A click on the chip dismisses it.
//
// The list is `GET /api/agents`, the hall's own answer (`Law 14`); nothing here
// decides what an agent may do. Text from a manifest is drawn as letters.

import Storage, { KEYS } from './storage.js';

function _isChatMode() {
  const b = document.getElementById('mode-chat-btn');
  return !!(b && b.classList.contains('active'));
}

export function getSummoned() {
  const raw = Storage.get(KEYS.SUMMONED_AGENT, '');
  if (!raw) return null;
  try {
    const v = typeof raw === 'string' ? JSON.parse(raw) : raw;
    return v && v.id ? { id: String(v.id), name: String(v.name || v.id) } : null;
  } catch (_) {
    return null;
  }
}

export function sync() {
  const chat = _isChatMode();
  const s = getSummoned();
  const chip = document.getElementById('summon-indicator-btn');
  const name = document.getElementById('summon-indicator-name');
  const item = document.getElementById('overflow-agents-btn');
  if (chip) {
    chip.style.display = (s && !chat) ? '' : 'none';
    chip.classList.toggle('active', !!s);
    if (s) chip.title = `${s.name} is summoned: this chat uses its playbook and only its tools.\nClick to dismiss.`;
  }
  if (name) name.textContent = s ? s.name : '';
  if (item) {
    item.style.display = chat ? 'none' : '';
    item.classList.toggle('active', !!s);
  }
  try { document.dispatchEvent(new CustomEvent('overflow-state-change')); } catch (_) {}
}

export function summon(agent) {
  Storage.set(KEYS.SUMMONED_AGENT, JSON.stringify({ id: agent.id, name: agent.name }));
  sync();
}

export function dismiss() {
  Storage.remove(KEYS.SUMMONED_AGENT);
  sync();
}

/** `B3012`. Apollo's page is Apollo's: an agent summoned into the chat before
 *  it steps aside there, and is back with the chat. It used to stay summoned
 *  with its chip hidden, so what was typed to Apollo went to that agent. One
 *  summoned on Apollo's page (`@`) shows its chip there like anywhere. */
export function putAway() {
  const s = getSummoned();
  if (!s) return;
  Storage.set(KEYS.SUMMONED_AWAY, JSON.stringify(s));
  dismiss();
}

export function bringBack() {
  const raw = Storage.get(KEYS.SUMMONED_AWAY, '');
  Storage.remove(KEYS.SUMMONED_AWAY);
  let was = null;
  try { was = typeof raw === 'string' ? JSON.parse(raw || 'null') : raw; } catch (_) { was = null; }
  if (was && was.id) summon({ id: String(was.id), name: String(was.name || was.id) });
  else dismiss();
}

export function applyMode(_mode) {
  sync();
}

/** The picker's rows for `agents`, those `mine` names first, filtered by `query`. */
export function pickerRows(agents, mine, query) {
  const q = String(query || '').trim().toLowerCase();
  const hits = (agents || []).filter((a) => !q
    || `${a.name} ${a.tagline} ${a.section_label || ''}`.toLowerCase().includes(q));
  const own = new Set(mine || []);
  return hits.filter((a) => own.has(a.id)).concat(hits.filter((a) => !own.has(a.id)));
}

// ── `P25-09` · an agent for what the person just described ─────────────────

const _declined = new Set();   // agents the person said *Not now* to, this page
let _offer = null;

function _el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
}

export function clearOffer() {
  if (_offer && _offer.parentNode) _offer.parentNode.removeChild(_offer);
  _offer = null;
}

/** Show the offer for `found` (`POST /api/agents/suggest`'s answer) above the
 *  composer: *Summon* (switching to Agent mode first when needed), *Not now*. */
export function showOffer(found) {
  clearOffer();
  if (!found || !found.agent || !found.agent.id) return null;
  const a = found.agent;
  const box = _el('div', 'agent-offer');
  box.setAttribute('role', 'status');
  box.dataset.agent = a.id;
  const words = _el('div', 'agent-offer-words');
  words.appendChild(_el('span', 'agent-offer-title', `${a.name} could help with this`));
  words.appendChild(_el('span', 'agent-offer-tag', a.tagline || ''));
  box.appendChild(words);
  const yes = _el('button', 'agent-offer-yes', 'Summon');
  yes.type = 'button';
  yes.addEventListener('click', () => {
    if (_isChatMode()) {
      const agentBtn = document.getElementById('mode-agent-btn');
      if (agentBtn) agentBtn.click();
    }
    summon({ id: a.id, name: a.name });
    clearOffer();
  });
  const no = _el('button', 'agent-offer-no', 'Not now');
  no.type = 'button';
  no.addEventListener('click', () => { _declined.add(a.id); clearOffer(); });
  box.appendChild(yes);
  box.appendChild(no);
  const bar = document.querySelector('.chat-input-bar') || document.body;
  bar.insertBefore(box, bar.firstChild);
  _offer = box;
  return box;
}

/** Ask whether an agent does the job `text` describes — not while one is
 *  summoned, and never one the person already declined. */
export async function offerFor(text) {
  if (getSummoned()) return null;
  let found = null;
  try {
    const res = await fetch('/api/agents/suggest', {
      method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text: String(text || '').slice(0, 4000), skip: [..._declined] }),
    });
    found = res.ok ? await res.json() : null;
  } catch (_) { found = null; }
  if (!found || !found.agent || getSummoned() || _declined.has(found.agent.id)) return null;
  return showOffer(found);
}

/** The *Agents ›* row is a submenu (`composerMenu.js`, `P25-01`) — the
 *  list it shows is `pickerRows`, and a pick is `summon`. */
export function initSummon() {
  const chip = document.getElementById('summon-indicator-btn');
  if (chip) chip.addEventListener('click', dismiss);
  window.addEventListener('pantheon:message-sent', (e) => {
    offerFor(e && e.detail ? e.detail.text : '');
  });
  sync();
}

export default { initSummon, getSummoned, summon, dismiss, applyMode, sync, pickerRows, offerFor,
  showOffer, clearOffer };
