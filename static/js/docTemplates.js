// SPDX-License-Identifier: AGPL-3.0-or-later
// `B2485`. Document templates in the editor: keep the open document as a
// template, and start a new document from one by answering its fields.
// The owner, 2026-12-09: "a user creates an initial template, and then that
// template can be saved and reused in the future infinitely."
//
// The rules for a template's text (what a field is, how one is filled) live
// on the server, in `src/document_templates.py`; this module draws the two
// dialogs and calls `/api/document-templates`. `document.js` hands it the
// editor's text and takes back what to open.
//
// `B2559`. A template reaches more than its owner (the owner, 2026-12-11: "A
// user (or group) should be able to create templates as well for themselves
// or their group, or organization to use as a whole"). The picker groups them
// as the server answers them: my own, shared with me, each group's, and
// everyone's. Who may share, publish, lock, change or withdraw one is the
// server's rule (`src/template_access.py`); the buttons here only offer what
// the caller's role allows, and a refusal is shown in its own words.
//
// `B2560`. A field says what it takes (a date, a number, money, one of a few
// choices, a person, a contact), may be required, and a table row of
// `Items.…` fields is a line item the writer adds rows to. The fill screen
// draws each as its own control and asks the server (`preview`) for the
// totals as they are typed: the sums are worked out in one place, on the
// server (`src/template_fields.py`), never again here.

import { openShareDialog } from './shareDialog.js';
import { findPeople, personLabel } from './peoplePicker.js';

const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

/** The writer's own date, the way their device writes it. */
export function todayText(now = new Date()) {
  try {
    return now.toLocaleDateString(undefined, { year: 'numeric', month: 'long', day: 'numeric' });
  } catch (_) {
    return now.toISOString().slice(0, 10);
  }
}

async function _json(res) {
  const j = await res.json().catch(() => ({}));
  if (!res.ok) {
    const d = j.detail;
    const msg = typeof d === 'string' ? d : (d && d.message) || `The request failed (${res.status}).`;
    const err = new Error(msg);
    err.status = res.status;
    err.detail = d;
    throw err;
  }
  return j;
}

/** The parts of the page a published template can keep as they are. */
export const LOCKABLE = [
  ['header', 'Header'],
  ['footer', 'Footer'],
  ['layout', 'Paper, margins and page numbers'],
];

/** The picker's sections, in order, each `{key, title, items}`; empty ones
 *  are left out. */
export function sectionsOf(list) {
  const mine = [], shared = [], everyone = [];
  const groups = new Map();
  for (const t of list || []) {
    const scope = t.scope || 'personal';
    if (scope === 'everyone') everyone.push(t);
    else if (scope === 'group') {
      const key = t.group || '';
      if (!groups.has(key)) groups.set(key, { key: `group:${key}`, title: t.group_name || 'A group', items: [] });
      groups.get(key).items.push(t);
    } else if (t.role === 'owner') mine.push(t);
    else shared.push(t);
  }
  const out = [];
  if (mine.length) out.push({ key: 'mine', title: 'My templates', items: mine });
  if (shared.length) out.push({ key: 'shared', title: 'Shared with me', items: shared });
  [...groups.values()].sort((a, b) => a.title.localeCompare(b.title)).forEach((g) => out.push(g));
  if (everyone.length) out.push({ key: 'everyone', title: 'Everyone', items: everyone });
  return out;
}

/** The line under a template's name. */
export function metaLine(t) {
  const asked = (t.fields || []).filter((f) => !f.built_in).length;
  const bits = [asked ? `${asked} field${asked === 1 ? '' : 's'}` : 'No fields'];
  if (t.use_count) bits.push(`used ${t.use_count} time${t.use_count === 1 ? '' : 's'}`);
  if ((t.scope || 'personal') !== 'personal') {
    if ((t.version || 1) > 1) bits.push(`version ${t.version}`);
    if (t.published_by) bits.push(`published by ${t.published_by}`);
  } else if (t.shared_by) {
    bits.push(`shared by ${t.shared_by}`);
  }
  const locked = (t.locked || []).map((p) => (LOCKABLE.find(([k]) => k === p) || [p, p])[1].toLowerCase());
  if (locked.length) bits.push(`keeps its ${locked.join(' and ')}`);
  return bits.join(' · ');
}

