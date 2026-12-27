// SPDX-License-Identifier: AGPL-3.0-or-later
//
// `B3040`. What a card's plan lacks and the person in front of it may give: root on
// a machine for that plan, a way in, a login, the vault. Drawn on the same card as
// the plan and given with the same press, so there is one yes and not two.
//
// Every word of an ask is the server's (`src/access_asks.py`), read from its own copy of
// the card; a page sends only which login to sign in with, and a password, which goes
// to `POST /api/access/{id}` and nowhere else. Text nodes only: it is a consent card.

import * as Store from './infraStore.js';

function _el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null && text !== '') n.textContent = String(text);
  return n;
}

function _field(label, input) {
  const cell = _el('label', 'networks-cell');
  cell.append(_el('span', 'networks-cell-label', label), input);
  return cell;
}

function _input(type, label, extra = {}) {
  const i = _el('input', 'settings-select');
  Object.assign(i, { type, spellcheck: false, autocomplete: type === 'password' ? 'new-password' : 'off', ...extra });
  i.setAttribute('aria-label', label);
  return i;
}

function _check(label, on = false) {
  const box = _el('input');
  Object.assign(box, { type: 'checkbox', checked: on });
  const row = _el('label', 'hosts-check');
  row.append(box, _el('span', '', label));
  return { box, row };
}

const _list = (v) => (Array.isArray(v) ? v : []);
const MACHINE = ['root', 'gate', 'way_in'];

/** What a card's summary asks for, or an empty list. */
export const asksOf = (summary) => _list(summary && summary.asks);

/** One machine: how to sign in to it this once, and whether it is for good. */
function _machine(ask, items) {
  const box = _el('div', 'access-machine');
  let key = null;
  let mine = null;
  const port = _input('number', 'SSH port', { value: '22', min: 1, max: 65535 });
  if (ask.kind === 'way_in') {
    port.classList.add('infra-port');
    const said = _el('p', 'infra-way-in-key', `Asking ${ask.at} for its key…`);
    said.setAttribute('role', 'status');
    mine = _check('That is my machine.');
    mine.row.hidden = true;
    const look = async () => {
      key = null;
      mine.row.hidden = true;
      mine.box.checked = false;
      said.replaceChildren(`Asking ${ask.at} for its key…`);
      const r = await Store.ask('POST', `/api/infrastructure/${encodeURIComponent(ask.id)}/way-in/look`, { port: Number(port.value) || 22 });
      const got = r.ok && (r.data.keys.find((k) => k.key.startsWith('ssh-ed25519')) || r.data.keys[0]);
      if (!got) { said.replaceChildren(r.ok ? `${ask.on} showed no key.` : r.sentence); return; }
      key = got.key;
      said.replaceChildren(`${ask.on} showed this key: `, _el('code', '', got.fingerprint), '. On the machine itself, this prints the same: ',
        _el('code', '', 'ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub'));
      mine.row.hidden = false;
    };
    port.addEventListener('change', look);
    look();
    box.append(_field('SSH port', port), said, mine.row);
  }
  const pick = _el('select', 'settings-select');
  pick.setAttribute('aria-label', `Sign in to ${ask.on} once with`);
  const known = ask.login && ask.login.id;
  if (known) pick.append(new Option(ask.login.label, known, true, true));
  pick.append(new Option('Type one, used once and not kept', ''));
  const user = _input('text', `User name on ${ask.on}`, { placeholder: 'root' });
  const secret = _input('password', `Password on ${ask.on}`);
  const typed = _el('div', 'infra-form-line');
  typed.append(_field('User name', user), _field('Password', secret));
  const which = () => { typed.hidden = !!pick.value; };
  pick.addEventListener('change', which);
  which();
  items.then((all) => {
    all.filter((i) => ['login', 'key'].includes(i.kind) && i.id !== known).forEach((i) => pick.append(new Option(i.label, i.id)));
  });
  const who = _field(`Sign in to ${ask.on} once with`, pick);
  box.append(who, typed);
  const always = ask.always ? _check(ask.always) : null;
  if (always) box.append(always.row);
  let first = null;         // the machine whose login this one uses too
  const login = () => (first ? first.login() : pick.value ? { item: pick.value } : { username: user.value.trim(), secret: secret.value });
  return {
    box,
    login,
    known: known || '',
    /** The login of another machine on the card, or its own again with null. */
    like: (other) => { first = other; who.hidden = !!other; if (other) typed.hidden = true; else which(); },
    read: () => ({
      ...login(),
      ...(always && always.box.checked ? { always: true } : {}),
      ...(mine && mine.box.checked && key ? { key, port: Number(port.value) || 22 } : {}),
    }),
    clear: () => { secret.value = ''; },
  };
}

