// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/profilePolicy.js — `B2552`. An admin's rules for profiles.
//
// Settings > Users: which profile fields every person must fill in, the
// widest each field may be shown (a person can choose narrower, never wider),
// and who the people directory lists. `GET`/`PUT /api/auth/profile-policy`
// (`routes/auth_routes.py`, admins only); the rules themselves are in
// `src/profiles.py`. Built with DOM calls: labels come from the server.

const $ = (id) => document.getElementById(id);
let _policy = null;

function _say(text, bad) {
  const msg = $('adm-profilePolicyMsg');
  if (!msg) return;
  msg.textContent = text || '';
  msg.style.color = bad ? 'var(--color-error)' : '';
}

function _draw(data) {
  _policy = data;
  const req = $('adm-profileRequired');
  if (req) {
    req.replaceChildren();
    for (const f of data.requirable || []) {
      const label = document.createElement('label');
      label.className = 'admin-toggle-sub';
      label.style.cssText = 'display:inline-flex;gap:4px;align-items:center;margin:0 12px 4px 0;';
      const box = document.createElement('input');
      box.type = 'checkbox';
      box.dataset.field = f.name;
      box.checked = (data.required || []).includes(f.name);
      label.append(box, document.createTextNode(f.label));
      req.appendChild(label);
    }
  }
  const widest = $('adm-profileWidest');
  if (widest) {
    widest.replaceChildren();
    for (const f of data.fields || []) {
      const row = document.createElement('div');
      row.className = 'settings-row';
      row.style.cssText = 'gap:8px;align-items:center;margin-bottom:4px;';
      const name = document.createElement('span');
      name.className = 'admin-toggle-sub';
      name.style.cssText = 'margin:0;flex:1 1 auto;';
      name.textContent = f.label;
      const sel = document.createElement('select');
      sel.dataset.field = f.name;
      sel.setAttribute('aria-label', `Widest anyone may show their ${f.label.toLowerCase()}`);
      for (const level of data.levels || []) {
        const opt = document.createElement('option');
        opt.value = level.value;
        opt.textContent = level.label;
        sel.appendChild(opt);
      }
      sel.value = (data.widest || {})[f.name] || 'everyone';
      row.append(name, sel);
      widest.appendChild(row);
    }
  }
  const dir = $('adm-profileDirectory');
  if (dir) dir.value = ['install', 'groups', 'off'].includes(data.directory) ? data.directory : 'install';
}

/** Read the rules into the card. */
export async function loadProfilePolicy() {
  if (!$('adm-profilePolicyCard')) return null;
  let res, data;
  try {
    res = await fetch('/api/auth/profile-policy', { credentials: 'same-origin' });
    data = await res.json().catch(() => ({}));
  } catch (_) {
    _say('Could not reach this Pantheon.', true);
    return null;
  }
  if (!res.ok) { _say(`The profile rules did not load: ${data.detail || res.status}`, true); return null; }
  _draw(data);
  return data;
}

/** Save what the card shows. */
export async function saveProfilePolicy() {
  const required = [...($('adm-profileRequired')?.querySelectorAll('input[type=checkbox]') || [])]
    .filter((b) => b.checked).map((b) => b.dataset.field);
  const widest = {};
  for (const sel of $('adm-profileWidest')?.querySelectorAll('select') || []) widest[sel.dataset.field] = sel.value;
  const body = { required, widest, directory: $('adm-profileDirectory')?.value || 'install' };
  let res, data;
  try {
    res = await fetch('/api/auth/profile-policy', {
      method: 'PUT', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    data = await res.json().catch(() => ({}));
  } catch (_) {
    _say('Could not reach this Pantheon. Nothing was saved.', true);
    return null;
  }
  if (!res.ok) { _say(`Not saved: ${data.detail || res.status}`, true); return null; }
  _draw({ ..._policy, ...data });
  _say('Saved. Each person sees the new rules on their Account tab.');
  return data;
}

export function initProfilePolicy() {
  const save = $('adm-profilePolicySave');
  if (save && !save.dataset.bound) {
    save.dataset.bound = '1';
    save.addEventListener('click', () => { saveProfilePolicy(); });
  }
}