/** What the caller can do with a template, by the role the server gave. */
export function actionsFor(t, { publishTo = [], everyone = false } = {}) {
  const personal = (t.scope || 'personal') === 'personal';
  const own = t.role === 'owner';
  const edits = own || t.role === 'editor';
  const acts = ['use'];
  if (edits) acts.push('edit');
  if (own && personal) {
    acts.push('share');
    if (publishTo.length || everyone) acts.push('publish');
  }
  if (!own) acts.push('copy');
  if (!personal && edits) acts.push('locks', 'withdraw');
  else if (edits && (t.fields || []).some((f) => f.type === 'seq')) acts.push('numbers');   // `B2560`
  if (own && personal) acts.push('delete');
  return acts;
}

const ACT_WORDS = {
  use: 'Use', edit: 'Edit', share: 'Share', publish: 'Publish…', copy: 'Copy to mine',
  locks: 'Locks and versions', withdraw: 'Withdraw', delete: 'Delete', numbers: 'Numbers given',
};

// ── `B2560`: the fill screen ──

/** What the fill screen asks for: the plain fields, each line item (its
 *  columns and its worked-out cells), the totals and the numbered series. */
export function fillPlan(fields) {
  const plan = { single: [], groups: [], totals: [], series: [] };
  const groups = new Map();
  for (const f of fields || []) {
    if (f.type === 'seq') { plan.series.push(f.series); continue; }
    if (f.rows) {
      if (!groups.has(f.rows)) {
        groups.set(f.rows, { key: f.rows, name: String(f.name).split('.')[0].trim(), columns: [], worked: [] });
      }
      const g = groups.get(f.rows);
      (f.kind === 'computed' ? g.worked : g.columns).push(f);
    } else if (f.kind === 'computed') {
      plan.totals.push(f.name);
    } else if (!f.built_in) {
      plan.single.push(f);
    }
  }
  plan.groups = [...groups.values()];
  return plan;
}

/** A line item's column heading: its name after the dot. */
export function columnName(f) {
  return String(f.name).split('.').slice(1).join('.').trim() || String(f.name);
}

/** A field's label: its name, its currency, and a star when it is required. */
export function labelFor(f, name = f.name) {
  return `${name}${f.type === 'currency' && f.currency ? ` (${f.currency})` : ''}${f.required ? ' *' : ''}`;
}

const LONG = /\b(body|summary|notes?|description|details|paragraph|message|text)\b/i;

/** One field's input, as HTML. A line item's cells are one line each. */
export function controlHtml(f, id, { inRow = false, label = '' } = {}) {
  const req = f.required ? ' required aria-required="true"' : '';
  const named = label ? ` aria-label="${esc(label)}"` : '';
  const cls = `doc-templates-input${inRow ? ' is-cell' : ''}`;
  const ph = esc(f.default || '');
  const data = ` data-field="${esc(f.name)}"`;
  if (f.type === 'date') {
    const iso = /^\d{4}-\d{2}-\d{2}$/.test(f.default || '') ? f.default : '';
    return `<input id="${id}" type="date" class="${cls}" value="${esc(iso)}"${req}${named}${data}>`;
  }
  if (f.type === 'number' || f.type === 'currency') {
    return `<input id="${id}" type="text" inputmode="decimal" class="${cls}" placeholder="${ph}"${req}${named}${data}>`;
  }
  if (f.type === 'choice') {
    const first = f.default ? '' : `<option value="">Choose…</option>`;
    return `<select id="${id}" class="${cls}"${req}${named}${data}>${first}` +
      (f.choices || []).map((c) => `<option${c === f.default ? ' selected' : ''}>${esc(c)}</option>`).join('') + '</select>';
  }
  const kind = f.type === 'person' || f.type === 'contact' ? ` data-pick="${f.type}" autocomplete="off"` : '';
  if (!inRow && f.type === 'text' && LONG.test(f.name)) {
    return `<textarea id="${id}" class="${cls}" rows="3" placeholder="${ph}"${req}${named}${data}></textarea>`;
  }
  return `<input id="${id}" type="text" class="${cls}" placeholder="${ph}"${req}${named}${data}${kind}>`;
}

