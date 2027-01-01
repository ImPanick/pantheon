// SPDX-License-Identifier: AGPL-3.0-or-later
// `B2415`. Sensitivity labels on a person's chats, in the page.
//
// A chat's labels arrive with it on `/api/sessions` (`labels: {label_set,
// labels: [{key, name, color_token, level}], summary, color_token, ...}`), and
// with a new chat's answer from `POST /api/session`. This module is what the
// page shows of them: the names beside a title wherever a title appears
// (sidebar rows, the chat's header, search results, the browser tab), the
// banner stuck to the top of a labeled chat, the label menu it opens, the
// "New labeled chat" picker, and notifications that name the label and carry
// no message text. Every rule (which labels exist, what a set allows, who may
// open a chat) is the server's: `src/label_policy.py`, `src/chat_labels.py`.
//
// Text only: label names are an admin's words, so nothing here is innerHTML.
//
// Reached bare, like `sessions.js` (`B780`).

import { topPortalZ } from './toolWindowZOrder.js';

const API_BASE = window.location.origin;

/** A chat's label description, or null for an unlabeled chat. */
export function labelInfo(session) {
  const info = session && session.labels;
  return info && Array.isArray(info.labels) && info.labels.length ? info : null;
}

/** The labels on a chat, strongest first, always an array. */
export function labelsOf(session) {
  const info = labelInfo(session);
  return info ? info.labels : [];
}

/** "Health · Financial", or "" for none. */
export function labelNames(info) {
  if (!info || !Array.isArray(info.labels)) return '';
  return info.labels.map((l) => String(l.name || l.key || '')).filter(Boolean).join(' · ');
}

/** "[Health · Financial] ", or "" for none: what goes before a title. */
export function labelPrefix(info) {
  const names = labelNames(info);
  return names ? `[${names}] ` : '';
}

/** A title with its labels in front, as the browser tab and search show it. */
export function titleWithLabels(title, info) {
  return labelPrefix(info) + String(title || '');
}

/** The tab's title for a chat: `[Health] Title`, or the app's own name. */
export function browserTitle(title, info, fallback = 'Pantheon Chat') {
  if (!info) return fallback;
  return titleWithLabels(title || 'New chat', info);
}

/** Set the browser tab for the chat on screen. */
export function paintBrowserTitle(title, info) {
  try { document.title = browserTitle(title, info); } catch (_) { /* no document */ }
}

/** The CSS colour for a label token, with the accent as its fallback. */
export function labelColor(token) {
  const t = String(token || '');
  return /^--label-[a-z0-9_-]+$/.test(t) ? `var(${t}, var(--accent, var(--red)))` : 'var(--accent, var(--red))';
}

function _lock(size = 11) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('width', String(size));
  svg.setAttribute('height', String(size));
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '2.4');
  svg.setAttribute('stroke-linecap', 'round');
  svg.setAttribute('stroke-linejoin', 'round');
  svg.setAttribute('aria-hidden', 'true');
  svg.classList.add('chat-label-lock');
  const rect = document.createElementNS(ns, 'rect');
  rect.setAttribute('x', '4'); rect.setAttribute('y', '11');
  rect.setAttribute('width', '16'); rect.setAttribute('height', '10'); rect.setAttribute('rx', '2');
  const path = document.createElementNS(ns, 'path');
  path.setAttribute('d', 'M8 11V7a4 4 0 0 1 8 0v4');
  svg.append(rect, path);
  return svg;
}

/**
 * The names on a sidebar row: a lock, then each label in its own colour.
 * `null` for an unlabeled chat. Goes before the row's title, so the label is
 * read first.
 */
export function labelBadges(session) {
  const info = labelInfo(session);
  if (!info) return null;
  const wrap = document.createElement('span');
  wrap.className = 'chat-label-badges';
  wrap.style.setProperty('--chat-label-color', labelColor(info.color_token));
  wrap.title = `${labelNames(info)}: ${info.summary || ''}`.trim();
  wrap.setAttribute('aria-label', `Labeled ${labelNames(info)}.`);
  wrap.appendChild(_lock());
  for (const l of info.labels) {
    const chip = document.createElement('span');
    chip.className = 'chat-label-name';
    chip.dataset.label = l.key || '';
    chip.style.setProperty('--chat-label-color', labelColor(l.color_token));
    chip.textContent = String(l.name || l.key || '');
    wrap.appendChild(chip);
  }
  return wrap;
}

