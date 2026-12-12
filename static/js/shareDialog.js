// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/shareDialog.js — `B2557`. Share a thing with people and groups.
//
// One dialog for the three things that phase 6 of the team collaboration plan
// shares: a document (viewer, commenter or editor), a finished research report
// (read-only) and a workflow (published to a group, which its members copy).
// The caller says where the shares live and which roles it offers; this asks
// the server for the current list, adds a person (found through the people
// directory, `peoplePicker.js`) or one of the caller's groups (`GET
// /api/groups`), and takes a share back. Every change is the server's to allow
// and to audit (`src/access.py`); a refusal is shown in its own words.

import { offerPeople } from './peoplePicker.js';

const ROLE_WORDS = {
  viewer: 'Can view',
  commenter: 'Can comment',
  editor: 'Can edit',
};

async function _call(url, opts = {}) {
  const res = await fetch(url, {
    credentials: 'same-origin',
    ...opts,
    headers: opts.body ? { 'Content-Type': 'application/json' } : undefined,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  const j = await res.json().catch(() => ({}));
  if (!res.ok) {
    const d = j.detail;
    throw new Error(typeof d === 'string' ? d : `That didn't work (${res.status}).`);
  }
  return j;
}

/** The caller's live groups, `[]` when there are none or groups are off. */
export async function myGroups() {
  try {
    const j = await _call('/api/groups');
    return (j.groups || []).filter((g) => !g.archived);
  } catch (_) {
    return [];
  }
}

function _el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}

function _button(cls, text, onClick) {
  const b = _el('button', cls, text);
  b.type = 'button';
  b.addEventListener('click', onClick);
  return b;
}

/**
 * Open the share dialog.
 *
 *   url      the shares collection: GET lists `{shares}`, POST `{name|group,
 *            role}` adds one
 *   oneUrl   `(id) => url` of one share, which DELETE takes back
 *   calls    or the same three as `{ list(), add(body), remove(id) }`, each
 *            answering `{shares}` (a module that spells out its own routes)
 *   title    the dialog's heading, as "Share “Plan”"
 *   lead     one sentence on what sharing does here
 *   roles    the roles offered; one role hides the picker
 *   people   false to share with groups only (a published workflow)
 *   roleWords what each role is called here, where it differs (a chat's
 *            editor sends to it: "Can read and send")
 *   onChange called with the new list after every change
 */
export async function openShareDialog({ url, oneUrl, calls = null, title, lead = '', roles = ['viewer'], people = true, roleWords: words = null, onChange } = {}) {
  const api = calls || {
    list: () => _call(url),
    add: (body) => _call(url, { method: 'POST', body }),
    remove: (id) => _call(oneUrl(id), { method: 'DELETE' }),
  };
  const dlg = _el('dialog', 'share-dlg');
  dlg.setAttribute('aria-label', title);
  const head = _el('header', 'share-dlg-h');
  head.appendChild(_el('h3', 'share-dlg-t', title));
  const close = _button('share-dlg-x', '×', () => dlg.close());
  close.setAttribute('aria-label', 'Close');
  head.appendChild(close);
  dlg.appendChild(head);
  if (lead) dlg.appendChild(_el('p', 'share-dlg-lead', lead));
  const problem = _el('p', 'share-dlg-problem');
  problem.setAttribute('role', 'alert');
  problem.hidden = true;
  const list = _el('ul', 'share-dlg-list');
  dlg.appendChild(list);

  const say = (err) => { problem.textContent = err ? err.message : ''; problem.hidden = !err; };
  const roleWords = (r) => (words && words[r]) || ROLE_WORDS[r] || r;

  const draw = (shares) => {
    list.replaceChildren();
    if (!shares.length) list.appendChild(_el('li', 'share-dlg-none', people ? 'Only you can open it.' : 'Not published to any group.'));
    for (const s of shares) {
      const li = _el('li', 'share-dlg-row');
      li.appendChild(_el('span', 'share-dlg-who', s.group ? `${s.name} (group)` : s.name));
      if (roles.length > 1) li.appendChild(_el('span', 'share-dlg-role', roleWords(s.role)));
      const x = _button('share-dlg-remove', people ? 'Remove' : 'Unpublish', async () => {
        x.disabled = true;
        try {
          const j = await api.remove(s.id);
          say(null);
          const next = j.shares || shares.filter((o) => o.id !== s.id);
          draw(next);
          onChange?.(next);
        } catch (err) { x.disabled = false; say(err); }
      });
      li.appendChild(x);
      list.appendChild(li);
    }
  };

  const form = _el('form', 'share-dlg-add');
  let who = null;
  if (people) {
    who = _el('input', 'share-dlg-name');
    who.type = 'text';
    who.maxLength = 120;
    who.placeholder = 'Name or account';
    who.autocomplete = 'off';
    who.setAttribute('aria-label', 'Person to share with');
    form.appendChild(who);
    offerPeople(who);
  }
  const groups = await myGroups();
  let group = null;
  if (groups.length) {
    group = _el('select', 'share-dlg-group');
    group.setAttribute('aria-label', 'Group to share with');
    if (people) group.appendChild(new Option('or a group…', ''));
    for (const g of groups) group.appendChild(new Option(g.name, g.id));
    form.appendChild(group);
  }
  let role = null;
  if (roles.length > 1) {
    role = _el('select', 'share-dlg-role-pick');
    role.setAttribute('aria-label', 'What they may do');
    for (const r of roles) role.appendChild(new Option(roleWords(r), r));
    form.appendChild(role);
  }
  const add = _el('button', 'share-dlg-go', people ? 'Share' : 'Publish');
  add.type = 'submit';
  form.appendChild(add);
  if (!people && !groups.length) {
    dlg.appendChild(_el('p', 'share-dlg-lead', 'You are not in any group yet. Groups are on the Groups page.'));
  } else {
    dlg.appendChild(form);
  }
  dlg.appendChild(problem);

  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    const body = { role: role ? role.value : roles[0] };
    if (group && group.value) body.group = group.value;
    else if (who && who.value.trim()) body.name = who.value.trim();
    else return;
    add.disabled = true;
    try {
      const j = await api.add(body);
      say(null);
      if (who) who.value = '';
      if (group) group.value = people ? '' : group.value;
      draw(j.shares || []);
      onChange?.(j.shares || []);
    } catch (err) { say(err); } finally { add.disabled = false; }
  });

  dlg.addEventListener('close', () => dlg.remove());
  document.body.appendChild(dlg);
  try { dlg.showModal(); } catch (_) { dlg.setAttribute('open', ''); }
  try { draw((await api.list()).shares || []); } catch (err) { say(err); }
  (who || group)?.focus();
  return dlg;
}

export default { openShareDialog, myGroups };
