// SPDX-License-Identifier: AGPL-3.0-or-later
//
// `B2510`. Settings → AI → Model hand-offs: smart model loading's two
// install-wide settings. *Unload a model to make room* is `model_swap_unload`;
// *Memory the model server may fill* is `model_swap_memory_gb` (blank: measure).
// Both are read by `src/model_swap.py` before each local model call and saved
// through `POST /api/auth/settings`, which checks the switch is a yes/no and
// holds the number to its range — so the card draws what the server kept, not
// what was typed (`Law 7`: the range lives in `src/settings.py`).

import { invalidateSettings } from './appConfig.js';

const $ = (id) => document.getElementById(id);
let _wired = false;

function _say(text, { error = false } = {}) {
  const out = $('swap-settingsResult');
  if (!out) return;
  out.textContent = text || '';
  out.hidden = !text;
  out.classList.toggle('agents-settings-error', !!error);
}

async function _read() {
  try {
    const res = await fetch('/api/auth/settings', { credentials: 'same-origin' });
    return res.ok ? await res.json() : {};
  } catch (_) {
    return {};
  }
}

function _draw(settings) {
  const toggle = $('swap-unloadToggle');
  const input = $('swap-memoryInput');
  if (toggle) toggle.checked = settings.model_swap_unload !== false;
  if (input) input.value = settings.model_swap_memory_gb == null ? '' : String(settings.model_swap_memory_gb);
}

/** Save one change; draw what the server kept. */
export async function save(body) {
  let res;
  try {
    res = await fetch('/api/auth/settings', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
  } catch (_) {
    _say("Pantheon's server did not answer. Nothing was changed.", { error: true });
    return false;
  }
  if (!res.ok) {
    let detail = 'The change was not saved.';
    try {
      const err = await res.json();
      if (err && err.detail) detail = String(err.detail);
    } catch (_) { /* keep the sentence */ }
    _say(detail, { error: true });
    _draw(await _read());
    return false;
  }
  invalidateSettings();
  const kept = await _read();
  _draw(kept);
  if ('model_swap_unload' in body) {
    _say(kept.model_swap_unload === false
      ? 'Pantheon only says when a model has to unload; you unload it.'
      : 'Pantheon unloads a model when the next one needs the room.');
  } else {
    _say(kept.model_swap_memory_gb == null
      ? 'Pantheon measures this machine when the model server runs on it.'
      : `Saved: the model server may fill ${kept.model_swap_memory_gb} GB.`);
  }
  return true;
}

export async function open() {
  _draw(await _read());
  _say('');
  if (_wired) return;
  _wired = true;
  $('swap-unloadToggle')?.addEventListener('change', (e) => {
    save({ model_swap_unload: !!e.target.checked });
  });
  $('swap-memoryInput')?.addEventListener('change', (e) => {
    const raw = String(e.target.value || '').trim();
    if (!raw) { save({ model_swap_memory_gb: null }); return; }
    const n = parseInt(raw, 10);
    if (!Number.isFinite(n)) { _say('Type a whole number of GB, or leave it blank.', { error: true }); return; }
    save({ model_swap_memory_gb: n });
  });
}

export default { open, save };
