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

/**
 * Keep `content` as a template. Asks for a name (the document's title, or
 * the template it was opened from), and before replacing one with that name.
 */
export async function saveAsTemplate({ apiBase, ui, content, language, title = '', templateName = '', layout = null }) {
  if (!content || !content.trim()) {
    ui?.showToast?.('Write the template first: this document is empty.');
    return null;
  }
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
 * The template picker: each template with Use, Edit and Delete. Use asks for
 * the template's fields, then hands `onCreate({title, content, language})`
 * the filled document; Edit hands `onEdit({name, content, language})` the
 * template's text to open as a document.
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
    let list;
    try {
      list = (await fetch(`${apiBase}/api/document-templates`, { credentials: 'same-origin' }).then(_json)).templates || [];
    } catch (e) {
      body.innerHTML = `<p class="doc-templates-note">${esc(e.message)}</p>`;
      return;
    }
    if (!list.length) {
      body.innerHTML =
        '<p class="doc-templates-note">No templates yet. Write a document with <code>{{Field}}</code> where each copy needs its own words, ' +
        'then choose <b>Save as template</b> from the editor’s More menu. You can also type <code>/field</code> to insert one.</p>';
      return;
    }
    body.innerHTML = '<ul class="doc-templates-list"></ul>';
    const ul = body.querySelector('ul');
    for (const t of list) {
      const li = document.createElement('li');
      li.className = 'doc-templates-row';
      const asked = t.fields.filter((f) => !f.built_in).length;
      li.innerHTML =
        `<div class="doc-templates-name">${esc(t.name)}</div>` +
        `<div class="doc-templates-meta">${asked ? `${asked} field${asked === 1 ? '' : 's'}` : 'No fields'}` +
        `${t.use_count ? ` · used ${t.use_count} time${t.use_count === 1 ? '' : 's'}` : ''}</div>` +
        '<div class="doc-templates-actions">' +
          '<button type="button" class="doc-templates-btn is-primary" data-act="use">Use</button>' +
          '<button type="button" class="doc-templates-btn" data-act="edit">Edit</button>' +
          '<button type="button" class="doc-templates-btn" data-act="delete">Delete</button>' +
        '</div>';
      li.querySelector('[data-act="use"]').addEventListener('click', () => showFill(t));
      li.querySelector('[data-act="edit"]').addEventListener('click', async () => {
        try {
          const full = await fetch(`${apiBase}/api/document-templates/${encodeURIComponent(t.id)}`, { credentials: 'same-origin' }).then(_json);
          close();
          onEdit?.({ name: full.name, content: full.content, language: full.language, layout: full.layout || null });
        } catch (e) {
          ui?.showError?.(e.message);
        }
      });
      li.querySelector('[data-act="delete"]').addEventListener('click', async () => {
        const ok = await ui.styledConfirm(`Delete the template “${t.name}”? Documents already made from it stay as they are.`, {
          title: 'Delete template', confirmText: 'Delete', danger: true,
        });
        if (!ok) return;
        try {
          await fetch(`${apiBase}/api/document-templates/${encodeURIComponent(t.id)}`, { method: 'DELETE', credentials: 'same-origin' }).then(_json);
          showList();
        } catch (e) {
          ui?.showError?.(e.message);
        }
      });
      ul.appendChild(li);
    }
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

export default { saveAsTemplate, openTemplates, todayText };
