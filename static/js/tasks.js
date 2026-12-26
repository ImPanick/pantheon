// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Tasks Module — scheduled recurring LLM prompts.
 */

import uiModule from './ui.js';
import markdownModule from './markdown.js';
import * as spinnerModule from './spinner.js';
import { makeWindowDraggable } from './windowDrag.js';
import { topPortalZ } from './toolWindowZOrder.js';
import { ordinalSuffix } from './util/ordinal.js';
// `P8-34`. The graph-to-Mermaid half, kept out of this file because it is pure
// and this file is not: the test drives it with no DOM and no stubs, and then
// hands what it produced to the real vendored Mermaid to parse.
import {
  componentOf, longestChain, workflowMermaid, workflowSentence, SHAPE_WORDS, KIND_WORDS,
} from './tasks/workflowDiagram.js';
// `P22-03`. The New/Edit form lives in `tasks/taskFields.js` now, mounted here
// and by the Workbench's side panel, so there is one form (`Law 7`). The other
// names are what this file's list shares with that form: the one action
// palette (`/meta/actions`) and its cache, the chain words, the time helpers.
// `sortModelIds`, `getSettings` and `invalidateSettings` went with the form,
// which was their only reader here.
import {
  mountTaskFields, resetTaskFieldCaches, _fetchActions, _actionNode, _categoryOrder,
  _builtinActions, _edgeWhenLabel, _localTimeToUtc, _zonePlace, _zoneDrawable,
  DAYS_OF_WEEK,
} from './tasks/taskFields.js';
import { scheduleKinds } from './tasks/scheduleKinds.js';   // `B3021`
import { DOORS, whenLine, waysButton } from './doors.js';   // `B3020`
import { bindMenuDismiss, dismissOrRemove, registerMenuDismiss } from './escMenuStack.js';
import backStack from './backStack.js';   // `P23-01`
import { PLAY_GLYPH, playIcon, stopIcon, WORKFLOW_GLYPH } from './icons.js';
import { scrollBehavior } from './motion.js';
import {
  runStatusLabel, runStaleLabel, runStatusTone, runStatusDotClass, isRunFinished,
  runLeftNoAnswer,
} from './runStatus.js';

// `B78`. `runStatusTone` was defined in this file and re-exported here instead,
// because `queuePanel.js` needs the same derivation and cannot import this
// module (see `runStatus.js`'s header). Kept on this module's surface because
// callers and tests already import it from here (`B891`: a count of them was
// written here, and a count in a comment is a measurement nothing re-takes),
// and taking an export away to move a function is a subtraction (`Law 1`).
export { runStatusTone };

const API_BASE = window.location.origin;
let _open = false;
let _tasksCascadeNext = false;   // play the domino-in entrance on the next render
let _tasks = [];
// `P8-34`. `GET /api/tasks` has answered `{ tasks, graph }` since `P8-26` and
// this file read `data.tasks` and dropped the rest on the floor. The graph is
// the nodes, the edges with a `when` on each, the condition vocabulary and the
// engine's depth cap — everything the diagram draws, from the same query the
// list is built from, so the two cannot disagree about what is chained.
let _graph = { nodes: [], edges: [], conditions: [], max_depth: 0 };
let _viewingWorkflow = null;     // task id when viewing the workflow diagram
let _tasksFetched = false;   // first-fetch sentinel — `false` → show loading row instead of "No tasks yet"
let _viewingRuns = null; // task id when viewing run history
let _clockInterval = null;
let _taskFailurePending = false;
let _taskCompletionPending = false;
let _taskBulkDeleting = false;

// `P22-03`. `DAYS_OF_WEEK`, `CHAIN_FIELDS` and `_edgeWhenLabel` were declared
// here; they are in `tasks/taskFields.js` with the form that is their main
// reader, and imported above where this file still needs them.

function _setTaskFailurePending(active) {
  _taskFailurePending = !!active;
  document.getElementById('tool-tasks-btn')?.classList.toggle('task-failure-pending', _taskFailurePending);
  document.getElementById('rail-tasks')?.classList.toggle('task-failure-pending', _taskFailurePending);
}

function _setTaskCompletionPending(active) {
  _taskCompletionPending = !!active;
  document.getElementById('tool-tasks-btn')?.classList.toggle('task-completion-pending', _taskCompletionPending);
  document.getElementById('rail-tasks')?.classList.toggle('task-completion-pending', _taskCompletionPending);
}

// ---- API ----

// `B1043`. The card's last-run badge (`.task-lastrun`, drawn from
// `last_run_status`) never rendered: `GET /api/tasks` puts the last run on a
// row only when asked (`include_last_run`), and this — the list's only fetch —
// never asked. The Workbench asks the same door the same way (`canvas.js:
// TASKS_URL`). The server reads the last runs in one statement and leaves dry
// runs out of them (`wb-runs`, `B1043`'s server half and `B1054`).
const TASKS_LIST_URL = '/api/tasks?include_last_run=true';

async function _fetchTasks() {
  try {
    const res = await fetch(`${API_BASE}${TASKS_LIST_URL}`, { credentials: 'same-origin' });
    const data = await res.json();
    _tasks = data.tasks || [];
    _graph = data.graph || { nodes: [], edges: [], conditions: [], max_depth: 0 };
  } catch (e) {
    console.error('Failed to fetch tasks:', e);
    _tasks = [];
    _graph = { nodes: [], edges: [], conditions: [], max_depth: 0 };
  }
  _tasksFetched = true;
}

async function _runFirstOpenOnboarding() {
  try {
    const res = await fetch(`${API_BASE}/api/tasks/onboarding`, { credentials: 'same-origin' });
    if (!res.ok) return;
    const state = await res.json();
    if (state.opened) return;

    await fetch(`${API_BASE}/api/tasks/onboarding`, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: false }),
    });
  } catch (e) {
    console.warn('Tasks onboarding failed:', e);
  }
}

// `P22-03`. `_createTask` and `_updateTask` moved to `tasks/taskFields.js`:
// the form is the only thing that creates or edits a task from here.

async function _deleteTask(id) {
  const res = await fetch(`${API_BASE}/api/tasks/${id}`, {
    method: 'DELETE', credentials: 'same-origin',
  });
  if (!res.ok) throw new Error('Failed to delete task');
}

function _taskCardById(id) {
  const safe = (window.CSS && CSS.escape) ? CSS.escape(String(id)) : String(id).replace(/"/g, '\\"');
  return document.querySelector(`.task-card[data-id="${safe}"]`);
}

function _animateTaskRemoval(ids) {
  const cards = ids.map(_taskCardById).filter(Boolean);
  if (!cards.length) return Promise.resolve();
  for (const card of cards) {
    card.style.maxHeight = `${Math.max(card.getBoundingClientRect().height, card.scrollHeight)}px`;
    card.classList.add('memory-tidy-removing');
  }
  return new Promise(resolve => setTimeout(resolve, 520));
}

function _setTaskCardsDeleting(ids, active) {
  for (const id of ids) {
    const card = _taskCardById(id);
    if (!card) continue;
    card.classList.toggle('task-card-deleting', !!active);
    const existing = card.querySelector('.task-card-delete-busy');
    if (!active) {
      existing?.remove();
      continue;
    }
    if (!existing) {
      const badge = document.createElement('span');
      badge.className = 'task-card-delete-busy';
      badge.innerHTML = '<span class="task-card-delete-busy-label">Deleting</span><span class="task-card-delete-busy-spin" aria-hidden="true"></span>';
      card.appendChild(badge);
    }
  }
}

async function _pauseTask(id) {
  const res = await fetch(`${API_BASE}/api/tasks/${id}/pause`, {
    method: 'POST', credentials: 'same-origin',
  });
  if (!res.ok) throw new Error('Failed to pause task');
}

async function _resumeTask(id) {
  const res = await fetch(`${API_BASE}/api/tasks/${id}/resume`, {
    method: 'POST', credentials: 'same-origin',
  });
  if (!res.ok) throw new Error('Failed to resume task');
}

/**
 * Start a run — or, with `dry`, ask for the plan of one.
 *
 * `P22-04` / `B802(a)`. `POST /api/tasks/{id}/run?dry=true` has existed since
 * `P8-33` and nothing in the browser sent it: this built `/run` with `?force`
 * and nothing else. A dry run is the same request with the same owner check,
 * admin gate and 409, which is why `P8-33` made it a parameter on this route
 * rather than a route of its own, and why it is a parameter here rather than a
 * second function.
 */
async function _runNow(id, force = false, dry = false) {
  const query = [force ? 'force=true' : '', dry ? 'dry=true' : ''].filter(Boolean).join('&');
  const res = await fetch(`${API_BASE}/api/tasks/${id}/run${query ? `?${query}` : ''}`, {
    method: 'POST', credentials: 'same-origin',
  });
  if (!res.ok) {
    // Surface the backend's actual reason — 409 means "already running",
    // 404 task missing, etc. Previously every error rendered as the same
    // generic "Failed to trigger task", which hid the cause.
    let msg = `Failed to trigger task (${res.status})`;
    try {
      const data = await res.json();
      if (data && data.detail) msg = data.detail;
    } catch (_) {}
    if (res.status === 409) msg = 'Task is already running';
    throw new Error(msg);
  }
  // `P22-04`: a dry run's reply carries the run that holds its plan.
  return res.json().catch(() => ({}));
}

async function _stopTask(id) {
  const res = await fetch(`${API_BASE}/api/tasks/${id}/stop`, {
    method: 'POST',
    credentials: 'same-origin',
  });
  if (!res.ok) {
    let msg = `Failed to stop task (${res.status})`;
    try {
      const data = await res.json();
      if (data && data.detail) msg = data.detail;
    } catch (_) {}
    throw new Error(msg);
  }
}

async function _fetchRuns(taskId, limit = 10) {
  const res = await fetch(`${API_BASE}/api/tasks/${taskId}/runs?limit=${limit}`, {
    credentials: 'same-origin',
  });
  if (!res.ok) return [];
  const data = await res.json();
  return data.runs || [];
}

// `P22-03`. The output targets, the action palette, the email-account and
// urgency-rule helpers and the event catalogue (`_fetchOutputTargets`,
// `_fetchActions`, `_fetchEvents`, `_populateEventPicker`, …) moved to
// `tasks/taskFields.js` with the form that draws them. The palette's fetch and
// cache are imported back above, because the list reads the same palette.

// ---- Helpers ----

/** `P22-02` / `B1046`. The Workbench on this task's workflow, with this
 *  window's schedule words — the one way a card opens it, for both doors
 *  (⋮ → *Workflow* and the workflow chip). Loaded on first use. */
function _openInWorkbench(task) {
  // `P22-05` (wf-ui). A workflow's start opens its document, by the id
  // `GET /api/tasks` puts on the row (`workflow_id`); the room finds it from
  // the task's id when a row does not carry one.
  const workflowId = task && task.task_type === 'workflow' && task.workflow_id != null ? task.workflow_id : null;
  // `P23-01` (NAV-U-4, C-NAV): opened from Tasks, the Workbench says `← Tasks`.
  const from = _open ? 'tasks-modal' : undefined;
  if (from) backStack.noteOpener('workbench-modal', from);
  return import('./workbench/workbench.js')
    .then((wb) => wb.openWorkbench({ focusId: task.id, workflowId, describeTrigger: _scheduleLabel, from }))
    .catch(() => uiModule.showError('The Workbench did not load. Reload the page and try again.'));
}

/** `P22-05` (wf-ui). Edit, on a card. A workflow's start is not edited in the
 *  task form — what it runs is a document of steps, and the form would offer
 *  to make it a Prompt — so its Edit opens the workflow in the Workbench,
 *  where its start, steps and name are. */
function _editTask(task) {
  if (task && task.task_type === 'workflow') return _openInWorkbench(task);
  return _showForm(task);
}

// `P23-05` (WB-U-11). An event as a person says it — the stored name
// (`src/event_bus.EVENT_CATALOGUE`, `FORBIDDEN.md` Part 1) is read, never
// written: [one, many]. A name not here is said as before, underscores spaced.
const _EVENT_WORDS = Object.freeze({
  session_created: ['new chat', 'new chats'],
  message_sent: ['message sent', 'messages sent'],
  document_created: ['new document', 'new documents'],
  document_updated: ['document update', 'document updates'],
  memory_added: ['new memory', 'new memories'],
  research_completed: ['finished research run', 'finished research runs'],
  email_received: ['email received', 'emails received'],
  skill_added: ['new skill', 'new skills'],
  report_filed: ['agent report filed', 'agent reports filed'],
  telemetry_alert: ['server alert', 'server alerts'],   // `B2598`
});

const _DAY_WORDS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];

/** `P23-05` (WB-U-11). The cron shapes the built-in tasks use, in words —
 *  "Every 2 hours", "At 06:00 and 18:00", "Every Monday at 09:00" — or `null`
 *  for any other, which the card then shows as written. */
function _cronWords(expr) {
  const f = String(expr || '').trim().split(/\s+/);
  if (f.length !== 5) return null;
  const [min, hour, dom, mon, dow] = f;
  const num = (s) => /^\d{1,2}$/.test(s);
  const clock = (h, m) => `${String(h).padStart(2, '0')}:${String(m).padStart(2, '0')}`;
  if (dom !== '*' || mon !== '*') return null;
  if (min.startsWith('*/') && num(min.slice(2)) && hour === '*' && dow === '*') {
    const n = Number(min.slice(2));
    return n === 1 ? 'Every minute' : `Every ${n} minutes`;
  }
  if (!num(min)) return null;
  if (hour === '*' && dow === '*') return Number(min) === 0 ? 'Every hour' : `Every hour at :${clock(0, min).slice(3)}`;
  if (hour.startsWith('*/') && num(hour.slice(2)) && dow === '*') {
    const n = Number(hour.slice(2));
    return (n === 1 ? 'Every hour' : `Every ${n} hours`) + (Number(min) ? ` at :${clock(0, min).slice(3)}` : '');
  }
  const hours = hour.split(',');
  if (!hours.every(num)) return null;
  const at = hours.map((h) => clock(h, min));
  const times = at.length > 1 ? `${at.slice(0, -1).join(', ')} and ${at[at.length - 1]}` : at[0];
  if (dow === '*') return `${at.length > 1 ? 'At' : 'Daily at'} ${times}`;
  if (dow === '1-5') return `Weekdays at ${times}`;
  if (/^[0-6]$/.test(dow)) return `Every ${_DAY_WORDS[Number(dow)]} at ${times}`;
  return null;
}

function _scheduleLabel(task) {
  const tt = task.trigger_type || 'schedule';
  if (tt === 'event') {
    // `Every 1 document updated` is what this said, and `P8-31` makes 1 the
    // common case rather than the rare one. `s` was pluralising the verb.
    const name = String(task.trigger_event || 'event');
    const words = _EVENT_WORDS[name] || [name.replace(/_/g, ' '), name.replace(/_/g, ' ')];
    const n = task.trigger_count || 1;
    return n > 1 ? `Every ${n} ${words[1]}` : `Every ${words[0]}`;
  }
  if (tt === 'webhook') return 'Webhook';
  if (tt === 'manual') return 'Only when you run it';   // `B1853`
  const t = task.scheduled_time || '00:00';
  // `P22-03`. A task with its own zone stores its time on that zone's clock
  // (`compute_next_run`), so the card says it that way — "Daily at 09:00
  // Sydney time" — instead of converting a UTC time that was never stored. A
  // task with no zone is drawn exactly as before. `B1040`: one linked to a
  // crew member, with no zone of its own, fires on the crew member's clock
  // (`crew_zone`) and is drawn on it — it was converted from UTC to this
  // browser's, three hours or more from when it runs.
  const zone = task.tz_name || task.crew_zone?.tz_name || '';
  const zoneWords = zone ? ` ${_zonePlace(zone)} time` : '';
  if (task.schedule === 'cron') {
    const said = _cronWords(task.cron_expression);
    return `${said || `Cron: ${task.cron_expression || '?'}`}${zone ? ` (${_zonePlace(zone)} time)` : ''}`;
  }
  if (task.schedule === 'once') {
    if (task.scheduled_date) {
      const d = new Date(task.scheduled_date);
      // A zone this browser cannot draw is named rather than thrown on.
      const inZone = zone && _zoneDrawable(zone) ? { timeZone: zone } : {};
      return `Once on ${d.toLocaleDateString([], inZone)} at ${d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', ...inZone })}${inZone.timeZone ? zoneWords : ''}`;
    }
    return 'Once';
  }
  const localTime = zone ? `${_wallClockLabel(t)}${zoneWords}` : _utcTimeToLocal(t);
  if (task.schedule === 'daily') return `Daily at ${localTime}`;
  if (task.schedule === 'weekly') {
    const day = DAYS_OF_WEEK[task.scheduled_day ?? 0];
    return `Weekly on ${day} at ${localTime}`;
  }
  if (task.schedule === 'monthly') {
    const d = task.scheduled_day ?? 1;
    const suffix = ordinalSuffix(d);
    return `Monthly on ${d}${suffix} at ${localTime}`;
  }
  return task.schedule || '—';
}

