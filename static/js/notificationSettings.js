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

function _say(text, bad = false) {
  const el = $('set-notify-msg');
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
export function draw(s) {
  const push = $('set-notify-push');
  const mail = $('set-notify-mail');
  const from = $('set-notify-quiet-from');
  const to = $('set-notify-quiet-to');
  const kinds = $('set-notify-kinds');
  if (push) push.checked = !!s.push;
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

async function _save(change) {
  _say('Saving…');
  const r = await _call('PUT', change);
  if (!r.ok) { _say(r.error, true); return; }
  draw(r.data);
  _say('Saved');
}

function _wire() {
  if (_ready) return;
  _ready = true;
  const push = $('set-notify-push');
  const mail = $('set-notify-mail');
  if (push) push.addEventListener('change', () => _save({ push: push.checked }));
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
  _say('');
  const r = await _call('GET');
  if (!r.ok) { _say(r.error, true); return; }
  draw(r.data);
}
