// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/brandKit.js — `B2559`. A group's brand kit, and this install's.
//
// The owner, 2026-12-11: templates "for themselves or their group, or
// organization to use as a whole… Be it invoice templates, letterheads etc."
// A brand kit is what a letterhead takes: a logo, a name, an address, two
// fonts and two colours. A template that uses `{{brand.logo}}`,
// `{{brand.name}}` or `{{brand.address}}` fills them from its group's kit
// (else this install's) and takes the kit's look for the page.
//
// This draws the kit on a group's page (Settings > Groups) and the card for
// everyone's kit on the same tab. Who may change a kit is the server's rule
// (`src/brand_kits.py`): the group's owners and managers, and for everyone's
// kit an admin or someone allowed to publish templates. Everyone else sees
// it read-only. The logo is uploaded as any file is, then picked.

const LOGO_TYPES = 'image/png,image/jpeg,image/webp,image/gif';

async function _call(method, url, body) {
  const res = await fetch(url, {
    method,
    credentials: 'same-origin',
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const j = await res.json().catch(() => ({}));
  if (!res.ok) {
    const d = j.detail;
    throw new Error(typeof d === 'string' ? d : `That didn't work (${res.status}).`);
  }
  return j;
}

function _el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}

/** The kits this person can use, `{kits, everyone_editable}`. */
export async function loadKits() {
  try {
    return await _call('GET', '/api/brand-kits');
  } catch (_) {
    return { kits: [], everyone_editable: false };
  }
}

/** The kit for a group (`null` for this install's), from `loadKits()`. */
export function kitFor(kits, groupId = null) {
  return (kits || []).find((k) => (k.group || null) === (groupId || null)) || null;
}

/** What a kit holds, in one line, for someone who can't change it. */
export function kitSummary(kit) {
  if (!kit) return 'No brand kit yet.';
  const bits = [];
  if (kit.name) bits.push(kit.name);
  if (kit.logo) bits.push('a logo');
  const fonts = [kit.fonts?.body, kit.fonts?.heading].filter(Boolean);
  if (fonts.length) bits.push(`fonts ${[...new Set(fonts)].join(' and ')}`);
  const colors = [kit.colors?.primary, kit.colors?.accent].filter(Boolean);
  if (colors.length) bits.push(`colours ${colors.join(' and ')}`);
  return bits.length ? `Brand kit: ${bits.join(', ')}.` : 'The brand kit is empty.';
}

/** The body `PUT /api/brand-kits/…` takes, from the form's fields. */
export function bodyFrom(f) {
  const v = (x) => String(x ?? '').trim();
  return {
    name: v(f.name),
    logo: v(f.logo) || null,
    address: String(f.address ?? '').replace(/\r\n/g, '\n').trim(),
    colors: { ...(v(f.primary) ? { primary: v(f.primary) } : {}), ...(v(f.accent) ? { accent: v(f.accent) } : {}) },
    fonts: { ...(v(f.body) ? { body: v(f.body) } : {}), ...(v(f.heading) ? { heading: v(f.heading) } : {}) },
  };
}

async function _upload(file) {
  const fd = new FormData();
  fd.append('files', file);
  const res = await fetch('/api/upload', { method: 'POST', body: fd, credentials: 'same-origin' });
  const j = await res.json().catch(() => ({}));
  const id = j.files?.[0]?.id;
  if (!res.ok || !id) throw new Error(j.files?.[0]?.error || 'The logo could not be uploaded.');
  return id;
}

function _field(form, label, input) {
  const row = _el('label', 'brand-kit-field');
  row.appendChild(_el('span', 'brand-kit-label', label));
  row.appendChild(input);
  form.appendChild(row);
  return input;
}

function _text(name, value, attrs = {}) {
  const i = document.createElement('input');
  i.type = 'text';
  i.name = name;
  i.className = 'settings-select brand-kit-input';
  i.value = value || '';
  i.autocomplete = 'off';
  for (const [k, v] of Object.entries(attrs)) i.setAttribute(k, v);
  return i;
}

/**
 * Draw a kit into `box`: read-only for someone who can't change it, a form
 * for someone who can.
 *
 *   kit       the kit as the server answers it, or null
 *   groupId   the group's id, or null for this install's kit
 *   editable  whether the caller may change it
 *   onSaved   called with the saved kit
 */
export function drawKit(box, { kit = null, groupId = null, editable = false, onSaved } = {}) {
  if (!box) return;
  box.replaceChildren();
  if (!editable) {
    box.appendChild(_el('div', 'admin-toggle-sub', kitSummary(kit)));
    if (kit?.logo) {
      const img = _el('img', 'brand-kit-logo');
      img.src = `/api/upload/${encodeURIComponent(kit.logo)}`;
      img.alt = kit.name ? `${kit.name} logo` : 'Logo';
      box.appendChild(img);
    }
    return;
  }
  const form = _el('form', 'brand-kit-form');
  const name = _field(form, 'Name', _text('name', kit?.name, { maxlength: '120', placeholder: 'Acme Ltd' }));
  const address = document.createElement('textarea');
  address.name = 'address';
  address.className = 'settings-select brand-kit-input';
  address.rows = 3;
  address.maxLength = 500;
  address.placeholder = '1 Main Street\nAnchorage, AK';
  address.value = kit?.address || '';
  _field(form, 'Address', address);
  const body = _field(form, 'Body font', _text('body', kit?.fonts?.body, { maxlength: '60', placeholder: 'Inter' }));
  const heading = _field(form, 'Heading font', _text('heading', kit?.fonts?.heading, { maxlength: '60', placeholder: 'Georgia' }));
  const hex = { maxlength: '7', placeholder: '#1f3a5f', pattern: '#[0-9a-fA-F]{6}', spellcheck: 'false' };
  const primary = _field(form, 'Text colour', _text('primary', kit?.colors?.primary, hex));
  const accent = _field(form, 'Heading colour', _text('accent', kit?.colors?.accent, { ...hex, placeholder: '#c0392b' }));

  let logo = kit?.logo || '';
  const logoRow = _el('div', 'brand-kit-field');
  logoRow.appendChild(_el('span', 'brand-kit-label', 'Logo'));
  const img = _el('img', 'brand-kit-logo');
  img.alt = 'Logo';
  const pick = document.createElement('input');
  pick.type = 'file';
  pick.accept = LOGO_TYPES;
  pick.className = 'brand-kit-file';
  pick.setAttribute('aria-label', 'Logo picture');
  const drop = _el('button', 'memory-toolbar-btn', 'Remove logo');
  drop.type = 'button';
  const showLogo = () => {
    img.hidden = !logo;
    if (logo) img.src = `/api/upload/${encodeURIComponent(logo)}`;
    drop.hidden = !logo;
  };
  const logoParts = _el('div', 'settings-row brand-kit-logo-row');
  logoParts.append(img, pick, drop);
  logoRow.appendChild(logoParts);
  form.appendChild(logoRow);
  showLogo();

  const said = _el('div', 'admin-toggle-sub brand-kit-said');
  said.setAttribute('role', 'status');
  const go = _el('button', 'memory-toolbar-btn', 'Save brand kit');
  go.type = 'submit';
  const actions = _el('div', 'settings-row');
  actions.appendChild(go);
  form.append(actions, said);
  box.appendChild(form);

  pick.addEventListener('change', async () => {
    const file = pick.files?.[0];
    if (!file) return;
    said.textContent = 'Uploading…';
    try {
      logo = await _upload(file);
      showLogo();
      said.textContent = 'Logo uploaded. Save to keep it.';
    } catch (e) {
      said.textContent = e.message;
    }
    pick.value = '';
  });
  drop.addEventListener('click', () => { logo = ''; showLogo(); said.textContent = 'Save to take the logo off.'; });
  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    go.disabled = true;
    const url = groupId ? `/api/brand-kits/group/${encodeURIComponent(groupId)}` : '/api/brand-kits/everyone';
    try {
      const saved = await _call('PUT', url, bodyFrom({
        name: name.value, logo, address: address.value, body: body.value, heading: heading.value,
        primary: primary.value, accent: accent.value,
      }));
      said.textContent = groupId
        ? 'Saved. The group’s templates use it from their next copy.'
        : 'Saved. Templates use it from their next copy, where their group has no kit of its own.';
      onSaved?.(saved);
    } catch (e) {
      said.textContent = e.message;
    }
    go.disabled = false;
  });
}

/** A group's kit on its page (Settings > Groups). Its owners and managers
 *  change it; an admin who is not in the group joins it first. */
export async function drawGroupKit(card, box, g) {
  if (!card || !box || !g) return;
  const { kits } = await loadKits();
  const editable = ['owner', 'manager'].includes(g.my_role) && !g.archived;
  const kit = kitFor(kits, g.id);
  card.hidden = !kit && !editable;
  drawKit(box, { kit, groupId: g.id, editable });
}

/** The card for everyone's kit on the Groups tab. */
export async function drawEveryoneKit(card, box) {
  if (!card || !box) return;
  const { kits, everyone_editable: editable } = await loadKits();
  const kit = kitFor(kits, null);
  card.hidden = !kit && !editable;
  drawKit(box, { kit, groupId: null, editable });
}

export default { loadKits, kitFor, kitSummary, bodyFrom, drawKit, drawGroupKit, drawEveryoneKit };