/** The banner's one line: "Health · Financial: local models only, no export". */
export function bannerText(info) {
  if (!info) return '';
  const names = labelNames(info);
  return info.summary ? `${names}: ${info.summary}` : names;
}

/**
 * Draw (or clear) the banner stuck to the top of the chat page. It is a note,
 * never dismissable, names every label and the combined policy, takes the
 * strongest label's colour, and opens the label menu when pressed.
 * `onOpen` is called with `info`.
 */
export function renderLabelBanner(el, info, { onOpen, raisedByModel = [], onUndo } = {}) {
  if (!el) return;
  el.textContent = '';
  if (!info) {
    el.hidden = true;
    el.classList.remove('is-labeled');
    return;
  }
  el.hidden = false;
  el.classList.add('is-labeled');
  el.setAttribute('role', 'note');
  el.setAttribute('aria-label', `This chat is labeled ${labelNames(info)}.`);
  el.style.setProperty('--chat-label-color', labelColor(info.color_token));
  const btn = document.createElement('button');
  btn.type = 'button';
  btn.className = 'chat-label-banner-btn';
  btn.title = 'What these labels do';
  btn.appendChild(_lock(13));
  const text = document.createElement('span');
  text.className = 'chat-label-banner-text';
  text.textContent = bannerText(info);
  btn.appendChild(text);
  btn.addEventListener('click', () => {
    if (typeof onOpen === 'function') onOpen(info);
    else openLabelMenu(info);
  });
  el.appendChild(btn);
  // `B2422`. A label the model put on says so, with an undo that goes
  // through the same confirmed removal as any other.
  const byModel = (info.labels || []).filter((l) => (raisedByModel || []).includes(l.key));
  if (byModel.length) {
    const note = document.createElement('span');
    note.className = 'chat-label-banner-raised';
    const names = byModel.map((l) => l.name).join(' and ');
    note.textContent = `The model added ${names}.`;
    el.appendChild(note);
    if (typeof onUndo === 'function') {
      const undo = document.createElement('button');
      undo.type = 'button';
      undo.className = 'chat-label-banner-undo';
      undo.textContent = 'Undo';
      undo.title = `Take ${names} off this chat`;
      undo.addEventListener('click', () => onUndo(byModel));
      el.appendChild(undo);
    }
  }
  if (info.locked) {
    const lock = document.createElement('span');
    lock.className = 'chat-label-banner-locked';
    lock.textContent = info.locked;
    el.appendChild(lock);
  }
}

/**
 * What a browser notification about a labeled chat may say: the label, never
 * a word of the chat. `kind` is "reply" or "research". Null for an unlabeled
 * chat, which keeps its own wording.
 */
export function notificationFor(info, kind = 'reply') {
  if (!info) return null;
  const names = labelNames(info);
  return {
    title: kind === 'research' ? 'Research Complete' : 'Response Complete',
    body: `A reply is ready in a chat labeled ${names}.`,
  };
}

/** The in-chat toast's words for a labeled chat: the label, no title or text. */
export function toastFor(info) {
  if (!info) return null;
  return `Response ready in a chat labeled ${labelNames(info)}`;
}

// ── Server calls ────────────────────────────────────────────────────────────

/** The labels a person can put on a new chat: `[{key, name, level, color_token, summary}]`. */
export async function fetchLabels() {
  const res = await fetch(`${API_BASE}/api/labels`, { credentials: 'same-origin' });
  if (!res.ok) throw new Error(`labels ${res.status}`);
  const data = await res.json();
  return Array.isArray(data.labels) ? data.labels : [];
}

/** What a set of labels allows together, as `effective_policy` says it. */
export async function fetchLabelPolicy(keys) {
  const qs = new URLSearchParams({ labels: (keys || []).join(',') });
  const res = await fetch(`${API_BASE}/api/labels/policy?${qs}`, { credentials: 'same-origin' });
  if (!res.ok) throw new Error(`label policy ${res.status}`);
  return res.json();
}

/** The combined policy in a few words, from `fetchLabelPolicy`'s answer. */
export function policySentence(pol) {
  if (!pol || !Array.isArray(pol.labels) || !pol.labels.length) return 'No labels: an ordinary chat.';
  return pol.summary || '';
}

// ── Sheets ──────────────────────────────────────────────────────────────────

