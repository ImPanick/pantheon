// SPDX-License-Identifier: AGPL-3.0-or-later
import { setBackgroundWork } from '../modalManager.js?v=20261009census';
/**
 * Research job queue — add, start, monitor, cancel research jobs.
 */

let _jobs = [];
let _apiBase = '';
let _renderCb = null;
let _idCounter = 0;

// Dismissed-from-panel IDs persist across reloads so Clear actually sticks.
// (Items still live on disk and in the Library; this just hides them here.)
const _DISMISSED_KEY = 'pantheon-research-dismissed';
function _loadDismissed() {
  try {
    const raw = localStorage.getItem(_DISMISSED_KEY);
    return new Set(raw ? JSON.parse(raw) : []);
  } catch { return new Set(); }
}
function _saveDismissed(set) {
  try { localStorage.setItem(_DISMISSED_KEY, JSON.stringify([...set])); } catch {}
}
function _isDismissed(id) { return _loadDismissed().has(id); }
function _markDismissed(ids) {
  const set = _loadDismissed();
  for (const id of ids) set.add(id);
  _saveDismissed(set);
}

let _activePollInterval = null;
let _activePollInFlight = false;
const _ACTIVE_POLL_MS = 20000;
let _lastActivePollAt = 0;
let _visibilityHooked = false;
let _librarySyncInFlight = false;
let _lastLibrarySyncAt = 0;
const _LIBRARY_SYNC_MIN_MS = 120000;

export function init(apiBase) {
  _apiBase = apiBase;
  _reconnectActive({ includeLibrary: true, forceLibrary: true });
  // Poll for active sessions periodically so research started elsewhere
  // (e.g. by the agent via trigger_research) gets adopted into the
  // sidebar — _reconnectActive only ran once at load before, so
  // agent-started jobs never appeared until a page reload.
  //
  // `P23-07` (PERF-M-12): not while the tab is hidden — measured, a hidden tab
  // asked `/api/research/active` five times in 90 s for a panel nobody could
  // see. Coming back to the tab looks once, if a look is due.
  if (_activePollInterval) clearInterval(_activePollInterval);
  _activePollInterval = setInterval(() => {
    if (document.visibilityState !== 'hidden') _reconnectActive();
  }, _ACTIVE_POLL_MS);
  if (!_visibilityHooked) {
    _visibilityHooked = true;
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState !== 'hidden' && Date.now() - _lastActivePollAt >= _ACTIVE_POLL_MS) {
        _reconnectActive();
      }
    });
  }
}

// Allow an immediate adopt when the chat stream signals a new research
// session (research_started ui_event) — faster than the 12s poll.
export function adoptSession(sessionId) {
  if (!sessionId || _jobs.some(j => j.id === sessionId)) return;
  _reconnectActive();
}

export function refreshLibrary(options = {}) {
  return _syncLibrary(options);
}

async function _reconnectActive(options = {}) {
  if (_activePollInFlight) return;
  _activePollInFlight = true;
  _lastActivePollAt = Date.now();
  try {
    // Reconnect to running tasks
    const res = await fetch(`${_apiBase}/api/research/active`, { credentials: 'same-origin' });
    if (res.ok) {
      const data = await res.json();
      for (const task of (data.active || [])) {
        if (_jobs.some(j => j.id === task.session_id)) continue;
        const job = {
          // `DR-4`. An Apollo lead's own research says whose it is.
          id: task.session_id, query: task.by === 'apollo' ? `Apollo: ${task.query}` : task.query,
          status: 'running', by: task.by || 'you',
          progress: task.progress || {},
          startedAt: task.started_at ? task.started_at * 1000 : Date.now(),
          elapsed: task.started_at ? Date.now() - task.started_at * 1000 : 0,
          result: null, sources: null, findings: null,
          errorMsg: null, avgDuration: null, modelName: null,
          settings: {}, _es: null, _timerInterval: null,
        };
        _jobs.push(job);
        _connectStream(job);
      }
    }

    if (options.includeLibrary) await _syncLibrary({ force: !!options.forceLibrary });
    if (options.includeLibrary) await _addResumable();   // `DR-7`
    _notify();
  } catch {
  } finally {
    _activePollInFlight = false;
  }
}

