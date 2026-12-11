// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Try the app (`code-ide` P10, `B2330`), in the Code window's Run pane.
//
// A web app: the dev server the project's own files name (`package.json`'s
// `dev` script, `manage.py`, …) runs in the workstation after the person has
// seen the command, and opens in the workstation's browser. The agent is then
// asked to check the page with its browser tool, and the page shows in the
// review pane as the agent sees it.
//
// An Android app: the debug build runs in the terminal in front, where the
// person watches it; Install puts the newest built app on the person's
// Android VM and opens it, and the agent is asked to tap through it.
//
// Every step here is the person's press. The agent's checks run through the
// chat (`handOver`), under its own tools and approvals (`src/code_try.py`).

function _el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null && text !== '') n.textContent = String(text);
  return n;
}

const _q = (v) => encodeURIComponent(v);

/** The line under "Web app" for a plan and what runs now. Pure, for a test. */
export function webWords(plan) {
  const p = plan || {};
  // `B2442`: a failed read says so, not that the project has no way to serve.
  if (p.error) return `Couldn't read how this project serves: ${p.error}`;
  if (p.running) return `Running ${p.running.command} at ${p.running.url}`;
  if (p.web) return `${p.web.why}. Start runs ${p.web.command} on port ${p.web.port}.`;
  return 'Nothing in this project says how it serves. Start asks for the command.';
}

/** The line under "Android app", or '' when it isn't an Android project. */
export function androidWords(plan) {
  const a = (plan || {}).android;
  return a ? `Build runs ${a.build} in the terminal; Install puts the newest build on your phone and opens it.` : '';
}

/**
 * opts: `api(url, init)`, `project()`, `btn(text, fn, cls)`, `status(text,
 * tone)`, `ask({title, text, fields})` → Promise<values|null>,
 * `confirm({title, text, yes})` → Promise<boolean>, `runInTerminal(cmd)`,
 * `handOver(text)` (a message to the agent), `showPage(shot)` (the review
 * pane's page). Answers `{ node, refresh }`.
 */
export function createTryIt(opts) {
  const node = _el('details', 'cde-debug-sec cde-try');
  node.open = true;
  node.appendChild(_el('summary', 'cde-debug-sum', 'Try the app'));
  const body = _el('div', 'cde-debug-body');
  node.appendChild(body);

  body.appendChild(_el('p', 'cde-try-said', 'Web app'));
  const webSaid = _el('p', 'cde-try-said');
  webSaid.setAttribute('role', 'status');
  const webRow = _el('div', 'cde-try-row');
  const startBtn = opts.btn('Start and check', () => startWeb(), 'cde-btn-primary');
  const checkBtn = opts.btn('Check the page', () => checkPage());
  const pageBtn = opts.btn('Show the page', () => showPage());
  const stopBtn = opts.btn('Stop', () => stopWeb(), 'cde-btn-danger');
  webRow.append(startBtn, checkBtn, pageBtn, stopBtn);
  const tail = _el('pre', 'cde-try-tail');
  tail.hidden = true;
  body.append(webSaid, webRow, tail);

  const droidHead = _el('p', 'cde-try-said', 'Android app');
  const droidSaid = _el('p', 'cde-try-said');
  droidSaid.setAttribute('role', 'status');
  const droidRow = _el('div', 'cde-try-row');
  const buildBtn = opts.btn('Build', () => buildApp());
  const installBtn = opts.btn('Install and test', () => installApp(), 'cde-btn-primary');
  droidRow.append(buildBtn, installBtn);
  body.append(droidHead, droidSaid, droidRow);

  let _plan = null;
  let _gen = 0;
  let _busy = false;

  function paint() {
    const running = !!(_plan && _plan.running);
    webSaid.textContent = webWords(_plan);
    startBtn.textContent = running ? 'Restart' : 'Start and check';
    checkBtn.hidden = !running;
    stopBtn.hidden = !running;
    for (const b of [startBtn, checkBtn, pageBtn, stopBtn, buildBtn, installBtn]) b.disabled = _busy || !opts.project();
    const droid = androidWords(_plan);
    droidHead.hidden = droidSaid.hidden = droidRow.hidden = !droid;
    droidSaid.textContent = droid;
  }

  async function refresh() {
    const project = opts.project();
    const mine = ++_gen;
    _plan = null;
    if (!project) { paint(); return; }
    let got = null;
    try { got = await opts.api(`/api/code/try?project=${_q(project)}`); } catch (e) { got = { error: (e && e.message) || 'the workstation didn’t answer' }; }
    if (mine !== _gen) return;
    _plan = got;
    paint();
  }

  async function _guard(fn) {
    if (_busy) return;
    _busy = true;
    paint();
    try { await fn(); } catch (e) { opts.status(e.message, 'error'); } finally { _busy = false; paint(); }
  }

  function startWeb() {
    return _guard(async () => {
      const was = (_plan && (_plan.running || _plan.web)) || {};
      const values = await opts.ask({
        title: 'Start the dev server',
        text: 'It runs in your workstation, in this project, as you. Check the command first: it is the project’s own.',
        fields: [
          { name: 'command', label: 'Command', value: was.command || '', placeholder: 'npm run dev' },
          { name: 'port', label: 'Port', value: String(was.port || ''), placeholder: '3000' },
        ],
      });
      if (!values || !String(values.command || '').trim()) return;
      tail.hidden = true;
      opts.status(`Starting ${values.command} and waiting for port ${values.port}…`);
      let got;
      try {
        got = await opts.api('/api/code/try/web', { method: 'POST', body: { project: opts.project(), command: values.command, port: Number(values.port) } });
      } catch (e) {
        const [first, ...rest] = String(e.message).split('\n');
        tail.textContent = rest.join('\n');
        tail.hidden = !rest.length;
        throw new Error(first);
      }
      opts.status(got.opened ? `Running at ${got.url}, open in your workstation’s browser.` : `Running at ${got.url}.`, 'ok');
      await refresh();
      opts.handOver(got.check);
      await showPage();
    });
  }

  function checkPage() {
    if (_plan && _plan.running && _plan.check) opts.handOver(_plan.check);
  }

  async function showPage() {
    const project = opts.project();
    if (!project) return;
    try {
      opts.showPage(await opts.api(`/api/code/try/page?project=${_q(project)}`));
    } catch (e) {
      opts.status(e.message, 'warn');
    }
  }

  function stopWeb() {
    return _guard(async () => {
      await opts.api('/api/code/try/web/stop', { method: 'POST', body: { project: opts.project() } });
      opts.status('Stopped the dev server.', 'ok');
      await refresh();
    });
  }

  async function buildApp() {
    const a = _plan && _plan.android;
    if (!a) return;
    const yes = await opts.confirm({ title: 'Build the app', text: `Run ${a.build} in the terminal? It runs the project’s own Gradle build in your workstation.`, yes: 'Build' });
    if (!yes) return;
    if (!opts.runInTerminal(a.build)) opts.status('No terminal could start for the build.', 'error');
  }

  function installApp() {
    return _guard(async () => {
      opts.status('Installing the newest build on your phone…');
      const got = await opts.api('/api/code/try/android', { method: 'POST', body: { project: opts.project() } });
      opts.status(got.opened ? `Installed ${got.apk} and opened it on your phone.` : `Installed ${got.apk}. Open it on your phone; its id wasn’t found to open it here.`, 'ok');
      opts.handOver(got.check);
    });
  }

  paint();
  return { node, refresh };
}

export default { createTryIt, webWords, androidWords };