function _utcTimeToLocal(hhmm) {
  const [h, m] = hhmm.split(':').map(Number);
  const d = new Date();
  d.setUTCHours(h, m, 0, 0);
  return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

/** `P22-03`. A stored `HH:MM` drawn as it is — the same format
 *  `_utcTimeToLocal` gives, without the conversion, for a task whose time is
 *  already on its own zone's clock. */
function _wallClockLabel(hhmm) {
  const [h, m] = String(hhmm || '00:00').split(':').map(Number);
  const d = new Date();
  d.setHours(h || 0, m || 0, 0, 0);
  return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

/** `P22-03`. What a task does when a run fails, for the card — or `''`. */
function _retryWords(task) {
  // `B805`: every trigger retries now — an event or webhook task with what
  // started it — so every card says so. (It said nothing for those two, which
  // was true while their retries did nothing.)
  const n = Number(task?.max_retries) || 0;
  if (n <= 0) return '';
  return `${n} ${n === 1 ? 'retry' : 'retries'} if it fails`;
}

/**
 * `B675`. "Deferred until 14:20 (in 20m): <why>" while the task's next run is
 * the one its last run asked for (`deferred_until`, served beside
 * `defer_reason`); `''` otherwise — an edit that moved the next run, or a run
 * since, ends it.
 */
function _deferredWords(task) {
  if (!task || task.status !== 'active' || !task.deferred_until || !task.next_run) return '';
  const until = new Date(task.deferred_until);
  if (isNaN(until.getTime()) || until.getTime() !== new Date(task.next_run).getTime()) return '';
  const clock = until.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  const why = String(task.defer_reason || '').trim();
  return `Deferred until ${clock} (${_relativeTime(task.deferred_until)})` + (why ? `: ${why}` : '');
}

/** `P22-03`. A run's time limit in the unit a person would say it in. */
function _timeLimitWords(seconds) {
  const s = Number(seconds) || 0;
  if (s <= 0) return '';
  if (s % 3600 === 0) return `${s / 3600} h`;
  if (s % 60 === 0) return `${s / 60} min`;
  return `${s} s`;
}


function _relativeTime(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return '';
  const now = Date.now();
  const diff = d - now;
  const abs = Math.abs(diff);
  const past = diff < 0;
  if (abs < 60000) return past ? 'just now' : 'in a moment';
  if (abs < 3600000) {
    const m = Math.round(abs / 60000);
    return past ? `${m}m ago` : `in ${m}m`;
  }
  if (abs < 86400000) {
    const h = Math.round(abs / 3600000);
    return past ? `${h}h ago` : `in ${h}h`;
  }
  const days = Math.round(abs / 86400000);
  return past ? `${days}d ago` : `in ${days}d`;
}

// Absolute local time — unique per second. Used in run history so clustered
// runs don't all read as "just now".
function _absoluteTime(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return '';
  const now = new Date();
  const sameDay = d.toDateString() === now.toDateString();
  const hh = String(d.getHours()).padStart(2, '0');
  const mm = String(d.getMinutes()).padStart(2, '0');
  const ss = String(d.getSeconds()).padStart(2, '0');
  if (sameDay) return `${hh}:${mm}:${ss}`;
  const mo = String(d.getMonth() + 1).padStart(2, '0');
  const da = String(d.getDate()).padStart(2, '0');
  return `${mo}/${da} ${hh}:${mm}`;
}

// `runStatusTone` — the six stored run statuses (core/database.py documents
// them) reduced to the three things every renderer needs — is imported above
// and re-exported. It was defined here until `B78` measured a fifth ladder
// outside this file; see `runStatus.js` for why it moved and what it decides.

// The run-history dot. One caller — `_showRunHistory`.
//
// `B78` found two vocabularies in one map and only one of them had keys.
// `active`/`paused`/`completed` are TASK statuses; `error`/`failed` are RUN
// statuses; and the single caller passed `'active'` for a successful run and
// the raw run status otherwise. Measured on that tree, `queued`, `running`,
// `skipped` and `aborted` had no key at all, so four of the six runs a person
// can see drew the SAME grey dot — an aborted run and a queued one were the
// same mark in the list whose only job is to say what happened. `B78` added the
// four keys and copied the four colours out of `.task-log-status-*`.
//
// `B110` removes the copy. Copying them meant `#fbbf24` was the queued dot in
// two files — once as a CSS rule and once as a hex literal in a template
// string — so a theme edit moved one of them and not the other (`Law 14`). The
// history row now takes the class the Activity row takes, off the same
// `runStatusDotClass` derivation, and the sheet is the only palette. Two things
// come with that: `skipped` and `aborted` stop sharing one grey (the sheet
// splits them with a dashed border, which the old 8px inline span had no room
// for), and the neutral becomes `color-mix(in srgb, var(--fg) 30%, transparent)`
// — theme-aware, where `#888` was not.
//
// What went with the literals, and why it is not a subtraction (`Law 1`): the
// three TASK-status keys were unreachable. The one caller passes either a run
// status or the string `'active'`, which it substituted for `success` — so
// `paused` and `completed` could not be produced by any input a person has, and
// `active` only ever meant "this run succeeded". The caller passes the run's own
// status now and the substitution goes with the palette. A value outside the
// six still gets a dot: `runStatusDotClass` answers `''` and the bare
// `.task-log-status` base paints the neutral, which is what `#888` was.
function _statusDot(status) {
  const cls = runStatusDotClass(status);
  return `<span class="task-log-status${cls ? ` task-log-status-${cls}` : ''}"></span>`;
}

// `P8-22`. Keyed by the server's **semantic icon name**, not by action name.
// Every path here is the one that shipped; what changed is the key, so an
// eighteenth action arrives already drawn as long as it names one of these —
// and it does, because the same sixteen names are what `BUILTIN_ACTION_META`
// picks from. Adding a glyph is now the only edit a new icon needs.
//
// `terminal` and `book` are new, and they are why this re-key was not cosmetic:
// `ssh_command`, `run_script`, `run_local` and `cookbook_serve` were keyed by
// nothing and drew the generic gear.
const _TASK_ICONS = {
  chat:           '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',
  document:       '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/>',
  brain:          '<path d="M12 2a4 4 0 0 0-4 4v2H6a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V10a2 2 0 0 0-2-2h-2V6a4 4 0 0 0-4-4z"/>',
  search:         '<circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/>',
  envelope:       '<rect x="2" y="4" width="20" height="16" rx="2"/><path d="m22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7"/>',
  reply:          '<polyline points="9 17 4 12 9 7"/><path d="M20 18v-2a4 4 0 0 0-4-4H4"/>',
  translate:      '<path d="M5 8h9"/><path d="M9 4v4"/><path d="M4 13c2.2-.2 4.2-1.1 5.5-2.8"/><path d="M10.5 13c-1.1-.6-2-1.5-2.7-2.8"/><path d="M14 20l4-9 4 9"/><path d="M15.4 17h5.2"/>',
  'calendar-plus':'<rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/><path d="M7 14h5"/><path d="M7 18h8"/>',
  'calendar-tags':'<rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/><path d="M8 15h.01M12 15h.01M16 15h.01"/>',
  signature:      '<path d="M20 6 9 17l-5-5"/><path d="M14 6h6v6"/>',
  bell:           '<path d="M13.73 21a2 2 0 0 1-3.46 0"/><path d="M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9"/>',
  clock:          '<circle cx="12" cy="12" r="10"/><path d="M12 6v6l4 2"/>',
  'check-square': '<path d="M9 11l3 3L22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/>',
  'check-book':   '<path d="M9 11l3 3L22 4"/><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M4 4.5A2.5 2.5 0 0 1 6.5 2H20v15H6.5A2.5 2.5 0 0 0 4 19.5z"/>',
  terminal:       '<polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/>',
  book:           '<path d="M12 7v14"/><path d="M3 18a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h5a4 4 0 0 1 4 4 4 4 0 0 1 4-4h5a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1h-6a3 3 0 0 0-3 3 3 3 0 0 0-3-3z"/>',
  // Generic action fallback (gear)
  _action_default:'<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>',
  // LLM task fallback (chat bubble)
  _llm_default:   '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',
};

function _taskIcon(task) {
  // `P23-06` (WB-M-13): a workflow's start wears the Workbench's workflow mark.
  if (task && task.task_type === 'workflow') {
    return `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="opacity:0.4;flex-shrink:0;position:relative;top:-4px;">${WORKFLOW_GLYPH}</svg>`;
  }
  const node = _actionNode(task && task.action);
  let path = node ? _TASK_ICONS[node.icon] : null;
  if (!path) {
    path = task.task_type === 'action' ? _TASK_ICONS._action_default : _TASK_ICONS._llm_default;
  }
  return `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="opacity:0.4;flex-shrink:0;position:relative;top:-4px;">${path}</svg>`;
}

function _taskAiMark(task) {
  const kind = task?.task_type || task?.kind || '';
  // `P8-22`. This was a hand-kept `Set` of ten action names beside a
  // `TaskScheduler._MODEL_BACKED_ACTIONS` that decided whether the same action
  // took a model slot. One fact, two lists, and nothing checked they agreed.
  // The badge now reads the flag the scheduler reads.
  const aiAction = !!_actionNode(task?.action || '')?.model_backed;
  if (!(kind === 'llm' || kind === 'research' || task?.model || task?.endpointUrl || aiAction)) return '';
  return '<svg class="task-ai-mark" width="10" height="10" viewBox="0 0 24 24" fill="currentColor" aria-label="Uses model" title="Uses model"><path d="M12 0L14.59 8.41L23 12L14.59 15.59L12 24L9.41 15.59L1 12L9.41 8.41Z"/></svg>';
}


// ---- Render ----

// `P8-22`. `_CATEGORY_MAP` — nineteen action→category entries, two of them
// (`tidy_calendar`, `ping_events`) for actions that no longer exist — and
// `_CATEGORY_ORDER`, eleven names in the order the groups render, both lived
// here. They are `/meta/actions`'s `category` and `categories` now. The order
// is byte-identical to what shipped (Forge first so a just-saved schedule is at
// the top, then the order users have already learned); it is stated once, in
// `src/builtin_actions.ACTION_CATEGORY_ORDER`, and read here.
const _CATEGORY_ICONS = {
  Calendar:  '<rect x="3" y="4" width="18" height="18" rx="2"/><line x1="16" y1="2" x2="16" y2="6"/><line x1="8" y1="2" x2="8" y2="6"/><line x1="3" y1="10" x2="21" y2="10"/>',
  Email:     '<rect x="2" y="4" width="20" height="16" rx="2"/><path d="m22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7"/>',
  Chats:     '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',
  Documents: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/>',
  Brain:     '<path d="M12 2a4 4 0 0 0-4 4v2H6a2 2 0 0 0-2 2v10a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V10a2 2 0 0 0-2-2h-2V6a4 4 0 0 0-4-4z"/>',
  Research:  '<circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/>',
  Skills:    '<path d="M9 11l3 3L22 4"/><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M4 4.5A2.5 2.5 0 0 1 6.5 2H20v15H6.5A2.5 2.5 0 0 0 4 19.5z"/>',
  Assistant: '<circle cx="12" cy="12" r="10"/><circle cx="12" cy="10" r="3"/><path d="M7 18a5 5 0 0 1 10 0"/>',
  System:    '<rect x="2" y="3" width="20" height="14" rx="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/>',
  // Forge icon — matches the recipe-book glyph used on the sidebar.
  Forge:  '<path d="M12 7v14"/><path d="M3 18a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h5a4 4 0 0 1 4 4 4 4 0 0 1 4-4h5a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1h-6a3 3 0 0 0-3 3 3 3 0 0 0-3-3z"/>',
  Other:     '<circle cx="12" cy="12" r="3"/>',
};

function _categoryFor(task) {
  if (task.task_type === 'action' && task.action) {
    return _actionNode(task.action)?.category || 'Other';
  }
  // LLM tasks → Assistant if linked to a crew member, else Other
  if (task.task_type === 'llm' || !task.task_type) {
    return task.crew_member_id ? 'Apollo' : 'Other';
  }
  return 'Other';
}

// ---- Multi-select mode (mirrors the library's Select / bulk-bar) ----
function _taskEnterSelect() {
  _taskSelectMode = true; _taskSelected.clear();
  document.getElementById('tasks-bulk-bar')?.classList.remove('hidden');
  const _sb = document.getElementById('tasks-select-btn');
  if (_sb) { _sb.classList.add('active'); _sb.textContent = 'Cancel'; }
  _taskUpdateBulkCount();
  _renderList();
}
function _taskExitSelect() {
  _taskSelectMode = false; _taskSelected.clear();
  document.getElementById('tasks-bulk-bar')?.classList.add('hidden');
  const _sb = document.getElementById('tasks-select-btn');
  if (_sb) { _sb.classList.remove('active'); _sb.textContent = 'Select'; }
  const sa = document.getElementById('tasks-select-all'); if (sa) sa.checked = false;
  _renderList();
}
function _taskToggleSelectAll() {
  const sa = document.getElementById('tasks-select-all');
  if (!sa) return;
  if (sa.checked) _tasks.forEach(t => _taskSelected.add(t.id)); else _taskSelected.clear();
  _taskUpdateBulkCount();
  _renderList();
}
function _taskUpdateBulkCount() {
  const c = document.getElementById('tasks-selected-count');
  if (c) c.textContent = `${_taskSelected.size} Selected`;
  const del = document.getElementById('tasks-bulk-delete');
  if (del) del.disabled = _taskSelected.size === 0;
}
async function _taskBulkDelete() {
  const ids = [..._taskSelected];
  if (!ids.length || _taskBulkDeleting) return;
  const ok = uiModule?.styledConfirm
    ? await uiModule.styledConfirm(`Delete ${ids.length} task${ids.length > 1 ? 's' : ''}? This cannot be undone.`, { confirmText: 'Delete', danger: true })
    : confirm(`Delete ${ids.length} task(s)?`);
  if (!ok) return;
  _taskBulkDeleting = true;
  const countEl = document.getElementById('tasks-selected-count');
  const deleteBtn = document.getElementById('tasks-bulk-delete');
  const cancelBtn = document.getElementById('tasks-bulk-cancel');
  const selectAll = document.getElementById('tasks-select-all');
  const originalDeleteHtml = deleteBtn?.innerHTML || '';
  let busySpinner = null;
  if (deleteBtn) {
    deleteBtn.disabled = true;
    deleteBtn.classList.add('tasks-bulk-loading');
    deleteBtn.innerHTML = '<span class="tasks-bulk-loading-label">Deleting</span>';
    busySpinner = spinnerModule.create('', 'clean', 'whirlpool');
    const spEl = busySpinner.createElement();
    spEl.classList.add('tasks-bulk-whirlpool');
    deleteBtn.appendChild(spEl);
    busySpinner.start();
  }
  if (cancelBtn) cancelBtn.disabled = true;
  if (selectAll) selectAll.disabled = true;
  if (countEl) countEl.textContent = `Deleting 0/${ids.length}…`;
  _setTaskCardsDeleting(ids, true);
  const deletedIds = [];
  let finished = 0;
  try {
    const results = await Promise.allSettled(ids.map(async (id) => {
      try {
        await _deleteTask(id);
        deletedIds.push(id);
      } finally {
        finished += 1;
        if (countEl) countEl.textContent = `Deleting ${finished}/${ids.length}…`;
      }
    }));
    const failed = results.filter(r => r.status === 'rejected').length;
    await _animateTaskRemoval(deletedIds);
    if (uiModule) {
      const msg = failed
        ? `Deleted ${deletedIds.length}, failed ${failed}`
        : `Deleted ${deletedIds.length} task${deletedIds.length > 1 ? 's' : ''}`;
      uiModule.showToast(msg);
    }
    await _fetchTasks();
  } finally {
    _setTaskCardsDeleting(ids, false);
    if (busySpinner) busySpinner.destroy();
    if (deleteBtn) {
      deleteBtn.classList.remove('tasks-bulk-loading');
      deleteBtn.innerHTML = originalDeleteHtml || deleteBtn.innerHTML;
    }
    if (cancelBtn) cancelBtn.disabled = false;
    if (selectAll) selectAll.disabled = false;
    _taskBulkDeleting = false;
    _taskExitSelect();  // clears selection + re-renders the fresh list
  }
}

// Category filter chips (library-style tags) — solo-select: click one to
// show only that category, click it again to clear. Hidden if ≤1 category.
function _renderTaskChips() {
  const bar = document.getElementById('tasks-filter-chips');
  if (!bar) return;
  const counts = {};
  for (const t of _tasks) { const c = _categoryFor(t); counts[c] = (counts[c] || 0) + 1; }
  const cats = Object.keys(counts).sort((a, b) => {
    const order = _categoryOrder();
    const ia = order.indexOf(a), ib = order.indexOf(b);
    return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
  });
  if (_taskFilter && !counts[_taskFilter]) _taskFilter = null;
  bar.innerHTML = '';
  bar.style.display = cats.length > 1 ? 'flex' : 'none';
  // Exact library style: .memory-cat-chip, an "all (N)" chip, then one per
  // category with its count. Clicking "all" clears the filter.
  // `B610`. A category's chip carries its glyph (`_CATEGORY_ICONS`), as the
  // document library's folder chips beside these carry theirs. The glyphs
  // were drawn nowhere — their one reader was a test checking the names
  // agree — and "all" stays bare, as it is everywhere.
  const mkChip = (label, value, active) => {
    const b = document.createElement('button');
    b.className = 'memory-cat-chip' + (active ? ' active' : '');
    const glyph = value ? _CATEGORY_ICONS[value] : '';
    if (glyph) {
      b.innerHTML = `<svg class="task-cat-chip-icon" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" style="vertical-align:-1px;margin-right:4px;">${glyph}</svg>`;
      b.appendChild(document.createTextNode(label));
    } else {
      b.textContent = label;
    }
    b.addEventListener('click', () => { _taskFilter = value; _renderList(); });
    bar.appendChild(b);
  };
  // `B1241` (round 2): "all", bare — the tab says "Tasks 19", and "all (19)"
  // said it again under it (measured on `a936b5c`). Activity's chips already
  // read "all".
  mkChip('all', null, !_taskFilter);
  for (const c of cats) mkChip(`${c} (${counts[c]})`, c, _taskFilter === c);
}

const _TASK_CACHE_LABELS = {
  summarize_emails: 'email summaries',
  draft_email_replies: 'AI reply drafts',
  email_auto_translate: 'email translations',
  extract_email_events: 'email calendar cache',
  learn_sender_signatures: 'sender signatures',
  check_email_urgency: 'email tags',
};

function _taskClearCacheLabel(taskOrEntry) {
  return _TASK_CACHE_LABELS[taskOrEntry?.action || ''] || '';
}

/** `P10-06`. A task card's name, as the card's keyboard control (see
 *  `_renderList`). Its own function so a test can render one. */
function _taskNameButton(task) {
  return `<button type="button" class="memory-item-title task-card-toggle" aria-expanded="false">${_escHtml(task && task.name)}</button>`;
}

function _renderList() {
  const list = document.getElementById('tasks-list');
  if (!list) return;
  list.innerHTML = '';
  // Sync the count badges (tab + header).
  const _tabCount = document.getElementById('tasks-tab-count');
  if (_tabCount) _tabCount.textContent = _tasks.length;
  const _headCount = document.getElementById('tasks-head-count');
  // `P23-05` (COPY-U-15): the count is the tab's; the header is bare.
  if (_headCount) _headCount.textContent = '';

  if (_tasks.length === 0) {
    // Differentiate "still loading" from "really empty" so the first paint
    // shows the app whirlpool (matching the document library) rather than a
    // misleading "No tasks yet" message before the fetch completes.
    if (!_tasksFetched) {
      list.appendChild(spinnerModule.createLoadingRow('Loading…'));
    } else {
      list.innerHTML = '<div style="opacity:0.4;font-size:12px;text-align:center;padding:24px 0;">No tasks yet.</div>';
    }
    return;
  }

  _renderTaskChips();

  // Filter by the active category tag + search query, then flatten into one
  // list (the tag chips replace the old per-category collapsible headers).
  const q = _taskSearch.trim().toLowerCase();
  const visible = _tasks.filter(t => {
    if (_taskFilter && _categoryFor(t) !== _taskFilter) return false;
    if (q && !(`${t.name} ${t.prompt || ''} ${t.action || ''}`.toLowerCase().includes(q))) return false;
    return true;
  });
  const _statusRank = { active: 0, paused: 1, completed: 2 };
  visible.sort((a, b) => {
    if (_taskSort === 'name') return (a.name || '').localeCompare(b.name || '');
    if (_taskSort === 'status') {
      const sa = _statusRank[a.status] ?? 9, sb = _statusRank[b.status] ?? 9;
      if (sa !== sb) return sa - sb;
      return (a.name || '').localeCompare(b.name || '');
    }
    // 'recent' (default): category order, then name.
    const order = _categoryOrder();
    const ia = order.indexOf(_categoryFor(a)), ib = order.indexOf(_categoryFor(b));
    if (ia !== ib) return (ia < 0 ? 99 : ia) - (ib < 0 ? 99 : ib);
    return (a.name || '').localeCompare(b.name || '');
  });
  if (visible.length === 0) {
    list.innerHTML = '<div style="opacity:0.4;font-size:12px;text-align:center;padding:24px 0;">No matching tasks.</div>';
    return;
  }

  for (const task of visible) {
    const card = document.createElement('div');
    card.className = 'memory-item task-card' + (task.status === 'paused' ? ' task-paused' : '');
    card.dataset.id = task.id;

    // Title row: icon + name (left); status pill + chevron/actions (right).
    // The status pill replaces the old dot and doubles as pause/resume.
    const titleRow = document.createElement('div');
    titleRow.style.cssText = 'display:flex;align-items:center;gap:6px;cursor:pointer;';
    // `B1576`. Opens the task from the keyboard too; it holds the status
    // button, so it is focusable and pressed by `a11y.js`'s delegated activation.
    titleRow.tabIndex = 0;
    titleRow.dataset.a11yActivatable = '1';
    const statusBadge = task.status === 'paused'
      ? `<button type="button" class="task-status-badge task-state-badge task-paused-badge" data-task-status-action="resume" title="Paused - click to resume" style="position:relative;top:4px;"><svg width="10" height="10" viewBox="0 0 24 24" fill="currentColor"><rect x="6" y="5" width="4" height="14" rx="1"/><rect x="14" y="5" width="4" height="14" rx="1"/></svg><span class="task-state-label">paused</span></button>`
      : task.status === 'active'
        ? `<button type="button" class="task-status-badge task-state-badge task-active-badge" data-task-status-action="pause" title="Active - click to pause" style="position:relative;top:4px;">${playIcon({ size: 10 })}<span class="task-state-label">active</span></button>`
        : '';
    const builtinBadge = task.is_builtin
      ? `<span class="task-builtin-badge${task.is_modified ? ' modified' : ''}" title="${task.is_modified ? 'Built-in task — edited from its default' : 'Built-in task'}">built-in${task.is_modified ? ' · edited' : ''}</span>`
      : '';
    // `P10-06`. The task's name is the card's keyboard control: a real
    // `<button>` that opens the card's detail (last run, what it does, Run
    // and Edit) the way a click on the row does, because pressing it IS a
    // click on the row (the handler below). The row itself cannot be the
    // button — it holds two of its own, the status pill and the kebab
    // (`P10-02`'s rule). Measured 2026-09-27 before this: Tab reached a
    // card's status pill and kebab and never its detail. The class did not
    // move; the tag did.
    titleRow.innerHTML = `${_taskIcon(task)}${_taskNameButton(task)}${_taskAiMark(task)}${builtinBadge}<span style="flex:1;"></span>${statusBadge}`;

    // ... menu button (hover to show)
    const actionsWrap = document.createElement('div');
    actionsWrap.className = 'memory-item-actions';
    const menuBtn = document.createElement('button');
    menuBtn.className = 'memory-item-btn';
    menuBtn.title = 'Actions';
    menuBtn.style.position = 'relative';
    menuBtn.style.top = '4px';
    menuBtn.innerHTML = '<svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><circle cx="12" cy="5" r="2"/><circle cx="12" cy="12" r="2"/><circle cx="12" cy="19" r="2"/></svg>';
    menuBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      const items = [];
      // Run now stays in the kebab too for users coming from muscle-memory /
      // mobile long-press. The expanded card also shows it next to Edit.
      if (task.status !== 'completed') items.push({ label: 'Run now', icon: '<polyline points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/>', action: () => _doRunNow(task.id) });
      // `P22-04`. Beside Run now, because it is the question to ask before
      // pressing it. The plan is drawn on the card, so the card opens.
      if (task.status !== 'completed') items.push({ label: 'Show me what this would do', icon: '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>', action: () => { setDetailOpen(true); _doDryRun(task.id, dryPlan, dryBtn); } });
      items.push({ label: task.task_type === 'workflow' ? 'Edit in the Workbench' : 'Edit', icon: '<path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/><path d="M18.5 2.5a2.12 2.12 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"/>', action: () => _editTask(task) });
      if (task.status === 'active') items.push({ label: 'Pause', icon: '<rect x="6" y="4" width="4" height="16"/><rect x="14" y="4" width="4" height="16"/>', action: () => _doPause(task.id) });
      else if (task.status === 'paused') items.push({ label: 'Resume', icon: PLAY_GLYPH, action: () => _doResume(task.id) });
      items.push({ label: 'History', icon: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>', action: () => _showRunHistory(task.id, task.name) });
      // `P8-34`. Beside History because they are the same question asked two
      // ways — History is what this task did, Workflow is what it is part of.
      // `P22-02`: Workflow opens the Workbench on this task's workflow, and the
      // Mermaid drawing stays one item down as *Read as a diagram*.
      // `B1092`: one word per thing — a task's chain is a chain (the chip says
      // "Part of a 4-step chain"); "Workflow" is a workflow's start only, the
      // named document on the Workbench's shelf.
      items.push({ label: task.task_type === 'workflow' ? 'Workflow' : 'Chain', icon: WORKFLOW_GLYPH, action: () => _openInWorkbench(task) });
      items.push({ label: 'Read as a diagram', icon: '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>', action: () => _showWorkflowDiagram(task.id, task.name) });
      if (task.is_builtin && task.is_modified) {
        items.push({ label: 'Revert to default', icon: '<polyline points="1 4 1 10 7 10"/><path d="M3.51 15a9 9 0 1 0 2.13-9.36L1 10"/>', action: () => _doRevert(task.id) });
      }
      if (_taskClearCacheLabel(task)) {
        items.push({ label: 'Clear cache', icon: '<path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M19 6l-1 14H6L5 6"/><path d="M10 11v5"/><path d="M14 11v5"/>', action: () => _doClearTaskCache(task.id, _taskClearCacheLabel(task)) });
      }
      items.push({ label: 'Delete', icon: '<polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/>', action: () => _doDelete(task.id), danger: true });
      _showTaskDropdown(menuBtn, items);
    });
    actionsWrap.appendChild(menuBtn);
    titleRow.appendChild(actionsWrap);

    // Content area
    const content = document.createElement('div');
    content.style.cssText = 'flex:1;min-width:0;position:relative;top:1px;';

    content.appendChild(titleRow);

    // Slim meta line (always visible): schedule · next · run count.
    const metaParts = [_scheduleLabel(task)];
    // `P22-03`. Said beside the schedule it changes, so "09:00 Sydney, retry 3
    // times" set in the form reads back the same on the card.
    const retries = _retryWords(task);
    if (retries) metaParts.push(retries);
    // `B675`. A run that asked to come back later leaves no row, so the next
    // run's line says it, with the action's own reason — or a task deferring
    // on every tick reads as a task that is simply not running.
    const deferred = _deferredWords(task);
    if (deferred) metaParts.push(deferred);
    else if (task.next_run && task.status === 'active') metaParts.push('Next: ' + _relativeTime(task.next_run));
    if (task.run_count > 0) metaParts.push(task.run_count + ' run' + (task.run_count !== 1 ? 's' : ''));
    const meta = document.createElement('div');
    meta.className = 'memory-item-meta';
    meta.style.cssText = 'font-size:10px;opacity:0.4;margin-top:-1px;';
    meta.textContent = metaParts.join(' · ');
    content.appendChild(meta);

    // `P8-34` / `P8-00`. A chained task looked exactly like a lone one: `edges`
    // has been on every task in this payload since `P8-26` and nothing drew it,
    // so the only way to find out that finishing this task starts another was
    // to open Edit and read the "Then run" dropdown. The chip says so on the
    // card; the kebab keeps the entry for anyone who goes looking there first.
    // `B1046`: the chip — the most visible door on a chained card — opens the
    // Workbench on that workflow, where it can be changed, as ⋮ → *Workflow*
    // does; the read-only drawing stays one item under it, *Read as a diagram*.
    if (_graph.edges && _graph.edges.length) {
      const steps = componentOf(_graph, task.id).nodes.length;
      if (steps > 1) {
        const chip = document.createElement('button');
        chip.type = 'button';
        chip.className = 'task-workflow-chip';
        // `P23-05` (`B1092`, Doc 2 § 5): a chain is a chain — the word
        // *workflow* is the Workbench's document, which this card is not.
        chip.title = 'Open this chain in the Workbench';
        chip.textContent = `Part of a ${steps}-step chain`;
        chip.addEventListener('click', (e) => {
          e.stopPropagation();
          _openInWorkbench(task);
        });
        content.appendChild(chip);
      }
    }
    // `P23-06` (WB-M-13). The card that IS a workflow said nothing — only ⋮ →
    // *Edit in the Workbench* told — while the chain cards beside it wore a
    // chip. It wears one too: a door to the Workbench, on this workflow.
    if (task.task_type === 'workflow') {
      const chip = document.createElement('button');
      chip.type = 'button';
      chip.className = 'task-workflow-chip';
      chip.title = 'Open this workflow in the Workbench';
      chip.textContent = 'Workflow';
      chip.addEventListener('click', (e) => {
        e.stopPropagation();
        _openInWorkbench(task);
      });
      content.appendChild(chip);
    }

    const statusPill = titleRow.querySelector('[data-task-status-action]');
    if (statusPill) {
      statusPill.addEventListener('click', async (e) => {
        e.stopPropagation();
        if (statusPill.dataset.taskStatusAction === 'pause') await _doPause(task.id);
        else await _doResume(task.id);
      });
    }

    // Expandable detail (revealed on click) — like the library doc/chat cards:
    // extra meta + last-run result + description.
    const detail = document.createElement('div');
    detail.style.cssText = 'display:none;margin-top:7px;padding:8px 0 2px;border-top:1px solid var(--border);position:relative;';
    const detailActions = document.createElement('div');
    detailActions.className = 'task-detail-actions';
    detailActions.style.cssText = 'display:flex;justify-content:flex-end;gap:6px;margin-top:7px;';
    // `P22-04` / `B802(a)`. The dry run `P8-33` built, on the card. Labelled
    // with the question rather than "Test" or "Dry run", because the word a
    // person reads decides whether they trust it to send nothing — and the
    // answer is drawn here, under the buttons, where they pressed it.
    const dryPlan = document.createElement('div');
    dryPlan.className = 'task-dry-plan';
    dryPlan.hidden = true;
    dryPlan.setAttribute('role', 'status');
    let dryBtn = null;
    if (task.status !== 'completed') {
      dryBtn = document.createElement('button');
      dryBtn.type = 'button';
      dryBtn.className = 'memory-toolbar-btn task-detail-dry-btn';
      dryBtn.title = 'Plans a run and shows it here. Nothing runs and nothing changes.';
      dryBtn.textContent = 'Show me what this would do';
      dryBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        _doDryRun(task.id, dryPlan, dryBtn);
      });
      detailActions.appendChild(dryBtn);
    }
    if (task.status !== 'completed') {
      const runBtn = document.createElement('button');
      runBtn.className = 'memory-toolbar-btn task-detail-run-btn';
      runBtn.title = 'Run now';
      runBtn.innerHTML = '<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-1px;margin-right:4px;"><polyline points="13 2 3 14 12 14 11 22 21 10 12 10 13 2"/></svg>Run';
      runBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        _doRunNow(task.id);
      });
      detailActions.appendChild(runBtn);
    }
    const editBtn = document.createElement('button');
    editBtn.className = 'memory-toolbar-btn task-detail-edit-btn';
    editBtn.title = 'Edit task';
    editBtn.innerHTML = '<svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-1px;margin-right:4px;"><path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/><path d="M18.5 2.5a2.12 2.12 0 0 1 3 3L12 15l-4 1 1-4 9.5-9.5z"/></svg>Edit';
    if (task.task_type === 'workflow') editBtn.title = 'Open this workflow in the Workbench';
    editBtn.addEventListener('click', (e) => {
      e.stopPropagation();
      _editTask(task);
    });
    detailActions.appendChild(editBtn);
    const extra = [];
    if (task.last_run) extra.push('Last: ' + _relativeTime(task.last_run));
    if (task.output_target && task.output_target !== 'session') extra.push('→ ' + task.output_target.replace(/^mcp__/, '').replace(/__/g, ' › '));
    if (task.model) extra.push('model: ' + (task.model.split('/').pop() || task.model));
    // `P22-03`. The ceiling a run is held to, when one is set.
    const limitWords = _timeLimitWords(task.timeout_seconds);
    if (limitWords) extra.push('time limit: ' + limitWords);
    // `B1475`. The networks its runs are held to, when it names any.
    if (Array.isArray(task.networks) && task.networks.length) extra.push('networks: ' + task.networks.join(', '));
    if (extra.length) {
      const ex = document.createElement('div');
      ex.style.cssText = 'font-size:10px;opacity:0.4;margin-bottom:6px;';
      ex.textContent = extra.join(' · ');
      detail.appendChild(ex);
    }
    if (task.last_run_status) {
      // Three outcomes, not two. The old form was `isErr ? red ✗ : green ✓`,
      // so "Action 'x' requires admin privileges" got a green tick the moment
      // B07 re-filed it as `skipped` — and `aborted` and `running` always had
      // one. Anything that is neither a success nor a failure gets the neutral
      // dot and says what it was.
      const tone = runStatusTone(task.last_run_status);
      const isErr = tone === 'error';
      // `B110`. The stripe, its tint and the glyph were painted from a colour
      // string built here — `var(--red,#e06c75)` / `var(--green,#50fa7b)` /
      // a `color-mix` on `--fg` — which made this file the second place a run
      // status has a palette. The three variants are `.task-lastrun-*` rules in
      // the sheet now, holding the SAME tokens and the same fallbacks, so the
      // rendering does not move and a theme edit reaches the badge with
      // everything else (`Law 14`).
      const variant = isErr ? 'error' : tone === 'ok' ? 'ok' : 'info';
      const mark = isErr ? '✗' : tone === 'ok' ? '✓' : '·';
      // `B84`. Three registers in six lines: two human sentences and, for
      // `skipped`/`aborted`/`running`, the raw stored value — *skipped (no
      // detail)* beside *Failed (no detail)*. All three read the same word out
      // of the shared table now. `Success` and `Failed` are that table's `job`
      // entries BECAUSE they were these two strings, so both sentences are
      // byte-identical to what shipped and only the third one changes.
      const word = runStatusLabel(task.last_run_status, 'job');
      const empty = tone === 'ok' ? `${word} (no output)` : `${word} (no detail)`;
      const result = (task.last_run_result || '').trim();
      const prev = result.length > 200 ? result.slice(0, 200) + '…' : result;
      const lr = document.createElement('div');
      lr.className = `task-lastrun task-lastrun-${variant}`;
      lr.innerHTML = `<span class="task-lastrun-mark">${mark}</span> <span class="task-lastrun-text">${_escHtml(prev) || empty}</span>`;
      lr.title = 'Open full history';
      lr.tabIndex = 0;                      // `B1576`: a button to a keyboard too (`a11y.js`)
      lr.setAttribute('role', 'button');
      lr.dataset.a11yActivatable = '1';
      lr.addEventListener('click', (e) => { e.stopPropagation(); _showRunHistory(task.id, task.name); });
      detail.appendChild(lr);
    }
    const taskType = task.task_type || 'llm';
    const p = task.prompt || '';
    if (p || taskType === 'action') {
      const desc = document.createElement('div');
      desc.style.cssText = 'font-size:11px;opacity:0.6;line-height:1.4;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;word-break:break-word;';
      if (taskType === 'action') {
        const am = (_builtinActions || []).find(a => a.name === task.action);
        desc.textContent = am?.description || task.action || '—';
      } else {
        desc.textContent = p;
      }
      detail.appendChild(desc);
    }
    detail.appendChild(detailActions);
    detail.appendChild(dryPlan);
    content.appendChild(detail);

    // Select-mode checkbox (mirrors the library's .memory-select-cb).
    if (_taskSelectMode) {
      if (_taskSelected.has(task.id)) card.classList.add('selected');
      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.className = 'memory-select-cb';
      cb.checked = _taskSelected.has(task.id);
      cb.addEventListener('click', (e) => e.stopPropagation());
      cb.addEventListener('change', () => {
        if (cb.checked) _taskSelected.add(task.id); else _taskSelected.delete(task.id);
        card.classList.toggle('selected', cb.checked);
        _taskUpdateBulkCount();
        const sa = document.getElementById('tasks-select-all');
        if (sa) sa.checked = _tasks.length > 0 && _tasks.every(t => _taskSelected.has(t.id));
      });
      titleRow.insertBefore(cb, titleRow.firstChild);
    }

    // Open or close the card's detail. One function because two things do it:
    // a click on the row, and the kebab's *Show me what this would do*, whose
    // answer is drawn inside the detail (`P22-04`).
    function setDetailOpen(open) {
      detail.style.display = open ? '' : 'none';
      card.classList.toggle('expanded', open);
      const toggle = titleRow.querySelector('.task-card-toggle');
      if (toggle) toggle.setAttribute('aria-expanded', String(open));
    }

    // Title-row click: in select mode toggle the checkbox; otherwise expand.
    titleRow.addEventListener('click', (e) => {
      if (card._suppressNextClick) return;  // long-press just opened the menu
      if (e.target.closest('.memory-item-actions')) return;
      if (_taskSelectMode) {
        if (e.target.classList.contains('memory-select-cb')) return;
        const cb = titleRow.querySelector('.memory-select-cb');
        if (cb) { cb.checked = !cb.checked; cb.dispatchEvent(new Event('change')); }
        return;
      }
      setDetailOpen(detail.style.display === 'none');
    });

    // Long-press (mobile) opens the ⋮ actions menu.
    _attachTaskLongPress(card, menuBtn);

    card.appendChild(content);
    list.appendChild(card);
  }
  // Domino-in cascade on the first render-with-cards after opening — same
  // staggered entrance the gallery / document library uses. We consume the
  // flag here OR in the early-return branches above so subsequent re-renders
  // (search, filter, edit) don't replay it. Note: opening with 0 tasks AND
  // hitting the early-return ALSO clears the flag, so creating a first task
  // afterwards won't replay the cascade — keeps the entrance scoped to the
  // very first render of the panel.
  if (_tasksCascadeNext && list.children.length) {
    list.classList.remove('tasks-just-opened');
    void list.offsetWidth;  // force reflow so the class re-fires on re-add
    list.classList.add('tasks-just-opened');
    setTimeout(() => list.classList.remove('tasks-just-opened'), 900);
  }
  _tasksCascadeNext = false;
}