function _sheet(titleText) {
  const back = document.createElement('div');
  back.className = 'chat-label-sheet-backdrop';
  // Above every open tool window, as the other portaled sheets are.
  try { back.style.zIndex = String(topPortalZ()); } catch (_) { /* no window stack */ }
  const sheet = document.createElement('div');
  sheet.className = 'chat-label-sheet';
  sheet.setAttribute('role', 'dialog');
  sheet.setAttribute('aria-modal', 'true');
  const h = document.createElement('h3');
  h.className = 'chat-label-sheet-title';
  h.id = `chat-label-sheet-${Date.now()}`;
  h.textContent = titleText;
  sheet.setAttribute('aria-labelledby', h.id);
  sheet.appendChild(h);
  back.appendChild(sheet);
  const close = () => {
    back.remove();
    document.removeEventListener('keydown', onKey, true);
  };
  const onKey = (e) => { if (e.key === 'Escape') { e.stopPropagation(); close(); } };
  back.addEventListener('click', (e) => { if (e.target === back) close(); });
  document.addEventListener('keydown', onKey, true);
  document.body.appendChild(back);
  return { sheet, close };
}

function _button(text, cls = '') {
  const b = document.createElement('button');
  b.type = 'button';
  b.className = `chat-label-action ${cls}`.trim();
  b.textContent = text;
  return b;
}

/** `B2421`. A chat's labels as the server keeps them: who put each on. */
export async function fetchChatLabels(sessionId, signal) {
  const res = await fetch(`${API_BASE}/api/session/${encodeURIComponent(sessionId)}/labels`,
    { credentials: 'same-origin', cache: 'no-store', signal });
  if (!res.ok) throw new Error(`chat labels ${res.status}`);
  return res.json();
}

export function notifyChatRestriction(sessionId) {
  window.dispatchEvent(new CustomEvent('pantheon:queue-restricted', { detail: { sessionId } }));
}

/**
 * `B2421`. Add labels to a chat, or take them off with their names typed as
 * `confirm`. Resolves to the server's answer (`info` is the chat's new label
 * description); rejects with the sentence the server gave.
 */
export async function editChatLabels(sessionId, { add = [], remove = [], confirm = '' } = {}) {
  const res = await fetch(`${API_BASE}/api/session/${encodeURIComponent(sessionId)}/labels`, {
    method: 'PATCH',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ add, remove, confirm }),
  });
  if (res.ok && add.length) notifyChatRestriction(sessionId);
  let data = null;
  try { data = await res.json(); } catch (_) { data = null; }
  if (!res.ok) {
    const why = data && (typeof data.detail === 'string' ? data.detail : data.detail && data.detail.sentence);
    throw new Error(why || `labels ${res.status}`);
  }
  return data;
}

/**
 * `B2421`. The memories a chat's raise set aside (its quarantine), opened for
 * its owner, and their deletion. Nothing puts them back into shared memory.
 */
export async function fetchQuarantine(sessionId) {
  const res = await fetch(`${API_BASE}/api/session/${encodeURIComponent(sessionId)}/labels/quarantine`,
    { credentials: 'same-origin' });
  if (!res.ok) throw new Error(`set-aside memories ${res.status}`);
  return (await res.json()).memories || [];
}

export async function clearQuarantine(sessionId) {
  const res = await fetch(`${API_BASE}/api/session/${encodeURIComponent(sessionId)}/labels/quarantine`,
    { method: 'DELETE', credentials: 'same-origin' });
  if (!res.ok) throw new Error(`set-aside memories ${res.status}`);
  return res.json();
}

/** The set-aside memories under the label menu: read them, or delete them
 *  with a second press. */
