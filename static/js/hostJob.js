// SPDX-License-Identifier: AGPL-3.0-or-later
//
// `B3063`. A job that runs on a host now, as it goes: the machine, the command, for how
// long, what stands in its way, the latest it said, and Stop. The running card in a chat,
// Apollo's plan on the Network page and Settings → Host access all draw it from here
// (`src/host_jobs.py`, `public`).
//
// A job is drawn once and then refreshed in place, so a press on Stop, a selection in what
// it says and a place scrolled to are not lost to the next second. Text nodes only.

/** For how long, in a person's words. */
export function ranFor(seconds) {
  const s = Math.max(0, Math.floor(Number(seconds) || 0));
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min ${s % 60} s`;
  return `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`;
}

function _part(tag, cls, box) {
  const n = document.createElement(tag);
  n.className = cls;
  box.appendChild(n);
  return n;
}

const _set = (node, text) => { if (node.textContent !== text) node.textContent = text; };

/** Ask first, with what stopping it halfway can leave behind, then stop it. */
async function _stop(box) {
  const { job, stop } = box._hostJob;
  const { styledConfirm } = await import('./ui.js');
  const [head, ...rest] = String(job.stop_says || '').split('\n\n');
  if (!await styledConfirm(rest.join('\n\n') || head, { title: rest.length ? head : 'Stop it?', confirmText: 'Stop it', cancelText: 'Let it run', danger: true, focusCancel: true })) return;
  stop.disabled = true;
  let said = "Pantheon's server did not answer, so it was not stopped.";
  try {
    const res = await fetch(`/api/hosts/jobs/${encodeURIComponent(job.id)}/stop`, {
      method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ sure: true }) });
    const data = await res.json().catch(() => null);
    if (res.ok && data && data.job) { stop.disabled = false; refreshJob(box, data.job); return; }
    said = (data && typeof data.detail === 'string' && data.detail) || 'It was not stopped.';
  } catch (_) { /* said below */ }
  stop.disabled = false;
  box._hostJob.no = said;
  _set(box._hostJob.words, said);
  box._hostJob.words.hidden = false;
}

function _newest(at) {
  if (at.low) at.said.scrollTop = at.said.scrollHeight;
}

/** How a job stands now, on the box `jobBox` made for it. */
export function refreshJob(box, job) {
  const at = box._hostJob;
  at.job = job;
  const open = job.state === 'sent' || job.state === 'running';
  _set(at.host, job.host || '');
  _set(at.command, job.command || '');
  _set(at.time, job.stopping ? `stopping, ${ranFor(job.ran_for)}` : open ? `running, ${ranFor(job.ran_for)}` : `ended after ${ranFor(job.ran_for)}`);
  box.classList.toggle('is-waiting', !!(job.asks || job.silent_for >= 20 || job.cant_stop));
  if (job.words) at.no = '';
  _set(at.words, job.words || at.no || '');
  at.words.hidden = !at.words.textContent;
  at.stop.hidden = !open || !!job.stopping;
  const said = String(job.said || '').trimEnd();
  if (at.said.textContent !== said) {
    at.said.textContent = said;
    _newest(at);
  }
  at.said.hidden = !said;
}

/** A job as a box of its own. */
export function jobBox(job) {
  const box = document.createElement('div');
  box.className = 'host-job';
  box.dataset.job = job.id;
  const head = _part('div', 'host-job-h', box);
  const at = { job, host: _part('strong', 'host-job-on', head), time: _part('span', 'host-job-time', head), stop: _part('button', 'host-job-stop', head) };
  at.stop.type = 'button';
  at.stop.textContent = 'Stop';
  at.stop.title = 'Stop this job on its machine. You are told first what that can leave behind.';
  at.stop.addEventListener('click', (ev) => { ev.stopPropagation(); _stop(box); });
  at.command = _part('code', 'host-job-do', box);
  at.words = _part('p', 'host-job-words', box);
  at.words.setAttribute('role', 'status');
  at.said = _part('pre', 'host-job-said', box);
  at.said.setAttribute('aria-label', 'The latest it said');
  at.said.tabIndex = 0;
  // Its newest line is in view until the person scrolls up to read, and again once they are back down.
  at.low = true;
  at.said.addEventListener('scroll', () => { at.low = at.said.scrollHeight - at.said.scrollTop - at.said.clientHeight < 24; });
  box._hostJob = at;
  refreshJob(box, job);
  requestAnimationFrame(() => _newest(at));       // it has no height before it is on the page
  return box;
}

/** Refresh the boxes of these jobs under `root`, where they are drawn already. */
export function refreshUnder(root, jobs) {
  for (const box of root.querySelectorAll('.host-job')) {
    const job = jobs.find((j) => j.id === box.dataset.job);
    if (job) refreshJob(box, job);
  }
}

/** These jobs, and no other, as the children of `root`. */
export function drawJobs(root, jobs) {
  const drawn = new Map([...root.querySelectorAll('.host-job')].map((b) => [b.dataset.job, b]));
  for (const [id, box] of drawn) if (!jobs.some((j) => j.id === id)) box.remove();
  for (const job of jobs) {
    const box = drawn.get(job.id);
    if (box) refreshJob(box, job); else root.appendChild(jobBox(job));
  }
}

export default { ranFor, jobBox, refreshJob, refreshUnder, drawJobs };