async function _syncLibrary(options = {}) {
  const now = Date.now();
  if (_librarySyncInFlight) return;
  if (!options.force && now - _lastLibrarySyncAt < _LIBRARY_SYNC_MIN_MS) return;
  _librarySyncInFlight = true;
  try {
    const libRes = await fetch(`${_apiBase}/api/research/library?sort=recent&limit=20`, { credentials: 'same-origin' });
    if (libRes.ok) {
      const libData = await libRes.json();
      const dismissed = _loadDismissed();
      for (const raw of (libData.research || [])) {
        // `DR-4`: an Apollo lead's run is labelled as Apollo's.
        const item = raw.by === 'apollo' ? { ...raw, query: `Apollo: ${raw.query}` } : raw;
        if (item.status !== 'done') continue;
        if (dismissed.has(item.id)) continue;
        const elapsed = item.duration ? _parseDuration(item.duration) : 0;
        const existing = _jobs.find(j => j.id === item.id);
        if (existing) {
          let changed = false;
          const updates = {
            query: item.query || existing.query,
            status: 'done',
            elapsed: elapsed || existing.elapsed || 0,
            sourceCount: item.source_count || existing.sourceCount || 0,
            thumbnail: item.thumbnail || existing.thumbnail || '',
            category: item.category || existing.category || '',
            // `B1188`: the run's own reason (`BRAIN-M-6`), so a card drawn
            // from the Library after a reload says why it found nothing.
            stopped: item.stopped || existing.stopped || '',
            stoppedWhy: item.stopped_why || existing.stoppedWhy || '',   // `B3080`
            _fromLibrary: true,
          };
          for (const [key, value] of Object.entries(updates)) {
            if (existing[key] !== value) {
              existing[key] = value;
              changed = true;
            }
          }
          if (changed) _notify();
          continue;
        }
        _jobs.push({
          id: item.id, query: item.query, status: 'done',
          progress: {}, startedAt: (item.started_at || 0) * 1000,
          elapsed, result: null, sources: null, findings: null,
          sourceCount: item.source_count || 0,
          thumbnail: item.thumbnail || '',
          category: item.category || '',
          stopped: item.stopped || '',   // `B1188`
          stoppedWhy: item.stopped_why || '',   // `B3080`
          errorMsg: null, avgDuration: null, modelName: null,
          settings: { max_rounds: item.rounds || 8 },
          _es: null, _timerInterval: null, _fromLibrary: true,
        });
      }
    }
    _lastLibrarySyncAt = Date.now();
    _notify();
  } catch {}
  finally {
    _librarySyncInFlight = false;
  }
}

function _parseDuration(s) {
  if (!s) return 0;
  const m = s.match(/(\d+)/);
  return m ? parseInt(m[1], 10) * 1000 : 0;
}
export function setRenderCallback(cb) { _renderCb = cb; }
export function getJobs() { return _jobs; }

export function addToQueue(query, settings) {
  const job = _makeJob(query, settings);
  _jobs.push(job);
  _notify();
  return job;
}

export async function startJob(query, settings) {
  const job = addToQueue(query, settings);
  await _launchJob(job);
  return job;
}

export async function startQueued(jobId) {
  const job = _jobs.find(j => j.id === jobId);
  if (!job || job.status !== 'queued') return;
  await _launchJob(job);
}

export async function startAllQueued() {
  const queued = _jobs.filter(j => j.status === 'queued');
  await Promise.all(queued.map(j => _launchJob(j)));
}

/** Run queued jobs one at a time — waits for each to finish before launching
 *  the next. Useful when you want to avoid hammering the same model server. */
export async function startAllQueuedSequential() {
  const queued = _jobs.filter(j => j.status === 'queued');
  for (const job of queued) {
    await _launchJob(job);
    // Wait until this specific job is no longer running
    await new Promise(resolve => {
      const tick = setInterval(() => {
        if (job.status !== 'running') { clearInterval(tick); resolve(); }
      }, 1000);
    });
  }
}

