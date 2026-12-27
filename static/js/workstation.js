// SPDX-License-Identifier: AGPL-3.0-or-later
//
// `P20-02`. The Workstation panel (`D-2026-09-30-03`).
//
// Two cards, two audiences. The first is for anyone signed in and says what the
// server says: is it on, may I use it, does it answer right now and what it
// said, my account and whether my home was there — and, for a person who may
// use it, *Reset my workstation*, behind a confirmation. The second is the
// admin's settings, and it is drawn only from a status answer that carries
// `settings`; the server decides who gets one (`routes/workstation_routes.py`).
//
// **Every rule lives in Python.** Which state the workstation is in, the
// sentence for it, which layer the address and the token came from, and what a
// valid address looks like are all answered by `src/workstation_access.py`; this
// file puts them on the screen. The choices in the two selects come from the
// protocol through the same answer (`settings.backends`, `settings.network_modes`)
// so a mode the protocol adds is offered without an edit here — only its words
// are written below, and a value with no words is shown as itself.
//
// **The token is never read back.** The status answer does not carry it — only
// `token_present` and `token_source` — and the field it can be pasted into is
// cleared after every save, which is `netagent`'s rule in `networks.js` for the
// same reason: re-populating a secret field from a GET is how a masked value is
// written back over the real one.

import uiModule from './ui.js';
import { esc } from './util/escapeHtml.js';
import { invalidateSettings } from './appConfig.js';

const $ = (id) => document.getElementById(id);

// Words for the protocol's values. Keyed by value; the values themselves come
// from the server.
const BACKEND_WORDS = {
  // `D-2026-10-25-04` §4: the shipped choice.
  auto: {
    label: 'Automatic',
    says: 'A virtual machine per person where this install has one running on KVM — each '
      + 'person’s machine is their own, root included; otherwise the container, with sudo off.',
  },
  container: {
    label: 'Container beside Pantheon',
    says: 'An Ubuntu container beside Pantheon, started by the workstation overlay. '
      + 'People are kept apart by Unix accounts inside it.',
  },
  vm: {
    label: 'Virtual machine',
    says: 'An Ubuntu virtual machine — a stronger wall between people than accounts in one container.',
  },
  remote: {
    label: 'Another machine',
    says: 'Another machine running the workstation daemon, at the address above.',
  },
};

// `B981`. What `sudo` reaches depends on the kind of machine. In the container
// people are Unix accounts in one machine, so root in it reads every home — the
// sentence the page ships with beside the switch (`index.html`, `#ws-sudo-why`),
// said there once and kept for any kind without words of its own. On the VM
// backend each person has a machine of their own, and root in one found no trace
// of another's home (measured in `P20-07`). Another machine is wherever the
// daemon runs, and root there is root there. Keyed by `machineKind`.
const SUDO_WORDS = {
  vm: 'With sudo on, an agent can install software in its own person’s machine. Other '
    + 'people’s machines are separate: it cannot reach their homes.',
  remote: 'With sudo on, an agent can install software on that machine — and can read other '
    + 'people’s workstation homes and anything else on it.',
};

const NETWORK_WORDS = {
  full: {
    label: 'Internet and local network',
    says: 'The internet and your local network. Something an agent reads could steer it '
      + 'to devices on your LAN.',
  },
  internet: {
    label: 'Internet only',
    says: 'The internet, but not your local network.',
  },
  none: {
    label: 'No network',
    says: 'No network at all. Installing software from the internet will fail.',
  },
};

// `P20-06`. Said beside the network mode: whether the choice is in force, who
// holds it, and whether an agent using sudo can lift it — one sentence per state
// the server works out (`workstation_access.network_view`), never a claim the
// system does not keep. `{held}` is the mode actually in force.
const NETWORK_STATE_WORDS = {
  unrestricted: '',
  enforced: 'Enforced outside the workstation, so it holds even for an agent using sudo.',
  enforced_sudo_off: 'Enforced for workstation accounts. It holds while sudo is off.',
  liftable: 'Enforced only while sudo is off — and sudo is on, so an agent can lift it.',
  needs_recreate: 'Not enforced: this workstation was started without its network gate. '
    + 'Recreate it with the current workstation overlay (docker compose up -d) to enforce it.',
  not_enforced: 'Not enforced: this workstation cannot hold a network mode, so it has '
    + 'whatever network its machine gives it.',
  pending: 'Not in force yet: the workstation is still held at “{held}”.',
  unknown: 'Whether it is in force is checked when the workstation answers.',
};

/** The sentence for one `network_view` answer, or '' when there is nothing to
 *  add to the mode's own words. */
function networkStateSentence(view) {
  if (!view || !view.state) return NETWORK_STATE_WORDS.unknown;
  const words = NETWORK_STATE_WORDS[view.state];
  if (words === undefined) return '';
  const held = NETWORK_WORDS[view.in_force] ? NETWORK_WORDS[view.in_force].label : view.in_force;
  return words.replace('{held}', held || '');
}

const URL_SOURCE_WORDS = {
  setting: 'set here',
  environment: 'set by the workstation overlay (PANTHEON_WORKSTATION_URL)',
};

const TOKEN_SOURCE_WORDS = {
  setting: 'Present — set here.',
  environment: 'Present — from PANTHEON_WORKSTATION_TOKEN.',
  pairing: 'Present — read from the pairing volume the workstation shares with Pantheon.',
  // `COPY-U-43` (P23-03): one line each, the same facts.
  none: 'None yet. Read from the pairing volume when the workstation starts. For a remote '
    + 'one, set PANTHEON_WORKSTATION_TOKEN on both sides or paste it.',
};

// `B980`. Where the pinned certificate came from, said beside its fingerprint.
const PIN_SOURCE_WORDS = {
  setting: 'set here',
  environment: 'from PANTHEON_WORKSTATION_CERT_SHA256',
};
const PIN_NONE_WORDS = 'None: an https:// address is checked against the system\'s trusted '
  + 'certificates. For one workstation/install.py set up, paste the fingerprint it printed.';

const HOME_WORDS = {
  kept: 'kept from before',
  made_now: 'made just now',
};

// `B959` (`P20-07`): the status looks without making, so a person who has never
// used the workstation has no home yet — and is told when one appears.
const HOME_NONE_WORDS = 'no home yet — it is made the first time you or your agent work there';

// `P20-07`: what the machine under a workstation is, from the daemon's own
// look (`health.machine`). Said only where it changes what a person expects.
const ACCEL_WORDS = {
  kvm: 'hardware-accelerated (KVM)',
  tcg: 'emulated without KVM — slow',
};
const IMAGE_WORDS = {
  preparing: 'preparing the machine image (first start)',
  waiting: 'the machine image is made when the workstation is first turned on',
  failed: 'the machine image could not be prepared',
};

// `B979`: on the VM backend, a machine nobody has used for a while is powered
// off (its disk kept) and the host caps how many run. Said beside the daemon's
// facts, and to a person whose own machine is off.
const YOUR_MACHINE_WORDS = {
  stopped: 'your machine is off — it starts when you or your agent next work there',
};

function minutes(seconds) {
  const n = Math.max(1, Math.round(seconds / 60));
  return n === 1 ? '1 minute' : `${n} minutes`;
}

/** `health.machines` as words: how many run, of how many, and when one stops. */
function describeMachines(machines) {
  if (!machines || typeof machines.running !== 'number') return [];
  const parts = [];
  const what = machines.running === 1 && typeof machines.max_running !== 'number'
    ? 'machine' : 'machines';
  parts.push(typeof machines.max_running === 'number'
    ? `${machines.running} of ${machines.max_running} ${what} running`
    : `${machines.running} ${what} running`);
  if (typeof machines.idle_stop_s === 'number') {
    parts.push(`a machine stops after ${minutes(machines.idle_stop_s)} unused`);
  }
  return parts;
}

let _status = null;
let _wired = false;

function show(node, on) {
  if (node) node.hidden = !on;
}

function say(id, text, ok) {
  const out = $(id);
  if (!out) return;
  out.textContent = text || '';
  out.classList.toggle('networks-probe-hit', !!ok);
  out.hidden = !text;
}