function _quarantinePanel(sessionId, count, { fetchHeld = fetchQuarantine, clearHeld = clearQuarantine } = {}) {
  const box = document.createElement('div');
  box.className = 'chat-label-held';
  const row = document.createElement('div');
  row.className = 'chat-label-actions';
  const show = _button('Show them', 'is-quiet');
  const del = _button('Delete them', 'is-quiet');
  const list = document.createElement('ul');
  list.className = 'chat-label-held-list';
  list.hidden = true;
  const msg = document.createElement('span');
  msg.className = 'chat-label-status';
  msg.setAttribute('role', 'status');
  show.addEventListener('click', async () => {
    if (!list.hidden) { list.hidden = true; show.textContent = 'Show them'; return; }
    show.disabled = true;
    try {
      const held = await fetchHeld(sessionId);
      list.textContent = '';
      for (const m of held) {
        const li = document.createElement('li');
        li.textContent = m.text == null ? '(sealed: its key is not available here)' : String(m.text);
        list.appendChild(li);
      }
      list.hidden = false;
      show.textContent = 'Hide them';
    } catch (e) {
      msg.textContent = e.message;
    } finally {
      show.disabled = false;
    }
  });
  let armed = false;
  del.addEventListener('click', async () => {
    if (!armed) {
      armed = true;
      del.textContent = `Delete ${count} for good`;
      del.classList.remove('is-quiet');
      del.classList.add('is-danger');
      return;
    }
    del.disabled = true;
    try {
      const done = await clearHeld(sessionId);
      msg.textContent = `Deleted ${done.deleted}.`;
      list.hidden = true;
      show.hidden = true;
      del.hidden = true;
    } catch (e) {
      msg.textContent = e.message;
      del.disabled = false;
    }
  });
  row.append(show, del, msg);
  box.append(row, list);
  return box;
}

/** The labels a model added, from a chat's `set_by` list. */
export function modelRaised(labels) {
  return (labels || []).filter((l) => String(l.set_by || '').startsWith('model')).map((l) => l.key);
}

/**
 * The confirmation for taking labels off: what it does, and a box where the
 * person types the labels' names. Resolves to the typed text, or null.
 */
export function confirmLowering(names) {
  return new Promise((resolve) => {
    const list = names.join(' and ');
    const { sheet, close } = _sheet(`Take ${list} off this chat?`);
    let settled = false;
    const finish = (v) => { if (settled) return; settled = true; close(); resolve(v); };
    const what = document.createElement('p');
    what.className = 'chat-label-note';
    what.textContent = names.length > 1
      ? 'These labels’ protection ends for this chat: its messages are sealed again under the labels left, or stored as an ordinary chat if none are. Nothing that was kept apart goes back into shared memory.'
      : 'This label’s protection ends for this chat: its messages are sealed again under the labels left, or stored as an ordinary chat if none are. Nothing that was kept apart goes back into shared memory.';
    sheet.appendChild(what);
    const lab = document.createElement('label');
    lab.className = 'chat-label-confirm';
    lab.textContent = `Type ${list} to confirm`;
    const box = document.createElement('input');
    box.type = 'text';
    box.className = 'chat-label-confirm-input';
    box.autocomplete = 'off';
    box.spellcheck = false;
    lab.appendChild(box);
    sheet.appendChild(lab);
    const row = document.createElement('div');
    row.className = 'chat-label-actions';
    const cancel = _button('Keep the labels');
    const go = _button('Take off', 'is-danger');
    go.disabled = true;
    const want = names.map((n) => n.toLowerCase()).sort().join('|');
    box.addEventListener('input', () => {
      const typed = box.value.toLowerCase().split(/\s*(?:,|\band\b|\+)\s*/).map((t) => t.trim()).filter(Boolean).sort().join('|');
      go.disabled = typed !== want;
    });
    cancel.addEventListener('click', () => finish(null));
    go.addEventListener('click', () => { if (!go.disabled) finish(box.value); });
    row.append(cancel, go);
    sheet.appendChild(row);
    const watch = new MutationObserver(() => {
      if (!sheet.isConnected) { watch.disconnect(); if (!settled) { settled = true; resolve(null); } }
    });
    watch.observe(document.body, { childList: true });
    box.focus();
  });
}

/**
 * The label menu the banner and a chat's row open: each label on the chat,
 * who put it on, what the set does together; with a chat id, labels to add
 * and a way to take one off (confirmed by typing its name). `onChanged` gets
 * the chat's new label description (null once the last label is off).
 */
