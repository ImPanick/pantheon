// SPDX-License-Identifier: AGPL-3.0-or-later
//
// `B2729`. *Let Apollo in* on a machine, and the certificate of a thing's page:
// the two questions a person answers once so that Apollo can act on it. Both
// show what the other end showed first (a key, a certificate) and trust it only
// on a press. The rules are the server's (`src/host_way_in.py`,
// `src/vault_names.py`).

import * as Store from './infraStore.js';

function _el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null && text !== '') n.textContent = String(text);
  return n;
}

function _btn(label, fn, cls = '') {
  const b = _el('button', `memory-toolbar-btn${cls ? ` ${cls}` : ''}`, label);
  b.type = 'button';
  b.addEventListener('click', fn);
  return b;
}

function _field(label, input) {
  const cell = _el('label', 'networks-cell');
  cell.append(_el('span', 'networks-cell-label', label), input);
  return cell;
}

function _input(type, value = '', extra = {}) {
  const i = _el('input', 'settings-select');
  Object.assign(i, { type, value, spellcheck: false, autocomplete: type === 'password' ? 'new-password' : 'off', ...extra });
  return i;
}

/** Whether a thing is a machine someone could sign in to over SSH. */
export const isMachine = (e) => !!e.at && !['internet', 'site', 'cloud', 'service', 'phone', 'printer', 'camera'].includes(e.shown_kind)
  && !(e.inside && !e.address);

/** The form under *Let Apollo in*: the key it showed, the login, root lines. */
export function wayInForm(e, logins, { took, cancel }) {
  const box = _el('div', 'infra-way-in');
  const port = _input('number', '22', { min: 1, max: 65535 });
  port.classList.add('infra-port');
  const say = _el('p', 'infra-hint');
  say.setAttribute('role', 'status');
  const next = _el('div', 'infra-way-in-next');

  const look = async () => {
    say.textContent = `Asking ${e.at} for its key…`;
    next.replaceChildren();
    const r = await Store.ask('POST', `/api/infrastructure/${encodeURIComponent(e.id)}/way-in/look`, { port: Number(port.value) || 22 });
    if (!r.ok) { say.textContent = r.sentence; return; }
    say.textContent = '';
    ask(r.data);
  };

  const ask = ({ keys, elevate: may, any_root: anyRoot, root_reads: rootReads }) => {
    const key = keys.find((k) => k.key.startsWith('ssh-ed25519')) || keys[0];
    const shown = _el('p', 'infra-way-in-key');
    shown.append('It showed this key: ', _el('code', '', key.fingerprint),
      '. On the machine itself, this prints the same: ', _el('code', '', 'ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub'));
    const pick = _el('select', 'settings-select');
    pick.append(new Option('Type one, used once and not kept', ''), ...logins.map((l) => new Option(l.label, l.id, false, !!e.login && e.login.id === l.id)));
    const user = _input('text');
    const secret = _input('password');
    const typed = _el('div', 'infra-form-line');
    typed.append(_field('User name', user), _field('Password', secret));
    const which = () => { typed.hidden = !!pick.value; };
    pick.addEventListener('change', which);
    which();
    const root = _el('textarea', 'settings-select infra-way-in-root');
    root.rows = 3;
    root.spellcheck = false;
    root.value = may.join('\n');
    root.placeholder = '/usr/bin/systemctl restart nginx';
    const any = _el('input');
    Object.assign(any, { type: 'checkbox', checked: anyRoot });
    const all = _el('label', 'hosts-check');
    all.append(any, _el('span', '', 'Any command, in a plan I approve'));
    const reads = _el('input');
    Object.assign(reads, { type: 'checkbox', checked: !!rootReads });
    const seeAll = _el('label', 'hosts-check');
    seeAll.append(reads, _el('span', '', 'Its questions may read what only root can (firewall rules, disk health). They never change anything.'));
    const more = _el('details', 'infra-more');
    more.open = anyRoot || !!may.length;
    more.append(_el('summary', '', 'What it may run as root'),
      _el('p', 'infra-hint', 'One command a line, by its full path. Without any, Apollo changes only what an ordinary account can. Each still waits for your yes.'), root, all,
      _el('p', 'infra-hint', 'With this on, a plan can do anything to this machine once you press Go, so read it first. Fixes and Autopilot still keep to the list.'));
    const go = _btn('This is my machine. Let Apollo in', async () => {
      go.disabled = true;
      say.textContent = `Signing in to ${e.name} once and setting it up. This takes up to a minute…`;
      const body = { key: key.key, port: Number(port.value) || 22, any_root: any.checked, root_reads: reads.checked, elevate: root.value.split('\n').map((l) => l.trim()).filter(Boolean) };
      if (pick.value) body.item = pick.value;
      else Object.assign(body, { username: user.value.trim(), secret: secret.value });
      secret.value = '';
      const r = await Store.ask('POST', `/api/infrastructure/${encodeURIComponent(e.id)}/way-in`, body);
      go.disabled = false;
      if (!r.ok) { say.textContent = r.sentence; return; }
      took(r);
    }, 'active');
    next.replaceChildren(shown, _field('Sign in once with', pick), typed, seeAll, more, go,
      _el('p', 'infra-hint', 'It makes two accounts for Pantheon there: one that only looks, one that runs a command you said yes to. After this Apollo never uses your login again: it comes in with a certificate made for each call.'));
  };

  const line = _el('div', 'infra-form-line');
  line.append(_field('SSH port', port), _btn('Look again', look), _btn('Cancel', cancel));
  box.append(line, say, next);
  look();
  return box;
}

/** What certificate a thing's page shows, and *Trust it* when this machine
 *  knows nobody who signed it. */
export async function certificate(e, box) {
  box.replaceChildren(_el('span', 'infra-hint', 'Looking at its certificate…'));
  const r = await Store.ask('POST', `/api/vault/mine/items/${encodeURIComponent(e.login.id)}/test`);
  const got = r.ok && (r.data.results || []).find((x) => x.origin === e.url);
  const c = got && got.cert;
  if (!c) { box.replaceChildren(_el('span', '', r.ok ? `It showed none: ${(got && (got.tls_error || got.http_error)) || 'no answer'}.` : r.sentence)); return; }
  const trusted = c.pinned || c.trusted;
  box.replaceChildren(_el('span', '', c.pinned ? 'Trusted: the one you said yes to.' : c.trusted ? 'Trusted.'
    : `${c.changed ? 'Not the one you trusted. ' : ''}Signed by nobody this machine knows${c.self_signed ? ' (by itself, as home and office gear usually is)' : ''}: ${c.sha256}`));
  if (trusted) return;
  box.append(_btn('Trust this one', async () => {
    const u = await Store.ask('POST', `/api/vault/mine/items/${encodeURIComponent(e.login.id)}/pin`, { origin: e.url, sha256: c.sha256 });
    if (u.ok) certificate(e, box);
    else box.replaceChildren(_el('span', '', u.sentence));
  }));
}

export default { certificate, isMachine, wayInForm };