/** A day as the writer's device writes it, for a date field's ISO day. */
export function dayText(iso) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(iso || '')) return '';
  return todayText(new Date(`${iso}T00:00:00`));
}

/** A contact's parts for the fields named after its field: picking a
 *  client fills `{{Client.address}}`, `{{Client.email}}`, `{{Client.phone}}`. */
export function contactParts(plan, contactName, contact) {
  const out = {};
  const head = String(contactName).trim().toLowerCase();
  const parts = { address: contact?.address || '', email: (contact?.emails || [])[0] || '', phone: (contact?.phones || [])[0] || '' };
  for (const f of plan.single) {
    const [before, ...after] = String(f.name).split('.');
    const part = after.join('.').trim().toLowerCase();
    if (before.trim().toLowerCase() === head && parts[part]) out[f.name] = parts[part];
  }
  return out;
}

/** The totals line under the fields, from the server's preview. */
export function totalsLine(answer, plan) {
  const bits = (plan?.totals || []).map((n) => `${n} ${answer?.computed?.[n] ?? ''}`.trim());
  const numbers = Object.values(answer?.numbers || {}).filter(Boolean);
  const line = bits.join(' · ');
  if (!numbers.length) return line;
  const said = `${numbers.length === 1 ? 'Number' : 'Numbers'} ${numbers.join(', ')} ${numbers.length === 1 ? 'is' : 'are'} given when you create the document.`;
  return line ? `${line}. ${said}` : said;
}


async function _newVersion({ apiBase, ui, template, content, language, layout }) {
  const ok = await ui.styledConfirm(
    `Save this as a new version of “${template.name}”? Everyone who uses it makes their next copies from this version; documents already made stay as they are.`,
    { title: 'New template version', confirmText: 'Save version' },
  );
  if (!ok) return null;
  try {
    const saved = await fetch(`${apiBase}/api/document-templates/${encodeURIComponent(template.id)}`, {
      method: 'PUT',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ content, language: language || 'markdown', layout }),
    }).then(_json);
    ui?.showToast?.(`Saved version ${saved.version} of “${saved.name}”.`);
    return saved;
  } catch (e) {
    ui?.showError?.(e.message || 'Could not save the template.');
    return null;
  }
}

/**
 * Keep `content` as a template. Asks for a name (the document's title, or
 * the template it was opened from), and before replacing one with that name.
 * `template` (`B2559`) is the template the document was opened to edit,
 * `{id, name, own}`: one that isn't the caller's own (a group's or
 * everyone's, which they may change) gets a new version instead.
 */
