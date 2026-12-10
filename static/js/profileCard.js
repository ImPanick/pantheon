// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/profileCard.js — `B2515`. A person's profile has a door.
//
// 2026-10-31 built the profile: `GET`/`PUT /api/auth/profile` (display name,
// email, phone, about), `POST`/`DELETE /api/auth/profile/avatar` (a picture of
// at most 2 MB, recognised by its own first bytes) and `GET /api/auth/avatar/
// {username}`, and `GET /api/auth/status` has carried `display_name` and
// `has_avatar` since. Nothing under static/ called any of it: the sidebar and
// the Account card drew the first letter of the username, always.
//
// This is the card on the Account tab that edits it, and the one painter the
// sidebar and that card use, so a picture uploaded here shows everywhere at
// once. Each person edits only their own: the routes take the account from
// the session and have no username parameter.
//
// Built with textContent and DOM calls: every string is the person's own or
// the server's, and none of it is markup.

const $ = (id) => document.getElementById(id);

// The server's rule (`routes/auth_routes.py`, `AVATAR_MAX_BYTES` and
// `_AVATAR_KINDS`), checked here only so a wrong file is named before it is
// sent; the server still decides.
export const PICTURE_MAX_BYTES = 2 * 1024 * 1024;
export const PICTURE_TYPES = ['image/png', 'image/jpeg', 'image/gif', 'image/webp'];

// Every place that shows the person's picture.
const PICTURE_SPOTS = ['user-bar-avatar', 'settings-account-avatar', 'settings-profile-picture'];

let _who = { username: '', display_name: '', has_avatar: false };
let _version = '';

async function _json(res) {
  try { return await res.json(); } catch (_) { return {}; }
}

function _refusal(res, data) {
  return (data && (data.detail || data.error)) || `HTTP ${res.status}`;
}

function _say(text, bad) {
  const msg = $('settings-profile-msg');
  if (!msg) return;
  msg.textContent = text || '';
  msg.style.color = bad ? 'var(--color-error)' : '';
}

/** The name to show for a person: what they chose, else their username. */
export function shownName(who) {
  const chosen = String((who && who.display_name) || '').trim();
  return chosen || String((who && who.username) || '');
}

/** Draw one picture spot: the uploaded picture, or the first letter of the
 *  name when there is none or it does not load. */
export function paintPicture(node, who, version = '') {
  if (!node) return;
  node.replaceChildren();
  node.classList.remove('has-picture');
  const letter = (shownName(who) || '?').charAt(0).toUpperCase();
  if (!who || !who.has_avatar || !who.username) {
    node.textContent = letter;
    return;
  }
  const img = document.createElement('img');
  img.alt = '';
  img.className = 'user-avatar-img';
  img.src = `/api/auth/avatar/${encodeURIComponent(who.username)}${version ? `?v=${encodeURIComponent(version)}` : ''}`;
  img.addEventListener('error', () => {
    node.replaceChildren();
    node.classList.remove('has-picture');
    node.textContent = letter;
  });
  node.classList.add('has-picture');
  node.appendChild(img);
}

/** Repaint every spot, and the sidebar's name, from what is known now. */
export function paintEverywhere(who = _who) {
  _who = { ..._who, ...who };
  for (const id of PICTURE_SPOTS) paintPicture($(id), _who, _version);
  const name = shownName(_who);
  const bar = $('user-bar-name');
  // A chosen name is shown as typed. A username that is an email address is
  // masked by `app.js` and left alone here.
  if (bar && String(_who.display_name || '').trim()) bar.textContent = name;
  const acct = $('settings-account-username');
  if (acct && _who.username) {
    acct.textContent = String(_who.display_name || '').trim()
      ? `${_who.display_name} (${_who.username})` : _who.username;
  }
}

function _fill(profile) {
  const set = (id, v) => { const n = $(id); if (n) n.value = v == null ? '' : String(v); };
  set('settings-profile-name', profile.display_name);
  set('settings-profile-email', profile.email);
  set('settings-profile-phone', profile.phone);
  set('settings-profile-bio', profile.bio);
  const remove = $('settings-profile-remove');
  if (remove) remove.hidden = !profile.avatar;
}