function _form(id, asks) {
  const box = _el('section', 'access-ask');
  box.setAttribute('aria-label', 'More access');
  box.append(_el('p', 'access-ask-h', 'It needs more access than it has'));
  const items = asks.some((a) => MACHINE.includes(a.kind))
    ? Store.ask('GET', '/api/vault/mine').then((r) => (r.ok ? _list(r.data.items) : [])) : Promise.resolve([]);
  const machines = new Map();
  let password = null;
  asks.forEach((a) => {
    const one = _el('div', 'access-ask-one');
    one.append(_el('p', 'access-ask-wants', a.wants));
    if (a.allows) one.append(_el('p', 'access-ask-allows', a.allows));
    if (_list(a.commands).length) {
      const all = _el('details', 'access-ask-lines');
      all.append(_el('summary', '', a.commands.length > 1 ? `The ${a.commands.length} commands` : 'The command'));
      // What an earlier step fills in is one plain id, so it is drawn as a gap.
      a.commands.forEach((parts) => all.append(_el('code', '', _list(parts).join('…'))));
      one.append(all);
    }
    if (MACHINE.includes(a.kind)) {
      const m = _machine(a, items);
      machines.set(a.on, m);
      one.append(m.box);
    }
    if (a.kind === 'vault') {
      password = _input('password', 'Your Pantheon password', { autocomplete: 'current-password' });
      one.append(_field('Your Pantheon password', password));
    }
    box.append(one);
  });
  if (machines.size > 1) {
    const [head, ...rest] = machines.values();
    const same = _check(`Use this login on all ${machines.size} machines`, rest.every((m) => m.known === head.known));
    const tell = () => rest.forEach((m) => m.like(same.box.checked ? head : null));
    same.box.addEventListener('change', tell);
    tell();
    head.box.append(same.row);
  }
  const say = _el('p', 'access-ask-say', machines.size ? 'It signs in once with that, to set this up. Apollo never sees the login.' : '');
  say.setAttribute('role', 'status');
  box.append(say);

  let given = false;
  let going = null;
  const send = async () => {
    say.classList.remove('access-ask-no');
    say.textContent = machines.size ? 'Signing in once and setting it up. This takes up to a minute…' : 'Allowing it…';
    const body = { machines: Object.fromEntries([...machines].map(([on, m]) => [on, m.read()])) };
    if (password) body.password = password.value;
    const r = await Store.ask('POST', `/api/access/${encodeURIComponent(id)}`, body);
    machines.forEach((m) => m.clear());
    if (password) password.value = '';
    if (r.ok) {
      given = true;
      _forms.forEach((f, key) => { if (f === form) _forms.delete(key); });
      say.textContent = 'Allowed.';
      return true;
    }
    say.classList.add('access-ask-no');
    say.textContent = r.sentence;
    return false;
  };
  /** Gives what is asked; whether it was given. A no says why on the card, which stays. */
  const give = () => {
    if (given) return Promise.resolve(true);
    going = going || send().finally(() => { going = null; });
    return going;
  };
  const form = { el: box, give };
  return form;
}

// A list that is drawn again keeps the form it had, with what was typed in it.
const _forms = new Map();

/** The form for what the card `id` asks for: `{el, give}`, or null when it asks nothing.
 *  `where` names a list that draws itself again and again. */
export function accessAsk(id, summary, where = '') {
  const asks = asksOf(summary);
  if (!id || !asks.length) return null;
  if (!where) return _form(id, asks);
  const key = `${where} ${id}`;
  if (!_forms.has(key)) {
    if (_forms.size > 30) _forms.delete(_forms.keys().next().value);
    _forms.set(key, _form(id, asks));
  }
  return _forms.get(key);
}

/** Before a card's answer is sent: true once what it asks for is given, and at once for a
 *  no. A card that asks for nothing has no form, and its answer doesn't come by here. */
export async function givenFirst(form, decision) {
  return decision === 'deny' || form.give();
}

export default { accessAsk, asksOf, givenFirst };