function _btn(label, onClick) {
  const b = document.createElement('button');
  b.className = 'task-btn';
  b.textContent = label;
  b.addEventListener('click', (e) => { e.stopPropagation(); onClick(); });
  return b;
}

// Long-press a task card (mobile) to open its ⋮ actions menu. Hold 500ms;
// moving the finger >10px or releasing early cancels. Mirrors the library.
function _attachTaskLongPress(card, menuBtn) {
  let hold = null, start = null;
  const cancel = () => { if (hold) { clearTimeout(hold); hold = null; } start = null; };
  card.addEventListener('pointerdown', (e) => {
    if (e.target.closest('.memory-item-actions, .memory-select-cb, button, a, input')) return;
    start = { x: e.clientX, y: e.clientY };
    hold = setTimeout(() => {
      hold = null;
      card._suppressNextClick = true;
      setTimeout(() => { card._suppressNextClick = false; }, 400);
      if (navigator.vibrate) { try { navigator.vibrate(15); } catch (_) {} }
      menuBtn.click();
    }, 500);
  });
  card.addEventListener('pointermove', (e) => {
    if (start && Math.hypot(e.clientX - start.x, e.clientY - start.y) > 10) cancel();
  });
  card.addEventListener('pointerup', cancel);
  card.addEventListener('pointercancel', cancel);
}