export async function retryJob(jobId) {
  const job = _jobs.find(j => j.id === jobId);
  if (!job) return;
  job.status = 'queued';
  job.progress = {};
  job.errorMsg = null;
  job.result = null;
  job.sources = null;
  job.findings = null;
  job.elapsed = 0;
  job.avgDuration = null;
  _notify();
  await _launchJob(job);
}

// `DR-7`. Steer a running job, answer its plan review, carry a stopped one on.
async function _post(path, body) {
  try {
    const res = await fetch(`${_apiBase}${path}`, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    return res;
  } catch { return null; }
}

export async function steerJob(id, note) {
  const job = _jobs.find(j => j.id === id);
  if (!job || !note) return false;
  const res = await _post(`/api/research/${id}/steer`, { note });
  if (!res || !res.ok) return false;
  (job._steering = job._steering || []).push(note);
  _notify();
  return true;
}

export async function answerPlan(id, subQuestions, note) {
  const res = await _post(`/api/research/${id}/plan`, { sub_questions: subQuestions, note: note || '' });
  return !!(res && res.ok);
}

export async function resumeJob(id) {
  const job = _jobs.find(j => j.id === id);
  if (!job) return;
  const res = await _post(`/api/research/${id}/resume`);
  if (!res || !res.ok) {
    job._resumeNote = 'Nothing was saved from this run to carry on. Retry starts it over.';
    _notify();
    return;
  }
  if (job._es) { job._es.close(); job._es = null; }
  if (job._timerInterval) { clearInterval(job._timerInterval); job._timerInterval = null; }
  Object.assign(job, { status: 'running', progress: {}, errorMsg: null, _resumeNote: '',
                       _planSent: false, startedAt: Date.now(), elapsed: 0 });
  _connectStream(job);
  _notify();
}

async function _addResumable() {
  try {
    const res = await fetch(`${_apiBase}/api/research/resumable`, { credentials: 'same-origin' });
    if (!res.ok) return;
    const data = await res.json();
    for (const r of (data.resumable || [])) {
      if (_jobs.some(j => j.id === r.session_id) || _isDismissed(r.session_id)) continue;
      _jobs.push({
        id: r.session_id, query: r.by === 'apollo' ? `Apollo: ${r.query}` : r.query,
        status: 'cancelled', by: r.by || 'you', progress: {}, settings: {},
        startedAt: null, elapsed: 0, result: null, sources: null, findings: null,
        errorMsg: null, avgDuration: null, modelName: null, _es: null, _timerInterval: null,
        _resumeNote: `Stopped after ${r.rounds} ${r.rounds === 1 ? 'round' : 'rounds'} with ${r.claims} ${r.claims === 1 ? 'claim' : 'claims'}.`,
      });
    }
  } catch {}
}

export async function cancelJob(id) {
  const job = _jobs.find(j => j.id === id);
  if (!job) return;
  if (job.status === 'queued') { job.status = 'cancelled'; _notify(); return; }
  try { await fetch(`${_apiBase}/api/research/cancel/${id}`, { method: 'POST', credentials: 'same-origin' }); } catch {}
  _finishJob(job, 'cancelled');
}

export function removeJob(id) {
  const idx = _jobs.findIndex(j => j.id === id);
  if (idx >= 0) {
    const job = _jobs[idx];
    // Persist dismissal so it doesn't reappear from the library on reload.
    if (job.status === 'done' || job._resumeNote) _markDismissed([id]);
    _jobs.splice(idx, 1);
  }
  _notify();
}

export function clearAll() {
  // Mark all completed jobs as dismissed so they don't reappear on reload.
  const doneIds = _jobs.filter(j => j.status === 'done').map(j => j.id);
  if (doneIds.length) _markDismissed(doneIds);
  for (const job of _jobs) {
    if (job._es) { job._es.close(); job._es = null; }
    if (job._timerInterval) { clearInterval(job._timerInterval); job._timerInterval = null; }
  }
  _jobs = [];
  _notify();
}

export function formatElapsed(ms) {
  if (!ms) return '0:00';
  const s = Math.floor(ms / 1000);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

// `DR-3`. A run with several researchers says how many and what each is
// doing: "3 researchers: 2 searching, 1 done". Empty for a one-researcher run.
export function formatTeam(progress) {
  const w = progress && Array.isArray(progress.workers) ? progress.workers : [];
  if (w.length < 2) return '';
  const order = ['planning', 'searching', 'reading', 'done', 'failed'];
  const counts = {};
  w.forEach(x => { const st = x && x.state ? String(x.state) : 'planning'; counts[st] = (counts[st] || 0) + 1; });
  const parts = Object.keys(counts)
    .sort((a, b) => (order.indexOf(a) + 99) % 99 - (order.indexOf(b) + 99) % 99)
    .map(k => `${counts[k]} ${k}`);
  return `${w.length} researchers: ${parts.join(', ')}`;
}

export function formatPhase(progress, maxRounds) {
  if (!progress || !progress.phase) return 'Starting...';
  const p = progress;
  const rn = p.round ? (maxRounds ? `Round ${p.round}/${maxRounds}: ` : `Round ${p.round}: `) : '';
  const team = formatTeam(p);
  const withTeam = (text) => team ? `${text} -- ${team}` : text;
  switch (p.phase) {
    case 'probing': return 'Probing model...';
    case 'planning': return p.team > 1 ? `Planning research strategy (${p.team} researchers)...` : 'Planning research strategy...';
    // `B3080`: the first look, in the question's own words, before the plan.
    case 'searching': if (p.round === 0 && p.query_preview) return `Looking up "${p.query_preview}"`;
      return withTeam(team ? `${rn}Searching` : `${rn}Searching (${p.queries || 0} queries)`);
    case 'reading': return withTeam(`${rn}Reading ${p.total_sources || 0} sources`);
    case 'analyzing': return `${rn}Analyzing ${p.total_findings || 0} findings`;
    case 'writing': return `Writing report -- ${p.total_sources || 0} sources`;
    case 'warning': return p.message || 'Warning';
    case 'error': return p.message || 'Stopped';   // `B3080`
    // `DR-7`.
    case 'plan_review': return 'Waiting for you to review the plan';
    case 'heavy': {   // `DR-8`
      const runs = Array.isArray(p.runs) ? p.runs : [];
      const done = runs.filter(r => r.state === 'done').length;
      return `${runs.length} independent runs · ${done} done · ${p.evidence || 0} claims`;
    }
    case 'steered': return `Steered: ${p.message || ''}`;
    case 'resuming': return `Carrying on with ${p.evidence || 0} claims`;
    default: return p.phase;
  }
}

function _makeJob(query, settings) {
  return {
    id: `pending-${++_idCounter}`,
    query, settings, status: 'queued',
    progress: {}, startedAt: null, elapsed: 0,
    result: null, sources: null, findings: null,
    category: settings?.category || '',
    errorMsg: null, avgDuration: null,
    modelName: null, endpointName: null,
    _es: null, _timerInterval: null,
  };
}

async function _launchJob(job) {
  const body = { query: job.query, ...job.settings };
  let data;
  try {
    const res = await fetch(`${_apiBase}/api/research/start`, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    if (!res.ok) {
      const txt = await res.text();
      try { job.errorMsg = JSON.parse(txt).detail || txt; } catch { job.errorMsg = txt; }
      job.status = 'error';
      _notify();
      return;
    }
    data = await res.json();
  } catch (e) {
    job.errorMsg = e.message;
    job.status = 'error';
    _notify();
    return;
  }
  job.id = data.session_id;
  job.status = 'running';
  job.startedAt = Date.now();
  _connectStream(job);
  _notify();
}

function _connectStream(job) {
  job._timerInterval = setInterval(() => {
    job.elapsed = Date.now() - job.startedAt;
    _notify();
  }, 1000);

  const es = new EventSource(`${_apiBase}/api/research/stream/${job.id}`);
  job._es = es;

  es.onmessage = (evt) => {
    try {
      const d = JSON.parse(evt.data);
      if (d.status === 'not_found') { _finishJob(job, 'error'); return; }
      job.progress = d;
      if (d.model && !job.modelName) job.modelName = d.model;
      if (d.final) {
        if (d.error) job.errorMsg = d.error;
        _finishJob(job, d.status === 'done' ? 'done' : d.status === 'cancelled' ? 'cancelled' : 'error');
        if (d.status === 'done') _fetchResult(job);
        return;
      }
      _notify();
    } catch {}
  };

  es.onerror = () => {
    es.close();
    if (job.status === 'running') setTimeout(() => _pollFallback(job), 3000);
  };
}

async function _pollFallback(job) {
  if (job.status !== 'running') return;
  try {
    const res = await fetch(`${_apiBase}/api/research/status/${job.id}`, { credentials: 'same-origin' });
    if (!res.ok) { _finishJob(job, 'error'); return; }
    const d = await res.json();
    job.progress = d.progress || {};
    if (d.avg_duration) job.avgDuration = d.avg_duration;
    if (d.status !== 'running') {
      _finishJob(job, d.status === 'done' ? 'done' : 'error');
      if (d.status === 'done') _fetchResult(job);
      return;
    }
    setTimeout(() => _pollFallback(job), 2000);
  } catch { _finishJob(job, 'error'); }
}

function _finishJob(job, status) {
  job.status = status;
  if (job._es) { job._es.close(); job._es = null; }
  if (job._timerInterval) { clearInterval(job._timerInterval); job._timerInterval = null; }
  job.elapsed = Date.now() - (job.startedAt || Date.now());
  if (status === 'done') {
    if ('Notification' in window && Notification.permission === 'granted') {
      try { new Notification('Research Complete', { body: job.query.slice(0, 80) }); } catch {}
    }
    if (_onCompleteCb) _onCompleteCb(job);
  }
  _notify();
}

let _onCompleteCb = null;
export function onComplete(cb) { _onCompleteCb = cb; }

async function _fetchResult(job) {
  try {
    const res = await fetch(`${_apiBase}/api/research/result-peek/${job.id}`, {
      method: 'POST', credentials: 'same-origin',
    });
    if (!res.ok) return;
    const d = await res.json();
    job.result = d.result;
    job.sources = d.sources;
    job.findings = d.raw_findings;
    job.stopped = d.stopped || '';   // `BRAIN-M-6` (P23-02, fx-brain merge point)
    job.stoppedWhy = d.stopped_why || '';   // `B3080`
    if (d.category && !job.category) job.category = d.category;
    _notify();
  } catch {}
}

/**
 * `P9-11`. Every job-state change in this module already funnels through here,
 * which is why the dock chip is written here and not in `panel.js`: the panel
 * is what a person sees **when the overlay is open**, and the whole complaint
 * the row makes is about the other case.
 *
 * Research is the one background job that can be running several at once, so
 * the chip counts them and names the question only when there is exactly one —
 * two truncated questions on a 16ch chip is less legible than a number.
 */
function _syncResearchChip() {
  const live = _jobs.filter(j => j && (j.status === 'running' || j.status === 'queued'));
  const running = live.filter(j => j.status === 'running');
  if (!live.length) { setBackgroundWork('research-overlay', null); return; }
  const queued = live.length - running.length;
  const label = live.length === 1
    ? (running.length ? 'Researching' : 'Queued')
    : `${running.length} running`;
  const one = live[0];
  setBackgroundWork('research-overlay', {
    label: live.length === 1 ? label : label + (queued ? ` · ${queued} queued` : ''),
    detail: live.length === 1
      ? `${running.length ? 'Researching' : 'Queued'}: ${one.query || 'untitled question'}`
      : `${running.length} research job${running.length === 1 ? '' : 's'} running`
        + (queued ? `, ${queued} queued` : ''),
  });
}

function _notify() { _syncResearchChip(); if (_renderCb) _renderCb(); }