export async function saveAsTemplate({ apiBase, ui, content, language, title = '', templateName = '', layout = null, template = null }) {
  if (!content || !content.trim()) {
    ui?.showToast?.('Write the template first: this document is empty.');
    return null;
  }
  if (template && template.id && !template.own) {
    return _newVersion({ apiBase, ui, template, content, language, layout });
  }
  templateName = templateName || template?.name || '';
  const name = await ui.styledPrompt(
    'Name the template. Put {{Field}} where each new document needs its own words, like {{Client name}}, or {{Field|default}} for words to use when it is left blank.',
    { title: 'Save as template', defaultValue: templateName || title || '', placeholder: 'Cover letter', confirmText: 'Save template', maxLength: 80 },
  );
  if (!name || !name.trim()) return null;
  const post = (replace) => fetch(`${apiBase}/api/document-templates`, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    // `B2558`: the page setup (header, footer, paper) goes with the words.
    body: JSON.stringify({ name, content, language: language || 'markdown', replace, layout }),
  }).then(_json);
  try {
    let saved;
    try {
      saved = await post(false);
    } catch (e) {
      if (e.status !== 409) throw e;
      const ok = await ui.styledConfirm(`${e.message} Replace it with this document?`, {
        title: 'Replace template', confirmText: 'Replace', cancelText: 'Keep both names',
      });
      if (!ok) return null;
      saved = await post(true);
    }
    const n = saved.fields?.filter((f) => !f.built_in).length || 0;
    ui?.showToast?.(`Saved “${saved.name}” as a template${n ? ` with ${n} field${n === 1 ? '' : 's'}` : ''}.`);
    return saved;
  } catch (e) {
    ui?.showError?.(e.message || 'Could not save the template.');
    return null;
  }
}

/**
 * The template picker: each template with what the caller may do with it.
 * Use asks for the template's fields, then hands `onCreate({title, content,
 * language, layout, template_id, locked})` the filled document; Edit hands
 * `onEdit({id, own, name, content, language, layout})` the template's text to
 * open as a document.
 */