export function openLabelMenu(info, { sessionId = null, onChanged = null,
  fetchList = fetchLabels, fetchMine = fetchChatLabels, edit = editChatLabels,
  fetchHeld = fetchQuarantine, clearHeld = clearQuarantine } = {}) {
  const opts = { fetchHeld, clearHeld };
  if (!info && !sessionId) return null;
  const { sheet, close } = _sheet(info ? 'Labels on this chat' : 'Label this chat');
  if (info) sheet.style.setProperty('--chat-label-color', labelColor(info.color_token));
  const status = document.createElement('p');
  status.className = 'chat-label-status';
  status.setAttribute('role', 'status');
  status.setAttribute('aria-live', 'polite');
  const changed = async (data) => {
    close();
    if (typeof onChanged === 'function') onChanged(data ? data.info || null : null, data);
  };
  if (info) {
    const list = document.createElement('ul');
    list.className = 'chat-label-list';
    for (const l of info.labels) {
      const li = document.createElement('li');
      li.className = 'chat-label-item';
      li.dataset.labelKey = l.key;
      li.style.setProperty('--chat-label-color', labelColor(l.color_token));
      li.appendChild(_lock());
      const name = document.createElement('span');
      name.className = 'chat-label-name';
      name.textContent = String(l.name || l.key || '');
      li.appendChild(name);
      if (sessionId) {
        const off = _button('Take off', 'is-quiet');
        off.addEventListener('click', async () => {
          const typed = await confirmLowering([String(l.name || l.key)]);
          if (typed == null) return;
          try {
            changed(await edit(sessionId, { remove: [l.key], confirm: typed }));
          } catch (e) {
            status.textContent = e.message;
          }
        });
        li.appendChild(off);
      }
      list.appendChild(li);
    }
    sheet.appendChild(list);
    const p = document.createElement('p');
    p.className = 'chat-label-summary';
    p.textContent = `Together: ${info.summary || ''}.`;
    sheet.appendChild(p);
    if (info.locked) {
      const lock = document.createElement('p');
      lock.className = 'chat-label-locked';
      lock.textContent = info.locked;
      sheet.appendChild(lock);
    }
    const note = document.createElement('p');
    note.className = 'chat-label-note';
    note.textContent = 'Its messages are stored encrypted, and it stays out of search across chats, memory, skills and other chats’ tools.';
    sheet.appendChild(note);
  } else {
    const note = document.createElement('p');
    note.className = 'chat-label-note';
    note.textContent = 'A label seals this chat’s messages, takes it out of search across chats and shared memory, and sets which models may see it. Only you can take a label off again.';
    sheet.appendChild(note);
  }
  if (sessionId) {
    const addWrap = document.createElement('div');
    addWrap.className = 'chat-label-picks';
    addWrap.setAttribute('role', 'group');
    addWrap.setAttribute('aria-label', 'Labels to add');
    sheet.appendChild(addWrap);
    const who = document.createElement('p');
    who.className = 'chat-label-note';
    sheet.appendChild(who);
    const picked = new Set();
    const addBtn = _button('Add labels', 'is-primary');
    addBtn.disabled = true;
    addBtn.addEventListener('click', async () => {
      if (!picked.size) return;
      addBtn.disabled = true;
      try {
        changed(await edit(sessionId, { add: [...picked] }));
      } catch (e) {
        status.textContent = e.message;
        addBtn.disabled = false;
      }
    });
    Promise.resolve().then(() => Promise.all([fetchList(), info ? fetchMine(sessionId) : null]))
      .then(([labels, mine]) => {
        const on = new Set(((mine && mine.labels) || []).map((l) => l.key));
        const byModel = modelRaised(mine && mine.labels);
        if (byModel.length) {
          const names = (info ? info.labels : []).filter((l) => byModel.includes(l.key)).map((l) => l.name);
          who.textContent = `Added by the model: ${names.join(', ') || byModel.join(', ')}.`;
        }
        if (mine && mine.quarantined) {
          who.textContent += `${who.textContent ? ' ' : ''}${mine.quarantined} memor${mine.quarantined === 1 ? 'y' : 'ies'} from before the label are set aside, not in shared memory.`;
          who.after(_quarantinePanel(sessionId, mine.quarantined, opts));
        }
        const free = (labels || []).filter((l) => !on.has(l.key) && !(info && info.labels.some((x) => x.key === l.key)));
        if (!free.length) { addWrap.hidden = true; return; }
        const h = document.createElement('p');
        h.className = 'chat-label-subhead';
        h.textContent = info ? 'Add a label' : 'Pick the labels this chat should carry';
        addWrap.appendChild(h);
        for (const l of free) {
          const lab = document.createElement('label');
          lab.className = 'chat-label-pick';
          lab.style.setProperty('--chat-label-color', labelColor(l.color_token));
          const box = document.createElement('input');
          box.type = 'checkbox';
          box.value = l.key;
          box.addEventListener('change', () => {
            if (box.checked) picked.add(l.key); else picked.delete(l.key);
            addBtn.disabled = picked.size === 0;
          });
          const name = document.createElement('span');
          name.className = 'chat-label-name';
          name.textContent = String(l.name || l.key);
          const what = document.createElement('span');
          what.className = 'chat-label-pick-summary';
          what.textContent = String(l.summary || '');
          lab.append(box, _lock(), name, what);
          addWrap.appendChild(lab);
        }
      })
      .catch(() => { addWrap.textContent = 'Could not load the labels. Try again.'; });
    const row = document.createElement('div');
    row.className = 'chat-label-actions';
    const done = _button('Close');
    done.addEventListener('click', close);
    row.append(done, addBtn);
    sheet.append(status, row);
    done.focus();
    return { sheet, close };
  }
  const row = document.createElement('div');
  row.className = 'chat-label-actions';
  const done = _button('Close', 'is-primary');
  done.addEventListener('click', close);
  row.appendChild(done);
  sheet.appendChild(row);
  done.focus();
  return { sheet, close };
}

