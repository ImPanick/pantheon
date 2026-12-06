// SPDX-License-Identifier: AGPL-3.0-or-later
// Several of the Code window's agent chats at once (`code-ide` P24, `B2438`).
//
// Panick (2026-12-06): "multiple-chats to multiple-actions in parallel in the
// IDE". Each lane is a whole agent chat (`codeChat.js`) on a chat of its own:
// its own run, queue, "until done" chain, approvals, tray and children, all
// going on while another lane is in front. A strip of tabs over the panel
// says which lanes there are, which are working (a dot) and which finished
// while out of sight; + opens another, up to `MAX_LANES`.
//
// What keeps two lanes from undoing each other:
//
//   * A file one lane's run is changing is held for that run: another lane's
//     write to it is refused, and its agent is told to work on other files or
//     come back to it once the first run has ended (`src/code_claims.py`).
//   * Undo, Redo and "go back to before this message" in one lane leave the
//     files only the other lanes' chats wrote, and say which they left
//     (`keep_sessions`, `code_checkpoints.split_kept`).
//   * One chat is open in one lane: picking a chat another lane has goes to
//     that lane.
//
// The window talks to this as it talked to one chat: every call goes to the
// lane in front. The lanes past the first are remembered per project in this
// browser and opened again with it.

import { createCodeChat } from './codeChat.js';

/** The most lanes a window holds. */
export const MAX_LANES = 6;
const LANES_LS = 'pantheon-code-lanes:';

/** What a project's saved lanes read back as: the chats of the lanes past
 *  the first (no blanks, no repeats, at most `MAX_LANES - 1`) and which lane
 *  was in front. */
export function readLanes(saved) {
  const v = saved && typeof saved === 'object' ? saved : {};
  const chats = [];
  for (const sid of Array.isArray(v.chats) ? v.chats : []) {
    if (typeof sid === 'string' && sid && !chats.includes(sid) && chats.length < MAX_LANES - 1) chats.push(sid);
  }
  const front = Number.isInteger(v.front) && v.front >= 0 && v.front <= chats.length ? v.front : 0;
  return { chats, front };
}

/** A lane's tab: its words, and what it says to a screen reader. */
export function laneTab({ title, busy, unseen }) {
  const name = String(title || 'New chat');
  const state = busy ? 'working' : (unseen ? 'finished' : '');
  return { text: name, label: state ? `${name}, ${state}` : name };
}

function _el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}