function _showTaskDropdown(anchor, items) {
  const existing = document.querySelector('.task-dropdown');
  if (existing && existing._anchor === anchor) {
    if (typeof existing._dismiss === 'function') existing._dismiss();
    else existing.remove();
    return;
  }
  document.querySelectorAll('.task-dropdown').forEach(d => {
    if (typeof d._dismiss === 'function') d._dismiss();
    else dismissOrRemove(d);
  });
  const dd = document.createElement('div');
  dd.className = 'task-dropdown';
  dd._anchor = anchor;
  dd.style.cssText = `position:fixed;z-index:${topPortalZ()};background:var(--panel);border:1px solid var(--border);border-radius:6px;box-shadow:0 4px 12px rgba(0,0,0,0.3);padding:4px;min-width:120px;`;
  items.forEach(item => {
    const btn = document.createElement('button');
    btn.style.cssText = 'display:flex;align-items:center;gap:8px;width:100%;text-align:left;padding:6px 10px;border:none;background:none;color:var(--fg);font-size:11px;font-family:inherit;cursor:pointer;border-radius:4px;transition:background 0.1s;';
    if (item.danger) btn.style.color = 'var(--color-error)';
    if (item.icon) {
      btn.innerHTML = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="opacity:0.6;flex-shrink:0;">${item.icon}</svg><span>${item.label}</span>`;
    } else {
      btn.textContent = item.label;
    }
    btn.addEventListener('mouseenter', () => { btn.style.background = 'color-mix(in srgb, var(--fg) 8%, transparent)'; });
    btn.addEventListener('mouseleave', () => { btn.style.background = 'none'; });
    btn.addEventListener('click', (e) => { e.stopPropagation(); close(); item.action(); });
    dd.appendChild(btn);
  });
  document.body.appendChild(dd);
  // Sit above the currently-raised tool modal at any stack depth (#4720): the
  // modal bring-to-front counter climbs unbounded, so a hardcoded z eventually
  // loses. topPortalZ() derives the value from the live tool-window stack.
  dd.style.zIndex = String(topPortalZ());
  const rect = anchor.getBoundingClientRect();
  let top = rect.bottom + 4;
  let left = rect.right - dd.offsetWidth;
  if (left < 8) left = 8;
  if (top + dd.offsetHeight > window.innerHeight - 8) top = rect.top - dd.offsetHeight - 4;
  dd.style.top = top + 'px';
  dd.style.left = left + 'px';
  const openedAt = performance.now();
  const close = bindMenuDismiss(dd, () => { dd.remove(); }, (ev) => {
    // Ignore any clicks that occur within 250ms of the open (covers touch
    // "ghost click" duplicates that were firing right after pointerup and
    // removing the dropdown before the user could see it) — treat as inside.
    if (performance.now() - openedAt < 250) return false;
    return !dd.contains(ev.target);
  });
  dd._dismiss = () => {
    close();
  };
}

// ---- Presets ----

const _TASK_PRESETS = [
  { label: 'Prompt on schedule',    desc: 'Run a prompt daily, weekly, etc.',             taskType: 'llm',      triggerType: 'schedule' },
  { label: 'Prompt on event',       desc: 'Trigger every N chats or messages',            taskType: 'llm',      triggerType: 'event' },
  { label: 'Research on schedule',  desc: 'Run deep research on a topic',                 taskType: 'research', triggerType: 'schedule' },
  { label: 'Research on event',     desc: 'Run deep research after app events',           taskType: 'research', triggerType: 'event' },
  { label: 'Action on schedule',    desc: 'Run tidy/cleanup on a timer',                  taskType: 'action',   triggerType: 'schedule' },
  { label: 'Action on event',       desc: 'Run tidy/cleanup every N chats or messages',   taskType: 'action', triggerType: 'event' },
  { label: 'Webhook triggered',     desc: 'Trigger via external HTTP call',               taskType: 'llm',      triggerType: 'webhook' },
  // `B3021`. The scheduler's other work, made in the same form.
  { label: 'Agent on schedule',     desc: 'One of the agents, doing its job on its own',  kind: 'agent' },
  { label: 'Workflow',              desc: 'Several steps in a row, drawn in the Workbench', kind: 'workflow' },
  { label: 'Apollo’s check-ins',    desc: 'When Apollo briefs you, and its quiet hours',  kind: 'checkins' },
];

/** `B3021`. The kinds beside the task's own, for the tools this person has. */
function _moreKinds() {
  const openBench = (opts) => {
    const from = _open ? 'tasks-modal' : undefined;
    if (from) backStack.noteOpener('workbench-modal', from);
    return import('./workbench/workbench.js')
      .then((wb) => wb.openWorkbench({ room: 'automations', describeTrigger: _scheduleLabel, from, ...opts }))
      .catch(() => uiModule.showError('The Workbench did not load. Reload the page and try again.'));
  };
  return scheduleKinds({
    say: (text) => uiModule.showToast(text),
    done: () => _formSaved(),
    cancel: () => { _formDirty = false; _switchTab('tasks'); },
    openWorkflow: (id) => openBench({ workflowId: id }),
    describeWorkflow: (text) => openBench({ describe: text }),
  });
}

// Icon for each preset, keyed off task/trigger type (24x24 stroke SVG).
function _presetIcon(p) {
  const wrap = (inner) => `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="opacity:0.4;flex-shrink:0;">${inner}</svg>`;
  if (p.kind === 'agent') return wrap('<rect x="4" y="8" width="16" height="12" rx="3"/><path d="M12 4v4"/><path d="M9 13h.01M15 13h.01"/>');
  if (p.kind === 'workflow') return wrap('<rect x="3" y="3" width="7" height="6" rx="1.5"/><rect x="14" y="15" width="7" height="6" rx="1.5"/><path d="M6.5 9v5a3 3 0 0 0 3 3H14"/>');
  if (p.kind === 'checkins') return wrap('<circle cx="12" cy="12" r="4"/><path d="M12 3v2M12 19v2M3 12h2M19 12h2"/>');
  if (p.taskType === 'research') return wrap('<circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/>');
  if (p.taskType === 'action') return wrap('<path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10z"/>'); // sparkle
  if (p.triggerType === 'webhook') return wrap('<path d="M9 17H7A5 5 0 0 1 7 7h2"/><path d="M15 7h2a5 5 0 0 1 0 10h-2"/><line x1="8" y1="12" x2="16" y2="12"/>'); // link
  if (p.triggerType === 'event') return wrap('<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>'); // activity pulse
  return wrap('<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>'); // clock (scheduled prompt)
}

function _showPresetPicker() {
  _releaseLayers();   // `P23-01`: the form it replaces leaves the Escape stack
  const modal = document.getElementById('tasks-modal');
  if (!modal) return;
  const body = modal.querySelector('.modal-body');
  if (!body) return;

  let html = '<div class="admin-card" style="flex:1;display:flex;flex-direction:column;overflow:hidden;">';
  html += '<div style="display:flex;align-items:baseline;gap:8px;margin-bottom:2px;"><h2 style="margin:0;padding:0;line-height:1;">Add task</h2></div>';
  html += '<p class="memory-desc" style="position:relative;top:4px;">Describe it, or pick what should run.</p>';
  // flex-wrap + min-width:0 on the input lets the row collapse cleanly
  // on narrow modal widths instead of pushing the AI button past the
  // right edge. margin-left:-4px nudges the compose row 4px into the
  // description bar above so the input lines up with it visually.
  html += '<div class="task-ai-compose" style="display:flex;gap:6px;margin:6px 0 10px -4px;flex-wrap:wrap;align-items:center;">'
    + '<input type="text" id="task-ai-input" class="memory-search-input" style="flex:1 1 220px;min-width:0;" placeholder="Describe a task — e.g. &quot;every weekday 7am summarize my unread email&quot;" />'
    + '<button class="memory-toolbar-btn active" id="task-ai-btn" title="Draft a task from your words" style="white-space:nowrap;height:28px;flex:0 0 auto;"><svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor" style="vertical-align:-1px;margin-right:3px;"><path d="M12 0L14.59 8.41L23 12L14.59 15.59L12 24L9.41 15.59L1 12L9.41 8.41Z"/></svg>Draft it</button>'
    + '</div>';
  html += '<div class="memory-list" style="max-height:none;flex:1;gap:0px;margin-top:2px;padding-right:8px;">';
  const offered = new Set(_moreKinds().map((k) => k.val));
  _TASK_PRESETS.forEach((p, i) => {
    if (p.kind && !offered.has(p.kind)) return;   // its tool is switched off
    html += `<button class="memory-item task-card" data-idx="${i}" style="cursor:pointer;text-align:left;width:100%;font-family:inherit;">
      <div style="flex:1;min-width:0;">
        <div style="display:flex;align-items:center;gap:6px;">${_presetIcon(p)}<span class="memory-item-title" style="flex:1;position:relative;top:0px;">${p.label}</span></div>
        <div style="font-size:10px;opacity:0.4;margin-top:-1px;position:relative;top:3px;">${p.desc}</div>
      </div>
    </button>`;
  });
  html += '</div>';
  html += '</div>';
  body.innerHTML = html;

  body.querySelectorAll('.memory-item[data-idx]').forEach(card => {
    card.addEventListener('click', () => {
      const p = _TASK_PRESETS[parseInt(card.dataset.idx, 10)];
      _showForm(null, p.taskType, p.triggerType, p.kind);
    });
  });

  // Describe a task in plain language → AI drafts the structured task + opens the form.
  const aiInput = document.getElementById('task-ai-input');
  const aiBtn = document.getElementById('task-ai-btn');
  if (aiBtn && aiInput) {
    aiInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); aiBtn.click(); } });
    aiBtn.addEventListener('click', () => _aiDraftTask(aiInput, aiBtn));
  }
}

// ---- Form ----

/**
 * The Tasks window's New/Edit view: the one task form, mounted into this
 * window's body (`P22-03`).
 *
 * This was the form — 700 lines of markup, nested renderers and the save — and
 * it is `tasks/taskFields.js:mountTaskFields` now, which the Workbench's side
 * panel mounts too. What stays here is what only this window means: a preset
 * from the Add tab and *Draft with AI* arrive as a draft with no id; Cancel and
 * a save go back to the Tasks tab, after a save with the list refetched; and Esc
 * steps back to the Add tab's presets rather than closing the window.
 */
function _showForm(existing, initTaskType, initTriggerType, startKind = '') {
  const modal = document.getElementById('tasks-modal');
  if (!modal) return;
  const body = modal.querySelector('.modal-body');
  if (!body) return;

  // A preset names a type and a trigger and nothing else; that is a draft.
  const task = existing
    || ((initTaskType || initTriggerType)
      ? { task_type: initTaskType || 'llm', trigger_type: initTriggerType || 'schedule' }
      : null);
  mountTaskFields(body, {
    task,
    tasks: _tasks,
    onSaved: _formSaved,
    moreKinds: task?.id ? [] : _moreKinds(),
    startKind,
    onCancel: () => { _formDirty = false; _switchTab('tasks'); },
  });

  // Esc on the form goes back to the Add tab's preset picker (not the Tasks
  // tab — Cancel handles that).
  //
  // `P23-01` (NAV-M-2, NAV-M-6). This was a `document` capture listener that
  // ran after `ui.js`'s arbiter, so the arbiter — or `app.js`'s second one,
  // which removed the window — closed Tasks and dropped the draft before it
  // was asked. The form is a layer on the Escape stack now (`escMenuStack.js`),
  // which the arbiter asks first, for Escape and for Back alike; and a form
  // with changes asks before it goes (`B1052`'s question, `askBeforeLeaving`).
  // A key typed in a field leaves the field first (the arbiter's own rule).
  _formDirty = false;
  _trackFormEdits(body);
  _releaseLayers();
  _holdFormLayer();
}

/** Something was made or saved: back to the list, read again. */
async function _formSaved() {
  _formDirty = false;
  await _fetchTasks();
  _switchTab('tasks');
  const after = _afterSave;
  _afterSave = null;
  if (typeof after === 'function' && after !== _showPresetPicker) after();
}

// `P23-01`. The Tasks window's two inner layers, on the Escape stack while
// they are on screen: the form (with whether it has changes) and a task's run
// history.
let _formLayer = null;
let _runsLayer = null;
let _formDirty = false;

function _releaseLayers() {
  if (_formLayer) { _formLayer(); _formLayer = null; }
  if (_runsLayer) { _runsLayer(); _runsLayer = null; }
}

function _formMounted() {
  const m = document.getElementById('tasks-modal');
  return !!(m && m.querySelector('#task-form-save'));
}

/** Whether the form on show has changes, and how it calls itself. */
function _formChanges() {
  if (!_formMounted() || !_formDirty) return null;
  const m = document.getElementById('tasks-modal');
  // `B3021`. A kind that is not the form's own has a button of its own, and
  // check-ins are saved as they change: with nothing to press, nothing is lost.
  const more = m.querySelector('.task-form[data-more]');
  if (more) return _moreGo(more) ? { name: more.dataset.more === 'agent' ? 'This agent' : 'This workflow' } : null;
  const name = (m.querySelector('#task-form-name')?.value || '').trim();
  return { name: name || 'This task' };
}

/** `B3021`. The button that makes what is on show, when it is not a task. */
function _moreGo(form) {
  return form ? form.querySelector('.task-form-more .agents-primary, .task-form-more .memory-toolbar-btn.active') : null;
}

function _trackFormEdits(body) {
  if (!body || body._tasksEditsWired) return;
  body._tasksEditsWired = true;
  const mark = () => { if (_formMounted()) _formDirty = true; };
  body.addEventListener('input', mark);
  body.addEventListener('change', mark);
}

function _holdFormLayer() {
  if (_formLayer) _formLayer();
  _formLayer = registerMenuDismiss(() => {
    _formLayer = null;
    if (!_formMounted()) return;
    const u = _formChanges();
    if (!u) { _showPresetPicker(); return; }
    _askAboutForm(u, () => _showPresetPicker());
  });
}

/** Ask Save / Discard / Keep editing, then `go` after a save or a discard. */
async function _askAboutForm(u, go) {
  const answer = await uiModule.askBeforeLeaving(u.name);
  if (answer === 'keep' || !_formMounted()) {
    if (_formMounted() && !_formLayer) _holdFormLayer();
    return;
  }
  if (answer === 'discard') { _formDirty = false; go(); return; }
  // Save: the form's own Save, which goes back to the list when it works;
  // `go` runs after it (`onSaved`). A refused save keeps the form and says why.
  _afterSave = go;
  (_moreGo(document.querySelector('#tasks-modal .task-form[data-more]')) || document.getElementById('task-form-save'))?.click();
  if (_formMounted() && !_formLayer) _holdFormLayer();
}
let _afterSave = null;

// ---- Run History ----

/**
 * `P8-25`. Open the step log for one Activity row.
 *
 * The chip is a door, not a second renderer: the steps are drawn in one place
 * and this is what takes you there. A named function because the handler that
 * calls it lives in `_wireActivityRows`, against markup the DOM shim does not
 * parse — so a mutation emptying the handler would only ever be visible to an
 * assertion about its source text.
 */
function _openStepLogFor(entry) {
  if (!entry || !entry.taskId) return false;
  _showRunHistory(entry.taskId, entry.taskName || 'Task');
  return true;
}


/**
 * `P8-25`. What a run actually did, step by step.
 *
 * `TaskRun.steps` is migrated, written by both executors and serialised on
 * `GET /api/tasks/{id}/runs` — and until this, nothing drew it: the history
 * showed one result string for the whole task, which for an action task was the
 * LAST line its `progress_cb` reported and for an LLM task was the final
 * answer. The tools it called, the order, and which one failed were recorded
 * and shown to nobody.
 *
 * Two shapes, as served: a `progress` step has `detail`; a `tool` step has
 * `tool`, `round`, `detail` (the command), `status` and `output`. Collapsed
 * behind a `<details>` because the interesting run is one in a list of twenty,
 * and the summary carries the count so the interesting one is findable without
 * opening all of them.
 *
 * `B670` / `B802(b)` / `P22-04`. **Every step that was not a tool call was
 * drawn under the word `progress`**, whatever it was: `kind` was read as
 * `=== 'tool' ? 'tool' : 'progress'`. Measured against the writers in
 * `src/task_scheduler.py`, three kinds reach this list and only one of them is
 * progress — `trigger` (`P8-23`: step one of every fired run, *"Triggered by
 * document_updated — …"*, and `P8-29`'s *"From “…” (it worked): …"* for a
 * chained one — `B1096`), `dry-run` (`P8-33`: every line of a plan), and `progress` itself. So a
 * run's cause, and a plan in which nothing ran, both read as work being done.
 * Each kind now has its word (`_STEP_KIND_WORDS`); a kind this file has never
 * heard of is drawn as itself rather than given a word that is not true of it;
 * and a tool step's stored status (`ok`, `error`, `blocked`, `running`) is
 * said in words, with the stored value kept in the `title` (`B84`'s rule).
 *
 * `opts.open` draws it already open and `opts.summary` replaces the count —
 * how the card's dry-run plan reuses this rather than drawing steps a second
 * way (`Law 14`).
 */
const _STEP_KIND_WORDS = {
  trigger: 'cause',
  'dry-run': 'dry run',
  tool: 'tool',
  progress: 'progress',
  // `P22-05` (wf-ui). A workflow run's own line per step it ran (design
  // § 2.4): "step · Summarise my inbox — worked". "node" is a word a person
  // never meets (§ 6.6).
  node: 'step',
  // `B612`. The log's last line when it hit the scheduler's step cap
  // (`STEP_KIND_CAPPED`): it says how many steps were not recorded.
  capped: 'log full',
};
const _TOOL_STEP_STATUS_WORDS = {
  ok: 'done',
  error: 'failed',
  blocked: 'blocked',
  running: 'running',
};

/** The word a step is drawn under. */
function _stepKindWord(kind) {
  const k = String(kind || '').trim();
  if (!k) return 'step';
  return _STEP_KIND_WORDS[k] || k.replace(/[-_]+/g, ' ');
}

function _renderRunSteps(run, opts = {}) {
  const steps = Array.isArray(run && run.steps) ? run.steps : [];
  if (!steps.length) return '';
  const rows = steps.map((s) => {
    const rawKind = String((s && s.kind) || '');
    // The class keeps to letters, digits and dashes whatever the wire says.
    const kind = rawKind.replace(/[^A-Za-z0-9-]/g, '') || 'step';
    const word = `<span class="task-run-step-kind">${_escHtml(_stepKindWord(rawKind))}</span>`;
    const status = String((s && s.status) || '');
    const statusClass = status ? ` task-run-step-${_escHtml(status)}` : '';
    const head = kind === 'tool'
      ? word
        + `<span class="task-run-step-tool">${_escHtml(s.tool || 'tool')}</span>`
        + (s.round ? `<span class="task-run-step-round">round ${_escHtml(s.round)}</span>` : '')
        + (status ? `<span class="task-run-step-status" title="${_escHtml(status)}">${_escHtml(_TOOL_STEP_STATUS_WORDS[status] || status)}</span>` : '')
      : word;
    const detail = s && s.detail ? `<span class="task-run-step-detail">${_escHtml(s.detail)}</span>` : '';
    const output = s && s.output ? `<div class="task-run-step-output">${_escHtml(s.output)}</div>` : '';
    return `<li class="task-run-step task-run-step-${kind}${statusClass}">${head}${detail}${output}</li>`;
  }).join('');
  const failed = steps.filter(s => s && (s.status === 'error' || s.status === 'blocked')).length;
  // `B612`. A log that hit the scheduler's cap ends with one `capped` line,
  // which is not a step: the count is the steps kept, and the summary says how
  // many more there were — it read "200 steps" as though that were all.
  const capped = steps.find(s => s && s.kind === 'capped');
  // `B1081`. A workflow's run says how many of its steps it reached
  // (`node_count`), as the Activity chip does; its log also holds a
  // "Continued to …" line between two steps, which is not a step.
  const kept = (run && run.node_count != null && Number.isFinite(Number(run.node_count)))
    ? Number(run.node_count) : steps.length - (capped ? 1 : 0);
  const dropped = capped ? Math.max(0, Number(capped.dropped) || 0) : 0;
  const summary = opts.summary
    || (`${kept} step${kept === 1 ? '' : 's'}`
      + (dropped ? ` · ${dropped} more not recorded` : '')
      + (failed ? ` · ${failed} did not finish` : ''));
  return `<details class="task-run-steps"${opts.open ? ' open' : ''}>
      <summary>${_escHtml(summary)}</summary>
      <ol class="task-run-step-list">${rows}</ol>
    </details>`;
}

async function _showRunHistory(taskId, taskName) {
  _viewingRuns = taskId;
  const modal = document.getElementById('tasks-modal');
  if (!modal) return;
  const body = modal.querySelector('.modal-body');
  if (!body) return;
  // `P23-01`: Escape and Back go back to the list first, like *← Back*.
  _releaseLayers();
  _runsLayer = registerMenuDismiss(() => {
    _runsLayer = null;
    if (_viewingRuns == null) return;
    _viewingRuns = null;
    _renderMainView();
  });

  body.innerHTML = '';
  body.appendChild(spinnerModule.createLoadingRow('Loading…'));

  const runs = await _fetchRuns(taskId);

  let html = `<div class="task-history-header">
    <button id="task-history-back" class="task-btn">← Back</button>
    <span style="font-size:13px;opacity:0.7;">${_escHtml(taskName)} — Run history</span>
  </div>`;

  if (runs.length === 0) {
    html += '<div style="opacity:0.4;font-size:12px;text-align:center;padding:24px 0;">No runs yet.</div>';
  } else {
    html += '<div class="task-runs-list">';
    for (const run of runs) {
      // `skipped` and `aborted` fell into the trailing `task-run-running`
      // branch — a terminal run drawn with the in-flight style. They get the
      // neutral class now; the derivation is shared so this list and the task
      // card cannot drift apart again.
      //
      // `B84`: the word beside the dot was `${run.status}` — the STORED ENUM,
      // lowercase and unglossed, shown to a person working out why a task did
      // not do what they expected. It reads out of the shared table now, as a
      // job, because a task run is one. The raw value moves to the `title` so
      // anyone who was reading it off the screen to match a log line still can
      // (`Law 1`): the gloss is added, the fact is not taken away.
      const _tone = runStatusTone(run.status);
      const statusClass = _tone === 'ok' ? 'task-run-success'
        : _tone === 'error' ? 'task-run-error'
        : _tone === 'info' ? 'task-run-skipped'
        : 'task-run-running';
      html += `<div class="task-run-item ${statusClass}">
        <div class="task-run-item-header">
          ${_statusDot(run.status)}
          <span title="${_escHtml(run.status || '')}">${_escHtml(runStatusLabel(run.status, 'job'))}</span>
          ${run.model ? `<span class="task-run-model" style="font-size:10px;opacity:0.5;">${_escHtml(run.model.split('/').pop())}</span>` : ''}
          <span class="task-run-time" title="${run.started_at ? _escHtml(_relativeTime(run.started_at)) : ''}">${run.started_at ? _absoluteTime(run.started_at) : ''}</span>
        </div>
        <div class="task-run-result">${_escHtml(run.result ? (run.result.length > 300 ? run.result.slice(0, 300) + '…' : run.result) : run.error || '—')}</div>
        ${_renderRunSteps(run)}
      </div>`;
    }
    html += '</div>';
  }

  body.innerHTML = html;

  document.getElementById('task-history-back').addEventListener('click', () => {
    _viewingRuns = null;
    if (_runsLayer) { _runsLayer(); _runsLayer = null; }
    _renderMainView();
  });

  // Click to expand/collapse result
  body.querySelectorAll('.task-run-item').forEach((item, i) => {
    const resultEl = item.querySelector('.task-run-result');
    const run = runs[i];
    if (!run.result || run.result.length <= 300) return;
    let expanded = false;
    resultEl.style.cursor = 'pointer';
    resultEl.addEventListener('click', () => {
      expanded = !expanded;
      resultEl.textContent = expanded ? run.result : run.result.slice(0, 300) + '…';
    });
  });
}

// ---- Workflow diagram (`P8-34`) ----

/** The words for a node's second line: what kind of step it is, and — for an
 *  action — what that action actually does, read off `P8-22`'s palette rather
 *  than off a table in this file. */
function _workflowDetail(task) {
  if (!task) return '';
  const kind = task.task_type || 'llm';
  // `B1045`. The kind's word is `workflowDiagram.js:KIND_WORDS`, the table the
  // Workbench's canvas names a step with, so the diagram and the canvas say the
  // same word for a step (`Law 7`); an unknown kind reads as a prompt, as here
  // and there it always did.
  if (kind === 'action') {
    const node = _actionNode(task.action);
    const said = (node && (node.description || node.name)) || task.action || KIND_WORDS.action;
    return KIND_WORDS.action + ' · ' + (said.length > 58 ? said.slice(0, 57) + '…' : said);
  }
  return KIND_WORDS[kind] || KIND_WORDS.llm;
}

/**
 * `P8-34`. The view one task's workflow is drawn from.
 *
 * The component walk, the depth count and the Mermaid text are all in
 * `tasks/workflowDiagram.js`, which is pure. What is here is the part that
 * needs this file: the schedule wording (`_scheduleLabel`, one sentence for
 * every trigger type the product has) and the action palette (`_actionNode`).
 * Building the words here rather than there is what keeps them from existing
 * twice — `Law 13` is the defect this phase has found most often.
 */
function _workflowView(taskId) {
  const component = componentOf(_graph, taskId);
  const byId = new Map(_tasks.map(t => [String(t.id), t]));
  const targeted = new Set(component.edges.map(e => String(e.to)));
  const nodes = component.nodes.map((node) => {
    const id = String(node.id);
    const task = byId.get(id) || null;
    const title = node.name || (task && task.name) || 'Task ' + id;
    // A node nothing points at is where the workflow starts, so it carries
    // what starts it. Anything downstream is started by the arrow into it, and
    // repeating a schedule there would say something untrue.
    const trigger = !targeted.has(id) && task ? _scheduleLabel(task) : '';
    const paused = task && task.status === 'paused';
    return {
      id,
      title,
      kind: (node.task_type || (task && task.task_type) || 'llm'),
      trigger,
      detail: node.missing
        ? 'not in your list of tasks'
        : (_workflowDetail(task) + (paused ? ' · paused' : '')),
      missing: !!node.missing,
      focus: id === String(taskId),
    };
  });
  return {
    nodes,
    edges: component.edges,
    depth: longestChain(component),
    maxDepth: Number(_graph && _graph.max_depth) || 0,
    // `B872`. This used to carry `scheme`, read off `<html>`'s `color-scheme`,
    // so `workflowMermaid` could prepend a per-diagram theme directive and
    // stop this one surface inheriting `markdown.js`'s pinned `theme: 'dark'`.
    // The pin is gone: `markdown/mermaidTheme.js` decides for every caller of
    // `renderMermaid`, so there is nothing for this view to say about colour.
  };
}

/**
 * The surface. Mirrors `_showRunHistory` exactly — set the module's viewing
 * flag, replace the modal body, `← Back` returns to the list — because a
 * second way of showing a per-task view would be the `Law 13` shape twice in
 * one file.
 *
 * `Law 14` for the drawing itself: the `<div class="mermaid-container"><pre
 * class="mermaid">` markup and the `markdownModule.renderMermaid(container)`
 * call are `markdown.js`'s, the same pair a mermaid fence in a chat message
 * goes through. Nothing here loads or initialises Mermaid.
 */
/** `B1092`. What a task's drawing is called: a workflow's start is a
 *  workflow's; every other task's is its chain. */
function _chainOrWorkflowWord(taskId) {
  const task = _tasks.find((t) => String(t.id) === String(taskId));
  return task && task.task_type === 'workflow' ? 'Workflow' : 'Chain';
}

function _showWorkflowDiagram(taskId, taskName) {
  _viewingWorkflow = taskId;
  const modal = document.getElementById('tasks-modal');
  if (!modal) return;
  const body = modal.querySelector('.modal-body');
  if (!body) return;

  const view = _workflowView(taskId);
  const source = workflowMermaid(view);
  const sentence = workflowSentence(view);
  const alone = view.nodes.length === 1;
  const domId = 'task-workflow-' + String(taskId).replace(/[^A-Za-z0-9_-]/g, '');

  // The cap is served (`build_task_graph` → `CHAIN_MAX_DEPTH`) and has never
  // been shown to anybody, so a workflow one step from being refused looked
  // exactly like one that was not.
  const depthNote = (view.maxDepth && view.depth >= view.maxDepth - 1)
    ? `<p class="memory-desc" style="margin:6px 0 0;">This chain is ${view.depth} steps long and Pantheon runs at most ${view.maxDepth}. A further step would be refused.</p>`
    : '';

  // `B873` / `P8-00`. A chain that says only what happens when a step works
  // looks finished, and it is the half that matters least: the branch worth
  // building is the one that fires when something breaks. Said here because
  // this is where a person is looking at the arrow that is missing, and it
  // names the control that adds it rather than describing the idea.
  const failureBranch = view.edges.some(
    (e) => String(e.from) === String(taskId) && e.when === 'error');
  const branchNote = (!alone && !failureBranch)
    ? `<p class="memory-desc" style="margin:6px 0 0;">Nothing runs if this step fails. Open Edit and set “${_escHtml(_edgeWhenLabel('error'))}” under Chain to add that branch.</p>`
    : '';

  body.innerHTML = `
    <div class="task-history-header">
      <button id="task-workflow-back" class="task-btn">← Back</button>
      <span style="font-size:13px;opacity:0.7;">${_escHtml(taskName || '')} — ${_chainOrWorkflowWord(taskId)}</span>
    </div>
    <div style="flex:1;overflow:auto;min-height:0;">
      <p class="memory-desc" style="margin:0 0 8px;">${_escHtml(sentence)}</p>
      <div class="mermaid-container"><pre class="mermaid" id="${_escHtml(domId)}">${_escHtml(source)}</pre></div>
      <p class="memory-desc" style="margin:10px 0 0;font-size:11px;opacity:0.55;">
        ${alone ? `Nothing is chained to this task yet — open Edit and set “${_escHtml(_edgeWhenLabel('success'))}” or “${_escHtml(_edgeWhenLabel('error'))}” under Chain to add a step.`
                : 'A solid arrow is what runs next when a step works. A dotted arrow is what runs when it fails.'}
      </p>
      <p class="memory-desc" style="margin:2px 0 0;font-size:11px;opacity:0.55;">${SHAPE_WORDS.map(_escHtml).join(' · ')}</p>
      ${branchNote}
      ${depthNote}
    </div>
  `;

  document.getElementById('task-workflow-back')?.addEventListener('click', () => {
    _viewingWorkflow = null;
    _renderMainView();
  });

  // The vendored bundle is fetched on first use by `ensureMermaid`, so this is
  // a promise and the `<pre>` above is what a person sees until it resolves —
  // which is the diagram's own source text, and readable, rather than a blank
  // box. If the render throws, `renderMermaid` warns and the text stays.
  if (markdownModule && markdownModule.renderMermaid) {
    markdownModule.renderMermaid(body);
  }
  // The palette is what turns `action` into a sentence; if it has not landed
  // yet, fetch it and draw again rather than leaving an action node labelled
  // with its own enum.
  if (!_builtinActions && view.nodes.some(n => n.kind === 'action')) {
    _fetchActions().then(() => {
      if (_viewingWorkflow === taskId && document.getElementById('task-workflow-back')) {
        _showWorkflowDiagram(taskId, taskName);
      }
    });
  }
}

// ---- Actions ----

async function _doPause(id) {
  try {
    await _pauseTask(id);
    if (uiModule) uiModule.showToast('Task paused');
    await _fetchTasks();
    _renderMainView();
  } catch (e) { if (uiModule) uiModule.showError(e.message); }
}

async function _doResume(id) {
  try {
    await _resumeTask(id);
    if (uiModule) uiModule.showToast('Task resumed');
    await _fetchTasks();
    _renderMainView();
  } catch (e) { if (uiModule) uiModule.showError(e.message); }
}

async function _doRunNow(id, force = false) {
  try {
    await _runNow(id, force);
    if (uiModule) uiModule.showToast(force ? 'Task triggered in parallel' : 'Task triggered');
  } catch (e) {
    // Mirror the polling notification surface so the user sees the same kind
    // of feedback they get for finished/failed tasks — a real browser
    // Notification when permission is granted, toast fallback otherwise.
    const msg = e.message || 'Failed to trigger task';
    let fired = false;
    try {
      if (typeof Notification !== 'undefined' && Notification.permission === 'granted') {
        // P0-13: was `/static/favicon.ico`, a file this app never had (a 404, so no icon).
        new Notification('Task', { body: msg, tag: 'task-runnow-' + id, icon: '/static/icons/icon-192.png' });
        fired = true;
      }
    } catch (_) {}
    if (!fired && uiModule) uiModule.showError(msg);
  }
}

// ---- Dry run (`P22-04`, folding `B802`'s first two parts and `B670`) ----
//
// `P8-33` made a dry run a `return` above every executor: the eighteen actions,
// the agent loop and the research pipeline are below it, and so are delivery,
// notification and the chain. What it leaves is a run row with status
// `skipped` whose steps are the plan (`_record_dry_run`). Since `P22-04`'s
// server half the route answers only once that run is written, and carries it
// as `run` in `GET /runs`' shape — so the card draws the plan off the reply and
// asks the history for nothing. The same run is the one History shows.

/** Draw what came back into the card's plan box. The steps go through the one
 *  step renderer, open, under a heading that says no run happened. */
function _drawDryPlan(planEl, run) {
  if (!planEl) return;
  planEl.hidden = false;
  if (!run) {
    planEl.innerHTML = '<p class="task-dry-plan-note">The plan is not ready yet. It will be in this task’s History when it is.</p>';
    return;
  }
  const steps = _renderRunSteps(run, { open: true, summary: 'What a real run would do' });
  planEl.innerHTML = steps
    || `<p class="task-dry-plan-note">Nothing was planned: ${_escHtml(run.error || run.result || 'the server gave no reason')}.</p>`;
}

/**
 * *Show me what this would do*: ask for a dry run, wait for its plan, and draw
 * it on the card. Nothing runs and nothing changes — the server guarantees
 * that, not this function, which only ever sends `?dry=true`.
 *
 * Returns the run it drew (or `null`), so a caller can tell what was shown.
 */
async function _doDryRun(taskId, planEl, btn) {
  if (!taskId) return null;
  const label = btn ? btn.textContent : '';
  if (btn) {
    btn.disabled = true;
    btn.textContent = 'Working it out…';
  }
  if (planEl) {
    planEl.hidden = false;
    planEl.innerHTML = '<p class="task-dry-plan-note">Working out what a run would do. Nothing is running.</p>';
  }
  try {
    // The route answers after the plan is written, with that run in
    // `GET /runs`' shape (`wb-graph`, `P22-04`'s server half) — so there is
    // nothing to look for: the plan drawn is the one this press asked for.
    const reply = await _runNow(taskId, false, true);
    const run = reply && reply.run ? reply.run : null;
    _drawDryPlan(planEl, run);
    return run;
  } catch (e) {
    if (planEl) {
      planEl.innerHTML = `<p class="task-dry-plan-note">${_escHtml(e.message || 'Could not plan a run.')}</p>`;
    }
    return null;
  } finally {
    if (btn) {
      btn.disabled = false;
      btn.textContent = label;
    }
  }
}

async function _doDelete(id) {
  const ok = uiModule?.styledConfirm
    ? await uiModule.styledConfirm('Delete this task and all its run history?', { confirmText: 'Delete', danger: true })
    : confirm('Delete this task and all its run history?');
  if (!ok) return;
  try {
    await _deleteTask(id);
    await _animateTaskRemoval([id]);
    if (uiModule) uiModule.showToast('Task deleted');
    await _fetchTasks();
    _renderMainView();
  } catch (e) { if (uiModule) uiModule.showError(e.message); }
}

async function _doRevert(id) {
  const ok = uiModule?.styledConfirm
    ? await uiModule.styledConfirm('Revert this built-in task to its default schedule and settings?', { confirmText: 'Revert' })
    : confirm('Revert this built-in task to its default?');
  if (!ok) return;
  try {
    const res = await fetch(`${API_BASE}/api/tasks/${id}/revert`, { method: 'POST', credentials: 'same-origin' });
    if (!res.ok) throw new Error('Failed to revert task');
    if (uiModule) uiModule.showToast('Reverted to default');
    await _fetchTasks();
    _renderMainView();
  } catch (e) { if (uiModule) uiModule.showError(e.message); }
}

async function _doClearTaskCache(id, label = 'cache') {
  const ok = uiModule?.styledConfirm
    ? await uiModule.styledConfirm(`Clear cached ${label} for this task?`, { confirmText: 'Clear' })
    : confirm(`Clear cached ${label} for this task?`);
  if (!ok) return;
  try {
    const res = await fetch(`${API_BASE}/api/tasks/${encodeURIComponent(id)}/clear-cache`, {
      method: 'POST',
      credentials: 'same-origin',
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok || !data.ok) throw new Error(data.detail || data.error || `HTTP ${res.status}`);
    const n = Object.values(data.cleared || {}).reduce((a, b) => a + Number(b || 0), 0) + Number(data.files || 0);
    if (uiModule) uiModule.showToast(`Cleared ${label}${n ? ` (${n})` : ''}`);
  } catch (e) {
    if (uiModule) uiModule.showError(`Clear cache failed: ${e.message || e}`);
  }
}

async function _doToggleAll() {
  // If any task is active → pause all. Else resume all paused tasks.
  const hasActive = _tasks.some(t => t.status === 'active');
  const targets = _tasks.filter(t => t.status === (hasActive ? 'active' : 'paused'));
  if (targets.length === 0) {
    if (uiModule) uiModule.showToast('No tasks to ' + (hasActive ? 'pause' : 'resume'));
    return;
  }
  const verb = hasActive ? 'Pause' : 'Resume';
  let confirmed = true;
  if (uiModule?.styledConfirm) {
    confirmed = await uiModule.styledConfirm(
      `${verb} all ${targets.length} ${hasActive ? 'active' : 'paused'} task(s)?`,
      { confirmText: verb + ' all' }
    );
  } else if (typeof confirm === 'function') {
    confirmed = confirm(`${verb} ${targets.length} task(s)?`);
  }
  if (!confirmed) return;
  let ok = 0, fails = [];
  for (const t of targets) {
    try {
      if (hasActive) await _pauseTask(t.id);
      else await _resumeTask(t.id);
      ok++;
    } catch (e) {
      fails.push(t.name || t.id);
    }
  }
  if (uiModule) {
    if (fails.length === 0) uiModule.showToast(`${verb}d all ${ok} task(s)`);
    else uiModule.showError(`${verb}d ${ok}/${targets.length} — failed: ${fails.slice(0, 3).join(', ')}`);
  }
  await _fetchTasks();
  _renderMainView();
}

function _syncPauseAllButton() {
  const btn = document.getElementById('tasks-pause-all-btn');
  if (!btn) return;
  const pauseIco = '<svg width="11" height="11" viewBox="0 0 24 24" fill="currentColor" style="vertical-align:-1px;margin-right:3px;"><rect x="6" y="4" width="4" height="16" rx="1"/><rect x="14" y="4" width="4" height="16" rx="1"/></svg>';
  const playIco = playIcon({ size: 11, style: 'vertical-align:-1px;margin-right:3px;' });
  const hasActive = _tasks.some(t => t.status === 'active');
  const hasPaused = _tasks.some(t => t.status === 'paused');
  if (hasActive) {
    btn.innerHTML = pauseIco + 'Pause all';
    btn.title = 'Pause every active task';
    btn.style.opacity = '1';
    btn.disabled = false;
  } else if (hasPaused) {
    btn.innerHTML = playIco + 'Resume all';
    btn.title = 'Resume every paused task';
    btn.style.opacity = '1';
    btn.disabled = false;
  } else {
    btn.innerHTML = pauseIco + 'Pause all';
    btn.style.opacity = '0.4';
    btn.disabled = true;
  }
}

// ---- Tab routing ----

let _activeTab = 'tasks';

function _switchTab(tab) {
  _releaseLayers();   // `P23-01`
  _activeTab = tab;
  const modal = document.getElementById('tasks-modal');
  if (!modal) return;
  modal.querySelectorAll('.tasks-tab').forEach(b => {
    const on = b.dataset.tab === tab;
    b.setAttribute('aria-selected', on ? 'true' : 'false');
    b.classList.toggle('active', on);
  });
  if (tab === 'tasks') _renderMainView();
  else if (tab === 'completed') _renderCompletedView();
  else if (tab === 'activity') _renderActivityView();
  else if (tab === 'new') _showPresetPicker();
}

function _runToActivityEntry(r) {
  let resultText = r.result || r.error || '';
  if (!resultText) {
    if (r.status === 'queued')  resultText = '_Queued — waiting for a free slot…_';
    if (r.status === 'running') resultText = '_Running…_';
  }
  return {
    kind: r.task_type || 'llm',
    taskName: r.task_name || (r.task_type === 'action' ? (r.action || 'Action') : 'Task'),
    taskId: r.task_id,
    action: r.action || '',
    result: resultText,
    prompt: '',
    ts: r.finished_at || r.started_at,
    status: r.status,
    model: r.model || '',
    endpointUrl: r.endpoint_url || '',
    sessionId: r.session_id || '',
    researchId: r.research_id || '',
    output_target: r.output_target || 'session',
    // `P8-25`. `/runs/recent` serves `step_count` with `steps` emptied — 200
    // runs of up to 200 steps is a response in megabytes for a list drawing one
    // line each. The count is enough for the row; the log is one click away in
    // the task's own history. `B1081`: a workflow's run counts the steps it
    // reached (`node_count`), not its log's lines — "Continued to …" between
    // two steps made a two-step workflow read "3 steps".
    stepCount: (r.node_count != null && Number.isFinite(Number(r.node_count))
      ? Number(r.node_count) : Number(r.step_count)) || 0,
  };
}

// `B78` names this as a consumer that "excludes `skipped` from finished".
// Measured: it had exactly one caller, and for that caller the exclusion was
// right and the NAME was wrong. A stale-skipped run carries
// `error = "Task no longer active (status=paused)"`, which `_runToActivityEntry`
// promotes into `result` — so admitting `skipped` here would put that sentence
// in a list captioned *"Completed assistant/research outputs you can open in
// chat"*. Nothing a person sees changes: `finished` now means what the stored
// vocabulary says it means (not `queued`, not `running` — the same pair Python
// exports), and the `skipped` rule moved to the caller whose question it
// actually answers.
function _isFinishedRun(entry) {
  return isRunFinished(entry.status);
}

// `B113`. What this list is, stated once, because the caption above it used to
// promise something else. It is every assistant/research run that RAN and then
// finished, with whatever it left behind — an output, an exception message, or
// the sentence saying why it stopped. Three statuses reach it and they are not
// interchangeable, so the row carries the word for its own (see
// `_renderCompletedPreviewEntry`); the caption no longer claims all three are
// outputs.
//
// `skipped` is the one terminal status kept out, and the reason is the
// vocabulary's own: `core/database.py` defines `skipped` as "deliberately did
// not run" and `aborted` as "an infrastructure event ended the run". A skipped
// run never started, so there is nothing it left behind — its only text is the
// reason it did not run, e.g. *"Task no longer active (status=paused)"*, which
// `_runToActivityEntry` promotes into `result`. That belongs in Activity, which
// shows every run unfiltered, and it is where the caption now sends people.
// `B78` left this exclusion looking arbitrary next to `aborted`; it is not, but
// nothing said so.
function _isChatResultRun(entry) {
  return _isFinishedRun(entry)
    && entry.status !== 'skipped'
    && (entry.kind === 'llm' || entry.kind === 'research')
    && !!(entry.result || '').trim();
}

async function _renderCompletedView() {
  _setTaskCompletionPending(false);
  const modal = document.getElementById('tasks-modal');
  const body = modal?.querySelector('.modal-body');
  if (!body) return;
  body.innerHTML = `
    <div class="admin-card tasks-activity-card tasks-completed-card" style="flex:1;display:flex;flex-direction:column;overflow:hidden;min-height:0;">
      <div style="display:flex;align-items:baseline;gap:8px;margin-bottom:2px;">
        <h2 style="margin:0;padding:0;line-height:1;">Completed</h2>
        <button class="memory-toolbar-btn" id="tasks-completed-refresh" title="Refresh" style="margin-left:auto;"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-2px;"><path d="M1 4v6h6"/><path d="M23 20v-6h-6"/><path d="M20.49 9A9 9 0 0 0 5.64 5.64L1 10m22 4l-4.64 4.36A9 9 0 0 1 3.51 15"/></svg></button>
      </div>
      <p class="memory-desc">Finished assistant and research runs — the output, the error, or why it stopped.</p>
      <div id="tasks-completed-list" class="memory-list tasks-activity-list tasks-completed-list" style="flex:1;overflow:auto;font-size:13px;min-height:0;"></div>
    </div>
  `;
  document.getElementById('tasks-completed-refresh')?.addEventListener('click', _renderCompletedView);
  const list = document.getElementById('tasks-completed-list');
  list?.appendChild(spinnerModule.createLoadingRow('Loading…'));
  try {
    const res = await fetch(`${API_BASE}/api/tasks/runs/recent?limit=${_completedLimit}&max_result_chars=10000`, { credentials: 'same-origin' });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error((body && body.detail) || `The server answered ${res.status}.`);
    }
    const data = await res.json();
    const finished = (data.runs || []).map(_runToActivityEntry).filter(_isChatResultRun);
    _completedHasMore = !!data.has_more && _completedLimit < 200;
    _activityEntries = finished;
    _syncCompletedTabCount(finished.length);
    if (!list) return;
    if (finished.length === 0) {
      // `B730`: the shared empty state.
      uiModule.renderEmptyState(list, {
        kind: 'empty', title: 'No finished assistant or research runs yet',
        message: 'A run the assistant or Deep Research finishes is kept here: what it made, its error, or why it stopped.',
      });
      return;
    }
    list.innerHTML = finished.map(_renderCompletedPreviewEntry).join('');
    if (_completedHasMore) {
      list.insertAdjacentHTML('beforeend', `
        <button type="button" class="memory-toolbar-btn tasks-activity-load-more" id="tasks-completed-load-more" style="width:100%;justify-content:center;margin-top:6px;">
          Load more
        </button>
      `);
      list.querySelector('#tasks-completed-load-more')?.addEventListener('click', () => {
        _completedLimit = Math.min(200, _completedLimit + 40);
        _renderCompletedView();
      });
    }
    _wireCompletedPreviewRows(list);
  } catch (e) {
    // `B730`: the third state, at full ink (it was a line at half opacity),
    // with the server's words and *Try again*.
    if (list) {
      uiModule.renderEmptyState(list, {
        kind: 'error', title: 'Could not load completed tasks',
        reason: String((e && e.message) || e), onRetry: _renderCompletedView,
      });
    }
  }
}

// ---- Activity sources (P6-07) ----
//
// The Activity view already renders every run status with a shared elapsed
// timer, a force button and a stop button. Anything else that is "a thing
// happening now with a status" — the chat queue is the first — belongs IN it,
// not in a second panel that would drift out of sync with this one (`Law 14`).
//
// A source is a function returning rows in the SAME shape `_runToActivityEntry`
// produces, so the renderer needs no special case. **The accepted shape:**
//
//   {
//     status:   'queued' | 'running' | 'success' | 'error' | 'skipped' | 'aborted'
//               REQUIRED. The six shipped values and no others — they are the
//               vocabulary documented at `core/database.py` above `TaskRun`, and
//               `FORBIDDEN.md` pins them as stored enum values. A seventh value
//               renders as an untyped grey row and silently misfiles the entry;
//               in particular do NOT send `aborted` as `error`, which is what
//               corrupts error-rate statistics.
//     taskName: string   REQUIRED. The row title.
//     ts:       ISO 8601 string OR epoch milliseconds — both go through
//               `new Date(...)`. For `running` it is the START time and drives
//               the live elapsed counter; for terminal rows it is the finish
//               time and shows as "3m ago".
//     result:   string   Markdown body. Empty on a `queued` row is fine and
//               renders as a headline-only row.
//     kind:     'llm' | 'research' | 'action' | anything — picks the row icon.
//     category: string?  Filter-chip label. Defaults to the keyword match on
//               `taskName`, so a queued message reading "reply to the email"
//               would otherwise land under the "email" chip. Set it.
//     hue:      number?  0-359. Pins the row stripe so a group of rows reads as
//               one group; without it each row hashes its own title.
//     onForce:  function? Renders the existing "Start now" button on a `queued`
//               row and calls this instead of the task force-run endpoint.
//     onStop:   function? Renders the existing stop button and calls this. Its
//               presence also keeps a TERMINAL row removable, which a task run
//               never needs and a source row does.
//     onOpen:   function? Renders "Open in chat" and calls this. A source row
//               gets that button even with no `result` — a queued message has
//               nothing to read yet and still has somewhere to take you.
//     forceTitle / stopTitle / openTitle: string? tooltips for those buttons.
//     prompt / model / endpointUrl / action / output_target / taskId: optional,
//               with exactly the meanings `_runToActivityEntry` gives them.
//   }
//
// Callbacks may be sync or async; a throw or a rejection surfaces as an error
// toast and the view redraws either way.
//
// Sources are polled at render time, never cached: the queue changes without
// the tasks modal knowing, so a stale snapshot would be worse than no rows.
// Registered rows sort ahead of server run rows because a source only ever
// reports things that are happening now.
const _activitySources = new Map();

/** Register a live activity source. Re-registering an id replaces it. */
export function registerActivitySource(id, fn) {
  const key = String(id || '').trim();
  if (!key || typeof fn !== 'function') return false;
  _activitySources.set(key, fn);
  refreshActivityView();
  return true;
}

export function unregisterActivitySource(id) {
  const removed = _activitySources.delete(String(id || '').trim());
  if (removed) refreshActivityView();
  return removed;
}

/** Redraw the Activity tab if it is the one on screen. A source calls this when
 *  its rows change (item queued, promoted, removed) — cheap no-op otherwise. */
export function refreshActivityView() {
  if (!_open) return false;
  if (!document.querySelector('.tasks-tab.active[data-tab="activity"]')) return false;
  _renderActivityView();
  return true;
}

/** Which of the Activity row's shared controls an entry gets.
 *
 *  Exported because this IS the contract a registered source builds against
 *  (P6-07): "give me a queued row with a Start-now button" has to be answerable
 *  without reading the renderer. A task run qualifies through `taskId` (the
 *  buttons hit the task endpoints); a source's row qualifies by supplying the
 *  callback itself. `force` is offered only on a `queued` row, matching what
 *  the button has always meant: skip the wait, start this one now. */
export function activityEntryControls(entry) {
  const e = entry || {};
  const inFlight = e.status === 'queued' || e.status === 'running';
  return {
    force: e.status === 'queued' && !!(e.taskId || typeof e.onForce === 'function'),
    // A task run can only be stopped while it is actually in flight. A source
    // row supplies its own verb, so one the source still owns after it went
    // terminal — a queue item whose chat was deleted, say — stays removable
    // instead of becoming a row nobody can clear.
    stop: typeof e.onStop === 'function' || (inFlight && !!e.taskId),
    open: !!(typeof e.onOpen === 'function' || e.kind === 'llm' || e.kind === 'research'),
  };
}

/** Tooltip for the shared stop control. A task run is *stopped*; a source row
 *  is whatever its source calls it, defaulting to "Remove this" — the same
 *  button, an honest label. */
function _stopLabel(entry) {
  if (typeof entry?.onStop === 'function') return entry.stopTitle || 'Remove this';
  return 'Stop this task';
}

/** Collect every source's rows. A throwing source is skipped, not fatal: one
 *  bad source must not take the whole Activity view down with it. */
export function collectActivitySourceEntries() {
  const out = [];
  for (const [id, fn] of _activitySources) {
    let rows;
    try { rows = fn(); } catch (e) { console.warn('activity source failed:', id, e); continue; }
    if (!Array.isArray(rows)) continue;
    for (const row of rows) {
      if (!row || typeof row !== 'object') continue;
      out.push({ kind: 'llm', taskName: 'Activity', result: '', ...row, sourceId: id });
    }
  }
  return out;
}

/** Run a source row's own force/stop/open callback and redraw. Errors surface
 *  as a normal error toast instead of a dead button and a console line — the
 *  row's controls look identical to a task run's, so they must fail the same
 *  way a task run's do. */
function _runEntryAction(entry, key) {
  let result;
  try {
    result = entry[key](entry);
  } catch (err) {
    uiModule.showError((err && err.message) || `Action failed: ${key}`);
    return;
  }
  Promise.resolve(result)
    .catch(err => uiModule.showError((err && err.message) || `Action failed: ${key}`))
    .then(() => refreshActivityView());
}

// ---- Activity view (assistant session log) ----

async function _renderActivityView() {
  const modal = document.getElementById('tasks-modal');
  const body = modal?.querySelector('.modal-body');
  if (!body) return;
  body.innerHTML = `
    <div class="admin-card tasks-activity-card" style="flex:1;display:flex;flex-direction:column;overflow:hidden;min-height:0;">
      <div style="display:flex;align-items:baseline;gap:8px;margin-bottom:2px;">
        <h2 style="margin:0;padding:0;line-height:1;">Activity</h2>
        <button class="memory-toolbar-btn" id="tasks-activity-refresh" title="Refresh" style="margin-left:auto;"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-2px;"><path d="M1 4v6h6"/><path d="M23 20v-6h-6"/><path d="M20.49 9A9 9 0 0 0 5.64 5.64L1 10m22 4l-4.64 4.36A9 9 0 0 1 3.51 15"/></svg></button>
      </div>
      <div style="display:flex;align-items:center;gap:6px;margin:6px 0 8px;">
        <input type="text" id="tasks-activity-search" placeholder="Filter activity…" class="memory-search-input" style="flex:1;" />
      </div>
      <div class="tasks-activity-filters" id="tasks-activity-chips" style="display:flex;gap:5px;margin-bottom:8px;flex-wrap:wrap;"></div>
      <div id="tasks-activity-list" class="memory-list tasks-activity-list" style="flex:1;overflow:auto;font-size:13px;min-height:0;"></div>
    </div>
  `;

  document.getElementById('tasks-activity-refresh').addEventListener('click', _renderActivityView);

  // Solo filter: clicking a chip shows ONLY that group (a category, or
  // Errors). Clicking the active chip again clears the filter (show all).
  // At most one chip is active at a time. _solo holds the active key, or null.
  let _afQuery = '';
  let _solo = null;  // 'cat:<Category>' | 'status:error' | null

  // A registered source may name its own chip; task runs keep the keyword match.
  const _entryCat = (e) => e.category || _categoryLabel(e.taskName);
  // Prefer the run's own status over a text-scan of its output, matching the
  // renderer below. The old form fell through to _classifyResult, a regex over
  // `result` for /error|failed|exception|traceback/ — so an `aborted` run (user
  // stop, server restart) whose partial output mentioned an error was filed
  // under Errors. core/database.py's status block says folding infrastructure
  // events into `error` corrupts every error-rate statistic; this is where it
  // was happening. Text-scan remains the fallback for older rows with no status.
  const _entryStatus = (e) => {
    const tone = runStatusTone(e.status);
    // `pending` is not a chip bucket — an in-flight row is neither a success
    // nor an error, so it reads as `info` here exactly as it did before.
    if (tone) return tone === 'pending' ? 'info' : tone;
    const scanned = _classifyResult(e.result);
    return scanned === 'ok' ? 'ok' : scanned === 'error' ? 'error' : 'info';
  };
  const _isNotification = (e) => e.output_target === 'notification';

  const _matchesSolo = (e) => {
    // Notification rows are intentionally hidden from the default "All" view —
    // they're surfaced via the dedicated "notifications" chip so the noisy
    // alert stream doesn't drown the rest of the activity.
    if (!_solo) return !_isNotification(e);
    if (_solo === 'notifications') return _isNotification(e);
    if (_solo.startsWith('cat:')) return _entryCat(e) === _solo.slice(4);
    if (_solo === 'status:error') return _entryStatus(e) === 'error';
    return true;
  };

  const _applyFilter = () => {
    const list = document.getElementById('tasks-activity-list');
    if (!list) return;
    const q = _afQuery.trim().toLowerCase();
    const filtered = _activityEntries.filter(e => {
      if (!_matchesSolo(e)) return false;
      if (q && !(`${e.taskName} ${e.result}`.toLowerCase().includes(q))) return false;
      return true;
    });
    if (filtered.length === 0) {
      list.innerHTML = '<div style="opacity:0.5;padding:12px;">No matching activity.</div>';
      return;
    }
    list.innerHTML = _stackActivityEntries(filtered).map(_renderActivityEntry).join('');
    if (_activityHasMore && !q) {
      list.insertAdjacentHTML('beforeend', `
        <button type="button" class="memory-toolbar-btn tasks-activity-load-more" id="tasks-activity-load-more" style="width:100%;justify-content:center;margin-top:6px;">
          Load more
        </button>
      `);
      list.querySelector('#tasks-activity-load-more')?.addEventListener('click', () => {
        _activityLimit = Math.min(200, _activityLimit + 40);
        _renderActivityView();
      });
    }
    _wireActivityRows(list);
  };

  const _buildChips = () => {
    const chipBar = document.getElementById('tasks-activity-chips');
    if (!chipBar) return;
    // Distinct categories present (excluding notifications — those have their
    // own chip and are hidden from the default view).
    const cats = [];
    for (const e of _activityEntries) {
      if (_isNotification(e)) continue;
      const c = _entryCat(e);
      if (!cats.includes(c)) cats.push(c);
    }
    const hasErrors = _activityEntries.some(e => !_isNotification(e) && _entryStatus(e) === 'error');
    // Count notifications that would actually display under the chip — applies
    // the active search query so the badge matches what you'd see, not a
    // misleading total.
    const _q = _afQuery.trim().toLowerCase();
    const notifCount = _activityEntries.filter(e =>
      _isNotification(e) && (!_q || `${e.taskName} ${e.result}`.toLowerCase().includes(_q))
    ).length;
    // Active chip is highlighted; when one is soloed the rest dim ('off').
    // Library-style .memory-cat-chip, with an "all" chip; the active one
    // highlights. Solo-select: clicking shows only that group.
    const cls = (active) => 'memory-cat-chip' + (active ? ' active' : '');
    let html = `<button class="${cls(!_solo)}" data-key="">all</button>`;
    html += cats.map(c =>
      `<button class="${cls(_solo === 'cat:' + c)}" data-key="cat:${c}">${_escHtml(c)}</button>`
    ).join('');
    if (hasErrors) {
      html += `<button class="${cls(_solo === 'status:error')}" data-key="status:error">errors</button>`;
    }
    if (notifCount) {
      html += `<button class="${cls(_solo === 'notifications')}" data-key="notifications">notifications <span style="opacity:0.6;font-weight:normal;">${notifCount}</span></button>`;
    }
    chipBar.innerHTML = html;
    chipBar.querySelectorAll('.memory-cat-chip').forEach(chip => {
      chip.addEventListener('click', () => {
        const key = chip.dataset.key;
        _solo = key ? (_solo === key ? null : key) : null;  // "all" or re-click clears
        _buildChips();
        _applyFilter();
      });
    });
  };

  const searchEl = document.getElementById('tasks-activity-search');
  if (searchEl) searchEl.addEventListener('input', () => { _afQuery = searchEl.value; _buildChips(); _applyFilter(); });

  // P6-07: registered sources are read every render, and they paint BEFORE the
  // network round trip — a queued chat message is the most current thing in the
  // panel and should not wait on a run-history fetch to become visible.
  const _sourceEntries = collectActivitySourceEntries();
  const _actList = document.getElementById('tasks-activity-list');
  if (_activityEntries.length || _sourceEntries.length) {
    if (_sourceEntries.length && !_activityEntries.length) _activityEntries = _sourceEntries;
    _buildChips();
    _applyFilter();
  } else if (_actList) {
    _actList.appendChild(spinnerModule.createLoadingRow('Loading…'));
  }

  try {
    const res = await fetch(`${API_BASE}/api/tasks/runs/recent?limit=${_activityLimit}&max_result_chars=6000`, { credentials: 'same-origin' });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    const runs = data.runs || [];
    _activityHasMore = !!data.has_more && _activityLimit < 200;
    const list = document.getElementById('tasks-activity-list');
    if (!list) return;
    if (runs.length === 0 && !_sourceEntries.length) {
      list.innerHTML = '<div style="opacity:0.5;padding:12px;">No activity yet. Scheduled tasks will log here once they run.</div>';
      return;
    }
    _activityEntries = _sourceEntries.concat(runs.map(_runToActivityEntry));
    _syncCompletedTabCount(_activityEntries.filter(_isChatResultRun).length);
    _buildChips();
    _applyFilter();
  } catch (e) {
    const list = document.getElementById('tasks-activity-list');
    if (!list) return;
    // A failed run-history fetch must not blank rows a source already gave us.
    if (_sourceEntries.length) {
      _activityEntries = _sourceEntries;
      _buildChips();
      _applyFilter();
      return;
    }
    list.innerHTML = `<div style="opacity:0.5;padding:12px;">Failed to load activity: ${_escHtml(e.message || String(e))}</div>`;
  }
}

let _activityEntries = [];
let _activityLimit = 40;
let _activityHasMore = false;
let _completedLimit = 40;
let _completedHasMore = false;

function _syncCompletedTabCount(count) {
  const el = document.getElementById('tasks-completed-tab-count');
  if (el) el.textContent = String(count || 0);
}

function _stackActivityEntries(entries) {
  const out = [];
  const byKey = new Map();
  const maxStack = 8;
  const hourBucket = (ts) => {
    const d = ts ? new Date(ts) : null;
    if (!d || Number.isNaN(d.getTime())) return '';
    d.setMinutes(0, 0, 0);
    return d.toISOString();
  };
  const normalizeResult = (entry) => {
    const text = (entry.result || '').trim();
    if (/^Email\b/i.test(entry.taskName || '')) {
      if (/^skipped\s*[—-]/i.test(text) || /\bNo recent emails\b/i.test(text)) {
        return text.replace(/\d+/g, '#');
      }
      return '__email_run__';
    }
    return text;
  };
  for (const entry of entries) {
    const key = [
      // A registered source's rows never collapse into a task run's, even if
      // every other field happens to match (P6-07).
      entry.sourceId || '',
      entry.taskId || '',
      entry.taskName || '',
      entry.kind || '',
      entry.status || '',
      entry.output_target || '',
      normalizeResult(entry),
      /^Email\b/i.test(entry.taskName || '') ? hourBucket(entry.ts) : '',
    ].join('\u0001');
    const existing = byKey.get(key);
    if (
      existing
      && entry.status !== 'running'
      && entry.status !== 'queued'
      && (existing.repeatCount || 1) < maxStack
    ) {
      existing.repeatCount = (existing.repeatCount || 1) + 1;
      continue;
    }
    const stacked = { ...entry, repeatCount: 1, sourceIdx: _activityEntries.indexOf(entry) };
    byKey.set(key, stacked);
    out.push(stacked);
  }
  return out;
}

// "5s" / "1m 23s" / "2h 14m" — same compact ladder the activity timestamps use.
function _fmtElapsed(ms) {
  const s = Math.max(0, Math.floor(ms / 1000));
  if (s < 60) return s + 's';
  const m = Math.floor(s / 60);
  if (m < 60) return m + 'm ' + (s % 60) + 's';
  const h = Math.floor(m / 60);
  return h + 'h ' + (m % 60) + 'm';
}

// Single 1-second interval ticks all running rows' elapsed counters.
// Started lazily when a running row appears, cleared when none remain.
let _activityTimerInterval = null;
function _startActivityTimers(root) {
  // Tick once immediately so the freshly-rendered row jumps to the right
  // value before the interval fires.
  _tickActivityTimers(root || document);
  if (_activityTimerInterval) return;
  _activityTimerInterval = setInterval(() => {
    if (!_tickActivityTimers(document)) {
      // No live rows anymore — stop the interval to avoid burning a tick.
      clearInterval(_activityTimerInterval);
      _activityTimerInterval = null;
    }
  }, 1000);
}
function _tickActivityTimers(root) {
  const els = (root || document).querySelectorAll('.task-log-running-elapsed[data-since]');
  if (!els.length) return false;
  const now = Date.now();
  els.forEach(el => {
    const since = parseInt(el.dataset.since, 10);
    if (since) el.textContent = _fmtElapsed(now - since);
  });
  return true;
}

// Wire row interactions: expand toggle + "Open in chat".
function _wireActivityRows(list) {
  // Replace the [data-spin-here] placeholders in running/queued rows with the
  // app's whirlpool spinner element (createElement, with a stop hook so the
  // poll's next render clears them cleanly).
  list.querySelectorAll('[data-spin-here]').forEach(slot => {
    try {
      const wp = spinnerModule.createWhirlpool(12);
      // Right-side placement (next to the "Running" label) — small left
      // margin to separate from the text, no right margin so the spinner
      // sits flush with the row's right edge.
      wp.element.style.cssText = 'display:inline-flex;width:12px;height:12px;margin:0 0 0 6px;vertical-align:middle;';
      slot.replaceWith(wp.element);
    } catch (_) {
      slot.textContent = '…';
    }
  });
  // Kick the live elapsed-timer interval (running rows only — queued has no
  // counter). No-op when there's nothing to tick.
  _startActivityTimers(list);
  list.querySelectorAll('.task-log-row').forEach(row => {
    // Click anywhere on the row to toggle expand.
    // Buttons inside still get their own handlers via stopPropagation.
    if (!row.classList.contains('is-skipped')) {
      row.addEventListener('click', () => row.classList.toggle('expanded'));
    }
    row.querySelector('.task-log-row-toggle')?.addEventListener('click', (e) => {
      e.stopPropagation();
      row.classList.toggle('expanded');
    });
    row.querySelector('.task-log-open-chat')?.addEventListener('click', (e) => {
      e.stopPropagation();
      const idx = parseInt(row.dataset.entryIdx, 10);
      const entry = _activityEntries[idx];
      if (!entry) return;
      // P6-07: a registered source owns what "open" means for its own rows.
      if (typeof entry.onOpen === 'function') { _runEntryAction(entry, 'onOpen'); return; }
      _openResultInChat(entry);
    });
    row.querySelector('.task-log-open-report')?.addEventListener('click', (e) => {
      e.stopPropagation();
      const idx = parseInt(row.dataset.entryIdx, 10);
      const entry = _activityEntries[idx];
      if (entry?.researchId) window.open(`${API_BASE}/api/research/report/${encodeURIComponent(entry.researchId)}`, '_blank');
    });
    row.querySelector('.task-log-force-run')?.addEventListener('click', (e) => {
      e.stopPropagation();
      const idx = parseInt(row.dataset.entryIdx, 10);
      const entry = _activityEntries[idx];
      if (!entry) return;
      if (typeof entry.onForce === 'function') { _runEntryAction(entry, 'onForce'); return; }
      if (entry.taskId) _doRunNow(entry.taskId, true);
    });
    row.querySelector('.task-log-stop')?.addEventListener('click', async (e) => {
      e.stopPropagation();
      const idx = parseInt(row.dataset.entryIdx, 10);
      const entry = _activityEntries[idx];
      if (!entry) return;
      if (typeof entry.onStop === 'function') { _runEntryAction(entry, 'onStop'); return; }
      if (!entry.taskId) return;
      try {
        await _stopTask(entry.taskId);
        uiModule.showToast('Task stopped');
        _renderActivityView();
      } catch (err) {
        uiModule.showError(err.message || 'Failed to stop task');
      }
    });
    // `P8-25`. The chip is the door to the step log, which lives in the task's
    // own run history — one renderer for the steps, not two.
    row.querySelector('.task-log-steps')?.addEventListener('click', (e) => {
      e.stopPropagation();
      _openStepLogFor(_activityEntries[parseInt(row.dataset.entryIdx, 10)]);
    });
    row.querySelector('.task-log-run-again')?.addEventListener('click', (e) => {
      e.stopPropagation();
      const idx = parseInt(row.dataset.entryIdx, 10);
      const entry = _activityEntries[idx];
      if (entry?.taskId) _doRunNow(entry.taskId);
    });
    row.querySelector('.task-log-copy')?.addEventListener('click', (e) => {
      e.stopPropagation();
      const idx = parseInt(row.dataset.entryIdx, 10);
      const entry = _activityEntries[idx];
      if (!entry) return;
      const txt = `${entry.taskName || ''}\n${entry.result || ''}`.trim();
      try {
        uiModule.copyToClipboard(txt);
        uiModule.showToast('Log copied');
      } catch (_) { uiModule.showError('Copy failed'); }
    });
    row.querySelector('.task-log-clear-cache')?.addEventListener('click', (e) => {
      e.stopPropagation();
      const idx = parseInt(row.dataset.entryIdx, 10);
      const entry = _activityEntries[idx];
      if (entry?.taskId) _doClearTaskCache(entry.taskId, _taskClearCacheLabel(entry));
    });
  });
}

function _renderCompletedPreviewEntry(entry) {
  const entryIdx = _activityEntries.indexOf(entry);
  const tsLabel = _relativeTime(entry.ts);
  const tsAbs = entry.ts ? new Date(entry.ts).toLocaleString() : '';
  const modelTag = entry.model
    ? `<span class="doclib-chat-msg-model">${_escHtml(entry.model.split('/').pop())}</span>`
    : '';
  const raw = (entry.result || '').trim();
  const truncated = raw.length > 1400 ? raw.slice(0, 1400) + '…' : raw;
  const cleaned = truncated
    .replace(/<think>[\s\S]*?<\/think>/g, '')
    .replace(/<think>[\s\S]*$/, '')
    .trim();
  let body;
  try {
    body = markdownModule.mdToHtml(cleaned);
  } catch {
    body = _escHtml(cleaned);
  }
  const title = _escHtml(entry.taskName || 'Task');
  const time = `<span class="task-log-time" title="${_escHtml(tsAbs)}">${_escHtml(tsLabel)}</span>`;
  // `B113`. Three outcomes reach this list and all three were drawn as an
  // assistant chat bubble with nothing beside it, so an exception message and a
  // run that was stopped before it produced anything read exactly like an
  // answer. The dot is the Activity row's own `.task-log-status` — same rules,
  // same sheet — and the word is the shared table's. The word is shown only when
  // the run did not succeed: a success is what the tab is for, and labelling
  // every row *Success* would be noise; the dot still carries it, titled, for
  // the rows that have no word.
  const _dotCls = runStatusDotClass(entry.status);
  const _word = runStatusLabel(entry.status, 'job');
  // `B171`. The row already says which outcome it is; the button under it said
  // *"Open chat"* for all three, and did the same thing for all three. Both
  // come from one place now, shared with the Activity row's copy of the same
  // control.
  const _open = _openInChatControl(entry);
  const outcome = `<span class="task-log-status${_dotCls ? ` task-log-status-${_dotCls}` : ''}" title="${_escHtml(_word || entry.status || '')}"></span>`
    + (runStatusTone(entry.status) === 'ok' || !_word
        ? '' : `<span class="task-completed-outcome">${_escHtml(_word)}</span>`);
  return `
    <div class="memory-item doclib-chat-row task-completed-preview-row" data-entry-idx="${entryIdx}">
      <div class="doclib-chat-header task-completed-preview-head">
        ${outcome}
        <span class="task-log-task-icon">${_taskIcon({ action: entry.action, task_type: entry.kind })}</span>
        <span class="task-log-name">${title}</span>${_taskAiMark(entry)}
        <span style="flex:1"></span>
        ${time}
      </div>
      <div class="doclib-chat-preview task-completed-chat-preview" style="display:block;">
        <div class="doclib-chat-preview-messages">
          <div class="doclib-chat-bubble-row assistant">
            <div class="doclib-chat-bubble">
              ${modelTag}
              <div class="doclib-chat-bubble-body">${body}</div>
            </div>
          </div>
        </div>
        <div class="doclib-chat-preview-actions">
          <button class="doclib-chat-copy-btn task-completed-copy-btn" type="button">
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>
            Copy
          </button>
          <button class="doclib-chat-open-btn task-completed-open-chat" type="button" title="${_escHtml(_open.title)}">
            <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14M13 5l7 7-7 7"/></svg>
            ${_escHtml(_open.label)}
          </button>
        </div>
      </div>
    </div>
  `;
}

function _wireCompletedPreviewRows(list) {
  list.querySelectorAll('.task-completed-open-chat').forEach(btn => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      const row = btn.closest('.task-completed-preview-row');
      const idx = parseInt(row?.dataset.entryIdx || '-1', 10);
      const entry = _activityEntries[idx];
      if (entry) _openResultInChat(entry);
    });
  });
  list.querySelectorAll('.task-completed-copy-btn').forEach(btn => {
    btn.addEventListener('click', (e) => {
      e.stopPropagation();
      const row = btn.closest('.task-completed-preview-row');
      const idx = parseInt(row?.dataset.entryIdx || '-1', 10);
      const entry = _activityEntries[idx];
      if (!entry) return;
      try {
        uiModule.copyToClipboard((entry.result || '').trim());
        // `B171`. The same sentence for all three outcomes called an exception
        // message an output. One word, off the same question the button asks.
        uiModule.showToast(runLeftNoAnswer(entry.status)
          ? 'Copied what the run reported' : 'Output copied');
      } catch (_) {
        uiModule.showError('Copy failed');
      }
    });
  });
}

/**
 * `B171`. What the open-in-chat control says, for both surfaces that draw it.
 *
 * The Activity row and the Completed tab each build their own button and both
 * call `_openResultInChat`, so the sentence describing what pressing it does
 * has to be decided once or the two will say different things about one action
 * (`Law 13`). They already did: *"Open in chat"* in one, *"Open chat"* in the
 * other, and both promised a result to read on a run that produced none.
 *
 * A run that left no answer gets a different word AND a different sentence,
 * because what happens is genuinely different — no assistant turn is restored,
 * the text the run reported arrives as the person's own quoted note, and that
 * is worth knowing before the button is pressed rather than after.
 */
function _openInChatControl(entry) {
  const noAnswer = runLeftNoAnswer(entry?.status);
  return {
    noAnswer,
    label: noAnswer ? 'Ask about this' : 'Open in chat',
    title: noAnswer
      ? 'Open a new chat about this run. It produced no answer, so what it '
        + 'reported goes in as your own quoted note.'
      : 'Open this result in a chat to read full-width and ask follow-ups',
  };
}

/**
 * A run's text as a fenced block, with a fence long enough to survive it.
 *
 * `B171`. The text being quoted is an exception message or a traceback, which
 * is exactly the kind of string that contains backticks; a hard-coded three
 * would let a quoted fence end the quote early and put the tail of a traceback
 * back into the prose.
 */
function _quoteRunText(text) {
  const t = String(text == null ? '' : text);
  let longest = 0;
  for (const run of t.match(/`+/g) || []) longest = Math.max(longest, run.length);
  const fence = '`'.repeat(Math.max(3, longest + 1));
  return `${fence}\n${t}\n${fence}`;
}

// Open a task run's result in a fresh chat session so it's comfortable
// to read full-width and the user can ask follow-ups.
async function _openResultInChat(entry) {
  try {
    // Pick an endpoint/model. Prefer the model the task actually ran on
    // (if it's currently reachable), else fall back to the first online
    // endpoint. The user can switch models in the chat anyway.
    let url = '', model = '', epId = '';
    const items = (() => {
      try { return (window.modelsModule && window.modelsModule.getCachedItems) ? window.modelsModule.getCachedItems() : []; }
      catch { return []; }
    })();
    if (entry.model) {
      // Find an online endpoint that serves the task's model.
      const match = items.find(it => !it.offline && (it.models || []).includes(entry.model));
      if (match) { url = match.url; model = entry.model; epId = match.endpoint_id || ''; }
      else if (entry.endpointUrl) {
        // Endpoint known but not in the live list (e.g. cookbook model
        // not currently served) — try it anyway with skip_validation.
        url = entry.endpointUrl; model = entry.model;
      }
    }
    if (!url) {
      try {
        const dcRes = await fetch(`${API_BASE}/api/default-chat`, { credentials: 'same-origin' });
        const dc = dcRes.ok ? await dcRes.json() : {};
        url = dc.endpoint_url || '';
        model = dc.model || model || '';
        epId = dc.endpoint_id || '';
      } catch (_) {}
    }
    if (!url) {
      // Skip embedding/tts/whisper/moderation/image models — they can't chat,
      // and an endpoint may list one first (e.g. text-embedding-ada-002).
      const _isChatModel = (m) => {
        const l = (m || '').toLowerCase();
        return !!l && !['text-embedding', 'embedding', 'tts-', 'whisper', 'text-moderation', 'moderation-', 'dall-e', 'rerank'].some(p => l.includes(p));
      };
      const online = items.find(it => !it.offline && (it.models || []).some(_isChatModel))
        || items.find(it => !it.offline && (it.models || []).length);
      if (online) {
        url = online.url;
        model = (online.models || []).find(_isChatModel) || (online.models || [])[0];
        epId = online.endpoint_id || '';
      }
    }

    const fd = new FormData();
    fd.append('name', `Task: ${entry.taskName}`.slice(0, 60));
    fd.append('skip_validation', 'true');
    if (url) fd.append('endpoint_url', url);
    if (model) fd.append('model', model);
    if (epId) fd.append('endpoint_id', epId);
    const res = await fetch(`${API_BASE}/api/session`, { method: 'POST', credentials: 'same-origin', body: fd });
    if (!res.ok) { uiModule.showToast(`Couldn't create chat (HTTP ${res.status})`); return; }
    const sess = await res.json();
    const sid = sess.id || sess.session_id;
    if (!sid) { uiModule.showToast('Chat created, but it could not be opened'); return; }

    // Seed the conversation.
    //
    // `B171`. A success gets what it always got: a framing user line and the
    // run's output as the assistant's turn, because that IS the assistant's
    // turn — the model wrote it.
    //
    // A run that produced no answer has no assistant turn to restore. Its text
    // is an exception message or the sentence saying why it stopped, and
    // replaying that as the assistant's own words makes the product tell the
    // user the model said something it never said — and then hands the same
    // fiction back to the model as context on the next turn, where it reads as
    // an answer it has to be consistent with. It lands as the person's own
    // quoted note instead: one user message, the run named and its outcome
    // stated in the shared table's word, and the text fenced so a traceback
    // reads as a traceback.
    //
    // Removing the button for those runs was the other option and it is a
    // subtraction (`Law 1`): pasting a traceback into a chat to ask what it
    // means is a thing people do, and it is most of why this control is worth
    // having on a failed run at all.
    const _noAnswer = runLeftNoAnswer(entry.status);
    const _text = entry.result || '(no output)';
    const _messages = _noAnswer
      ? [{ role: 'user', content:
            `My scheduled task "${entry.taskName}" produced no answer. `
            + `Run status: ${runStatusLabel(entry.status, 'job') || entry.status}. `
            + `This is the text it left behind:\n\n${_quoteRunText(_text)}` }]
      : [{ role: 'user', content: `Here is the latest run of my scheduled task "${entry.taskName}". Let's review it.` },
         { role: 'assistant', content: _text }];
    await fetch(`${API_BASE}/api/session/${sid}/inject_messages`, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ messages: _messages }),
    });

    closeTasks();
    if (window.sessionModule) {
      if (window.sessionModule.loadSessions) await window.sessionModule.loadSessions();
      if (window.sessionModule.selectSession) window.sessionModule.selectSession(sid);
    }
  } catch (e) {
    uiModule.showToast(`Open in chat failed: ${e.message || e}`);
  }
}