/**
 * "New labeled chat": a multi-select of the labels a person can use, with
 * the combined policy shown as they pick. Resolves to the picked keys, or
 * null if they closed it. `fetchList` and `fetchPolicy` are the server
 * calls, passed in for the tests.
 */
export function openLabelPicker({ fetchList = fetchLabels, fetchPolicy = fetchLabelPolicy, preselect = [] } = {}) {
  return new Promise((resolve) => {
    const { sheet, close } = _sheet('New labeled chat');
    let settled = false;
    const finish = (value) => {
      if (settled) return;
      settled = true;
      close();
      resolve(value);
    };
    const intro = document.createElement('p');
    intro.className = 'chat-label-note';
    intro.textContent = 'Pick every label this chat should carry. The strictest setting of each one applies.';
    sheet.appendChild(intro);
    const list = document.createElement('div');
    list.className = 'chat-label-picks';
    list.setAttribute('role', 'group');
    list.setAttribute('aria-label', 'Labels');
    list.textContent = 'Loading…';
    sheet.appendChild(list);
    const preview = document.createElement('p');
    preview.className = 'chat-label-summary';
    preview.setAttribute('role', 'status');
    preview.setAttribute('aria-live', 'polite');
    sheet.appendChild(preview);
    const row = document.createElement('div');
    row.className = 'chat-label-actions';
    const cancel = _button('Cancel');
    const start = _button('Start labeled chat', 'is-primary');
    start.disabled = true;
    row.append(cancel, start);
    sheet.appendChild(row);
    cancel.addEventListener('click', () => finish(null));
    // A closed sheet (Escape, the backdrop) is a "no".
    const watch = new MutationObserver(() => {
      if (!sheet.isConnected) { watch.disconnect(); if (!settled) { settled = true; resolve(null); } }
    });
    watch.observe(document.body, { childList: true });

    const picked = new Set(preselect);
    let ask = 0;
    const refresh = async () => {
      start.disabled = picked.size === 0;
      if (!picked.size) { preview.textContent = 'Pick at least one label.'; return; }
      const mine = ++ask;
      try {
        const pol = await fetchPolicy([...picked]);
        if (mine === ask) preview.textContent = `Together: ${policySentence(pol)}.`;
      } catch (_) {
        if (mine === ask) preview.textContent = 'Could not check what these labels do together.';
      }
    };
    start.addEventListener('click', () => { if (picked.size) finish([...picked]); });

    Promise.resolve().then(fetchList).then((labels) => {
      list.textContent = '';
      if (!labels.length) {
        list.textContent = 'No labels are switched on. An admin can switch them on in Settings.';
        return;
      }
      for (const l of labels) {
        const lab = document.createElement('label');
        lab.className = 'chat-label-pick';
        lab.style.setProperty('--chat-label-color', labelColor(l.color_token));
        const box = document.createElement('input');
        box.type = 'checkbox';
        box.value = l.key;
        box.checked = picked.has(l.key);
        box.addEventListener('change', () => {
          if (box.checked) picked.add(l.key); else picked.delete(l.key);
          refresh();
        });
        const name = document.createElement('span');
        name.className = 'chat-label-name';
        name.textContent = String(l.name || l.key);
        const what = document.createElement('span');
        what.className = 'chat-label-pick-summary';
        what.textContent = String(l.summary || '');
        lab.append(box, _lock(), name, what);
        list.appendChild(lab);
      }
      refresh();
      const first = list.querySelector('input');
      if (first) first.focus();
    }).catch(() => {
      list.textContent = 'Could not load the labels. Try again.';
    });
  });
}