/** The daemon's own answer as one line: what it is and how it is set. */
function describeDaemon(daemon) {
  if (!daemon) return '';
  const parts = [];
  // `B1747`: which system answered, in its own words (its /etc/os-release).
  if (daemon.system && daemon.system.name) parts.push(daemon.system.name);
  if (daemon.backend) {
    const words = BACKEND_WORDS[daemon.backend];
    parts.push(words ? words.label : daemon.backend);
  }
  if (daemon.protocol !== undefined) parts.push(`protocol ${daemon.protocol}`);
  if (daemon.version) parts.push(`daemon ${daemon.version}`);
  if (typeof daemon.sudo === 'boolean') parts.push(daemon.sudo ? 'sudo on' : 'sudo off');
  if (daemon.network) {
    const words = NETWORK_WORDS[daemon.network];
    parts.push(`network: ${words ? words.label.toLowerCase() : daemon.network}`);
  }
  if (Array.isArray(daemon.screen) && daemon.screen.length === 2) {
    parts.push(`screen ${daemon.screen[0]}×${daemon.screen[1]}`);
  }
  if (typeof daemon.accounts === 'number') {
    parts.push(daemon.accounts === 1 ? '1 account' : `${daemon.accounts} accounts`);
  }
  const machine = daemon.machine;
  if (machine && typeof machine === 'object') {
    if (ACCEL_WORDS[machine.accel]) parts.push(ACCEL_WORDS[machine.accel]);
    if (IMAGE_WORDS[machine.image]) parts.push(IMAGE_WORDS[machine.image]);
  }
  parts.push(...describeMachines(daemon.machines));  // `B979`
  return parts.join(' · ');
}

// ── `B1747`: which system ─────────────────────────────────────────────────────

/** The System picker: every system, the ones this stack does not run marked
 *  so, and under it what the person gets and — for one that is not running —
 *  what an admin does to start it. Hidden for a person who may not use it. */
function renderSystem(view) {
  const row = $('ws-system-row');
  const why = $('ws-system-why');
  const select = $('ws-system');
  show(row, !!view);
  if (!view) { show(why, false); return; }
  if (select) {
    select.textContent = '';
    for (const sys of view.systems || []) {
      const opt = document.createElement('option');
      opt.value = sys.id;
      opt.textContent = sys.runs || sys.id === 'ubuntu' ? sys.name : `${sys.name} (not running)`;
      select.appendChild(opt);
    }
    select.value = view.chosen;
  }
  if (why) {
    const named = (id) => ((view.systems || []).find((s) => s.id === id) || {}).name || id;
    let line = '';
    if (view.chosen !== view.in_use) {
      const picked = (view.systems || []).find((s) => s.id === view.chosen) || {};
      line = `${named(view.chosen)} is not running on this server, so you are on ${named(view.in_use)}.`;
      if (picked.how) line += ` An admin starts it: ${picked.how}`;
    } else if (view.in_use !== 'ubuntu') {
      line = `Your agent works in ${named(view.in_use)}. Your files there are separate from your Ubuntu ones.`;
    }
    why.textContent = line;
    show(why, !!line);
  }
}

async function chooseSystem(system) {
  try {
    const res = await fetch('/api/prefs/workstation_system', {
      method: 'PUT', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ value: system }),
    });
    if (!res.ok) { say('ws-result', await readError(res), false); return; }
  } catch (_) {
    say('ws-result', 'Pantheon did not answer. Try again.', false);
    return;
  }
  say('ws-result', '', true);
  await load();
}

function describeYou(you) {
  if (!you || !you.account) return '';
  let line = `Your account: ${you.account}`;
  if (you.home_state === 'none') return `${line} · ${HOME_NONE_WORDS}`;
  if (you.home) {
    const when = HOME_WORDS[you.home_state];
    line += ` · home ${you.home}${when ? ` (${when})` : ''}`;
  }
  if (YOUR_MACHINE_WORDS[you.machine]) line += ` · ${YOUR_MACHINE_WORDS[you.machine]}`;  // `B979`
  return line;
}

/** The first card, from one status answer. */
function render(status) {
  _status = status;
  const box = $('ws-status');
  if (box) box.dataset.state = status.state || 'unknown';
  const text = $('ws-status-text');
  if (text) text.textContent = status.sentence || '';

  // What the daemon said, when it answered. When a probe failed and the
  // headline is not already that failure (an admin's check of a workstation
  // that is switched off), the failure goes here instead, in its own words.
  const facts = $('ws-facts');
  if (facts) {
    let line = describeDaemon(status.daemon);
    if (!line && status.error && status.state !== 'down') line = status.error.message || '';
    facts.textContent = line;
    show(facts, !!line);
  }

  const you = $('ws-you');
  if (you) {
    const line = describeYou(status.you);
    you.textContent = line;
    show(you, !!line);
  }

  renderSystem(status.may_use ? status.system : null);  // `B1747`

  show($('ws-check'), !!status.is_admin);
  // Only for a person who may use it and only while it answers: a reset of a
  // workstation that is down would fail, and a button that cannot work is a
  // control left dangling (`Law 15`).
  show($('ws-reset'), !!status.may_use && status.state === 'up');
  // `P20-05`. The window onto the screen, on the same terms. It is a
  // `[data-open-workstation-screen]` door, answered by `workstationScreen.js`.
  show($('ws-open-screen'), !!status.may_use && status.state === 'up');
  // `B1725`, `B1733`: Computer Use and the starting point, for a person who
  // may use it — the starting point only while it answers.
  if (status.may_use) loadComputerUse(); else renderComputerUse(null);
  if (status.may_use && status.state === 'up') loadStartingPoint(); else renderStartingPoint(null);
  // Only a workstation that gives each person a machine of their own has
  // processors to choose (`daemon.cpus_max`); no call is made to any other.
  const ownMachines = !!(status.daemon && typeof status.daemon.cpus_max === 'number');
  if (status.may_use && status.state === 'up' && ownMachines) loadCpus(); else renderCpus(null);

  show($('ws-admin'), !!status.settings);
}

/** One status answer, everywhere it goes: the first card, and for an admin
 *  the controls and the sentences under them. */
// While the VM host makes its machine image (the first time the workstation is
// switched on), the panel asks again on its own, so "ready" arrives without a
// click. Only while the panel is on screen.
const IMAGE_POLL_MS = 20000;
let _imageTimer = null;

function _pollWhilePreparing(status) {
  if (_imageTimer) { clearTimeout(_imageTimer); _imageTimer = null; }
  const image = status && status.daemon && status.daemon.machine && status.daemon.machine.image;
  if (image !== 'preparing' && image !== 'waiting') return;
  const onScreen = () => { const panel = $('ws-status'); return !!(panel && panel.offsetParent) && !document.hidden; };
  if (!onScreen()) return;
  _imageTimer = setTimeout(() => {
    _imageTimer = null;
    if (onScreen()) load();
  }, IMAGE_POLL_MS);
}

function apply(status) {
  render(status);
  if (status.settings) {
    fillSettings(status.settings);
    renderEffects(status.settings, status.daemon, status.network);
  }
  _pollWhilePreparing(status);
  return status;
}

function fillSelect(select, values, words, current) {
  if (!select) return;
  select.textContent = '';
  for (const value of values || []) {
    const opt = document.createElement('option');
    opt.value = value;
    opt.textContent = words[value] ? words[value].label : value;
    if (value === current) opt.selected = true;
    select.appendChild(opt);
  }
  select.value = current;
}

/** The admin's controls, set to what is stored. The token field is never set. */
function fillSettings(settings) {
  if (!settings) return;
  if ($('ws-enabled')) $('ws-enabled').checked = !!settings.enabled;
  if ($('ws-sudo')) $('ws-sudo').checked = !!settings.sudo;
  if ($('ws-route-tools')) $('ws-route-tools').checked = !!settings.route_tools;
  if ($('ws-lan-reach')) $('ws-lan-reach').checked = settings.lan_reach !== false;  // `P16-20`, default on
  if ($('ws-commands-only')) $('ws-commands-only').checked = settings.commands_only === true;  // `B2502`, default off
  // `SET-M-13` (P23-03): what the admin typed and has not saved yet is kept —
  // a re-read on reopen or a status poll emptied the field without a word.
  if ($('ws-url') && !_typed($('ws-url'))) $('ws-url').value = settings.url_setting || '';
  // `B980`: shown, unlike the token — a certificate's fingerprint is no secret.
  if ($('ws-tls-pin') && !_typed($('ws-tls-pin'))) $('ws-tls-pin').value = settings.tls_pin_setting || '';
  fillSelect($('ws-backend'), settings.backends, BACKEND_WORDS, settings.backend);
  fillSelect($('ws-network'), settings.network_modes, NETWORK_WORDS, settings.network);
}