function _classifyResult(text) {
  const t = (text || '').toLowerCase();
  if (/\b(error|failed|failure|exception|traceback|could not|couldn't)\b/.test(t)) return 'error';
  if (/\b(done|completed|success|ok|finished)\b/.test(t)) return 'ok';
  return 'info';
}

// Category → fixed hue. Anything that doesn't match a keyword gets a stable
// hue derived from the task name's hash, so a recurring custom task keeps
// the same color from one run to the next.
const _CATEGORY_HUES = [
  { hue: 210, kw: /\b(email|inbox|mail|smtp|imap|reply|summary|spam|urgency)\b/i },     // blue   — email
  { hue: 280, kw: /\b(research|web ?search|deep[-_ ]research|sources?|investigate)\b/i },// purple — research
  { hue:  35, kw: /\b(cookbook|model[-_ ]?(serve|download)|hf|huggingface|vllm|llama|ollama)\b/i }, // amber — cookbook
  { hue: 150, kw: /\b(calendar|event|meeting|appointment|schedule)\b/i },                // green  — calendar
  { hue: 330, kw: /\b(reminder|note|notify|alert)\b/i },                                 // pink   — reminders
  { hue:  10, kw: /\b(check[-_ ]?in|morning|evening|daily|standup)\b/i },                // red    — check-ins
  { hue: 190, kw: /\b(memory|memories|remember|recall)\b/i },                            // teal   — memory
];

function _hashHue(s) {
  let h = 0;
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0;
  return Math.abs(h) % 360;
}

function _categoryHue(taskName, kind) {
  if (kind === 'you') return 220;          // user message — neutral blue-grey
  const t = (taskName || '').toLowerCase();
  for (const c of _CATEGORY_HUES) {
    if (c.kw.test(t)) return c.hue;
  }
  return _hashHue(t || 'task');
}

// Coarse category label for the activity filter chips. Mirrors the
// hue keyword groups so the chip color matches the row stripe.
const _CATEGORY_LABELS = [
  { label: 'email',     kw: /\b(email|inbox|mail|smtp|imap|reply|spam|urgency)\b/i },
  { label: 'research',  kw: /\b(research|web ?search|deep[-_ ]research|sources?|investigate)\b/i },
  { label: 'cookbook',  kw: /\b(cookbook|model[-_ ]?(serve|download)|hf|huggingface|vllm|llama|ollama)\b/i },
  { label: 'calendar',  kw: /\b(calendar|event|meeting|appointment|schedule)\b/i },
  { label: 'reminders', kw: /\b(reminder|note|notify|alert)\b/i },
  { label: 'check-in',  kw: /\b(check[-_ ]?in|morning|evening|daily|standup)\b/i },
  { label: 'memory',    kw: /\b(memory|memories|remember|recall)\b/i },
];
function _categoryLabel(taskName) {
  const t = (taskName || '').toLowerCase();
  for (const c of _CATEGORY_LABELS) if (c.kw.test(t)) return c.label;
  return 'other';
}

function _renderActivityEntry(entry, opts = {}) {
  // Canonical index into _activityEntries (map() passes the FILTERED
  // index, which would be wrong) — used by the Open-in-chat handler.
  const entryIdx = Number.isInteger(entry.sourceIdx) ? entry.sourceIdx : _activityEntries.indexOf(entry);
  const repeatBadge = entry.repeatCount > 1
    ? `<span class="task-log-repeat" title="${entry.repeatCount} similar activity rows">+${entry.repeatCount - 1} repeats</span>`
    : '';
  const tsLabel = _relativeTime(entry.ts);
  const tsAbs = entry.ts ? new Date(entry.ts).toLocaleString() : '';
  // Prefer the run's own status over heuristic text classification; fall back
  // to the text-scan only for older rows where entry.status is missing.
  // The dot/stripe keeps the row's own status name where one exists (there is
  // a `.task-log-status-*` rule per value); `runStatusTone` only decides which
  // of the two *scored* names — ok / error — a status collapses to, so this and
  // the Errors chip cannot disagree about what counts as a failure.
  //
  // `B78`: this ladder was spelled out here AND, by hand, in `queuePanel.js`
  // `statusClass`, which cannot import this module. Measured, the two answered
  // differently for legacy `failed` — `error` here, `info` there. It is one
  // call to `runStatusDotClass` in both places now. The text-scan fallback is
  // still this file's, and only this file's: the panel has no result text to
  // scan and says `info` instead, which is why the shared function answers `''`
  // for an unknown value rather than picking one of the two for both.
  const status = runStatusDotClass(entry.status) || _classifyResult(entry.result);
  const statusDot = `<span class="task-log-status task-log-status-${status}" title="${status}"></span>`;
  const failedTag = status === 'error'
    ? '<span class="task-log-failed-tag">(failed)</span>'
    : '';
  // `B1062` (wf-ui). A stopped run's row said its name and "just now" and
  // nothing else — measured on the pre-empted *Webhook digest* — while a
  // skipped row says "skipped — <why>" and a failed one "(failed)". Why it
  // stopped was in the row's body, which a compact row does not show, and
  // one click away in History. The head says it now, from the text History
  // shows (`result`, else `error`), in `runStatus.js`'s word for the status.
  const stoppedTag = entry.status === 'aborted'
    ? `<span class="task-log-stopped-reason">${_escHtml(_stoppedWords(entry.result))}</span>`
    : '';
  // Render the result through markdown so code blocks, lists, links look right.
  let resultHtml;
  const _isRunning = entry.status === 'running' || entry.status === 'queued';
  // Skipped (noop) rows: render as a slim, dimmed one-liner — no body, no
  // actions, just `· name · skipped — reason · time`. CSS via .is-skipped.
  const _isSkipped = entry.status === 'skipped';
  // `P23-05` (WB-M-12). A dry run is stored `skipped` with a result that starts
  // with the plan's mark (`task_scheduler.DRY_RUN_MARK`): it is a plan, not a
  // run that was skipped, and *Run again* on it would run the task for real.
  const _isDry = _isSkipped && String(entry.result || '').startsWith('Dry run — ');
  if (_isRunning && !(entry.result || '').trim()) {
    resultHtml = '';
  } else {
    try {
      resultHtml = markdownModule.processWithThinking(markdownModule.squashOutsideCode(entry.result || ''));
    } catch {
      resultHtml = `<pre style="white-space:pre-wrap;word-break:break-word;">${_escHtml(entry.result || '')}</pre>`;
    }
  }
  // Bracketed prefixes like "[Default] No recent emails" — the fan-out across
  // accounts joins per-account results. Style them as compact accent tags so
  // the activity row reads as "<tag> message" instead of a wall of brackets.
  // Skip <pre>/<code> blocks: bash output / tracebacks / numbered lists often
  // contain "\n[N] ..." sequences that the prefix regex would otherwise mangle.
  {
    const tagRe = /(^|<p>|<br\s*\/?>|\n)\[([^\]\n<>]{1,40})\]\s*/g;
    const replaceTags = (s) => s.replace(tagRe, '$1<span class="task-log-account-tag">$2</span> ');
    // Split on whole <pre>...</pre> blocks (greedy match per block); only
    // transform the outside-of-pre segments. Then do the same for any stray
    // inline <code>...</code> spans inside the surviving outside text.
    const parts = resultHtml.split(/(<pre[\s\S]*?<\/pre>)/i);
    resultHtml = parts.map((seg, i) => {
      if (i % 2 === 1) return seg;  // odd indices = the <pre>…</pre> chunks, leave intact
      const codeParts = seg.split(/(<code[\s\S]*?<\/code>)/i);
      return codeParts.map((cs, j) => j % 2 === 1 ? cs : replaceTags(cs)).join('');
    }).join('');
  }
  const lineCount = (entry.result || '').split('\n').length;
  const long = (entry.result || '').length > 600 || lineCount > 8;
  const promptHtml = entry.prompt
    ? `<details class="task-log-prompt"><summary>Prompt</summary><pre>${_escHtml(entry.prompt)}</pre></details>`
    : '';
  // A source may pin its rows' hue (P6-07). Without it every queued chat
  // message would hash its own text to a different colour and the group would
  // read as unrelated rows.
  const _entryHue = Number(entry.hue);
  const hue = status === 'error'
    ? 0
    : (Number.isFinite(_entryHue) ? _entryHue : _categoryHue(entry.taskName, entry.kind));
  const rowStatusClass = ` task-log-row-${status}`;
  // CSS vars feed the colored title + accent stripe.
  const styleVars = `--cat-hue:${hue};`;
  const _runningPlaceholder = /^(Starting…|Starting\.\.\.|_Running…_|_Running\.\.\._|_Queued\b)/i.test((entry.result || '').trim());
  const hasResult = !!(entry.result && entry.result.trim() && entry.status !== 'running' && entry.status !== 'queued');
  const hasRunningProgress = !!(entry.result && entry.result.trim() && !_runningPlaceholder && (entry.status === 'running' || entry.status === 'queued'));
  // "Open in chat" only makes sense for runs whose result is a real assistant
  // message (Prompt / Research tasks). Action/event runs are just log lines
  // (e.g. "No recent emails", "Tidied N memories") — for those, replace the
  // button with "Copy log" so you can grab the text without spawning a chat
  // with nothing useful in it.
  // P6-07: which shared controls this row gets — one rule, in one place, for
  // task runs and registered-source rows alike.
  const _controls = activityEntryControls(entry);
  const _isChatWorthy = _controls.open;
  let actionBtn = '';
  // A task run earns "Open in chat" by having a result worth reading. A source
  // row earns it by supplying `onOpen` — a queued message has no result yet and
  // still has somewhere to take you (P6-07).
  const _canOpen = hasResult || typeof entry.onOpen === 'function';
  if (_canOpen && _isChatWorthy) {
    // A row with no result yet is not being opened "to read full-width" — say
    // what the button actually does for it.
    // `B171`. A source row keeps its own sentence — it is not opening a run's
    // result at all, it is going somewhere the source owns. A task run's
    // sentence and word come from `_openInChatControl`, shared with the
    // Completed tab, which draws this same control and used to describe it
    // differently.
    const _open = _openInChatControl(entry);
    const _sourceRow = !hasResult && typeof entry.onOpen === 'function';
    const _openTitle = _sourceRow
      ? (entry.openTitle || 'Go to the chat this belongs to')
      : _open.title;
    const _openLabel = _sourceRow ? 'Open in chat' : _open.label;
    actionBtn = `<button class="task-log-open-chat" type="button" title="${_escHtml(_openTitle)}">
         <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>
         ${_escHtml(_openLabel)}
       </button>`;
    if (entry.kind === 'research' && entry.researchId) {
      actionBtn += `<button class="task-log-open-report" type="button" title="Open the visual research report">
         <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M21 14v5a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5"/></svg>
         Visual report
       </button>`;
    }
  } else if (hasResult) {
    actionBtn = `<button class="task-log-copy" type="button" title="Copy this log entry">
         <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>
         Copy log
       </button>`;
  }
  const clearLabel = _taskClearCacheLabel(entry);
  if (hasResult && clearLabel && entry.taskId) {
    actionBtn += `<button class="task-log-clear-cache" type="button" title="Clear cached ${_escHtml(clearLabel)} for this task">
         <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"/><path d="M8 6V4h8v2"/><path d="M19 6l-1 14H6L5 6"/><path d="M10 11v5"/><path d="M14 11v5"/></svg>
         Clear cache
       </button>`;
  }
  if (hasResult && entry.taskId && !_isDry) {
    actionBtn += `<button class="task-log-run-again" type="button" title="Run this task again">
         <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="23 4 23 10 17 10"/><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"/></svg>
         Run again
       </button>`;
  }
  // Running rows replace the relative-time on the right with "<word> NN" + a
  // live whirlpool spinner. A queued row gets the word the same way and no
  // timer — it has not actually started yet. The elapsed counter ticks every
  // second via `_startActivityTimers` after the row is in the DOM.
  //
  // `B13`: this view renders task runs AND the composer's queued messages, from
  // `registerActivitySource`. Both said "Queued"/"Running" while the docked
  // queue panel said "Waiting"/"Sending" for the very same row object, so one
  // message had two names with both surfaces open. The word now comes from
  // `runStatus.js`, picked by what the row is ABOUT — a row declares that
  // itself, because a renderer inferring it from a source id would be a second
  // place that has to learn every new source. Absent, it is a job, which is
  // what every task run is and what this branch has always said.
  let rightHtml;
  if (_isRunning) {
    const isQueued = entry.status === 'queued';
    const subject = entry.subject === 'message' ? 'message' : 'job';
    // Initial elapsed for the first paint; the 1s interval below keeps it live.
    const startMs = entry.ts ? new Date(entry.ts).getTime() : Date.now();
    const stale = !isQueued && (Date.now() - startMs) > 30 * 60 * 1000;
    const label = stale ? runStaleLabel(subject) : runStatusLabel(entry.status, subject);
    const elapsedInit = isQueued ? '' : `<span class="task-log-running-elapsed" data-since="${startMs}">${_fmtElapsed(Date.now() - startMs)}</span>`;
    // P6-07: the same two controls serve a registered source's rows — they just
    // dispatch to the entry's own callback instead of the task endpoints.
    const _forceTitle = typeof entry.onForce === 'function'
      ? (entry.forceTitle || 'Start now')
      : 'Start now in parallel, bypassing the queue';
    const forceBtn = _controls.force ? `<button class="task-log-force-run" type="button" title="${_escHtml(_forceTitle)}">${playIcon({ size: 9 })}<span>Start now</span></button>` : '';
    const stopBtn = _controls.stop ? `<button class="task-log-stop" type="button" title="${_escHtml(_stopLabel(entry))}">${stopIcon({ size: 9 })}</button>` : '';
    rightHtml = `<span class="task-log-running-inline"><span class="task-log-running-label">${label}</span>${elapsedInit}<span data-spin-here="1"></span>${forceBtn}${stopBtn}</span>`;
  } else {
    rightHtml = `<span class="task-log-time" title="${_escHtml(tsAbs)}">${_escHtml(tsLabel)}</span>`;
  }

  // `P8-25`. The one thing an Activity row could never say is how much happened
  // inside it — a five-tool run and a one-line no-op drew the same row. The
  // count is served per run; the log lives in the task's own history, so the
  // chip is the door to it rather than a second place the steps are drawn.
  const stepChip = (entry.stepCount > 0 && entry.taskId)
    ? `<button class="task-log-steps" type="button" title="Open this task's run history and read the step log">`
      + `${_escHtml(entry.stepCount)} step${entry.stepCount === 1 ? '' : 's'}</button>`
    : '';

  // Slim variant for skipped (noop) rows — single line, no body, no actions,
  // dimmed. The reason (entry.result, e.g. "no pings due") sits inline so
  // users can see *why* the row was skipped without expanding anything.
  if (_isSkipped) {
    const reason = (entry.result || '').trim();
    // P6-07: a skipped TASK run is history and needs no control. A skipped row
    // a source still owns — a queued message whose chat was deleted — needs a
    // way out, or the Activity view accumulates rows nobody can clear.
    const skippedStop = _controls.stop
      ? `<button class="task-log-stop" type="button" title="${_escHtml(_stopLabel(entry))}">${stopIcon({ size: 9 })}</button>`
      : '';
    // `actionBtn` is computed above and this template used to drop it on the
    // floor, so a skipped row had no Copy log and no Run again — and clicking
    // it does nothing either, because `_wireActivityRows` gives `.is-skipped`
    // no expand handler. Harmless while `skipped` only ever meant a cron
    // no-op; the moment B07 filed the admin-privilege refusal here it became a
    // subtraction, because that row had both buttons as an `error`. Kept in
    // the head rather than in a `.task-log-row-actions` footer: the footer is
    // hidden until a row expands, and this one cannot expand.
    return `
      <div class="task-log-row is-skipped${rowStatusClass}" data-kind="${_escHtml(entry.kind)}" data-entry-idx="${entryIdx}" style="${styleVars}">
        <div class="task-log-row-head">
          ${statusDot}
          <span class="task-log-task-icon">${_taskIcon({ action: entry.action, task_type: entry.kind })}</span>
          <span class="task-log-name">${_escHtml(entry.taskName)}</span>${_taskAiMark(entry)}
          ${repeatBadge}
          <span class="task-log-skipped-reason">${_isDry ? _escHtml(reason) : `skipped${reason ? ' — ' + _escHtml(reason) : ''}`}</span>
          ${actionBtn}
          ${skippedStop}
          <span class="task-log-time" title="${_escHtml(tsAbs)}">${_escHtml(tsLabel)}</span>
        </div>
      </div>
    `;
  }
  return `
    <div class="task-log-row${rowStatusClass}${long ? ' is-long' : ''}${_isRunning ? ' is-running' : ''}${opts.expanded ? ' expanded' : ''}" data-kind="${_escHtml(entry.kind)}" data-entry-idx="${entryIdx}" style="${styleVars}">
      <div class="task-log-row-head">
        ${statusDot}
        <span class="task-log-task-icon">${_taskIcon({ action: entry.action, task_type: entry.kind })}</span>
        <span class="task-log-name">${_escHtml(entry.taskName)}</span>${failedTag}${_taskAiMark(entry)}
        ${stoppedTag}
        ${repeatBadge}
        ${stepChip}
        <span style="flex:1"></span>
        ${rightHtml}
      </div>
      ${(_isRunning && !hasRunningProgress) ? '' : `<div class="task-log-row-body">${resultHtml}</div>`}
      ${promptHtml}
      <div class="task-log-row-actions">
        ${long ? '<button class="task-log-row-toggle" type="button">Show more</button>' : '<span></span>'}
        ${actionBtn}
      </div>
    </div>
  `;
}

/** `B1062`. What a stopped run's Activity row says beside its name: that it
 *  stopped, and the first line of why ("stopped — Paused because Pantheon
 *  became active"), or the reason alone when it already says it stopped
 *  ("Stopped by user"). A run that left no reason says so rather than
 *  nothing. */
function _stoppedWords(result) {
  const word = runStatusLabel('aborted', 'job');
  const line = String(result || '').split('\n').map((l) => l.trim()).find(Boolean) || '';
  const why = line.length > 160 ? line.slice(0, 159) + '…' : line;
  if (!why) return `${word.toLowerCase()} — no reason was recorded`;
  if (why.toLowerCase().startsWith(word.toLowerCase())) return why;
  return `${word.toLowerCase()} — ${why}`;
}

// `B611`, closed by `B866`'s sweep. This file had two escapers and every
// builder in it picked one by habit: `_esc` was a DOM round-trip, which the
// serialiser leaves `"` and `'` alone in, and `_escHtml` was five replaces.
// Three of `_esc`'s call sites were attributes — the task-name field and the
// search box, both holding what the user typed, and a run's
// `title="${_esc(run.status)}"`. There is one now, and it is
// `ui.js:esc` (`& < > " '`). `String(...)` first so a `0` still renders as `0`
// rather than as the empty string `esc`'s own `(s || '')` would give it.
function _escHtml(s) {
  return uiModule.esc(String(s == null ? '' : s));
}

// ---- Main view ----

// Tasks list view state — search query + active category tag + select mode.
let _taskSearch = '';
let _taskFilter = null;
let _taskSort = 'recent';
let _taskSelectMode = false;
const _taskSelected = new Set();

async function _aiDraftTask(inputEl, btnEl) {
  const desc = (inputEl.value || '').trim();
  if (!desc) { inputEl.focus(); return; }
  const origHtml = btnEl.innerHTML;
  btnEl.disabled = true;
  btnEl.classList.add('spinning');
  btnEl.textContent = '';
  // Match the Tidy buttons' silent whirlpool spinner.
  const _sp = spinnerModule.create('', 'clean', 'whirlpool');
  const _spEl = _sp.createElement();
  _spEl.style.position = 'relative';
  _spEl.style.top = '1px';
  btnEl.appendChild(_spEl);
  _sp.start();
  try {
    const res = await fetch(`${API_BASE}/api/tasks/parse`, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ description: desc }),
    });
    const data = await res.json();
    if (!data.success || !data.draft) {
      if (uiModule) uiModule.showError(data.message || 'Could not draft task');
      return;
    }
    const draft = data.draft;
    // The form treats scheduled_time as UTC (it converts UTC→local for the
    // picker). The AI returns LOCAL time, so convert local→UTC here for the
    // round-trip to land on the intended local time.
    if (draft.scheduled_time) {
      try { draft.scheduled_time = _localTimeToUtc(draft.scheduled_time); } catch (_) {}
    }
    // `B1210` (`D-2026-10-26-01` §12). Several things in a row read better as a
    // workflow, where each runs as its own step and is checked before it can;
    // the draft says so and offers the Workbench's drafter the same words.
    const severalSteps = !!draft.several_steps;
    delete draft.several_steps;
    // Pass the draft as a synthetic "existing" (no id) → form pre-fills every
    // field but still creates via POST on save.
    _showForm(draft, draft.task_type, draft.trigger_type || 'schedule');
    if (severalSteps && uiModule) _offerWorkflowDraft(desc);
  } catch (e) {
    if (uiModule) uiModule.showError('AI draft failed: ' + (e.message || e));
  } finally {
    try { _sp.stop(); } catch (_) {}
    btnEl.classList.remove('spinning');
    btnEl.disabled = false;
    btnEl.innerHTML = origHtml;
  }
}

