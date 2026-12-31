// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/notificationSettings.js — `B2555`. Settings > Notifications.
//
// How a person hears what lands in their inbox (the bell, `inbox.js`): on
// their phone or computer by Web Push (the "Push to your devices" card, which
// `settings/push.js` draws), by mail from their own mail account, at what
// hours to stay quiet, and which kinds not to hear about at all. Everyone has
// this panel; each person changes only their own (`/api/notifications/settings`).
// Nothing here stops a row reaching the inbox except a muted kind.

import { initPushSettings } from './settings/push.js';

const $ = (id) => document.getElementById(id);
let _ready = false;
let _pushReady = false;
let _readVersion = 0;

function _say(text, bad = false, id = 'set-notify-msg') {
  const el = $(id);
  if (!el) return;
  el.textContent = text || '';
  el.classList.toggle('error', !!bad);
}

async function _call(method, body) {
  let res, data;
  try {
    res = await fetch('/api/notifications/settings', {
      method, credentials: 'same-origin',
      headers: body ? { 'Content-Type': 'application/json' } : undefined,
      body: body ? JSON.stringify(body) : undefined,
    });
    data = await res.json().catch(() => ({}));
  } catch (_) {
    return { ok: false, error: 'Could not reach this Pantheon.' };
  }
  if (!res.ok) return { ok: false, error: data.detail || `It did not save (${res.status}).` };
  return { ok: true, data };
}

/** Draw *s* (the server's settings) into the panel. */
export function draw(s, { includePush = true } = {}) {
  const push = $('set-notify-push');
  const mail = $('set-notify-mail');
  const from = $('set-notify-quiet-from');
  const to = $('set-notify-quiet-to');
  const kinds = $('set-notify-kinds');
  if (push && includePush) {
    push.checked = !!s.push;
    push.disabled = typeof s.push !== 'boolean';
  }
  if (mail) mail.checked = !!s.mail;
  if (from) from.value = s.quiet_from || '';
  if (to) to.value = s.quiet_to || '';
  if (!kinds) return;
  kinds.replaceChildren();
  const muted = new Set(s.muted || []);
  for (const k of s.kinds || []) {
    const label = document.createElement('label');
    label.className = 'settings-row';
    label.style.gap = '6px';
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.value = k.kind;
    box.checked = !muted.has(k.kind);
    box.addEventListener('change', () => _save({ muted: _muted() }));
    label.appendChild(box);
    label.appendChild(document.createTextNode(` ${k.label}`));
    kinds.appendChild(label);
  }
}

function _muted() {
  const kinds = $('set-notify-kinds');
  if (!kinds) return [];
  return [...kinds.querySelectorAll('input[type="checkbox"]')].filter((b) => !b.checked).map((b) => b.value);
}

// The push preference belongs to the account. Enrolling a device is a
// separate, explicit action in settings/push.js.
async function _savePush(push) {
  // Other preference saves must never replace this control's status.
  const status = (text, bad) => _say(text, bad, 'set-notify-push-status');
  const wanted = push.checked;
  ++_readVersion;
  push.setAttribute('aria-busy', 'true');
  push.setAttribute('aria-disabled', 'true');
  status('Saving push preference…');
  try {
    const write = await _call('PUT', { push: wanted });
    if (write.ok && write.data?.push === wanted) {
      status(wanted ? 'Saved. Push is on.' : 'Saved. Push is off.');
      return;
    }
    // Even a lost reply may have followed a successful write. Reconcile
    // against this user's own settings without replaying the action.
    const read = await _call('GET');
    if (read.ok && typeof read.data?.push === 'boolean') {
      push.checked = read.data.push;
      const state = push.checked ? 'Push is on.' : 'Push is off.';
      status((write.error || 'Could not confirm the change.') + ' ' + state, true);
    } else {
      push.checked = !wanted;
      push.disabled = true;
      status('Could not verify the push preference. Reopen Notifications to check.', true);
    }
  } finally {
    push.removeAttribute('aria-busy');
    push.removeAttribute('aria-disabled');
  }
}

async function _save(change) {
  _say('Saving…');
  const r = await _call('PUT', change);
  if (!r.ok) { _say(r.error, true); return; }
  // A reply about another field cannot change the switch mid-save.
  draw(r.data, { includePush: false });
  _say('Saved');
}

function _wire() {
  if (_ready) return;
  _ready = true;
  const push = $('set-notify-push');
  const mail = $('set-notify-mail');
  if (push) {
    // Native Space and label clicks share one change. Keep focus while
    // saving, and cancel repeat activation before the native change fires.
    push.addEventListener('click', event => {
      if (push.hasAttribute('aria-busy')) event.preventDefault();
    });
    push.addEventListener('change', () => _savePush(push));
  }
  if (mail) mail.addEventListener('change', () => _save({ mail: mail.checked }));
  const quiet = () => {
    const from = $('set-notify-quiet-from');
    const to = $('set-notify-quiet-to');
    if (!from || !to) return;
    if (!!from.value !== !!to.value) { _say('Give quiet hours a start and an end, or clear both.'); return; }
    _save({ quiet_from: from.value || null, quiet_to: to.value || null });
  };
  for (const id of ['set-notify-quiet-from', 'set-notify-quiet-to']) {
    const box = $(id);
    if (box) box.addEventListener('change', quiet);
  }
  const clear = $('set-notify-quiet-clear');
  if (clear) {
    clear.addEventListener('click', () => {
      $('set-notify-quiet-from').value = '';
      $('set-notify-quiet-to').value = '';
      _save({ quiet_from: null, quiet_to: null });
    });
  }
}

export async function open() {
  _wire();
  if (!_pushReady) { _pushReady = true; initPushSettings(); }
  const push = $('set-notify-push');
  if (push?.hasAttribute('aria-busy')) return;
  const version = ++_readVersion;
  _say('', false, 'set-notify-push-status');
  if (push) push.disabled = true;
  _say('Loading preferences…');
  const r = await _call('GET');
  if (version !== _readVersion) return;
  _say('');
  if (!r.ok) { _say(r.error, true); return; }
  if (typeof r.data?.push !== 'boolean') {
    _say('Could not load preferences. Reopen Notifications to try again.', true);
    return;
  }
  draw(r.data);
}