/** The sentences under the admin's controls — what each choice means now. */
function renderEffects(settings, daemon, network) {
  const url = $('ws-url-effect');
  if (url) {
    const where = URL_SOURCE_WORDS[settings.url_source];
    url.textContent = settings.url
      ? `In effect: ${settings.url} — ${where || settings.url_source}.`
      : 'No address yet. Filled in by the workstation overlay, or type one.';
  }
  const token = $('ws-token-effect');
  if (token) {
    token.textContent = TOKEN_SOURCE_WORDS[settings.token_present ? settings.token_source : 'none']
      || TOKEN_SOURCE_WORDS.none;
  }
  show($('ws-forget-token'), settings.token_source === 'setting');
  const pin = $('ws-tls-pin-effect');
  if (pin) {
    const where = PIN_SOURCE_WORDS[settings.tls_pin_source];
    pin.textContent = settings.tls_pin
      ? `Pinned: ${settings.tls_pin} — ${where || settings.tls_pin_source}.`
      : PIN_NONE_WORDS;
  }

  const backend = $('ws-backend-effect');
  if (backend) {
    const chosen = $('ws-backend') ? $('ws-backend').value || settings.backend : settings.backend;
    let line = BACKEND_WORDS[chosen] ? BACKEND_WORDS[chosen].says : '';
    // The daemon says what it is; when that is not what the setting says, the
    // admin is told rather than left to wonder which one is true.
    if (daemon && daemon.backend && daemon.backend !== chosen) {
      const theirs = BACKEND_WORDS[daemon.backend] ? BACKEND_WORDS[daemon.backend].label : daemon.backend;
      line += `${line ? ' ' : ''}The workstation that answered says it is: ${theirs.toLowerCase()}.`;
    }
    backend.textContent = line;
  }

  renderSudo(settings, daemon);
  renderRecreate(settings, daemon);
  renderMemory(settings, daemon);
  renderCpusPool(settings, daemon);
  renderPlacement(settings, daemon);

  const networkEffect = $('ws-network-effect');
  if (networkEffect) {
    const chosen = $('ws-network') ? $('ws-network').value || settings.network : settings.network;
    const words = NETWORK_WORDS[chosen];
    // The state is about the mode the server last pushed; a choice not yet
    // saved has no state of its own to report.
    const view = network && network.chosen === chosen ? network : null;
    // Full restricts nothing, so there is nothing to be in force until a
    // workstation says otherwise.
    const quiet = chosen === 'full' && (!view || view.state === 'unknown');
    const state = quiet ? '' : networkStateSentence(view);
    networkEffect.textContent = `${words ? words.says : chosen}${state ? ` ${state}` : ''}`;
  }
}

// ── the VM workstation's processors ───────────────────────────────────────────
//
// The owner (2026-11-16): *"The CPU setting should be user configurable with
// whatever is available for pantheon to use (admin set)"*. The admin sets the
// pool here (`workstation_vm_cpus_max`); each person chooses their own
// machine's count inside it, above (`/api/workstation/cpus`). A workstation
// that reports no pool has no machines of its own, and neither is shown.

function cpusWords(n) {
  return n === 1 ? '1 processor' : `${n} processors`;
}

function renderCpusPool(settings, daemon) {
  const row = $('ws-vm-cpus-row');
  const select = $('ws-vm-cpus');
  const effect = $('ws-vm-cpus-effect');
  const here = !!(daemon && 'cpus_max_choice' in daemon);
  show(row, here);
  show(effect, here);
  if (!here || !select) return;
  const host = typeof daemon.host_cpus === 'number' ? daemon.host_cpus : null;
  const choice = typeof settings.vm_cpus_max_choice === 'number' ? settings.vm_cpus_max_choice : null;
  const top = Math.min(64, Math.max(host || 0, choice || 0, daemon.cpus_max || 0));
  select.textContent = '';
  const all = document.createElement('option');
  all.value = '';
  all.textContent = host ? `All ${host} of this host's` : "All of this host's";
  select.appendChild(all);
  for (let n = 1; n <= top; n += 1) {
    const opt = document.createElement('option');
    opt.value = String(n);
    opt.textContent = String(n);
    select.appendChild(opt);
  }
  select.value = choice === null ? '' : String(choice);
  if (!effect) return;
  const parts = [`Each person may give their own machine up to ${cpusWords(daemon.cpus_max)}; `
    + `one who chooses none gets ${cpusWords(daemon.cpus_default)}, set by `
    + 'PANTHEON_WORKSTATION_VM_CPUS where Pantheon is started.'];
  if (choice !== null && host && choice > host) {
    parts.push(`This host has ${cpusWords(host)}, so that is the most for now.`);
  }
  parts.push('A machine running with more powers off cleanly and starts within the pool on its '
    + 'next use, its files kept.');
  effect.textContent = parts.join(' ');
}

// ── own machine or the shared one ─────────────────────────────────────────────
//
// The owner (2026-11-17): the admin decides whether each person runs their own
// VM or an account in a shared one. The default is for people who have no
// workstation yet; each person's own row overrides it, and an empty row leaves
// them where their workstation was made. Shown only when the workstation that
// answered is the VM one that reports `placement`.

const PLACEMENT_WORDS = {
  own: 'Own machine',
  shared: 'Shared machine',
};

export function placementPeopleBody(rows) {
  const people = {};
  rows.forEach((row) => { if (row.value) people[row.name] = row.value; });
  return { workstation_vm_placement_people: people };
}

function renderPlacement(settings, daemon) {
  const row = $('ws-vm-placement-row');
  const select = $('ws-vm-placement');
  const effect = $('ws-vm-placement-effect');
  const peopleRow = $('ws-vm-placement-people-row');
  const list = $('ws-vm-placement-people');
  const here = !!(daemon && daemon.placement && typeof daemon.placement === 'object');
  show(row, here);
  show(effect, here);
  show(peopleRow, here);
  if (!here) return;
  const chosen = settings.vm_placement === 'shared' ? 'shared' : 'own';
  if (select) select.value = chosen;
  if (effect) {
    const shared = daemon.placement.shared || {};
    const count = Array.isArray(shared.accounts) ? shared.accounts.length : 0;
    effect.textContent = (chosen === 'shared'
      ? 'People who have no workstation yet get an account on the one machine several people share. '
        + 'Sudo is off there and each person sees only their own home, projects and processes.'
      : 'People who have no workstation yet get a machine of their own.')
      + ` ${count === 1 ? '1 person works' : `${count} people work`} on the shared machine now.`
      + ' Changing this moves nobody who already has a workstation; choose them below.';
  }
  if (!list) return;
  list.textContent = '';
  const people = Array.isArray(settings.vm_people) ? settings.vm_people : [];
  const picks = [];
  people.forEach((person) => {
    const line = document.createElement('div');
    line.className = 'ws-placement-person';
    const name = document.createElement('label');
    name.textContent = person.name;
    const pick = document.createElement('select');
    pick.className = 'settings-select';
    pick.dataset.person = person.name;
    pick.id = `ws-vm-placement-${person.account}`;
    name.htmlFor = pick.id;
    const now = person.where ? PLACEMENT_WORDS[person.where].toLowerCase() : 'none yet';
    [['', `Leave it (now: ${now})`],
      ['own', PLACEMENT_WORDS.own], ['shared', PLACEMENT_WORDS.shared]].forEach(([value, words]) => {
      const opt = document.createElement('option');
      opt.value = value;
      opt.textContent = words;
      pick.appendChild(opt);
    });
    pick.value = person.choice || '';
    picks.push(pick);
    // The whole list goes, so one person's row never drops another's.
    pick.addEventListener('change', () => {
      save(placementPeopleBody(picks.map((n) => ({ name: n.dataset.person, value: n.value }))));
    });
    line.appendChild(name);
    line.appendChild(pick);
    list.appendChild(line);
  });
}

