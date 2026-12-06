// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Work alongside the agent, or watch it work (`code-ide` P15, `B2335`).
//
// One switch, two ways of working in the Code window:
//
//   * **Alongside**: the person edits, the agent edits, each in their own
//     place. What the agent writes waits as a pending change (P14) wherever it
//     lands; the editor stays where the person put it.
//   * **Watch**: the editor follows the agent. The file it writes opens, and
//     the view moves to the lines it is changing, so the person sees the work
//     as it happens and accepts or denies each change. Any keystroke in the
//     editor stops following, because the person has taken over; "Follow the
//     agent" (Ctrl+Alt+F) picks it up again.
//
// This module holds only the decision; the window opens files and moves the
// view (`open`, `reveal`).

export const MODES = Object.freeze(['alongside', 'watch']);
/** The least time between two files opened for the agent, in ms. */
export const SWITCH_GAP_MS = 1200;

const QUIET_KEYS = new Set(['Shift', 'Control', 'Alt', 'Meta', 'CapsLock', 'Escape', 'ContextMenu',
  'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'PageUp', 'PageDown', 'Home', 'End']);

/**
 * Does this key press take over from the agent? Typing and editing do; moving
 * about, a modifier alone and the window's own chords (Ctrl+Alt) do not.
 */
export function takesOver(e) {
  if (!e || QUIET_KEYS.has(e.key)) return false;
  if (e.ctrlKey && e.altKey) return false;
  if ((e.ctrlKey || e.metaKey) && ['c', 'f', 'g', 'p', 'a'].includes(String(e.key).toLowerCase())) return false;
  return /^F\d+$/.test(e.key) ? false : true;
}

/**
 * The follower. `deps`: `open(path)` (show the file; resolves when shown),
 * `reveal(path, pos)` (move the view there), `current()` (the path shown),
 * `status(text, tone)`, `now()` (for tests).
 */
export function createFollow(deps) {
  const now = deps.now || (() => Date.now());
  let mode = 'alongside';
  let following = false;
  let lastSwitch = -Infinity;
  let busy = null;
  const listeners = new Set();
  const changed = () => { for (const f of listeners) f({ mode, following }); };

  function setMode(next, { quiet = false } = {}) {
    const m = MODES.includes(next) ? next : 'alongside';
    const was = mode;
    mode = m;
    following = m === 'watch';
    if (!quiet && was !== m && deps.status) {
      deps.status(m === 'watch'
        ? 'Watching the agent: its changes open as it makes them. Type anywhere to take over.'
        : 'Working alongside the agent: its changes wait for you where they land.', 'ok');
    }
    changed();
  }

  /** The person typed in the editor: following stops until asked again. */
  function typed() {
    if (!following) return false;
    following = false;
    if (deps.status) deps.status('Stopped following the agent. Ctrl+Alt+F follows it again.');
    changed();
    return true;
  }

  /** Follow again (in Watch), or start watching (in Alongside). */
  function resume() {
    if (mode !== 'watch') { setMode('watch'); return; }
    following = true;
    if (deps.status) deps.status('Following the agent again.', 'ok');
    changed();
  }

  /**
   * The agent wrote `path` (at `pos` in it, when known). In Watch, while
   * following, the file is shown and the view goes there. Returns whether it
   * moved.
   */
  async function agentWrote(path, pos) {
    if (!following || !path) return false;
    const here = deps.current ? deps.current() : '';
    if (path !== here) {
      const t = now();
      if (t - lastSwitch < SWITCH_GAP_MS) return false;   // a burst across files: stay on the first
      lastSwitch = t;
      if (busy) return false;
      busy = Promise.resolve(deps.open(path));
      try { await busy; } finally { busy = null; }
      if (!following) return false;   // typed while it opened
    }
    if (typeof pos === 'number' && deps.reveal) deps.reveal(path, pos);
    return true;
  }

  /** Where an agent's cursor is in a live file (`peers` from the live document). */
  function peersMoved(path, peers) {
    const agent = (peers || []).find((p) => p && p.kind === 'agent' && p.sel);
    if (!agent) return false;
    return agentWrote(path, Number(agent.sel.head) || 0);
  }

  /** The files an agent wrote in the last few seconds (`presence.writing`). */
  function presence(got) {
    const writing = got && got.writing && typeof got.writing === 'object' ? Object.keys(got.writing) : [];
    if (!writing.length) return false;
    const here = deps.current ? deps.current() : '';
    if (writing.includes(here)) return false;
    // Newest first, as the server lists them (`code_presence.strip`).
    return agentWrote(writing[0]);
  }

  return {
    setMode,
    typed,
    resume,
    agentWrote,
    peersMoved,
    presence,
    mode: () => mode,
    following: () => following,
    onChange: (f) => { listeners.add(f); return () => listeners.delete(f); },
  };
}

export default { createFollow, takesOver, MODES, SWITCH_GAP_MS };
