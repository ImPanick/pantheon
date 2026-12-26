// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/settings/tokenExpiry.js — `B2741`. When an API token stops working.
//
// A new token lapses (90 days unless its maker says otherwise), so the list
// says when, the form asks how long, and a token that is running out or already
// has is given longer here rather than replaced on the machine that holds it.
// How long is offered comes from the server (`GET /api/tokens/profiles`,
// `days`), which also holds a token to the admin's ceiling, if there is one.

import uiModule from '../ui.js';
import { readRefusal } from '../workbench/refusal.js';

const esc = (v) => uiModule.esc(v);

/** What the server offers; an older answer without it offers its default. */
export const NO_CHOICES = { choices: [], default: null, longest: 0 };

/** "30 days", "1 year", or no end date. */
export function daysLabel(days) {
  if (!days) return 'No end date';
  if (days % 365 === 0) return days === 365 ? '1 year' : `${days / 365} years`;
  return `${days} days`;
}

/** The lengths this install allows, the admin's own ceiling among them. */
export function allowedDays({ choices = [], longest = 0 } = NO_CHOICES) {
  if (!longest) return [...choices];
  const within = choices.filter((d) => d && d < longest);
  return [...within, longest];
}

function _date(iso) {
  return new Date(/[zZ]|[+-]\d\d:\d\d$/.test(iso) ? iso : `${iso}Z`);
}

/** "works until 25 Mar 2027", "ended 3 Jan 2027", or "" for no end date. */
export function endsText(tok) {
  if (!tok || !tok.expires_at) return '';
  const day = _date(tok.expires_at).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
  return tok.expired ? `ended ${day}` : `works until ${day}`;
}

/** What the "Lasts" menu of the form that makes one offers. */
export function lastsOptions(days) {
  const offered = allowedDays(days);
  const chosen = offered.includes(days.default) ? days.default : offered[offered.length - 1];
  return offered.map((d) =>
    `<option value="${d}"${d === chosen ? ' selected' : ''}>${esc(daysLabel(d))}</option>`).join('');
}

/** One line for a token that exists: when it ends, and a menu to give it
 *  longer. `wireEnds` saves it. */
export function endsRow(tok, days) {
  const said = endsText(tok);
  const line = said ? said.charAt(0).toUpperCase() + said.slice(1) : 'No end date';
  return `
    <div class="settings-row uf-token-ends" style="align-items:center;gap:8px;">
      <label class="settings-label" for="uf-token-extend">Lasts</label>
      <span id="uf-token-ends-text" style="font-size:11px;${tok.expired ? 'color:var(--red);' : 'opacity:0.7;'}">${esc(line)}</span>
      <select id="uf-token-extend" class="settings-select" aria-label="Change how long this token lasts">
        <option value="">Change…</option>
        ${allowedDays(days).map((d) => `<option value="${d}">${d ? `${esc(daysLabel(d))} from now` : 'No end date'}</option>`).join('')}
      </select>
    </div>`;
}

/** Save a new length as it is chosen. *say(text, bad)* is the form's message
 *  line; *done* runs once the token has changed. */
export function wireEnds(root, tok, say, done) {
  const menu = root.querySelector('#uf-token-extend');
  if (!menu) return;
  menu.addEventListener('change', async () => {
    if (menu.value === '') return;
    menu.disabled = true;
    try {
      const r = await fetch(`/api/tokens/${encodeURIComponent(tok.id)}`, {
        method: 'PATCH', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ expires_in_days: Number(menu.value) }),
      });
      if (!r.ok) { say((await readRefusal(r, 'Not changed.')).sentence, true); return; }
      const now = await r.json();
      const line = root.querySelector('#uf-token-ends-text');
      const said = endsText(now);
      line.textContent = said ? said.charAt(0).toUpperCase() + said.slice(1) : 'No end date';
      line.style.color = '';
      say(now.expires_at ? `Saved: it ${said}.` : 'Saved: it has no end date.');
      await done(now);
    } catch (_) {
      say('Not changed: Pantheon did not answer.', true);
    } finally {
      menu.value = '';
      menu.disabled = false;
    }
  });
}