// ── images of your own ───────────────────────────────────────────────────────
//
// The owner (2026-12-10): *"Direct image upload, and the link. For admin
// controls, admin only. Admins provide the image to the backend."* An admin
// gives the VM workstation an operating-system image — by uploading the file
// or by a link Pantheon fetches — and chooses who runs one. Everything here is
// drawn from `GET /api/workstation/own-images` (`src/workstation_own_images.py`):
// the section's body only when that answer says the workstation takes images,
// otherwise the one sentence it gives. The upload is the file itself as the
// request body (an XHR, for its progress), never a form the server would parse.

const OWN_IMAGE_ABOUT = 'Each image boots on a throwaway disk: nothing a person does in it is '
  + 'kept after it powers off. Pantheon sees its screen and uses its keyboard and mouse, '
  + 'nothing else.';
const OWN_IMAGE_DESKTOP = 'Pantheon’s desktop';
const OWN_IMAGE_CAPS = [4, 8, 16, 32, 64, 128];
const OWN_IMAGE_JOB_WORDS = {
  fetching: 'Fetching',
  sending: 'Giving it to the workstation',
  done: 'Added',
  failed: 'Not added',
};
const OWN_IMAGE_POLL_MS = 3000;
let _ownImages = null;
let _ownImageTimer = null;

function gb(bytes) {
  return typeof bytes === 'number' ? `${(bytes / 1e9).toFixed(1)} GB` : '';
}

/** `{ workstation_own_image_people }` from each person's select. */
export function ownImagePeopleBody(rows) {
  const people = {};
  rows.forEach((row) => { if (row.value) people[row.name] = row.value; });
  return { workstation_own_image_people: people };
}

/** One line for a link job: what it is doing, how far, or how it ended. */
export function ownImageJobLine(job) {
  if (!job) return '';
  const words = OWN_IMAGE_JOB_WORDS[job.state] || job.state;
  if (job.state === 'failed' || job.state === 'done') {
    return `${job.name}: ${job.sentence || words}`;
  }
  const done = job.state === 'sending' ? job.sent : job.bytes;
  const of = typeof job.total === 'number' && job.total > 0 ? ` of ${gb(job.total)}` : '';
  return `${job.name}: ${words.toLowerCase()} from ${job.source} — ${gb(done || 0)}${of}.`;
}

function renderOwnImageList(view) {
  const list = $('ws-own-images-list');
  if (!list) return;
  const rows = (view.images || []).map((image) => {
    const row = document.createElement('div');
    row.className = 'ws-own-image';
    row.dataset.image = image.id;
    const name = document.createElement('span');
    name.className = 'ws-own-image-name';
    name.textContent = image.name;
    const facts = document.createElement('span');
    facts.className = 'ws-own-image-facts';
    const who = (image.people || []).length ? `runs for ${image.people.join(', ')}` : 'nobody runs it yet';
    facts.textContent = `${String(image.format || '').toUpperCase()}, ${gb(image.bytes)} — ${who}`;
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'memory-toolbar-btn';
    remove.textContent = 'Remove';
    remove.dataset.removeImage = image.id;
    remove.addEventListener('click', () => { removeOwnImage(image); });
    row.appendChild(name);
    row.appendChild(facts);
    row.appendChild(remove);
    return row;
  });
  if (!rows.length) {
    const none = document.createElement('div');
    none.className = 'admin-toggle-sub';
    none.textContent = 'No images yet. Upload one or add one from a link below.';
    rows.push(none);
  }
  (view.jobs || []).filter((job) => job.state !== 'done').forEach((job) => {
    const line = document.createElement('div');
    line.className = 'admin-toggle-sub';
    line.dataset.job = job.id;
    line.textContent = ownImageJobLine(job);
    rows.push(line);
  });
  list.replaceChildren(...rows);
}

function renderOwnImagePeople(view) {
  const list = $('ws-own-image-people');
  if (!list) return;
  const chosen = view.people || {};
  const images = view.images || [];
  const picks = [];
  const lines = (view.everyone || []).map((person, i) => {
    const line = document.createElement('div');
    line.className = 'ws-placement-person';
    const name = document.createElement('label');
    name.textContent = person;
    const pick = document.createElement('select');
    pick.className = 'settings-select';
    pick.dataset.person = person;
    pick.id = `ws-own-image-person-${i}`;
    name.htmlFor = pick.id;
    [['', OWN_IMAGE_DESKTOP], ...images.map((image) => [image.id, image.name])].forEach(([value, words]) => {
      const opt = document.createElement('option');
      opt.value = value;
      opt.textContent = words;
      pick.appendChild(opt);
    });
    pick.value = images.some((image) => image.id === chosen[person]) ? chosen[person] : '';
    picks.push(pick);
    // The whole map goes, so one person's choice never drops another's.
    // Read again either way: saved, each image says who runs it now; refused,
    // the selects go back to what is stored.
    pick.addEventListener('change', async () => {
      await save(ownImagePeopleBody(picks.map((n) => ({ name: n.dataset.person, value: n.value }))));
      await loadOwnImages();
    });
    line.appendChild(name);
    line.appendChild(pick);
    return line;
  });
  list.replaceChildren(...lines);
}

function renderOwnImageCap(view) {
  const select = $('ws-own-image-max');
  if (!select) return;
  const current = typeof view.max_gib === 'number' ? view.max_gib : 16;
  const sizes = OWN_IMAGE_CAPS.includes(current) ? OWN_IMAGE_CAPS
    : [...OWN_IMAGE_CAPS, current].sort((a, b) => a - b);
  select.textContent = '';
  sizes.forEach((n) => {
    const opt = document.createElement('option');
    opt.value = String(n);
    opt.textContent = `${n} GiB`;
    select.appendChild(opt);
  });
  select.value = String(current);
  const effect = $('ws-own-image-max-effect');
  if (effect) {
    const free = typeof view.free_bytes === 'number' ? ` The workstation has ${gb(view.free_bytes)} free.` : '';
    effect.textContent = `An image larger than this is refused before any of it is kept.${free}`;
  }
}

/** The section, from one `GET /api/workstation/own-images` answer (or `null`). */
export function renderOwnImages(view) {
  _ownImages = view;
  const box = $('ws-own-images');
  if (!box) return;
  show(box, !!view);
  if (!view) return;
  const why = $('ws-own-images-why');
  if (why) why.textContent = view.available ? (view.assign_error || OWN_IMAGE_ABOUT) : (view.why || '');
  if (why) why.classList.toggle('ws-warn', !!(view.available && view.assign_error));
  show($('ws-own-images-body'), !!view.available);
  if (!view.available) return;
  renderOwnImageList(view);
  renderOwnImagePeople(view);
  renderOwnImageCap(view);
  const running = (view.jobs || []).find((job) => job.state === 'fetching' || job.state === 'sending');
  const last = (view.jobs || [])[0];
  if (running) say('ws-own-image-link-result', ownImageJobLine(running), true);
  else if (last && last.state === 'failed') say('ws-own-image-link-result', ownImageJobLine(last), false);
  _pollOwnImages(!!running);
}

function _pollOwnImages(running) {
  if (_ownImageTimer) { clearTimeout(_ownImageTimer); _ownImageTimer = null; }
  if (!running) return;
  const onScreen = () => { const box = $('ws-own-images'); return !!(box && box.offsetParent) && !document.hidden; };
  if (!onScreen()) return;
  _ownImageTimer = setTimeout(() => {
    _ownImageTimer = null;
    if (onScreen()) loadOwnImages();
  }, OWN_IMAGE_POLL_MS);
}

async function loadOwnImages() {
  try {
    const res = await fetch('/api/workstation/own-images', { credentials: 'same-origin' });
    if (!res.ok) { renderOwnImages(null); return null; }
    const view = await res.json();
    renderOwnImages(view);
    return view;
  } catch (_) {
    renderOwnImages(null);
    return null;
  }
}