/** `B1210`. The task drafter's offer, when what was described is several
 *  things in a row: describe it as a workflow instead, in the Workbench's own
 *  *Or describe it* box, with the same words already in it. */
function _offerWorkflowDraft(desc) {
  uiModule.showToast('This reads as several steps in a row. A workflow runs each as its own step.', {
    duration: 12000,
    action: 'Describe it as a workflow',
    onAction: () => {
      const from = _open ? 'tasks-modal' : undefined;
      if (from) backStack.noteOpener('workbench-modal', from);
      import('./workbench/workbench.js')
        .then((wb) => wb.openWorkbench({ room: 'automations', describe: desc, describeTrigger: _scheduleLabel, from }))
        .catch(() => uiModule.showError('The Workbench did not load. Reload the page and try again.'));
    },
  });
}

function _renderMainView() {
  _releaseLayers();   // `P23-01`: the run history / form it replaces leaves the Escape stack
  const modal = document.getElementById('tasks-modal');
  if (!modal) return;
  const body = modal.querySelector('.modal-body');
  if (!body) return;

  body.innerHTML = `
    <div class="admin-card" style="flex:1;display:flex;flex-direction:column;overflow:hidden;position:relative;top:-2px;">
      <div style="display:flex;align-items:baseline;gap:8px;margin-bottom:2px;">
        <h2 style="margin:0;padding:0;line-height:1;position:relative;top:-4px;">Tasks <span id="tasks-head-count" class="memory-count" style="font-size:0.6em;opacity:0.6;font-weight:normal"></span></h2>
        <button class="memory-toolbar-btn" id="tasks-pause-all-btn" title="Pause all active tasks" style="margin-left:auto;">Pause all</button>
      </div>
      <div class="door-line" id="tasks-door-line"></div>
      <div class="memory-toolbar">
        <div class="memory-category-filters" style="display:flex;align-items:center;gap:6px;">
          <select class="memory-sort-select" id="tasks-sort" aria-label="Sort tasks" title="Sort tasks" style="position:relative;top:-4px;width:86px;font-size:11px;height:24px;">
            <option value="recent">Recent</option>
            <option value="name">A–Z</option>
            <option value="status">Status</option>
          </select>
          <button class="memory-toolbar-btn" id="tasks-select-btn" title="Select tasks" style="position:relative;top:-7px;">Select</button>
        </div>
        <input type="text" id="tasks-search" placeholder="Search tasks…" class="memory-search-input" value="${_escHtml(_taskSearch)}" style="position:relative;top:-4px;" />
      </div>
      <div id="tasks-bulk-bar" class="memory-bulk-bar${_taskSelectMode ? '' : ' hidden'}" style="position:relative;top:-4px;">
        <label class="memory-bulk-check-all" style="position:relative;top:0px;"><input type="checkbox" id="tasks-select-all" /> All</label>
        <span id="tasks-selected-count">0 Selected</span>
        <button id="tasks-bulk-delete" class="memory-toolbar-btn danger" style="position:relative;top:-2px;" disabled><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-1px;margin-right:3px;"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/></svg>Delete</button>
        <button id="tasks-bulk-cancel" class="memory-toolbar-btn" title="Cancel (Esc)" style="margin-left:4px;padding:3px 6px;position:relative;top:-2px;"><svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg></button>
      </div>
      <div id="tasks-filter-chips" class="tasks-activity-filters" style="display:flex;gap:5px;flex-wrap:wrap;margin-bottom:8px;position:relative;top:-4px;"></div>
      <div id="tasks-list" class="memory-list" style="flex:1;gap:4px;position:relative;top:-4px;"></div>
    </div>
  `;

  // `B3020`. When this is the page to use, and the ways it opens onto.
  const doorLine = document.getElementById('tasks-door-line');
  if (doorLine) {
    doorLine.appendChild(whenLine(DOORS.schedule.when));
    doorLine.appendChild(waysButton('schedule', 'memory-toolbar-btn'));
  }

  const searchEl = document.getElementById('tasks-search');
  if (searchEl) searchEl.addEventListener('input', () => { _taskSearch = searchEl.value; _renderList(); });

  const sortEl = document.getElementById('tasks-sort');
  if (sortEl) { sortEl.value = _taskSort; sortEl.addEventListener('change', () => { _taskSort = sortEl.value; _renderList(); }); }

  const selectBtn = document.getElementById('tasks-select-btn');
  if (selectBtn) {
    selectBtn.classList.toggle('active', _taskSelectMode);
    selectBtn.addEventListener('click', () => _taskSelectMode ? _taskExitSelect() : _taskEnterSelect());
  }
  document.getElementById('tasks-pause-all-btn')?.addEventListener('click', () => _doToggleAll());
  document.getElementById('tasks-select-all')?.addEventListener('change', _taskToggleSelectAll);
  document.getElementById('tasks-bulk-cancel')?.addEventListener('click', _taskExitSelect);
  document.getElementById('tasks-bulk-delete')?.addEventListener('click', _taskBulkDelete);

  _renderList();
  _syncPauseAllButton();
  // Lazy-load action descriptions so the list can show them under each
  // action task. Re-render once they arrive (no-op if already cached).
  if (!_builtinActions) {
    _fetchActions().then(() => {
      if (document.getElementById('tasks-list')) _renderList();
    });
  }
}

