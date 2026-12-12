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

import { openShareDialog } from './shareDialog.js';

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
  if (own && personal) acts.push('delete');
  return acts;
}

const ACT_WORDS = {
  use: 'Use', edit: 'Edit', share: 'Share', publish: 'Publish…', copy: 'Copy to mine',
  locks: 'Locks and versions', withdraw: 'Withdraw', delete: 'Delete',
};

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
    const asked = t.fields.filter((f) => !f.built_in);
    title.textContent = t.name;
    body.innerHTML = '<form class="doc-templates-form"></form>';
    const form = body.querySelector('form');
    if (!asked.length) {
      form.insertAdjacentHTML('beforeend', '<p class="doc-templates-note">This template has no fields to fill.</p>');
    }
    asked.forEach((f, i) => {
      const id = `doc-tpl-field-${i}`;
      const long = /\b(body|summary|notes?|description|details|paragraph|message|text)\b/i.test(f.name);
      form.insertAdjacentHTML('beforeend',
        `<label class="doc-templates-label" for="${id}">${esc(f.name)}</label>` +
        (long
          ? `<textarea id="${id}" class="doc-templates-input" rows="3" placeholder="${esc(f.default)}"></textarea>`
          : `<input id="${id}" type="text" class="doc-templates-input" placeholder="${esc(f.default)}">`));
    });
    form.insertAdjacentHTML('beforeend',
      '<div class="doc-templates-actions doc-templates-footer">' +
        '<button type="button" class="doc-templates-btn" data-act="back">Back</button>' +
        '<button type="submit" class="doc-templates-btn is-primary">Create document</button>' +
      '</div>');
    form.querySelector('[data-act="back"]').addEventListener('click', showList);
    form.querySelector('.doc-templates-input')?.focus();
    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const values = {};
      asked.forEach((f, i) => { values[f.name] = form.querySelector(`#doc-tpl-field-${i}`).value; });
      const btn = form.querySelector('[type="submit"]');
      btn.disabled = true;
      try {
        const made = await fetch(`${apiBase}/api/document-templates/${encodeURIComponent(t.id)}/fill`, {
          method: 'POST',
          credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ values, today: todayText() }),
        }).then(_json);
        close();
        onCreate?.(made);
      } catch (e) {
        btn.disabled = false;
        ui?.showError?.(e.message);
      }
    });
  };

  showList();
  return close;
}

export default { saveAsTemplate, openTemplates, todayText, sectionsOf, metaLine, actionsFor };