async function removeOwnImage(image) {
  const who = (image.people || []).length
    ? ` ${image.people.join(', ')} ${image.people.length === 1 ? 'goes' : 'go'} back to Pantheon’s desktop, `
      + 'and a machine running it is powered off first.'
    : '';
  const message = `${image.name} is taken off the workstation.${who} To use it again, add it again.`;
  let ok = false;
  try {
    ok = uiModule && uiModule.styledConfirm
      ? await uiModule.styledConfirm(message, { title: 'Remove this image?', confirmText: 'Remove', danger: true })
      : window.confirm(`Remove this image?\n\n${message}`);
  } catch (_) { ok = false; }
  if (!ok) return;
  const res = await fetch(`/api/workstation/own-images/${encodeURIComponent(image.id)}`,
    { method: 'DELETE', credentials: 'same-origin' });
  if (res.ok) {
    const body = await res.json().catch(() => ({}));
    invalidateSettings();
    say('ws-own-images-result', body.sentence || 'Removed.', true);
  } else {
    say('ws-own-images-result', await readError(res), false);
  }
  await loadOwnImages();
}

function _ownImageFields(nameId, shaId) {
  return { name: ($(nameId)?.value || '').trim(), sha256: ($(shaId)?.value || '').trim() };
}

function uploadOwnImage() {
  const input = $('ws-own-image-file');
  const file = input && input.files && input.files[0];
  const { name, sha256 } = _ownImageFields('ws-own-image-name', 'ws-own-image-sha');
  if (!file) { say('ws-own-image-upload-result', 'Choose the image file first.', false); return; }
  const label = name || String(file.name || '').replace(/\.(iso|img|raw|qcow2)$/i, '');
  const query = new URLSearchParams({ name: label });
  if (sha256) query.set('sha256', sha256);
  const bar = $('ws-own-image-progress');
  const button = $('ws-own-image-upload');
  if (button) button.disabled = true;
  if (bar) { bar.value = 0; bar.hidden = false; }
  say('ws-own-image-upload-result', `Uploading ${label}…`, true);
  const xhr = new XMLHttpRequest();
  xhr.open('PUT', `/api/workstation/own-images/upload?${query.toString()}`);
  xhr.withCredentials = true;
  xhr.setRequestHeader('Content-Type', 'application/octet-stream');
  xhr.upload.onprogress = (e) => {
    if (!e.lengthComputable || !bar) return;
    bar.value = Math.floor((e.loaded / e.total) * 100);
    // Every byte is with Pantheon; it now checks the image and gives it to
    // the workstation, which takes a while for a large one.
    if (e.loaded === e.total) say('ws-own-image-upload-result', `Checking ${label} and giving it to the workstation…`, true);
  };
  const done = (ok, text) => {
    if (button) button.disabled = false;
    if (bar) bar.hidden = true;
    say('ws-own-image-upload-result', text, ok);
    if (ok) { if (input) input.value = ''; ['ws-own-image-name', 'ws-own-image-sha'].forEach((id) => { if ($(id)) $(id).value = ''; }); }
    loadOwnImages();
  };
  xhr.onload = () => {
    let body = {};
    try { body = JSON.parse(xhr.responseText || '{}'); } catch (_) { body = {}; }
    if (xhr.status >= 200 && xhr.status < 300) done(true, body.sentence || `Added ${label}.`);
    else done(false, body.detail ? String(body.detail) : `Failed (${xhr.status})`);
  };
  xhr.onerror = () => done(false, 'The upload stopped before Pantheon had all of it. Try again.');
  xhr.send(file);
}

async function fetchOwnImage() {
  const url = ($('ws-own-image-url')?.value || '').trim();
  const { name, sha256 } = _ownImageFields('ws-own-image-link-name', 'ws-own-image-link-sha');
  const body = { url, name };
  if (sha256) body.sha256 = sha256;
  const res = await fetch('/api/workstation/own-images/link', {
    method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    say('ws-own-image-link-result', await readError(res), false);
    return;
  }
  const answer = await res.json().catch(() => ({}));
  say('ws-own-image-link-result', answer.sentence || 'Fetching the image.', true);
  ['ws-own-image-url', 'ws-own-image-link-name', 'ws-own-image-link-sha'].forEach((id) => { if ($(id)) $(id).value = ''; });
  await loadOwnImages();
}

/** `{ cpus, cpus_choice, cpus_default, cpus_max, running_cpus, sentence }`, or `null`. */
export async function readCpus() {
  try {
    const res = await fetch('/api/workstation/cpus', { credentials: 'same-origin' });
    if (!res.ok) return null;
    return await res.json();
  } catch (_) { return null; }
}

function renderCpus(state) {
  const row = $('ws-cpus-row');
  const select = $('ws-cpus');
  const why = $('ws-cpus-why');
  const here = !!(state && typeof state.cpus_max === 'number');
  // On the shared machine the count is not theirs to choose: the sentence
  // says so and why, and the choice is not offered.
  const shared = !!(state && state.placement === 'shared');
  show(row, here && !shared);
  show(why, here || shared);
  if (shared) {
    if (why) why.textContent = state.sentence || '';
    return;
  }
  if (!here || !select) return;
  select.textContent = '';
  const auto = document.createElement('option');
  auto.value = '';
  auto.textContent = `Default (${state.cpus_default})`;
  select.appendChild(auto);
  for (let n = 1; n <= state.cpus_max; n += 1) {
    const opt = document.createElement('option');
    opt.value = String(n);
    opt.textContent = String(n);
    select.appendChild(opt);
  }
  select.value = typeof state.cpus_choice === 'number' ? String(state.cpus_choice) : '';
  if (why) why.textContent = state.sentence || '';
}

async function loadCpus() {
  renderCpus(await readCpus());
}

async function chooseCpus(value) {
  const select = $('ws-cpus');
  if (select) select.disabled = true;
  let answer = null;
  try {
    const res = await fetch('/api/workstation/cpus', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ cpus: value === '' ? null : Number(value) }),
    });
    if (res.ok) answer = await res.json();
    else say('ws-result', await readError(res), false);
  } catch (_) {
    say('ws-result', 'Pantheon did not answer. Try again.', false);
  }
  if (select) select.disabled = false;
  renderCpus(answer || await readCpus());
}

// ── the VM workstation's memory ──────────────────────────────────────────────
//
// The owner (2026-11-14): a setting for it in Settings. The size is the
// daemon's to report (`health.memory_*`); a workstation that reports none has
// no machines of its own to size, and the control is not shown.

// What the phone needs of its machine: 8 GiB for Android, 1536 MiB for the
// desktop, and what the guest kernel keeps (`vm.PHONE_ROOM_MEMORY_MIB`).
const ANDROID_ROOM_MIB = 10240;

function memoryWords(mib) {
  if (typeof mib !== 'number') return '';
  return mib % 512 === 0 ? `${mib / 1024} GB` : `${mib} MiB`;
}

function renderMemory(settings, daemon) {
  const row = $('ws-vm-memory-row');
  const select = $('ws-vm-memory');
  const effect = $('ws-vm-memory-effect');
  const here = !!(daemon && 'memory_choice' in daemon);
  show(row, here);
  show(effect, here);
  if (!here || !select) return;
  const choice = typeof settings.vm_memory_choice === 'number' ? settings.vm_memory_choice : null;
  const sizes = Array.isArray(settings.vm_memory_sizes) ? settings.vm_memory_sizes.slice() : [];
  if (choice !== null && !sizes.includes(choice)) sizes.push(choice);
  sizes.sort((a, b) => a - b);
  select.textContent = '';
  const auto = document.createElement('option');
  auto.value = '';
  // Under KVM a machine too small for Android is given its memory only while
  // it runs (`vm.PHONE_ROOM_HOTPLUG_MIB`); the host says how much.
  const room = typeof daemon.phone_room_mib === 'number' ? daemon.phone_room_mib : 0;
  const roomFor = (mib) => (room > 0 && typeof mib === 'number' && mib < ANDROID_ROOM_MIB);
  auto.textContent = roomFor(daemon.memory_default_mib)
    ? `Automatic (${memoryWords(daemon.memory_default_mib)}, plus ${memoryWords(room)} while Android runs)`
    : `Automatic (${memoryWords(daemon.memory_default_mib)} here)`;
  select.appendChild(auto);
  for (const mib of sizes) {
    const opt = document.createElement('option');
    opt.value = String(mib);
    opt.textContent = memoryWords(mib);
    select.appendChild(opt);
  }
  select.value = choice === null ? '' : String(choice);
  if (!effect) return;
  const size = choice === null ? daemon.memory_default_mib : choice;
  const parts = [];
  if (choice === null) {
    parts.push(daemon.memory_default_source === 'env'
      ? `Automatic is ${memoryWords(daemon.memory_default_mib)}, set by `
        + 'PANTHEON_WORKSTATION_VM_MEMORY_MIB where Pantheon is started.'
      : `Automatic is ${memoryWords(daemon.memory_default_mib)}, sized from this host's `
        + `${memoryWords(daemon.host_memory_mib) || 'memory'}.`);
  }
  if (daemon.memory_returns_to_host) {
    parts.push('A machine holds on the host only what it uses: freed memory goes back to the host.');
  }
  parts.push('A running machine powers off cleanly and starts with a new size on its next use, '
    + 'its files kept.');
  if (roomFor(size)) {
    parts.push(`Android's ${memoryWords(room)} is added while Android runs and given back `
      + 'when it stops.');
  } else if (typeof size === 'number' && size < ANDROID_ROOM_MIB) {
    parts.push(`Android needs ${memoryWords(ANDROID_ROOM_MIB)} or more.`);
  }
  effect.textContent = parts.join(' ');
}