export function createCodeLanes(opts, make = createCodeChat) {
  const node = _el('div', 'cde-lanes');
  const strip = _el('div', 'cde-lanes-strip');
  strip.setAttribute('role', 'tablist');
  strip.setAttribute('aria-label', 'Agent chats running side by side');
  let lanes = [];      // { chat, busy, unseen }
  let front = null;
  let project = '';

  function _lsRead() {
    try { return JSON.parse(localStorage.getItem(LANES_LS + project) || 'null'); } catch (_) { return null; }
  }
  function _save() {
    if (!project) return;
    const chats = lanes.slice(1).map((l) => l.chat.session()).filter(Boolean);
    const at = Math.max(0, lanes.indexOf(front));
    try { localStorage.setItem(LANES_LS + project, JSON.stringify({ chats, front: at })); } catch (_) { /* private mode */ }
  }

  function _add({ quiet = false } = {}) {
    const lane = { chat: null, busy: false, unseen: false };
    lane.chat = make({
      ...opts,
      lane: lanes.length > 0,
      onState: () => { _paint(); _save(); },
      claimChat: (sid) => {
        const other = lanes.find((l) => l !== lane && l.chat.session() === sid);
        if (!other) return true;
        _focus(other);
        return false;
      },
      otherSessions: () => lanes.filter((l) => l !== lane).map((l) => l.chat.session()).filter(Boolean),
      // Only the lane in front says whether the panel is open.
      onShown: (on) => { if (lane === front) opts.onShown(on); },
    });
    lane.chat.node.hidden = true;
    node.appendChild(lane.chat.node);
    lanes.push(lane);
    if (!quiet) _paint();
    return lane;
  }

  function _focus(lane) {
    if (!lane || lane === front) return;
    const was = front;
    const open = !!(was && was.chat.isShown());
    front = lane;
    lane.unseen = false;
    if (was) {
      lane.chat.setWidth(was.chat.width());
      was.chat.hide();   // not in front any more, so the panel stays open
    }
    lane.chat.mountStrip(strip);
    if (open) {
      lane.chat.show();
      lane.chat.focus();
    }
    _paint();
    _save();
  }

  async function _new() {
    if (!project) { opts.status('Open a project first: the agent works in its folder.', 'warn'); return; }
    if (lanes.length >= MAX_LANES) { opts.status(`Up to ${MAX_LANES} chats can run side by side.`, 'warn'); return; }
    const lane = _add();
    await lane.chat.setProject(project);
    _focus(lane);
    if (!lane.chat.isShown()) lane.chat.show();
  }

  /** Close a lane past the first; the first keeps the project's current chat
   *  and is never closed (its menu changes its chat). */
  async function _close(lane) {
    if (lanes.indexOf(lane) < 1) return;
    if (lane.chat.busy()) {
      const how = opts.choose ? await opts.choose({
        title: 'Close this chat’s tab?',
        text: 'Its run carries on and finishes on its own. The chat stays in the chat menu, to open again.',
        buttons: [{ id: 'close', label: 'Close the tab', primary: true }, { id: 'cancel', label: 'Not now' }],
      }) : 'close';
      if (how !== 'close') return;
    }
    const at = lanes.indexOf(lane);
    if (lane === front) _focus(lanes[at + 1] || lanes[at - 1]);
    lanes.splice(at, 1);
    lane.chat.destroy();
    _paint();
    _save();
  }

  function _paint() {
    strip.textContent = '';
    for (const lane of lanes) {
      const busy = !!lane.chat.busy();
      if (lane.busy && !busy && lane !== front) lane.unseen = true;
      lane.busy = busy;
      const t = laneTab({ title: lane.chat.title(), busy, unseen: lane.unseen });
      const tab = _el('div', 'cde-lane');
      tab.classList.toggle('is-on', lane === front);
      tab.classList.toggle('is-busy', busy);
      tab.classList.toggle('is-unseen', lane.unseen);
      const go = _el('button', 'cde-lane-go');
      go.type = 'button';
      go.setAttribute('role', 'tab');
      go.setAttribute('aria-selected', String(lane === front));
      go.setAttribute('aria-label', t.label);
      go.title = t.label;
      go.append(_el('span', 'cde-lane-dot'), _el('span', 'cde-lane-t', t.text));
      go.addEventListener('click', () => _focus(lane));
      tab.appendChild(go);
      if (lane !== lanes[0]) {
        const x = _el('button', 'cde-lane-x', '×');
        x.type = 'button';
        x.title = 'Close this tab (the chat stays in the menu)';
        x.setAttribute('aria-label', `Close ${t.text}`);
        x.addEventListener('click', () => { _close(lane); });
        tab.appendChild(x);
      }
      strip.appendChild(tab);
    }
    const add = _el('button', 'cde-lane-add', '+');
    add.type = 'button';
    add.title = 'Another chat beside this one, running on its own';
    add.setAttribute('aria-label', 'New chat beside this one');
    add.disabled = !project || lanes.length >= MAX_LANES;
    add.addEventListener('click', () => { _new(); });
    strip.appendChild(add);
  }

  let _gen = 0;
  async function setProject(p) {
    const next = p || '';
    if (next === project) return;
    _save();
    project = next;
    const gen = ++_gen;   // `B2441`: a quicker switch after this one wins
    // The lanes past the first belonged to the last project.
    for (const lane of lanes.slice(1)) lane.chat.destroy();
    lanes = lanes.slice(0, 1);
    if (!lanes.length) _add({ quiet: true });
    const first = lanes[0];
    if (front !== first) {
      const open = !!(front && lanes.includes(front) && front.chat.isShown());
      front = first;
      first.chat.mountStrip(strip);
      if (open) first.chat.show();
    }
    await first.chat.setProject(project);
    if (gen !== _gen) return;
    const saved = readLanes(project ? _lsRead() : null);
    for (const sid of saved.chats) {
      const lane = _add({ quiet: true });
      await lane.chat.setProject(project);
      if (gen !== _gen) { lanes = lanes.filter((l) => l !== lane); lane.chat.destroy(); return; }
      await lane.chat.openChat(sid);
    }
    _paint();
    if (saved.front && lanes[saved.front]) _focus(lanes[saved.front]);
  }

  // The first lane, in front from the start.
  front = _add({ quiet: true });
  front.chat.mountStrip(strip);
  _paint();

  const now = () => front.chat;
  return {
    node,
    show: () => now().show(),
    hide: () => now().hide(),
    toggle: () => now().toggle(),
    isShown: () => now().isShown(),
    setProject,
    askAboutSelection: (...a) => now().askAboutSelection(...a),
    handOver: (...a) => now().handOver(...a),
    /** `B2440`: every lane's "files changed" line follows what still waits. */
    /** `B2441`: a deny's reason to the lane whose chat wrote the lines, brought
     *  to the front; the front lane when none here did. */
    handOverTo: (session, text) => {
      const lane = session ? lanes.find((l) => l.chat.session() === session) : null;
      if (!lane) return now().handOver(text);
      if (lane !== front) _focus(lane);
      return lane.chat.handOver(text);
    },
    pendingChanged: (paths) => { for (const l of lanes) if (l.chat.pendingChanged) l.chat.pendingChanged(paths); },
    model: () => now().model(),
    models: () => now().models(),
    undo: () => now().undo(),
    redo: () => now().redo(),
    focus: () => now().focus(),
    /** Another lane beside the one in front (the + on the strip; the palette). */
    newLane: () => _new(),
    destroy: () => { for (const l of lanes) l.chat.destroy(); lanes = []; node.remove(); },
  };
}

export default { createCodeLanes, readLanes, laneTab, MAX_LANES };