// ---- Modal ----

export function openTasks(focusId, opts) {
  startNotificationPolling();
  const o = opts || {};
  const openActivityForFailure = _taskFailurePending && !focusId && o.filter === undefined;
  const openCompletedForNotification = _taskCompletionPending && !focusId && o.filter === undefined;
  _setTaskFailurePending(false);
  _setTaskCompletionPending(false);
  if (_open) {
    // Already open — just focus the requested task / apply filter.
    if (openActivityForFailure) _switchTab('activity');
    else if (openCompletedForNotification) _switchTab('completed');
    if (o.filter !== undefined) { _taskFilter = o.filter; _renderList(); }
    if (focusId) _focusTask(focusId);
    return;
  }
  if (o.filter !== undefined) _taskFilter = o.filter;
  _pendingFocusTaskId = focusId || null;
  _open = true;
  _tasksCascadeNext = true;
  _viewingRuns = null;
  // Refresh the served lists — output targets, the action palette, the event
  // catalogue — which live with the form in `tasks/taskFields.js` (`P22-03`).
  resetTaskFieldCaches();

  const modal = document.createElement('div');
  modal.className = 'modal';
  modal.id = 'tasks-modal';
  modal.innerHTML = `
    <div class="modal-content tasks-modal-content">
      <div class="modal-header">
        <h4 style="position:relative;top:-2px;"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-2px;margin-right:6px"><circle cx="12" cy="13" r="8"/><path d="M12 9v4l2 2"/><path d="M5 3L2 6"/><path d="M22 6l-3-3"/></svg>Tasks</h4>
        <span style="flex:1"></span>
        <button class="close-btn" id="tasks-close" aria-label="Close">✖</button>
      </div>
      <div class="memory-tabs tasks-tabs" role="tablist">
        <button class="memory-tab tasks-tab active" data-tab="tasks" role="tab" aria-selected="true">
          <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-2px;margin-right:5px"><polyline points="9 11 12 14 22 4"/><path d="M21 12v7a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11"/></svg>
          Tasks <span id="tasks-tab-count" class="memory-count" style="font-size:0.8em;opacity:0.6;font-weight:normal;margin-left:4px">0</span>
        </button>
        <button class="memory-tab tasks-tab" data-tab="activity" role="tab" aria-selected="false">
          <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-2px;margin-right:5px"><path d="M22 12h-4l-3 9L9 3l-3 9H2"/></svg>
          Activity
        </button>
        <button class="memory-tab tasks-tab" data-tab="completed" role="tab" aria-selected="false">
          <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-2px;margin-right:5px"><path d="M20 6 9 17l-5-5"/></svg>
          Completed <span id="tasks-completed-tab-count" class="memory-count" style="font-size:0.8em;opacity:0.6;font-weight:normal;margin-left:4px">0</span>
        </button>
        <button class="memory-tab tasks-tab" data-tab="new" role="tab" aria-selected="false">
          <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-2px;margin-right:5px"><circle cx="12" cy="12" r="10"/><line x1="12" y1="8" x2="12" y2="16"/><line x1="8" y1="12" x2="16" y2="12"/></svg>
          Add
        </button>
      </div>
      <div class="modal-body" style="display:flex;flex-direction:column;gap:10px;overflow:hidden;"></div>
      <div class="tasks-clock" id="tasks-clock"></div>
    </div>
  `;
  document.body.appendChild(modal);

  // Tab routing
  modal.querySelectorAll('.tasks-tab').forEach(btn => {
    btn.addEventListener('click', () => _switchTab(btn.dataset.tab));
  });

  // Live clock
  function _tickClock() {
    const el = document.getElementById('tasks-clock');
    if (!el) return;
    const now = new Date();
    const day = now.toLocaleDateString([], { weekday: 'long' });
    const date = now.toLocaleDateString([], { month: 'short', day: 'numeric', year: 'numeric' });
    const local = now.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    el.textContent = `${day}, ${date} · ${local}`;
  }
  _tickClock();
  _clockInterval = setInterval(_tickClock, 1000);

  // Make draggable — shared helper handles drag + L/R dock + (none) fs.
  {
    const content = modal.querySelector('.modal-content');
    const header = modal.querySelector('.modal-header');
    if (content && header) {
      makeWindowDraggable(modal, { content, header });
    }
  }

  // Events
  document.getElementById('tasks-close').addEventListener('click', closeTasks);
  // "Pause all" + "Select" live in the main-view sub-header now (wired in _renderMainView).

  modal.addEventListener('click', (e) => {
    if (uiModule.isTouchInsideModal()) return;
    if (e.target === modal) closeTasks();
  });

  // `P23-01` (NAV-M-6). Tasks' own `document` Escape listener is gone: the
  // run history and the form are layers on the Escape stack (above), and the
  // window itself is closed by the one arbiter in `ui.js` through `tasks-close`
  // — so Escape, Back and × all reach `closeTasks`, which asks first when the
  // form has changes. `app.js`'s arbiter, registered before this listener,
  // used to close the window first, which is why this one never ran.

  // Paint the scaffolding immediately so the modal-enter animation reveals a
  // populated shell (header/search/sort/empty list with a spinner row) instead
  // of an empty modal-body that fills in after the fetch resolves — that delay
  // was visible as a "flicker" right after opening.
  _activeTab = 'tasks';
  _switchTab(openActivityForFailure ? 'activity' : openCompletedForNotification ? 'completed' : 'tasks');
  _fetchTasks().then(() => {
    // Re-render so the list swaps the Loading row for real cards.
    _renderList();
    _syncPauseAllButton();
    if (_pendingFocusTaskId) {
      _focusTask(_pendingFocusTaskId);
      _pendingFocusTaskId = null;
    }
    _runFirstOpenOnboarding();
  });
}