/**
 * `B956`. Beside `sudo`: turning it off applies from now on, and what gives a
 * clean system back. For the container, that is recreating it — every home
 * kept — with the command to copy, because Pantheon holds no Docker socket and
 * cannot run it. The command is the server's (`RECREATE_COMMAND`); the kind of
 * machine is what the daemon says it is, or the setting while it has not said.
 */
/** The kind of machine the workstation is: what the daemon that answered says
 *  it is (`health.backend`), else what the admin set while none has. One
 *  answer for every sentence that depends on it (`B956`, `B981`). */
function machineKind(settings, daemon) {
  return (daemon && daemon.backend) || (settings && settings.backend) || '';
}

/** `B981`. The sentence beside the `sudo` switch, for this kind of machine. The
 *  container's — and any kind's without words of its own, the cautious answer —
 *  is the one the page shipped with, kept the first time this runs. */
function renderSudo(settings, daemon) {
  const why = $('ws-sudo-why');
  if (!why) return;
  if (why.dataset.shipped === undefined) why.dataset.shipped = why.textContent;
  why.textContent = SUDO_WORDS[machineKind(settings, daemon)] || why.dataset.shipped;
  // `B1428`: with no answer of the admin's own, sudo is on — the owner
  // (2026-10-31): *"Agents get FULL access."*
  const auto = $('ws-sudo-auto');
  if (auto) {
    const byBackend = settings && settings.sudo_choice === null;
    auto.textContent = byBackend
      ? 'Automatic: on — agents get full access. Turn it off to keep them out of root.'
      : 'Set by an admin.';
    const reset = $('ws-sudo-reset');
    if (reset) reset.hidden = byBackend;
  }
}

function renderRecreate(settings, daemon) {
  const box = $('ws-recreate');
  if (!box) return;
  const kind = machineKind(settings, daemon);
  const command = typeof settings.recreate_command === 'string' ? settings.recreate_command : '';
  const container = kind === 'container' && !!command;
  const why = $('ws-recreate-why');
  if (why) {
    why.textContent = container
      ? 'Recreate the workstation for a clean system — every home and account is kept. '
        + 'Pantheon cannot do this itself; run this where you start Pantheon:'
      : 'For a clean system, rebuild that machine: Pantheon cannot reach past the workstation '
        + 'daemon to do it.';
  }
  const cmd = $('ws-recreate-cmd');
  if (cmd) cmd.textContent = container ? command : '';
  show($('ws-recreate-row'), container);
  show(box, true);
}

async function readError(res) {
  let detail = `Failed (${res.status})`;
  try {
    const body = await res.json();
    if (body && body.detail) detail = String(body.detail);
  } catch (_) { /* a non-JSON error body is still an error; keep the status */ }
  return detail;
}

async function fetchStatus(method) {
  const url = method === 'POST' ? '/api/workstation/check' : '/api/workstation/status';
  const res = await fetch(url, { method, credentials: 'same-origin' });
  if (!res.ok) throw new Error(await readError(res));
  return res.json();
}

function renderUnreachable(e) {
  render({
    state: 'unknown',
    sentence: `Pantheon could not say how the workstation is: ${String((e && e.message) || e)}`,
    may_use: false,
    is_admin: !!(_status && _status.is_admin),
  });
}

/** Ask again, as whoever is looking. */
export async function load() {
  try {
    return apply(await fetchStatus('GET'));
  } catch (e) {
    renderUnreachable(e);
    return null;
  }
}

/** The admin's *Check now*: asks even while it is switched off. */
async function check() {
  say('ws-result', '', false);
  try {
    return apply(await fetchStatus('POST'));
  } catch (e) {
    renderUnreachable(e);
    return null;
  }
}

// ── `B1478`: the workstation's containers, for an admin ─────────────────────

const MACHINE_WORDS = {
  'workstation-net': 'Network gate',
  workstation: 'Workstation',
  'workstation-vm': 'VM host',
};

/** The admin's view of the workstation's containers: each with its state and
 *  Start/Stop/Restart/Logs, or the sentence saying why Pantheon can't act. */
export function renderMachines(view) {
  const box = $('ws-machines');
  if (!box) return;
  box.hidden = !view;
  if (!view) return;
  const rows = (view.containers || []).map((c) => {
    const state = c.health ? `${c.state}, ${c.health}` : c.state;
    const running = c.state === 'running';
    const btn = (action, label, show) => (show
      ? `<button type="button" class="memory-toolbar-btn" data-service="${esc(c.service)}" data-action="${action}">${label}</button>`
      : '');
    return `<div class="ws-machine" data-service="${esc(c.service)}">`
      + `<span class="ws-machine-name">${esc(MACHINE_WORDS[c.service] || c.service)}</span>`
      + `<span class="ws-machine-state">${esc(state)}</span>`
      + btn('start', 'Start', !running) + btn('stop', 'Stop', running)
      + btn('restart', 'Restart', running) + btn('logs', 'Logs', true)
      + '</div>';
  }).join('');
  const sentence = view.sentence ? `<div class="admin-toggle-sub">${esc(view.sentence)}</div>` : '';
  box.innerHTML = rows + sentence;
}

async function loadMachines() {
  try {
    const res = await fetch('/api/workstation/machines', { credentials: 'same-origin' });
    if (!res.ok) { renderMachines(null); return null; }
    const view = await res.json();
    renderMachines(view);
    return view;
  } catch (_) {
    renderMachines(null);
    return null;
  }
}

async function machineAction(service, action) {
  if (action === 'logs') {
    const res = await fetch(`/api/workstation/machines/${encodeURIComponent(service)}/logs?tail=200`,
      { credentials: 'same-origin' });
    const out = $('ws-machine-logs');
    if (!out) return;
    out.hidden = false;
    out.textContent = res.ok ? ((await res.json()).text || '(no output)') : await readError(res);
    return;
  }
  say('ws-admin-result', `${action[0].toUpperCase()}${action.slice(1)}ing ${MACHINE_WORDS[service] || service}…`, true);
  const res = await fetch(`/api/workstation/machines/${encodeURIComponent(service)}/${action}`,
    { method: 'POST', credentials: 'same-origin' });
  say('ws-admin-result', res.ok ? 'Done.' : await readError(res), res.ok);
  await loadMachines();
  await check();
}

async function switchBackend(backend) {
  say('ws-admin-result', 'Switching…', true);
  const res = await fetch('/api/workstation/backend', {
    method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ backend }),
  });
  if (!res.ok) {
    say('ws-admin-result', await readError(res), false);
  } else {
    const body = await res.json();
    invalidateSettings();
    say('ws-admin-result', body.sentence || 'Saved.', true);
  }
  await loadMachines();
  await check();
}

/** One settings write. A refusal is shown in the server's words and the
 *  controls are put back to what is stored, so the page never shows a value
 *  the server refused. */