export function openTemplates({ apiBase, ui, onCreate, onEdit, zIndex }) {
  document.getElementById('doc-templates-modal')?.remove();
  const overlay = document.createElement('div');
  overlay.id = 'doc-templates-modal';
  overlay.className = 'modal doc-templates-modal';
  overlay.style.display = 'flex';
  if (zIndex) overlay.style.zIndex = String(zIndex);
  overlay.innerHTML =
    '<div class="modal-content doc-templates-box" role="dialog" aria-modal="true" aria-labelledby="doc-templates-title">' +
      '<div class="modal-header"><h4 id="doc-templates-title">New from template</h4>' +
      '<button type="button" class="doc-templates-close" aria-label="Close">×</button></div>' +
      '<div class="modal-body doc-templates-body"><p class="doc-templates-note">Loading…</p></div>' +
    '</div>';
  document.body.appendChild(overlay);
  const body = overlay.querySelector('.doc-templates-body');
  const title = overlay.querySelector('#doc-templates-title');
  const close = () => { overlay.remove(); document.removeEventListener('keydown', onKey, true); };
  const onKey = (e) => { if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); } };
  document.addEventListener('keydown', onKey, true);
  overlay.addEventListener('mousedown', (e) => { if (e.target === overlay) close(); });
  overlay.querySelector('.doc-templates-close').addEventListener('click', close);

  const showList = async () => {
    title.textContent = 'New from template';
    body.innerHTML = '<p class="doc-templates-note">Loading…</p>';
    let answer;
    try {
      answer = await fetch(`${apiBase}/api/document-templates`, { credentials: 'same-origin' }).then(_json);
    } catch (e) {
      body.innerHTML = `<p class="doc-templates-note">${esc(e.message)}</p>`;
      return;
    }
    const list = answer.templates || [];
    const ctx = { publishTo: answer.publish_to || [], everyone: !!answer.everyone };
    if (!list.length) {
      body.innerHTML =
        '<p class="doc-templates-note">No templates yet. Write a document with <code>{{Field}}</code> where each copy needs its own words, ' +
        'then choose <b>Save as template</b> from the editor’s More menu. You can also type <code>/field</code> to insert one.</p>';
      return;
    }
    body.replaceChildren();
    for (const section of sectionsOf(list)) {
      const h = document.createElement('h5');
      h.className = 'doc-templates-section';
      h.textContent = section.title;
      body.appendChild(h);
      const ul = document.createElement('ul');
      ul.className = 'doc-templates-list';
      for (const t of section.items) ul.appendChild(row(t, ctx));
      body.appendChild(ul);
    }
  };

  const call = (url, opts = {}) => fetch(url, {
    credentials: 'same-origin',
    ...opts,
    headers: opts.body ? { 'Content-Type': 'application/json' } : undefined,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  }).then(_json);
  const one = (t) => `${apiBase}/api/document-templates/${encodeURIComponent(t.id)}`;

  const row = (t, ctx) => {
    const li = document.createElement('li');
    li.className = 'doc-templates-row';
    const acts = actionsFor(t, ctx);
    li.innerHTML =
      `<div class="doc-templates-name">${esc(t.name)}</div>` +
      `<div class="doc-templates-meta">${esc(metaLine(t))}</div>` +
      '<div class="doc-templates-actions">' +
        acts.map((a) => `<button type="button" class="doc-templates-btn${a === 'use' ? ' is-primary' : ''}${a === 'delete' || a === 'withdraw' ? ' is-danger' : ''}" data-act="${a}">${ACT_WORDS[a]}</button>`).join('') +
      '</div>';
    const on = (act, fn) => li.querySelector(`[data-act="${act}"]`)?.addEventListener('click', async () => {
      try { await fn(); } catch (e) { ui?.showError?.(e.message); }
    });
    on('use', () => showFill(t));
    on('edit', async () => {
      const full = await call(one(t));
      close();
      onEdit?.({ id: t.id, own: t.role === 'owner' && (t.scope || 'personal') === 'personal',
        name: full.name, content: full.content, language: full.language, layout: full.layout || null });
    });
    on('share', () => openShareDialog({
      url: `${apiBase}/api/document-templates/${encodeURIComponent(t.id)}/shares`,
      oneUrl: (id) => `${apiBase}/api/document-templates/${encodeURIComponent(t.id)}/shares/${encodeURIComponent(id)}`,
      title: `Share “${t.name}”`,
      lead: 'People and groups you share it with can make documents from it. Editors can also change it.',
      roles: ['viewer', 'editor'],
    }));
    on('publish', () => showPublish(t, ctx));
    on('locks', () => showLocks(t));
    on('numbers', () => showNumbers(t));
    on('copy', async () => {
      const made = await call(`${apiBase}/api/document-templates/${encodeURIComponent(t.id)}/copy`, { method: 'POST' });
      ui?.showToast?.(`“${made.name}” is now in your templates.`);
      showList();
    });
    on('withdraw', async () => {
      const where = t.scope === 'everyone' ? 'everyone' : (t.group_name || 'its group');
      const ok = await ui.styledConfirm(`Withdraw “${t.name}” from ${where}? No one can make new documents from it; documents already made stay as they are.`, {
        title: 'Withdraw template', confirmText: 'Withdraw', danger: true,
      });
      if (!ok) return;
      await call(one(t), { method: 'DELETE' });
      showList();
    });
    on('delete', async () => {
      const ok = await ui.styledConfirm(`Delete the template “${t.name}”? Documents already made from it stay as they are.`, {
        title: 'Delete template', confirmText: 'Delete', danger: true,
      });
      if (!ok) return;
      await call(one(t), { method: 'DELETE' });
      showList();
    });
    return li;
  };

  const lockBoxes = (checked) => LOCKABLE.map(([key, words]) =>
    `<label class="doc-templates-check"><input type="checkbox" name="lock" value="${key}"${checked.includes(key) ? ' checked' : ''}> ${esc(words)}</label>`).join('');
  const lockedOf = (form) => [...form.querySelectorAll('input[name="lock"]:checked')].map((b) => b.value);
  const footer = (submit) =>
    '<div class="doc-templates-actions doc-templates-footer">' +
      '<button type="button" class="doc-templates-btn" data-act="back">Back</button>' +
      `<button type="submit" class="doc-templates-btn is-primary">${esc(submit)}</button>` +
    '</div>';

  const showPublish = (t, ctx) => {
    title.textContent = `Publish “${t.name}”`;
    const options = ctx.publishTo.map((g) => `<option value="group:${esc(g.id)}">${esc(g.name)}</option>`).join('') +
      (ctx.everyone ? '<option value="everyone">Everyone here</option>' : '');
    body.innerHTML =
      '<form class="doc-templates-form">' +
        '<p class="doc-templates-note">Publishing makes a copy for the group or for everyone. You keep your own; changes to the copy are new versions anyone who runs it can save.</p>' +
        '<label class="doc-templates-label" for="doc-tpl-publish-to">Publish to</label>' +
        `<select id="doc-tpl-publish-to" class="doc-templates-input">${options}</select>` +
        '<fieldset class="doc-templates-locks"><legend class="doc-templates-label">Documents made from it keep</legend>' +
          lockBoxes([]) + '</fieldset>' +
        footer('Publish') +
      '</form>';
    const form = body.querySelector('form');
    form.querySelector('[data-act="back"]').addEventListener('click', showList);
    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const to = form.querySelector('select').value;
      const btn = form.querySelector('[type="submit"]');
      btn.disabled = true;
      try {
        const made = await call(`${apiBase}/api/document-templates/${encodeURIComponent(t.id)}/publish`, { method: 'POST', body: {
          scope: to === 'everyone' ? 'everyone' : 'group',
          group: to.startsWith('group:') ? to.slice(6) : null,
          locked: lockedOf(form),
        } });
        ui?.showToast?.(`Published “${made.name}” to ${made.scope === 'everyone' ? 'everyone' : made.group_name || 'the group'}.`);
        showList();
      } catch (e) {
        btn.disabled = false;
        ui?.showError?.(e.message);
      }
    });
  };

  const showLocks = async (t) => {
    title.textContent = t.name;
    body.innerHTML = '<p class="doc-templates-note">Loading…</p>';
    let full;
    try { full = await call(one(t)); } catch (e) { body.innerHTML = `<p class="doc-templates-note">${esc(e.message)}</p>`; return; }
    const history = (full.versions || []).map((v) =>
      `<li>Version ${v.version}${v.saved_by ? ` by ${esc(v.saved_by)}` : ''}${v.saved_at ? `, ${esc(new Date(v.saved_at).toLocaleString())}` : ''}</li>`).join('');
    body.innerHTML =
      '<form class="doc-templates-form">' +
        '<fieldset class="doc-templates-locks"><legend class="doc-templates-label">Documents made from it keep</legend>' +
          lockBoxes(full.locked || []) + '</fieldset>' +
        (history ? `<h5 class="doc-templates-section">Versions</h5><ul class="doc-templates-versions">${history}</ul>` : '') +
        numbersHtml(full.numbers) +
        footer('Save locks') +
      '</form>';
    const form = body.querySelector('form');
    form.querySelector('[data-act="back"]').addEventListener('click', showList);
    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      try {
        await call(one(t), { method: 'PUT', body: { locked: lockedOf(form) } });
        showList();
      } catch (e) {
        ui?.showError?.(e.message);
      }
    });
  };

  const showFill = (t) => {
    const plan = fillPlan(t.fields);
    title.textContent = t.name;
    body.innerHTML = '<form class="doc-templates-form"></form>';
    const form = body.querySelector('form');
    if (!plan.single.length && !plan.groups.length) {
      form.insertAdjacentHTML('beforeend', '<p class="doc-templates-note">This template has no fields to fill.</p>');
    }
    plan.single.forEach((f, i) => {
      const id = `doc-tpl-field-${i}`;
      form.insertAdjacentHTML('beforeend',
        `<label class="doc-templates-label" for="${id}">${esc(labelFor(f))}</label>` + controlHtml(f, id));
    });
    // Line items: a table the writer adds rows to.
    plan.groups.forEach((g, gi) => {
      form.insertAdjacentHTML('beforeend',
        `<div class="doc-templates-label">${esc(g.name)}</div>` +
        `<div class="doc-templates-items-wrap"><table class="doc-templates-items" data-group="${esc(g.key)}"><thead><tr>` +
          g.columns.map((f) => `<th scope="col">${esc(labelFor(f, columnName(f)))}</th>`).join('') +
          g.worked.map((f) => `<th scope="col">${esc(columnName(f))}</th>`).join('') +
          '<th scope="col"><span class="a11y-visually-hidden">Remove</span></th></tr></thead><tbody></tbody></table></div>' +
        `<button type="button" class="doc-templates-btn doc-templates-add" data-add="${gi}">Add a row</button>`);
    });
    const addRow = (gi) => {
      const g = plan.groups[gi];
      const tbody = form.querySelectorAll('.doc-templates-items tbody')[gi];
      const n = tbody.children.length + 1;
      const tr = document.createElement('tr');
      tr.innerHTML =
        g.columns.map((f, ci) => `<td>${controlHtml(f, `doc-tpl-row-${gi}-${n}-${ci}`, { inRow: true, label: `${columnName(f)}, row ${n}` })}</td>`).join('') +
        g.worked.map((f) => `<td><output class="doc-templates-worked" data-worked="${esc(f.name)}"></output></td>`).join('') +
        `<td><button type="button" class="doc-templates-btn doc-templates-remove" aria-label="Remove row ${n}">×</button></td>`;
      tr.querySelector('.doc-templates-remove').addEventListener('click', () => { tr.remove(); later(); });
      tbody.appendChild(tr);
      wirePicks(tr);
    };
    form.insertAdjacentHTML('beforeend', '<p class="doc-templates-totals" aria-live="polite"></p>');
    form.insertAdjacentHTML('beforeend',
      '<div class="doc-templates-actions doc-templates-footer">' +
        '<button type="button" class="doc-templates-btn" data-act="back">Back</button>' +
        '<button type="submit" class="doc-templates-btn is-primary">Create document</button>' +
      '</div>');

    const answers = () => {
      const values = {}, shown = {}, rows = {};
      form.querySelectorAll(':scope > [data-field]').forEach((el) => {
        const f = plan.single.find((x) => x.name === el.dataset.field);
        values[el.dataset.field] = el.value;
        if (f?.type === 'date' && el.value) shown[el.dataset.field] = dayText(el.value);
      });
      plan.groups.forEach((g, gi) => {
        rows[g.name] = [...form.querySelectorAll('.doc-templates-items tbody')[gi].children].map((tr) => {
          const row = {};
          tr.querySelectorAll('[data-field]').forEach((el) => { row[el.dataset.field] = el.value; });
          return row;
        });
      });
      return { values, shown, rows };
    };
    const post = (extra) => fetch(`${apiBase}/api/document-templates/${encodeURIComponent(t.id)}/fill`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...answers(), today: todayText(), ...extra }),
    }).then(_json);

    // The totals, worked out by the server as the writer types.
    const totals = form.querySelector('.doc-templates-totals');
    let timer = null, asked = 0;
    const preview = async () => {
      if (!plan.totals.length && !plan.series.length && !plan.groups.some((g) => g.worked.length)) return;
      const mine = ++asked;
      try {
        const got = await post({ preview: true });
        if (mine !== asked) return;
        totals.textContent = totalsLine(got, plan);
        plan.groups.forEach((g, gi) => {
          const worked = got.row_computed?.[g.key] || [];
          [...form.querySelectorAll('.doc-templates-items tbody')[gi].children].forEach((tr, ri) => {
            tr.querySelectorAll('[data-worked]').forEach((out) => { out.textContent = worked[ri]?.[out.dataset.worked] ?? ''; });
          });
        });
      } catch (e) {
        if (mine === asked) totals.textContent = e.message;
      }
    };
    const later = () => { clearTimeout(timer); timer = setTimeout(preview, 300); };
    form.addEventListener('input', later);
    form.addEventListener('change', later);

    // A person from the directory, a client from Contacts.
    const wirePicks = (root) => {
      root.querySelectorAll('[data-pick]').forEach((input) => {
        const list = document.createElement('datalist');
        list.id = `${input.id}-list`;
        input.after(list);
        input.setAttribute('list', list.id);
        let found = [], off = false;
        const look = async () => {
          const q = input.value.trim();
          if (input.dataset.pick === 'person') {
            found = (await findPeople(q)).map((p) => ({ name: personLabel(p).split(' · ')[0] || p.username }));
          } else if (!off && q) {
            const res = await fetch(`${apiBase}/api/contacts/search?q=${encodeURIComponent(q)}`, { credentials: 'same-origin' }).catch(() => null);
            if (res && (res.status === 401 || res.status === 403)) off = true;   // Contacts are an admin's
            found = res?.ok ? ((await res.json().catch(() => ({}))).results || []) : [];
          }
          list.replaceChildren(...found.map((c) => Object.assign(document.createElement('option'), { value: c.name })));
        };
        input.addEventListener('focus', look);
        input.addEventListener('input', () => { clearTimeout(input._look); input._look = setTimeout(look, 200); });
        input.addEventListener('change', () => {
          if (input.dataset.pick !== 'contact') return;
          const contact = found.find((c) => c.name === input.value);
          if (!contact) return;
          for (const [name, value] of Object.entries(contactParts(plan, input.dataset.field, contact))) {
            const el = [...form.querySelectorAll(':scope > [data-field]')].find((x) => x.dataset.field === name);
            if (el && !el.value) el.value = value;
          }
        });
      });
    };
    wirePicks(form);
    plan.groups.forEach((_, gi) => addRow(gi));
    form.querySelectorAll('[data-add]').forEach((btn) => btn.addEventListener('click', () => { addRow(Number(btn.dataset.add)); later(); }));
    form.querySelector('[data-act="back"]').addEventListener('click', showList);
    form.querySelector('.doc-templates-input')?.focus();
    preview();
    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const btn = form.querySelector('[type="submit"]');
      btn.disabled = true;
      try {
        const made = await post({});
        close();
        onCreate?.(made);
      } catch (e) {
        btn.disabled = false;
        ui?.showError?.(e.message);
      }
    });
  };

  // `B2560`. The numbers a template's series gave, and the next.
  const numbersHtml = (numbers) => (numbers || []).map((n) =>
    `<h5 class="doc-templates-section">Numbers given: ${esc(n.series)} (next ${n.next})</h5>` +
    (n.recent.length
      ? `<ul class="doc-templates-versions">${n.recent.map((r) => `<li>${esc(r.text || r.number)}${r.by ? ` by ${esc(r.by)}` : ''}${r.at ? `, ${esc(new Date(r.at).toLocaleString())}` : ''}</li>`).join('')}</ul>`
      : '<p class="doc-templates-note">None yet.</p>')).join('');

  const showNumbers = async (t) => {
    title.textContent = t.name;
    body.innerHTML = '<p class="doc-templates-note">Loading…</p>';
    let full;
    try { full = await call(one(t)); } catch (e) { body.innerHTML = `<p class="doc-templates-note">${esc(e.message)}</p>`; return; }
    body.innerHTML = numbersHtml(full.numbers) +
      '<div class="doc-templates-actions doc-templates-footer"><button type="button" class="doc-templates-btn" data-act="back">Back</button></div>';
    body.querySelector('[data-act="back"]').addEventListener('click', showList);
  };

  showList();
  return close;
}

export default { saveAsTemplate, openTemplates, todayText, sectionsOf, metaLine, actionsFor, fillPlan, controlHtml, totalsLine };
