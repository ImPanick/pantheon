// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/groupLibrary.js — `B2568`. A group's library, on its page.
//
// Team collaboration plan, phase 9: "A group library: a member proposes, a
// group manager approves (same pattern as today's admin approval of
// LLM-drafted agents). Hires stay per person and run under the hirer's
// privileges." On a group's page (Settings > Groups) this draws what the
// library holds: its agents (hired from Agents, each hire the hirer's own),
// skills and workflows (taken as a copy of one's own); what waits, with its
// text, for an owner or manager to approve or decline; and a row to offer one
// of one's own. `/api/groups/{id}/library` (`routes/group_routes.py`); the
// rules are the server's (`src/group_library.py`). Built with DOM calls:
// names and text come from people.

const KIND_WORDS = { agent: 'Agent', skill: 'Skill', workflow: 'Workflow' };
const STATE_WORDS = { waiting: 'Waiting on a manager', approved: 'In the library', declined: 'Declined' };

async function _call(method, url, body) {
  const res = await fetch(url, {
    method,
    credentials: 'same-origin',
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const j = await res.json().catch(() => ({}));
  if (!res.ok) {
    const d = j.detail;
    throw new Error(typeof d === 'string' ? d : `That didn't work (${res.status}).`);
  }
  return j;
}

function _el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}

function _button(label, onClick) {
  const b = _el('button', 'memory-toolbar-btn', label);
  b.type = 'button';
  b.addEventListener('click', onClick);
  return b;
}

/** One line under an entry: who offered it, and what became of it. */
export function itemLine(item) {
  const parts = [`${KIND_WORDS[item.kind] || item.kind} offered by ${item.offered_by}`];
  if (item.state !== 'approved') parts.push(STATE_WORDS[item.state] || item.state);
  if (item.kind === 'agent' && item.state === 'approved') parts.push('Hire it from Agents');
  if (item.kind === 'agent' && (item.asks || []).length) parts.push(`uses ${item.asks.join(', ')}`);
  if (item.note) parts.push(item.note);
  return parts.join(' · ');
}

function _entry(item, groupId, redraw, say) {
  const box = _el('div', 'settings-col group-library-item');
  box.dataset.item = item.id;
  const row = _el('div', 'settings-row');
  const name = _el('span', null, item.name);
  name.style.flex = '1 1 auto';
  row.appendChild(name);
  const gid = encodeURIComponent(groupId);
  const iid = encodeURIComponent(item.id);
  const act = async (fn, said) => {
    try { await fn(); say(said); await redraw(); } catch (e) { say(e.message, true); }
  };
  if (item.may_take) {
    row.appendChild(_button('Take a copy', () => act(async () => {
      const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
      const r = await _call('POST', `/api/groups/${gid}/library/${iid}/take`, { tz });
      const notes = (r.notes || []).join(' ');
      say(`${item.name} is yours now${r.kind === 'workflow' ? ', switched off until you check its steps' : ''}.${notes ? ' ' + notes : ''}`);
    }, '')));
  }
  if (item.may_decide) {
    const note = _el('input', 'settings-select');
    note.type = 'text';
    note.maxLength = 600;
    note.placeholder = 'A note for them (optional)';
    note.setAttribute('aria-label', `Note on ${item.name}`);
    row.appendChild(note);
    row.appendChild(_button('Approve', () => act(() => _call('POST', `/api/groups/${gid}/library/${iid}/approve`, { note: note.value }),
      `${item.name} is in the library.`)));
    row.appendChild(_button('Decline', () => act(() => _call('POST', `/api/groups/${gid}/library/${iid}/decline`, { note: note.value }),
      `Declined ${item.name}. ${item.offered_by} will hear of it.`)));
  }
  if (item.may_remove) {
    row.appendChild(_button(item.state === 'waiting' && item.mine ? 'Withdraw' : 'Take out',
      () => act(() => _call('DELETE', `/api/groups/${gid}/library/${iid}`), `${item.name} is out of the library. Copies already taken stay.`)));
  }
  box.appendChild(row);
  box.appendChild(_el('div', 'admin-toggle-sub', itemLine(item)));
  if (item.text) {
    const details = _el('details', 'group-library-text');
    details.appendChild(_el('summary', null, 'Read what you would approve'));
    details.appendChild(_el('pre', null, item.text));
    box.appendChild(details);
  }
  return box;
}

async function _offerRow(groupId, redraw, say) {
  const row = _el('div', 'settings-row');
  row.style.gap = '8px';
  const kind = _el('select', 'settings-select');
  kind.setAttribute('aria-label', 'What to offer');
  const pick = _el('select', 'settings-select');
  pick.setAttribute('aria-label', 'Which one');
  pick.style.flex = '1 1 auto';
  let mine = { agent: [], skill: [], workflow: [] };
  try { mine = await _call('GET', '/api/groups/library/offerable'); } catch (_) { /* nothing to offer then */ }
  for (const [value, label] of Object.entries(KIND_WORDS)) {
    const opt = _el('option', null, label);
    opt.value = value;
    kind.appendChild(opt);
  }
  const fill = () => {
    pick.replaceChildren();
    const list = mine[kind.value] || [];
    if (!list.length) pick.appendChild(_el('option', null, `You have no ${kind.value}s of your own`));
    for (const it of list) {
      const opt = _el('option', null, it.name);
      opt.value = it.ref;
      pick.appendChild(opt);
    }
  };
  kind.addEventListener('change', fill);
  fill();
  row.appendChild(kind);
  row.appendChild(pick);
  row.appendChild(_button('Offer to the group', async () => {
    if (!pick.value || !(mine[kind.value] || []).length) { say('Choose one of your own first.', true); return; }
    try {
      const r = await _call('POST', `/api/groups/${encodeURIComponent(groupId)}/library`,
        { kind: kind.value, ref: pick.value });
      say(r.state === 'approved' ? `${r.name} is in the library.` : `Offered ${r.name}. The group's managers will hear of it.`);
      await redraw();
    } catch (e) { say(e.message, true); }
  }));
  return row;
}

/** Draw the library of group `g` into `card` (shown) and `box` (its body). */
export async function drawGroupLibrary(card, box, g, say = () => {}) {
  if (!card || !box || !g || !g.id) return;
  const redraw = () => drawGroupLibrary(card, box, g, say);
  let lib;
  try {
    lib = await _call('GET', `/api/groups/${encodeURIComponent(g.id)}/library`);
  } catch (_) {
    card.hidden = true;
    return;
  }
  card.hidden = false;
  box.replaceChildren();
  const items = lib.items || [];
  if (!items.length) {
    box.appendChild(_el('div', 'admin-toggle-sub', 'Nothing in the library yet.'));
  }
  for (const item of items) box.appendChild(_entry(item, g.id, redraw, say));
  if (lib.may_offer) box.appendChild(await _offerRow(g.id, redraw, say));
}

export default { drawGroupLibrary, itemLine };