async function save(body) {
  const res = await fetch('/api/auth/settings', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    say('ws-admin-result', await readError(res), false);
    await load();
    return false;
  }
  // The shared settings snapshot is now a lie; anything reading it next would
  // get the pre-save value.
  invalidateSettings();
  say('ws-admin-result', 'Saved.', true);
  // A check rather than a status read: it is what pushes a changed `sudo` to
  // the daemon, and it answers for a workstation that was just switched off.
  await check();
  return true;
}

async function saveAddress() {
  const body = { workstation_url: ($('ws-url')?.value || '').trim() };
  // An empty token box means "leave it alone", not "clear it" — the same rule
  // as the network agent's. Forgetting a token is its own button.
  const token = ($('ws-token')?.value || '').trim();
  if (token) body.workstation_token = token;
  // `B980`: the pin only when it was changed, so saving an address never
  // rewrites one by accident; emptied, it goes back to the environment's.
  const pin = ($('ws-tls-pin')?.value || '').trim();
  if ($('ws-tls-pin') && pin !== ((_status && _status.settings && _status.settings.tls_pin_setting) || '')) {
    body.workstation_tls_pin = pin;
  }
  const ok = await save(body);
  if ($('ws-token')) $('ws-token').value = '';
  if (ok) ['ws-url', 'ws-tls-pin'].forEach((id) => { if ($(id)) delete $(id).dataset.typed; });
  return ok;
}

/** Typed into since the last save (`SET-M-13`). */
function _typed(input) {
  return !!(input && input.dataset && input.dataset.typed === '1');
}

/**
 * The confirmation and the reset, shared by this panel and the workstation
 * screen window (`P20-05`) — one sentence for what is erased, one request.
 * Resolves `null` when the person said no, else `{ ok, message }` with the
 * server's sentence either way.
 */
export async function confirmAndResetMine() {
  // `B1733`: back to the person's own starting point, when they saved one.
  const point = await readStartingPoint();
  const message = point && point.saved
    ? 'Your workstation goes back to the starting point you saved — anything changed in it '
      + 'since is erased. Your projects folder is not touched, nor anybody else\'s workstation.'
    : 'Everything in your workstation home is erased — files, settings, anything '
      + 'installed into it — and it starts clean. Nobody else\'s home is touched.';
  let ok = false;
  try {
    ok = uiModule && uiModule.styledConfirm
      ? await uiModule.styledConfirm(message, {
        title: 'Reset your workstation?', confirmText: 'Reset', danger: true,
      })
      : window.confirm(`Reset your workstation?\n\n${message}`);
  } catch (_) { ok = false; }
  if (!ok) return null;
  const res = await fetch('/api/workstation/reset', { method: 'POST', credentials: 'same-origin' });
  if (!res.ok) return { ok: false, message: await readError(res) };
  const body = await res.json().catch(() => ({}));
  return { ok: true, message: body.sentence || 'Your workstation home is back to a clean start.' };
}

/** Restart the person's own workstation, behind a confirmation: nothing is
 *  erased. Resolves `null` when they said no, else `{ ok, message }`.
 *  `onGo` runs once they said yes, before the wait (a machine's clean
 *  power-off and boot take a while). */
export async function confirmAndRestartMine(onGo) {
  const message = 'Your workstation starts again: a desktop you cannot reach comes back, and '
    + 'what was running in it stops. Your files and everything installed are kept. Nobody '
    + 'else\'s workstation is touched.';
  let ok = false;
  try {
    ok = uiModule && uiModule.styledConfirm
      ? await uiModule.styledConfirm(message, {
        title: 'Restart your workstation?', confirmText: 'Restart',
      })
      : window.confirm(`Restart your workstation?\n\n${message}`);
  } catch (_) { ok = false; }
  if (!ok) return null;
  if (typeof onGo === 'function') onGo();
  let res;
  try {
    res = await fetch('/api/workstation/restart', { method: 'POST', credentials: 'same-origin' });
  } catch (_) {
    return { ok: false, message: 'Pantheon did not answer. Try again.' };
  }
  if (!res.ok) return { ok: false, message: await readError(res) };
  const body = await res.json().catch(() => ({}));
  return { ok: true, message: body.sentence || 'Your workstation started again.' };
}

/** `B2762`. Whether the person's own VM is on, what is open in it, and whether
 *  it is a machine that can be turned off on its own. `null` when not known. */
export async function readPower() {
  try {
    const res = await fetch('/api/workstation/power', { credentials: 'same-origin' });
    if (!res.ok) return null;
    return await res.json();
  } catch (_) { return null; }
}

async function setPower(action) {
  let res;
  try {
    res = await fetch('/api/workstation/power', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action }),
    });
  } catch (_) {
    return { ok: false, message: 'Pantheon did not answer. Try again.' };
  }
  if (!res.ok) return { ok: false, message: await readError(res) };
  const body = await res.json().catch(() => ({}));
  return { ok: true, message: body.sentence || '' };
}

/** Turn the person's own VM on. Never asks: nothing is lost by it. */
export function powerOnMine() { return setPower('on'); }

/** What a shut down would close, as a phrase, or ''. */
export function whatIsOpen(power) {
  const p = power || {};
  const open = (Array.isArray(p.windows) ? p.windows : []).slice(0, 5).map((w) => `\u201c${w}\u201d`);
  const more = (Array.isArray(p.windows) ? p.windows.length : 0) - open.length;
  if (more > 0) open.push(`${more} more window${more === 1 ? '' : 's'}`);
  if (p.terminals > 0) open.push(`${p.terminals} terminal${p.terminals === 1 ? '' : 's'}`);
  if (p.working > 0) open.push(`${p.working} running command${p.working === 1 ? '' : 's'}`);
  return open.join(', ');
}

/** Turn the person's own VM off, behind a question that names what is open in
 *  it. Resolves `null` when they said no, else `{ ok, message }`. */
export async function confirmAndPowerOffMine(onGo) {
  const power = await readPower();
  const open = whatIsOpen(power);
  // A machine that starts from its image every time keeps nothing (`fresh`).
  const fresh = !!(power && power.fresh);
  const message = `${open ? `Open in it now: ${open}. Anything unsaved there is lost. ` : ''}`
    + (fresh ? 'This VM starts from its image every time, so everything in it is erased when it turns off. '
      : 'Your files and everything installed are kept. ')
    + 'It stays off until you turn it on, or an '
    + 'agent of yours needs it for a job you gave it.';
  let ok = false;
  try {
    ok = uiModule && uiModule.styledConfirm
      ? await uiModule.styledConfirm(message, {
        title: 'Turn off your VM?', confirmText: 'Turn off', danger: fresh,
      })
      : window.confirm(`Turn off your VM?\n\n${message}`);
  } catch (_) { ok = false; }
  if (!ok) return null;
  if (typeof onGo === 'function') onGo();
  return setPower('off');
}

// ── `B1725` / `D-2026-11-01-02`: Computer Use ─────────────────────────────────
//
// No card for a step the agent takes inside this person's workstation, once
// they accept the warning — whose words, and whose id, come from the server
// (`GET /api/workstation/computer-use`), so the page never shows a copy that
// could drift from what is recorded. Turning it off never asks.

/** The server's answer, or `null` when it could not be read. */
export async function readComputerUse() {
  try {
    const res = await fetch('/api/workstation/computer-use', { credentials: 'same-origin' });
    if (!res.ok) return null;
    return await res.json();
  } catch (_) { return null; }
}

/**
 * Turn Computer Use on (behind its warning) or off. Resolves `null` when the
 * person kept asking, else `{ ok, state?, message? }`.
 */