let _pendingFocusTaskId = null;

// Scroll to + briefly highlight a task card by id. Used by the chat
// anchor-link delegate ([Name](#task-<id>)).
function _focusTask(taskId) {
  if (!taskId) return;
  // Find the task card with this id and scroll-into-view + flash it. Backend
  // task IDs are UUIDs so the unescaped selector is safe in practice; if that
  // changes, swap to `[data-id="${CSS.escape(taskId)}"]`.
  setTimeout(() => {
    const card = document.querySelector(`.task-card[data-id="${taskId}"], [data-id="${taskId}"]`);
    if (!card) return;
    card.scrollIntoView({ behavior: scrollBehavior(), block: 'center' });
    card.classList.add('task-card-flash');
    setTimeout(() => card.classList.remove('task-card-flash'), 2000);
  }, 150);
}

export function closeTasks() {
  if (!_open) return;
  // `P23-01` (NAV-M-2). A form with changes asks before the window goes, and
  // whichever way it was closed — ×, Escape, Back — it is the same question.
  const u = _formChanges();
  if (u) {
    _askAboutForm(u, () => { _formDirty = false; closeTasks(); });
    return;
  }
  _releaseLayers();
  _formDirty = false;
  _open = false;
  _viewingRuns = null;
  const modal = document.getElementById('tasks-modal');
  if (modal) {
    const content = modal.querySelector('.modal-content');
    if (content) {
      content.classList.add('modal-closing');
      content.addEventListener('animationend', () => modal.remove(), { once: true });
      setTimeout(() => { if (modal.parentElement) modal.remove(); }, 250);
    } else {
      modal.remove();
    }
  }
  if (_clockInterval) {
    clearInterval(_clockInterval);
    _clockInterval = null;
  }
}

export function isTasksOpen() { return _open; }

// ---- Task run notifications polling ----

let _notifInterval = null;

// `B1006`. The scheduled Documents Tidy's proposal, offered to the person
// (`documentPlanNotice.js`). Loaded the first time one arrives rather than
// with this module: almost every page never sees one, and the node sandboxes
// that copy this file stub its static imports one by one — a static import
// here turned 13 of `tests/test_tasks_activity_sources_js.py`'s 14 cases red
// (measured) for a module none of them is about.
function _offerDocumentPlan(review) {
  import('./documentPlanNotice.js')
    .then((m) => m.offerDocumentPlan(review))
    .catch(() => {});
}

function _offerWaitingDocumentPlans() {
  import('./documentPlanNotice.js')
    .then((m) => m.offerWaitingDocumentPlans())
    .catch(() => {});
}

// `P22-17` (wf-canvas). A workflow step waiting for the person's yes, offered
// the same way (`workflowApprovalNotice.js`): the queue's notification carries
// the card as `review` (`kind: "workflow_approval"`), and on page load the
// questions still waiting are offered again. Loaded on first use, as above.
function _offerWorkflowApproval(review) {
  import('./workflowApprovalNotice.js')
    .then((m) => m.offerWorkflowApproval(review))
    .catch(() => {});
}

function _offerWaitingWorkflowApprovals() {
  import('./workflowApprovalNotice.js')
    .then((m) => m.offerWaitingWorkflowApprovals())
    .catch(() => {});
}

async function _pollTaskNotifications() {
  try {
    const res = await fetch(`${API_BASE}/api/tasks/notifications`, { credentials: 'same-origin' });
    if (!res.ok) return;
    const data = await res.json();
    const notes = data.notifications || [];
    for (const n of notes) {
      // `B1006`. Something the person is asked to answer — the scheduled
      // Documents Tidy's list — is offered to open, not just announced.
      if (n.review && n.review.kind === 'document_plan') {
        _offerDocumentPlan(n.review);
        continue;
      }
      // `P22-17`. A workflow step's question: answered, not announced.
      if (n.review && n.review.kind === 'workflow_approval') {
        _offerWorkflowApproval({ ...n.review, workflow: n.review.workflow || n.task_name });
        continue;
      }
      // `B1102`. A plain task's question, the same way and by the same module.
      if (n.review && n.review.kind === 'task_approval') {
        _offerWorkflowApproval({ ...n.review, task: n.review.task || n.task_name });
        continue;
      }
      const ok = n.status === 'success';
      if (ok) {
        const completedOpen = _open && document.querySelector('.tasks-tab.active[data-tab="completed"]');
        if (completedOpen) {
          _setTaskCompletionPending(false);
          _renderCompletedView();
        } else {
          _setTaskCompletionPending(true);
        }
      }
      // Tasks with output_target='notification' carry the result text in `body`
      // — show it as a real browser Notification (richer than a toast). Falls
      // back to a toast when permission is denied or unavailable.
      if (ok && n.body) {
        const title = n.task_name || 'Task';
        let fired = false;
        try {
          if (typeof Notification !== 'undefined' && Notification.permission === 'granted') {
            // P0-13: was `/static/favicon.ico`, a file this app never had (a 404, so no icon).
            new Notification(title, { body: n.body, tag: 'task-' + (n.task_id || title), icon: '/static/icons/icon-192.png' });
            fired = true;
          }
        } catch (_) {}
        if (!fired && uiModule) uiModule.showToast(title + ': ' + n.body.slice(0, 140), { duration: 7000 });
        continue;
      }
      // `B78`. This was `ok ? 'finished' : 'failed'` — two outcomes over a
      // six-value vocabulary, so every non-`success` status was announced in a
      // red error toast as *"Task failed: <name>"* and raised the failure dot
      // with it. `core/database.py` is explicit that neither `skipped` (the
      // task deliberately did not run) nor `aborted` (a restart, a stop, a
      // foreground takeover) is a failure, and `B07` had to leave the
      // admin-privilege refusal SILENT rather than let this line call it one.
      //
      // Measured before the fix: no such notification is emitted today, because
      // both terminal branches in `_execute_task_locked` return before the
      // notify block — so this is the client being made honest so the server
      // may speak, not a lie currently on screen. Three outcomes now, from the
      // same `runStatusTone` the Errors chip and the badge already use:
      // `ok` toasts, `error` shouts, and a named non-failure says what it was
      // in a plain toast without touching the failure dot. An UNRECOGNISED
      // status still takes the loud branch — quietening something we cannot
      // name is the wrong direction to be wrong in (`Law 1`).
      //
      // `B112`. The reason travels with the notification now. The server sends
      // the skip's own sentence in `body` — *"Action 'run_local' requires admin
      // privileges"*, *"Task no longer active (status=paused)"* — and the
      // branch above only shows a body for `success`, so a person was told
      // *Task skipped: Nightly tidy* and nothing about why. That is the row's
      // complaint one surface later. Truncated at 140 like the success toast.
      const _tone = runStatusTone(n.status);
      const _quiet = _tone === 'info';
      const _why = _quiet && n.body ? ` — ${String(n.body).slice(0, 140)}` : '';
      const msg = _quiet
        ? `Task ${runStatusLabel(n.status, 'job').toLowerCase()}: ${n.task_name}${_why}`
        : `Task ${ok ? 'finished' : 'failed'}: ${n.task_name}`;
      if (!uiModule) continue;
      if (ok || _quiet) uiModule.showToast(msg, { duration: 5000 });
      else {
        _setTaskFailurePending(true);
        uiModule.showError(msg);
        if (_open && document.querySelector('.tasks-tab.active[data-tab="activity"]')) {
          _renderActivityView();
        }
      }
    }
  } catch (e) {
    // Silently ignore — server may be unreachable
  }
}

// `P23-07` (PERF-M-12). A hidden tab asked every 30 s whatever happened. What it
// can do with an answer while hidden is one thing: a task whose result goes to a
// notification raises a real desktop notification from this poll — so a hidden
// tab keeps asking when the browser lets it show one, and otherwise waits; a
// toast nobody can see is better shown when the tab comes back, and coming back
// asks at once if an ask is due.
const _NOTIF_POLL_MS = 30000;
let _lastNotifPollAt = 0;
function _notificationPollMayRun() {
  if (document.visibilityState !== 'hidden') return true;
  return typeof Notification !== 'undefined' && Notification.permission === 'granted';
}
function _pollTaskNotificationsNow() {
  _lastNotifPollAt = Date.now();
  return _pollTaskNotifications();
}
function _onVisibleAgainPollTasks() {
  if (document.visibilityState !== 'hidden' && Date.now() - _lastNotifPollAt >= _NOTIF_POLL_MS) {
    _pollTaskNotificationsNow();
  }
}

function startNotificationPolling() {
  if (_notifInterval) return;
  setTimeout(_pollTaskNotificationsNow, 1500);
  // `B1006`: a proposal still waiting from before this page loaded.
  setTimeout(_offerWaitingDocumentPlans, 2500);
  // `P22-17`: and a workflow step still waiting for a yes.
  setTimeout(_offerWaitingWorkflowApprovals, 3000);
  _notifInterval = setInterval(() => {
    if (_notificationPollMayRun()) _pollTaskNotificationsNow();
  }, _NOTIF_POLL_MS);
  document.addEventListener('visibilitychange', _onVisibleAgainPollTasks);
}

function stopNotificationPolling() {
  if (_notifInterval) {
    clearInterval(_notifInterval);
    _notifInterval = null;
  }
  document.removeEventListener('visibilitychange', _onVisibleAgainPollTasks);
}

// `P22-04`, the canvas half. The Workbench draws a step's full plan with the
// renderer above (`_renderRunSteps`), handed in by its glue
// (`workbench/workbench.js`) — one renderer for a run's steps, so the card and
// the canvas cannot word a plan two ways (`Law 7`). Exported here, beside the
// module's other surface, rather than under the function: a test harness
// lifts the text between `_renderRunSteps` and `_showRunHistory` as it is.
export { _renderRunSteps as renderRunSteps };

const tasksModule = {
  openTasks, closeTasks, isTasksOpen, startNotificationPolling, stopNotificationPolling,
  // P6-07 — how another module puts its live rows in the Activity view instead
  // of building a second one. The accepted entry shape is documented above
  // `_activitySources`.
  registerActivitySource, unregisterActivitySource, refreshActivityView,
  activityEntryControls, collectActivitySourceEntries,
  // `P22-02`. The words for what starts a task, for the Workbench's door in
  // `app.js` to hand its canvas — one wording of a schedule, and it lives here.
  scheduleLabel: _scheduleLabel,
};
export default tasksModule;
window.tasksModule = tasksModule;