/**
 * A pending chat's label description, made from the picker's keys and the
 * list it showed, so the banner is up before the chat exists.
 */
export function pendingInfo(keys, labels, pol) {
  if (!keys || !keys.length) return null;
  const byKey = new Map((labels || []).map((l) => [l.key, l]));
  const out = keys.map((k) => {
    const l = byKey.get(k) || {};
    return { key: k, name: l.name || k, color_token: l.color_token || null, level: l.level || 0 };
  }).sort((a, b) => (b.level - a.level) || String(a.name).localeCompare(String(b.name)));
  return {
    label_set: [...keys].sort().join('+'),
    labels: out,
    summary: pol ? policySentence(pol) : '',
    color_token: out.length ? out[0].color_token : null,
  };
}

// ── A labeled chat and the cloud (`B2416`–`B2420`) ──────────────────────────

/**
 * What the chat's next turn meets at its model, asked before the message
 * leaves the box: `{ok}`, `{ok:false, notice}` for a cloud provider not yet
 * named to the owner, or `{ok:false, sentence}` for a model its labels keep
 * out. The model's own call asks the same guard again on the server.
 */
export async function checkRoute(sessionId, url = '') {
  const qs = url ? `?${new URLSearchParams({ url })}` : '';
  const res = await fetch(`${API_BASE}/api/session/${encodeURIComponent(sessionId)}/route${qs}`,
    { credentials: 'same-origin' });
  if (!res.ok) throw new Error(`route ${res.status}`);
  return res.json();
}

/** "Send to <provider>": kept for this chat and provider on the server. */
export async function sendToProvider(sessionId, url) {
  const res = await fetch(`${API_BASE}/api/session/${encodeURIComponent(sessionId)}/disclosures`, {
    method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ url: String(url || '') }),
  });
  let body = null;
  try { body = await res.json(); } catch (_) { body = null; }
  if (!res.ok) {
    const d = body && body.detail;
    throw new Error(typeof d === 'string' ? d : `The notice was not kept (${res.status}).`);
  }
  return body;
}

/** The notice's heading: "Before this chat goes to OpenAI". */
export function cloudNoticeTitle(notice) {
  return `Before this chat goes to ${(notice && notice.provider_label) || 'a cloud provider'}`;
}

/**
 * Draw (or clear) the cloud notice above the composer: who the words go to,
 * that the provider keeps them under its own retention policy, whether a BAA
 * is on file, and the two answers. A card, not a modal; text only. `onSend`
 * and `onSwitch` are called when pressed; the message stays in the box.
 */
export function renderCloudNotice(el, notice, { info = null, onSend, onSwitch } = {}) {
  if (!el) return;
  el.textContent = '';
  if (!notice) { el.hidden = true; return; }
  el.hidden = false;
  if (info) el.style.setProperty('--chat-label-color', labelColor(info.color_token));
  const title = document.createElement('p');
  title.className = 'cloud-notice-title';
  title.textContent = cloudNoticeTitle(notice);
  const text = document.createElement('p');
  text.className = 'cloud-notice-text';
  text.textContent = notice.sentence || '';
  const actions = document.createElement('div');
  actions.className = 'chat-label-actions';
  const sw = _button('Switch to a local model');
  const send = _button(`Send to ${notice.provider_label || 'this provider'}`, 'is-primary');
  sw.addEventListener('click', () => { if (typeof onSwitch === 'function') onSwitch(notice); });
  send.addEventListener('click', async () => {
    send.disabled = true;
    try { if (typeof onSend === 'function') await onSend(notice); }
    finally { send.disabled = false; }
  });
  actions.append(sw, send);
  el.append(title, text, actions);
}

export default {
  labelInfo, labelsOf, labelNames, labelPrefix, titleWithLabels, browserTitle,
  paintBrowserTitle, labelColor, labelBadges, bannerText, renderLabelBanner,
  notificationFor, toastFor, fetchLabels, fetchLabelPolicy, policySentence,
  openLabelMenu, openLabelPicker, pendingInfo, fetchChatLabels, editChatLabels,
  fetchQuarantine, clearQuarantine, modelRaised, confirmLowering, checkRoute, sendToProvider, cloudNoticeTitle, renderCloudNotice,
};