export async function setComputerUse(on, state) {
  const now = state || await readComputerUse();
  if (!now) return { ok: false, message: 'Pantheon did not answer. Try again.' };
  const body = { on: !!on };
  if (on) {
    if (!now.allowed) return { ok: false, message: now.not_allowed || 'Not allowed.' };
    let ok = false;
    try {
      ok = uiModule && uiModule.styledConfirm
        ? await uiModule.styledConfirm(now.warning.text, {
          title: 'Turn on Computer Use?', confirmText: now.proceed_label,
          cancelText: now.keep_asking_label, danger: true, focusCancel: true,
        })
        : window.confirm(`Turn on Computer Use?\n\n${now.warning.text}`);
    } catch (_) { ok = false; }
    if (!ok) return null;
    body.accept_warning = now.warning.id;
  }
  try {
    const res = await fetch('/api/workstation/computer-use', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    if (!res.ok) return { ok: false, message: await readError(res) };
    return { ok: true, state: await res.json() };
  } catch (_) {
    return { ok: false, message: 'Pantheon did not answer. Try again.' };
  }
}

function renderComputerUse(state) {
  const row = $('ws-cu-row');
  const box = $('ws-cu');
  const why = $('ws-cu-why');
  show(row, !!state);
  if (!state) return;
  if (box) {
    box.checked = !!state.on;
    box.disabled = !state.allowed && !state.on;
  }
  if (why) {
    why.textContent = state.on
      ? 'On: the agent clicks, types and runs commands in your workstation without asking. '
        + 'A command that deletes or overwrites files still asks.'
      : (state.allowed ? 'Off: steps in the workstation ask, as everywhere else.'
        : (state.not_allowed || ''));
  }
}

async function loadComputerUse() {
  renderComputerUse(await readComputerUse());
}

async function toggleComputerUse(on) {
  const answer = await setComputerUse(on);
  if (answer && !answer.ok) say('ws-result', answer.message, false);
  await loadComputerUse();
}

// ── `B1733`: a starting point of the person's own ─────────────────────────────
//
// What Reset puts back: the workstation as the person set it up, saved here.
// On the container it is the home; on a VM, the whole machine.

/** `{ saved, at, scope, sentence }`, or `null`. */
export async function readStartingPoint() {
  try {
    const res = await fetch('/api/workstation/starting-point', { credentials: 'same-origin' });
    if (!res.ok) return null;
    return await res.json();
  } catch (_) { return null; }
}

/** Save (behind a confirmation) or forget. Resolves `null` when the person
 *  said no, else `{ ok, state?, message? }`. */
export async function changeStartingPoint(action) {
  if (action === 'save') {
    const message = 'Your workstation as it is right now becomes what Reset puts back: the '
      + 'apps, files and sign-ins in it. On a virtual machine it restarts while it is saved. '
      + 'Your projects folder is not part of it.';
    let ok = false;
    try {
      ok = uiModule && uiModule.styledConfirm
        ? await uiModule.styledConfirm(message, {
          title: 'Save as the starting point?', confirmText: 'Save',
        })
        : window.confirm(`Save as the starting point?\n\n${message}`);
    } catch (_) { ok = false; }
    if (!ok) return null;
  }
  try {
    const res = await fetch('/api/workstation/starting-point', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ action }),
    });
    if (!res.ok) return { ok: false, message: await readError(res) };
    return { ok: true, state: await res.json() };
  } catch (_) {
    return { ok: false, message: 'Pantheon did not answer. Try again.' };
  }
}

function renderStartingPoint(state) {
  show($('ws-sp-row'), !!state);
  if (!state) return;
  const text = $('ws-sp-text');
  if (text) {
    const when = state.saved && state.at ? ` Saved ${new Date(state.at * 1000).toLocaleString()}.` : '';
    text.textContent = `${state.sentence || ''}${when}`;
  }
  show($('ws-sp-forget'), !!state.saved);
}

async function loadStartingPoint() {
  renderStartingPoint(await readStartingPoint());
}

async function startingPoint(action) {
  const button = $(action === 'save' ? 'ws-sp-save' : 'ws-sp-forget');
  if (button) button.disabled = true;
  if (action === 'save') say('ws-result', 'Saving your starting point…', true);
  const answer = await changeStartingPoint(action);
  if (button) button.disabled = false;
  if (!answer) { say('ws-result', '', true); return; }
  say('ws-result', answer.ok
    ? (action === 'save' ? 'Saved. Reset now puts your workstation back to this.'
      : 'Forgotten. Reset gives you the clean start again.')
    : answer.message, answer.ok);
  renderStartingPoint(answer.ok ? answer.state : await readStartingPoint());
}

async function resetMine() {
  const answer = await confirmAndResetMine();
  if (!answer) return false;
  say('ws-result', answer.message, answer.ok);
  if (!answer.ok) return false;
  await load();
  return true;
}

function wire() {
  if (_wired) return;
  _wired = true;
  $('ws-check')?.addEventListener('click', () => { check(); });
  $('ws-reset')?.addEventListener('click', () => { resetMine(); });
  $('ws-cu')?.addEventListener('change', () => { toggleComputerUse(!!$('ws-cu').checked); });  // `B1725`
  $('ws-system')?.addEventListener('change', () => { chooseSystem($('ws-system').value); });  // `B1747`
  $('ws-sp-save')?.addEventListener('click', () => { startingPoint('save'); });          // `B1733`
  $('ws-sp-forget')?.addEventListener('click', () => { startingPoint('forget'); });
  // Each switch and select saves the moment it changes, like the email
  // approval switch does; the two text fields wait for their button, because a
  // half-typed address is not a choice.
  const onChange = (id, key, read) => {
    const node = $(id);
    node?.addEventListener('change', () => { save({ [key]: read(node) }); });
  };
  onChange('ws-enabled', 'workstation_enabled', (n) => !!n.checked);
  onChange('ws-sudo', 'workstation_sudo', (n) => !!n.checked);
  onChange('ws-route-tools', 'workstation_route_tools', (n) => !!n.checked);
  onChange('ws-lan-reach', 'agent_lan_reach', (n) => !!n.checked);        // `P16-20`
  onChange('ws-commands-only', 'agent_commands_only_in_workstation', (n) => !!n.checked);   // `B2502`
  // `B1478`: choosing a backend switches it — stored, and with the host's
  // Docker, that one started and the other stopped.
  $('ws-backend')?.addEventListener('change', () => { switchBackend($('ws-backend').value); });
  $('ws-machines')?.addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-service]');
    if (btn) machineAction(btn.dataset.service, btn.dataset.action);
  });
  onChange('ws-network', 'workstation_network', (n) => n.value);
  onChange('ws-vm-memory', 'workstation_vm_memory_mib',
    (n) => (n.value === '' ? null : Number(n.value)));
  onChange('ws-vm-cpus', 'workstation_vm_cpus_max',
    (n) => (n.value === '' ? null : Number(n.value)));
  onChange('ws-vm-placement', 'workstation_vm_placement', (n) => n.value);
  // Images of your own: the cap saves like any setting; the rest are actions.
  $('ws-own-image-max')?.addEventListener('change', async () => {
    await save({ workstation_own_image_max_gib: Number($('ws-own-image-max').value) });
    await loadOwnImages();
  });
  $('ws-own-image-upload')?.addEventListener('click', () => { uploadOwnImage(); });
  $('ws-own-image-fetch')?.addEventListener('click', () => { fetchOwnImage(); });
  $('ws-cpus')?.addEventListener('change', () => { chooseCpus($('ws-cpus').value); });
  $('ws-sudo-reset')?.addEventListener('click', () => { save({ workstation_sudo: null }); });
  $('ws-save-address')?.addEventListener('click', () => { saveAddress(); });
  $('ws-recreate-copy')?.addEventListener('click', () => {
    const text = $('ws-recreate-cmd')?.textContent || '';
    if (text && uiModule && uiModule.copyToClipboard) uiModule.copyToClipboard(text);
  });
  $('ws-forget-token')?.addEventListener('click', () => { save({ workstation_token: '' }); });
  ['ws-url', 'ws-tls-pin'].forEach((id) => {
    $(id)?.addEventListener('input', () => { $(id).dataset.typed = '1'; });
  });
}

export async function open() {
  wire();
  const status = await load();
  // An admin's only: the answer carries `settings` for an admin alone, and
  // nobody else is sent to an admin route to be refused.
  if (status && status.settings) { loadMachines(); loadOwnImages(); }
  return status;
}

export const _test = {
  describeMachines,  // `B979`
  describeDaemon, describeYou, render, apply, fillSettings, renderEffects, networkStateSentence,
  renderRecreate, renderSudo, machineKind, renderMachines,
  renderComputerUse, renderStartingPoint,   // `B1725`, `B1733`
  renderSystem,   // `B1747`
  renderOwnImages, ownImageJobLine, ownImagePeopleBody, loadOwnImages,   // own images
};
