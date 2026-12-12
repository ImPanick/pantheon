// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/accessReview.js — `B2554`. Admin > Access review.
//
// Every live share on this Pantheon (`/api/admin/access`, `routes/access_routes.py`):
// what it is, whose, who it reaches (a group's share says how many people),
// the role, since when and until when. An admin takes one back, or gives it
// an end; both are rows of the access log, which downloads as CSV. Built with
// DOM calls: names and item titles come from people.

const $ = (id) => document.getElementById(id);
const ROLE_WORDS = { viewer: 'Viewer', commenter: 'Commenter', editor: 'Editor', manager: 'Manager' };
let _grants = [];
let _audit = null;  // whether the access log's chain holds, as last read

function _say(text, bad = false) {
  const el = $('access-result');
  if (!el) return;
  el.hidden = !text;
  el.textContent = text || '';
  el.classList.toggle('error', !!bad);
}

async function _ask(method, url, body) {
  let res, data;
  try {
    res = await fetch(url, {
      method, credentials: 'same-origin',
      headers: body ? { 'Content-Type': 'application/json' } : undefined,
      body: body ? JSON.stringify(body) : undefined,
    });
    data = await res.json().catch(() => ({}));
  } catch (_) {
    return { ok: false, error: 'Could not reach this Pantheon.' };
  }
  if (!res.ok) return { ok: false, error: data.detail || `It did not work (${res.status}).` };
  return { ok: true, data };
}

function _day(iso) {
  return iso ? String(iso).slice(0, 10) : '';
}

function _button(label, onClick) {
  const b = document.createElement('button');
  b.type = 'button';
  b.className = 'memory-toolbar-btn';
  b.textContent = label;
  b.addEventListener('click', onClick);
  return b;
}

/** The words of one share, as a line a person reads. */
export function describe(g) {
  // `B2559`: a brand kit's logo can be shared with everyone here.
  const to = g.to_kind === 'group'
    ? `the group ${g.to} (${g.people} ${g.people === 1 ? 'person' : 'people'})`
    : g.to_kind === 'install' ? `everyone here (${g.people} ${g.people === 1 ? 'person' : 'people'})`
      : g.to;
  const until = g.expires ? `, until ${_day(g.expires)}` : '';
  const by = g.by && g.by !== g.owner ? `, shared by ${g.by}` : '';
  return `${g.owner}'s ${g.kind_words} “${g.item}” → ${to}, ${ROLE_WORDS[g.role] || g.role}, `
    + `since ${_day(g.since)}${until}${by}`;
}

function _matches(g, needle) {
  if (!needle) return true;
  return [g.owner, g.to, g.item, g.kind_words, g.by].some(
    (v) => String(v || '').toLowerCase().includes(needle));
}

function _row(g) {
  const row = document.createElement('div');
  row.className = 'settings-row';
  row.style.gap = '8px';
  row.dataset.grant = g.id;
  const text = document.createElement('span');
  text.style.flex = '1 1 auto';
  text.textContent = describe(g);
  const end = document.createElement('input');
  end.type = 'date';
  end.className = 'settings-select';
  end.value = _day(g.expires);
  end.setAttribute('aria-label', `End date for this share of “${g.item}”`);
  const save = _button('Set end', async () => {
    const r = await _ask('PUT', `/api/admin/access/${encodeURIComponent(g.id)}/expiry`,
      { expires_at: end.value ? `${end.value}T23:59:59Z` : null });
    if (!r.ok) return _say(r.error, true);
    _say(end.value ? `That share now ends on ${end.value}.` : 'That share no longer has an end.');
    await open();
  });
  const revoke = _button('Revoke', async () => {
    const r = await _ask('DELETE', `/api/admin/access/${encodeURIComponent(g.id)}`);
    if (!r.ok) return _say(r.error, true);
    _say(`${g.to} can no longer reach “${g.item}”.`);
    await open();
  });
  row.append(text, end, save, revoke);
  return row;
}

/** Draw the shares, filtered by what is typed. */
export function draw(grants, audit) {
  const list = $('access-list');
  if (!list) return;
  _grants = Array.isArray(grants) ? grants : [];
  const needle = String($('access-filter')?.value || '').trim().toLowerCase();
  const shown = _grants.filter((g) => _matches(g, needle));
  list.replaceChildren();
  if (audit) {
    const chain = document.createElement('div');
    chain.className = 'admin-toggle-sub';
    chain.textContent = audit.ok
      ? `The access log's ${audit.checked} entries check out: none was changed or removed.`
      : `The access log was changed at entry ${audit.broken_at}: ${audit.why}.`;
    chain.classList.toggle('error', !audit.ok);
    list.append(chain);
  }
  if (!shown.length) {
    const empty = document.createElement('div');
    empty.className = 'admin-toggle-sub';
    empty.textContent = _grants.length ? 'Nothing matches that.' : 'Nothing is shared on this Pantheon yet.';
    list.append(empty);
    return;
  }
  list.append(...shown.map(_row));
}

/** Read the shares and draw them. */
export async function open() {
  const filter = $('access-filter');
  if (filter && !filter.dataset.wired) {
    filter.dataset.wired = '1';
    filter.addEventListener('input', () => draw(_grants, _audit));
  }
  const r = await _ask('GET', '/api/admin/access');
  if (!r.ok) return _say(r.error, true);
  _audit = r.data.audit || null;
  draw(r.data.grants, _audit);
}
