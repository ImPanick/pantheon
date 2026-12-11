// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/peoplePicker.js — `B2552`. Find a person by name, not by
// remembering their username.
//
// Every box that names a person to share with (a board's members, a design's
// invitees, a note's readers) took a username typed from memory. This turns
// such a box into a search of the people directory (`GET /api/people`,
// `routes/people_routes.py`) as it is typed in: each suggestion shows the
// person's name and what they chose to show the asker (title, team), and
// picking one fills in their username, which is still what is sent. Where an
// admin turned the directory off, the box stays a plain username box.

let _seq = 0;
let _off = false;

/** One line for a person: their name, then title and team where shown. */
export function personLabel(p) {
  const name = String(p.display_name || '').trim()
    || [p.first_name, p.last_name].filter(Boolean).join(' ').trim();
  const extra = [p.title, p.department].filter(Boolean).join(', ');
  return [name && name !== p.username ? name : '', extra].filter(Boolean).join(' · ');
}

/** Ask the directory. An empty list when it is off or unreachable. */
export async function findPeople(query, { limit = 12 } = {}) {
  if (_off) return [];
  let res;
  try {
    res = await fetch(`/api/people?q=${encodeURIComponent(query || '')}&limit=${limit}`, { credentials: 'same-origin' });
  } catch (_) {
    return [];
  }
  if (res.status === 403) { _off = true; return []; }
  if (!res.ok) return [];
  const data = await res.json().catch(() => ({}));
  return Array.isArray(data.people) ? data.people : [];
}

/** Offer people as *input* is typed in. Idempotent per input. */
export function offerPeople(input) {
  if (!input || input.dataset.peoplePicker) return;
  input.dataset.peoplePicker = '1';
  const list = document.createElement('datalist');
  list.id = `people-picker-${++_seq}`;
  document.body.appendChild(list);
  input.setAttribute('list', list.id);
  let timer = null;
  let asked = '';
  const fill = async () => {
    const q = String(input.value || '').trim();
    if (q === asked) return;
    asked = q;
    const people = await findPeople(q);
    if (q !== String(input.value || '').trim()) return;   // typed on meanwhile
    list.replaceChildren();
    for (const p of people) {
      const opt = document.createElement('option');
      opt.value = p.username;
      const label = personLabel(p);
      if (label) opt.label = label;
      opt.textContent = label || p.username;
      list.appendChild(opt);
    }
  };
  input.addEventListener('focus', () => { fill(); });
  input.addEventListener('input', () => {
    clearTimeout(timer);
    timer = setTimeout(fill, 200);
  });
}