/** Read the signed-in person's own profile into the card. */
export async function loadProfile() {
  let res, data;
  try {
    res = await fetch('/api/auth/profile', { credentials: 'same-origin' });
    data = await _json(res);
  } catch (_) {
    _say('Could not reach this Pantheon.', true);
    return null;
  }
  if (res.status === 401) {
    // No account behind this page (sign-in is off): there is no profile to
    // edit, so the card is not offered rather than shown refusing.
    const card = $('settings-profile-card');
    if (card) card.hidden = true;
    return null;
  }
  if (!res.ok) { _say(`Your profile did not load: ${_refusal(res, data)}`, true); return null; }
  _fill(data);
  paintEverywhere({ username: data.username || _who.username,
                    display_name: data.display_name || '', has_avatar: !!data.avatar });
  return data;
}

/** Save the four text fields. A blank field clears it. */
export async function saveProfile() {
  const val = (id) => String($(id)?.value ?? '').trim();
  const body = {
    display_name: val('settings-profile-name'),
    email: val('settings-profile-email'),
    phone: val('settings-profile-phone'),
    bio: String($('settings-profile-bio')?.value ?? '').trim(),
  };
  let res, data;
  try {
    res = await fetch('/api/auth/profile', {
      method: 'PUT', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    data = await _json(res);
  } catch (_) {
    _say('Could not reach this Pantheon. Nothing was saved.', true);
    return null;
  }
  if (!res.ok) { _say(`Not saved: ${_refusal(res, data)}`, true); return null; }
  _fill(data);
  paintEverywhere({ display_name: data.display_name || '' });
  _say('Saved.');
  return data;
}

/** Send a picture. Checked for size and kind first, so a wrong file is named
 *  before it leaves the page. */
export async function uploadPicture(file) {
  if (!file) return null;
  if (file.type && !PICTURE_TYPES.includes(file.type)) {
    _say('The picture must be a PNG, JPEG, GIF or WebP image.', true);
    return null;
  }
  if (file.size > PICTURE_MAX_BYTES) {
    _say('The picture is larger than 2 MB.', true);
    return null;
  }
  const form = new FormData();
  form.append('file', file, file.name || 'picture');
  _say('Uploading…');
  let res, data;
  try {
    res = await fetch('/api/auth/profile/avatar', { method: 'POST', credentials: 'same-origin', body: form });
    data = await _json(res);
  } catch (_) {
    _say('Could not reach this Pantheon. The picture was not changed.', true);
    return null;
  }
  if (!res.ok) { _say(`Not uploaded: ${_refusal(res, data)}`, true); return null; }
  _version = String(data.avatar || Date.now());
  paintEverywhere({ has_avatar: true });
  const remove = $('settings-profile-remove');
  if (remove) remove.hidden = false;
  _say('Picture saved.');
  return data;
}

/** Take the picture off; the first letter shows again. */
export async function removePicture() {
  let res, data;
  try {
    res = await fetch('/api/auth/profile/avatar', { method: 'DELETE', credentials: 'same-origin' });
    data = await _json(res);
  } catch (_) {
    _say('Could not reach this Pantheon. The picture was not changed.', true);
    return false;
  }
  if (!res.ok) { _say(`Not removed: ${_refusal(res, data)}`, true); return false; }
  _version = '';
  paintEverywhere({ has_avatar: false });
  const remove = $('settings-profile-remove');
  if (remove) remove.hidden = true;
  _say('Picture removed.');
  return true;
}

/** What `GET /api/auth/status` said, so the sidebar can draw the picture
 *  before Settings is ever opened. */
export function noteStatus(status) {
  if (!status || !status.username) return;
  paintEverywhere({ username: status.username,
                    display_name: status.display_name || '',
                    has_avatar: !!status.has_avatar });
}

let _wired = false;

/** Wire the card once; read the profile each time the Account tab is set up. */
export async function initProfile() {
  if (!$('settings-profile-card')) return null;
  if (!_wired) {
    _wired = true;
    $('settings-profile-save')?.addEventListener('click', () => { saveProfile(); });
    $('settings-profile-remove')?.addEventListener('click', () => { removePicture(); });
    const input = $('settings-profile-file');
    // A button, not a label: it takes focus and Enter like every other control.
    $('settings-profile-pick')?.addEventListener('click', () => { input?.click(); });
    input?.addEventListener('change', async () => {
      const file = input.files && input.files[0];
      await uploadPicture(file);
      input.value = '';
    });
  }
  return loadProfile();
}
