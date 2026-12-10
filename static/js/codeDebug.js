// SPDX-License-Identifier: AGPL-3.0-or-later
/**
 * Run and Debug, and Testing, in the Code window (`code-ide` P7, `B2327`).
 *
 * Run and Debug starts a launch configuration (the project's
 * `.vscode/launch.json`, or a default for each debugger the workstation has),
 * attaches to one of the person's processes, or runs one of the project's
 * tasks in a terminal. While a program runs it keeps up with it through
 * `/api/code/dap/poll`: when it stops, the editor opens where it stopped and
 * the call stack, the variables and the watch expressions show that frame;
 * the console prints what it printed and evaluates in the stopped frame.
 * Breakpoints are the project's, set from the editor's gutter or by the agent
 * (`debug` tool), and the same list holds for every session.
 *
 * Testing lists the tests the project's runners find (`/api/code/tests`) and
 * runs all of them, a file's or one; a failure opens where it failed and can
 * be handed to the agent with its message.
 */

const WATCH_LS = 'pantheon.code.watch.';
const CONFIG_LS = 'pantheon.code.debugConfig.';
const POLL_WAIT_MS = 20000;

function _el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null && text !== '') n.textContent = String(text);
  return n;
}

const _q = (v) => encodeURIComponent(v);
const _sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const _lsGet = (k) => { try { return localStorage.getItem(k); } catch (_) { return null; } };
const _lsSet = (k, v) => { try { localStorage.setItem(k, v); } catch (_) { /* private mode */ } };

/** A breakpoint as it is kept: its line and what the person set on it. */
export function plainBreakpoint(b) {
  const out = { line: b.line };
  for (const k of ['condition', 'hitCondition', 'logMessage']) if (b[k]) out[k] = b[k];
  return out;
}

/** Where a stop is, in words: "Paused on breakpoint at" and the file and line. */
export function stopWords(info, frame) {
  if (!info) return '';
  if (info.status === 'ended') {
    const code = info.exit_code === null || info.exit_code === undefined ? '' : ` with exit code ${info.exit_code}`;
    return `Ended${code}.${info.why_ended ? ` ${info.why_ended}` : ''}`;
  }
  if (info.status === 'starting') return 'Starting…';
  if (info.status !== 'stopped') return 'Running';
  const why = (info.stopped && info.stopped.reason) || 'pause';
  const where = frame && frame.path ? ` at ${frame.path}:${frame.line}` : '';
  return `Paused on ${why}${where}`;
}

/** The first frame in the project, else the top one: where the editor goes. */
export function pickFrame(frames) {
  if (!frames || !frames.length) return null;
  return frames.find((f) => f.inside && f.path) || frames[0];
}

/** Tests grouped runner → file → tests, with the last results laid on them. */
export function groupTests(tests, results) {
  const byId = new Map((results || []).map((r) => [r.id, r]));
  const out = new Map();
  for (const t of tests || []) {
    const runner = out.get(t.runner) || new Map();
    out.set(t.runner, runner);
    const file = t.file || '';
    if (!runner.has(file)) runner.set(file, []);
    runner.get(file).push({ ...t, result: byId.get(t.id) || null });
  }
  // A result for a test the listing did not have (a parametrized case) shows too.
  const known = new Set((tests || []).map((t) => t.id));
  for (const r of results || []) {
    if (known.has(r.id)) continue;
    const runner = out.get(r.runner) || new Map();
    out.set(r.runner, runner);
    const file = r.file || '';
    if (!runner.has(file)) runner.set(file, []);
    runner.get(file).push({ id: r.id, runner: r.runner, name: r.name, file, line: r.line, result: r });
  }
  return out;
}

/**
 * What to tell someone whose debugger is missing, from `/api/code/dap/adapters`:
 * which one the configuration needs (by its `type`), and which the workstation
 * has. With no type, the ones it has and the ones it lacks.
 */
export function debuggerWords(adapters, type = '') {
  const list = Array.isArray(adapters) ? adapters : [];
  const have = list.filter((a) => a.found).map((a) => a.name);
  const has = have.length ? `The workstation has ${have.join(', ')}.` : 'The workstation has no debugger yet.';
  if (type) {
    const need = list.find((a) => (a.types || []).includes(type));
    if (!need) return `No debugger in Pantheon takes the type “${type}”. ${has}`;
    if (need.found) return `${need.name} is installed for “${type}”.`;
    return `“${type}” runs under ${need.name}, which is not installed in the workstation. ${has}`;
  }
  const lack = list.filter((a) => !a.found).map((a) => a.name);
  return lack.length ? `${has} Not installed: ${lack.join(', ')}.` : has;
}

/** A configuration that runs one test under the debugger, where its runner allows. */
export function debugTestConfig(test) {
  const id = String(test.id || '');
  const tid = id.slice(id.indexOf(':') + 1);
  if (test.runner === 'pytest') {
    return { name: `Debug ${test.name}`, type: 'debugpy', request: 'launch', module: 'pytest',
      args: ['-q', '-p', 'no:cacheprovider', tid], cwd: '${workspaceFolder}', justMyCode: false,
      console: 'internalConsole' };
  }
  if (test.runner === 'go') {
    const [pkg, name] = tid.split('::');
    // Delve builds the test binary with `go test -c <program>`, which takes the
    // package's import path as `go test -list` named it.
    return { name: `Debug ${name}`, type: 'go', request: 'launch', mode: 'test',
      program: pkg || '${workspaceFolder}', cwd: '${workspaceFolder}', args: ['-test.run', `^${name}$`] };
  }
  return null;
}

export function createDebugPane(opts) {
  let _gen = 0;
  let _configs = [];
  let _bps = {};                 // rel → [{line, condition, hitCondition, logMessage, verified}]
  const _sessions = new Map();   // id → { info, since, frames, frame, scopes }
  let _current = '';
  let _tests = { tests: [], runners: [], problems: {} };
  let _results = null;
  let _testsBusy = false;

  /* ── Run and Debug ── */
  const node = _el('div', 'cde-debug');
  node.hidden = true;
  node.setAttribute('role', 'region');
  node.setAttribute('aria-label', 'Run and Debug');
  const top = _el('div', 'cde-debug-top');
  const cfgSel = _el('select', 'cde-input cde-debug-cfg');
  cfgSel.setAttribute('aria-label', 'Launch configuration');
  cfgSel.addEventListener('change', () => { if (opts.project()) _lsSet(CONFIG_LS + opts.project(), cfgSel.value); });
  top.appendChild(opts.ibtn('play', 'Start debugging (F5)', () => start()));
  top.appendChild(cfgSel);
  top.appendChild(opts.ibtn('attach', 'Attach to a running process', () => attach()));
  top.appendChild(opts.ibtn('tasks', 'Run a task', () => runTask()));
  top.appendChild(opts.ibtn('refresh', 'Read the configurations again', () => _loadConfigs()));
  const tools = _el('div', 'cde-debug-tools');
  tools.setAttribute('role', 'toolbar');
  tools.setAttribute('aria-label', 'Debug');
  const contBtn = opts.ibtn('play', 'Continue (F5)', () => cont());
  const pauseBtn = opts.ibtn('pause', 'Pause (F6)', () => pause());
  tools.appendChild(contBtn);
  tools.appendChild(pauseBtn);
  tools.appendChild(opts.ibtn('stepOver', 'Step over (F10)', () => step('next')));
  tools.appendChild(opts.ibtn('stepIn', 'Step into (F11)', () => step('stepIn')));
  tools.appendChild(opts.ibtn('stepOut', 'Step out (Shift+F11)', () => step('stepOut')));
  tools.appendChild(opts.ibtn('runCursor', 'Run to the cursor (Ctrl+F10)', () => runToCursor()));
  tools.appendChild(opts.ibtn('restart', 'Restart (Ctrl+Shift+F5)', () => restart()));
  tools.appendChild(opts.ibtn('stop', 'Stop (Shift+F5)', () => stop()));
  tools.hidden = true;
  const sessSel = _el('select', 'cde-input cde-debug-sess');
  sessSel.setAttribute('aria-label', 'Debug run');
  sessSel.hidden = true;
  sessSel.addEventListener('change', () => { _current = sessSel.value; _paint(); _showFrame(); });
  const state = _el('p', 'cde-debug-state', 'Not running. Pick a configuration and start, or set a breakpoint in the gutter first.');
  state.setAttribute('aria-live', 'polite');
  const sec = (title) => {
    const d = _el('details', 'cde-debug-sec');
    d.open = true;
    d.appendChild(_el('summary', 'cde-debug-sum', title));
    const body = _el('div', 'cde-debug-body');
    d.appendChild(body);
    node.appendChild(d);
    return body;
  };
  node.appendChild(top);
  node.appendChild(tools);
  node.appendChild(sessSel);
  node.appendChild(state);
  const varsBox = sec('Variables');
  const watchBox = sec('Watch');
  const stackBox = sec('Call stack');
  const bpBox = sec('Breakpoints');
  const consoleSec = sec('Debug console');
  const out = _el('pre', 'cde-debug-out');
  out.setAttribute('role', 'log');
  const replForm = _el('form', 'cde-debug-repl');
  const repl = _el('input', 'cde-input');
  repl.placeholder = 'Evaluate in the paused frame';
  repl.setAttribute('aria-label', 'Evaluate');
  repl.spellcheck = false;
  replForm.appendChild(repl);
  replForm.addEventListener('submit', (e) => { e.preventDefault(); _evaluate(repl.value); });
  consoleSec.appendChild(out);
  consoleSec.appendChild(replForm);
  const watchForm = _el('form', 'cde-debug-repl');
  const watchIn = _el('input', 'cde-input');
  watchIn.placeholder = 'Add an expression to watch';
  watchIn.setAttribute('aria-label', 'Watch expression');
  watchForm.appendChild(watchIn);
  watchForm.addEventListener('submit', (e) => {
    e.preventDefault();
    const v = watchIn.value.trim();
    if (!v) return;
    _setWatches([..._watches(), v]);
    watchIn.value = '';
    _paintWatches();
  });
  const watchList = _el('ul', 'cde-debug-list');
  watchBox.appendChild(watchList);
  watchBox.appendChild(watchForm);

  /* ── Testing ── */
  const testNode = _el('div', 'cde-tests');
  testNode.hidden = true;
  testNode.setAttribute('role', 'region');
  testNode.setAttribute('aria-label', 'Testing');
  const tbar = _el('div', 'cde-debug-top');
  tbar.appendChild(opts.ibtn('play', 'Run all tests', () => runTests({})));
  tbar.appendChild(opts.ibtn('refresh', 'Find the tests again', () => loadTests()));
  const tfilter = _el('input', 'cde-input');
  tfilter.placeholder = 'Filter tests';
  tfilter.setAttribute('aria-label', 'Filter tests');
  tfilter.addEventListener('input', () => _paintTests());
  tbar.appendChild(tfilter);
  const tstate = _el('p', 'cde-debug-state', '');
  tstate.setAttribute('aria-live', 'polite');
  // `B2522`: nested lists of buttons, not a tree: a tree needs arrow keys on
  // every row, and these rows are buttons a screen reader reaches with Tab.
  const tlist = _el('ul', 'cde-tests-list');
  tlist.setAttribute('aria-label', 'Tests');
  testNode.appendChild(tbar);
  testNode.appendChild(tstate);
  testNode.appendChild(tlist);

  /* ── loading ── */

  async function setProject() {
    _gen += 1;
    for (const id of [..._sessions.keys()]) _sessions.delete(id);
    if (opts.paintStop) opts.paintStop(null, null);   // `B2442`: no paused line carries over
    _current = '';
    _bps = {};
    _tests = { tests: [], runners: [], problems: {} };
    _results = null;
    out.textContent = '';
    _paint();
    _paintTests();
    if (!opts.project()) return;
    const g = _gen;
    await Promise.all([_loadConfigs(), _loadBreakpoints()]);
    if (g !== _gen) return;
    try {
      const got = await opts.api(`/api/code/dap/sessions?project=${_q(opts.project())}`);
      for (const s of (got && got.sessions) || []) if (s.status !== 'ended') _adopt(s);
    } catch (_) { /* no workstation yet: nothing running */ }
  }

  async function _loadConfigs() {
    if (!opts.project()) return;
    const g = _gen;
    try {
      const got = await opts.api(`/api/code/dap/configs?project=${_q(opts.project())}`);
      if (g !== _gen) return;
      _configs = (got && got.configs) || [];
      if (got && got.problem) opts.status(got.problem, 'warn');
    } catch (e) {
      if (g === _gen) { _configs = []; opts.status(`The launch configurations could not be read: ${e.message}`, 'warn'); }
    }
    const keep = _lsGet(CONFIG_LS + opts.project()) || '';
    cfgSel.textContent = '';
    _configs.forEach((c, i) => {
      const o = _el('option', '', `${c.name}${c.found ? '' : ' (not installed)'}`);
      o.value = String(i);
      o.dataset.name = c.name;
      if (c.name === keep) o.selected = true;
      cfgSel.appendChild(o);
    });
    if (!_configs.length) {
      cfgSel.appendChild(_el('option', '', 'No debugger found'));
      opts.status(`No launch configuration. ${await _debuggers()}`, 'warn');
    }
  }

  /** The workstation's debuggers in words, for a configuration's `type` or all of them. */
  async function _debuggers(type = '') {
    try {
      const got = await opts.api(`/api/code/dap/adapters?project=${_q(opts.project())}`);
      return debuggerWords((got && got.adapters) || [], type);
    } catch (e) {
      return `Its debuggers could not be listed: ${e.message}`;
    }
  }

  async function _loadBreakpoints() {
    const g = _gen;
    try {
      const got = await opts.api(`/api/code/dap/breakpoints?project=${_q(opts.project())}`);
      if (g !== _gen) return;
      _bps = (got && got.files) || {};
    } catch (_) {
      _bps = {};
    }
    for (const [rel, list] of Object.entries(_bps)) opts.paintBreakpoints(rel, list);
    _paintBreakpoints();
  }

  /* ── breakpoints ── */

  function breakpointsFor(path) { return _bps[path] || []; }

  async function _saveBreakpoints(path, list) {
    _bps[path] = list;
    if (!list.length) delete _bps[path];
    opts.paintBreakpoints(path, list);
    _paintBreakpoints();
    try {
      const got = await opts.api('/api/code/dap/breakpoints', {
        method: 'POST', body: { project: opts.project(), path, breakpoints: list.map(plainBreakpoint) },
      });
      if (got && Array.isArray(got.breakpoints)) {
        if (got.breakpoints.length) _bps[path] = got.breakpoints; else delete _bps[path];
        opts.paintBreakpoints(path, got.breakpoints);
        _paintBreakpoints();
      }
    } catch (e) {
      opts.status(`The breakpoints could not be kept: ${e.message}`, 'error');
    }
  }

  function toggleBreakpoint(path, line) {
    if (!path || !opts.project()) return;
    const list = breakpointsFor(path);
    const next = list.some((b) => b.line === line) ? list.filter((b) => b.line !== line)
      : [...list, { line }].sort((a, b) => a.line - b.line);
    _saveBreakpoints(path, next);
  }

  async function editBreakpoint(path, line) {
    if (!path || !opts.project()) return;
    const list = breakpointsFor(path);
    const was = list.find((b) => b.line === line) || {};
    const got = await opts.ask({
      title: `Breakpoint at line ${line}`,
      text: 'Leave all three empty for a plain breakpoint. A log message is printed in place of stopping; {expression} in it is filled in.',
      fields: [
        { name: 'condition', label: 'Stop when this is true', value: was.condition || '', placeholder: 'x > 10' },
        { name: 'hitCondition', label: 'Stop on hit count', value: was.hitCondition || '', placeholder: '>= 3' },
        { name: 'logMessage', label: 'Log message', value: was.logMessage || '', placeholder: 'x is {x}' },
      ],
    });
    if (!got) return;
    const b = { line };
    for (const k of ['condition', 'hitCondition', 'logMessage']) if (got[k] && got[k].trim()) b[k] = got[k].trim();
    _saveBreakpoints(path, [...list.filter((x) => x.line !== line), b].sort((x, y) => x.line - y.line));
  }

  /** The editor moved breakpoints with the lines they are on. */
  function linesMoved(path, list) {
    const was = breakpointsFor(path).map((b) => b.line).join(',');
    if (was === list.map((b) => b.line).join(',')) return;
    _saveBreakpoints(path, list);
  }

  function _paintBreakpoints() {
    bpBox.textContent = '';
    const ul = _el('ul', 'cde-debug-list');
    const files = Object.keys(_bps).sort();
    for (const rel of files) {
      for (const b of _bps[rel]) {
        const li = _el('li', `cde-debug-row${b.verified === false ? ' is-off' : ''}`);
        const go = opts.btn(`${rel}:${b.line}`, () => opts.open(rel, b.line), 'cde-debug-link');
        li.appendChild(go);
        const what = b.logMessage ? `log “${b.logMessage}”` : b.condition ? `when ${b.condition}` : b.hitCondition ? `hit ${b.hitCondition}` : '';
        if (what) li.appendChild(_el('span', 'cde-debug-dim', what));
        if (b.verified === false) li.appendChild(_el('span', 'cde-debug-dim', b.message ? `not placed: ${b.message}` : 'not placed'));
        li.appendChild(opts.ibtn('x', 'Remove the breakpoint', () => toggleBreakpoint(rel, b.line)));
        ul.appendChild(li);
      }
    }
    if (!files.length) ul.appendChild(_el('li', 'cde-debug-dim', 'None. Press beside a line number to set one, or F9.'));
    else {
      const li = _el('li', 'cde-debug-row');
      li.appendChild(opts.btn('Remove all', () => { for (const rel of Object.keys(_bps)) _saveBreakpoints(rel, []); }, 'cde-btn-quiet'));
      ul.appendChild(li);
    }
    bpBox.appendChild(ul);
  }

  /* ── sessions ── */

  function _adopt(info) {
    if (_sessions.has(info.id)) return;
    _sessions.set(info.id, { info, since: 0, frames: [], frame: null, scopes: [] });
    if (!_current || !info.parent) _current = info.id;
    _poll(info.id);
    _paint();
  }

  async function _poll(id) {
    const g = _gen;
    let seq = -1;
    while (g === _gen && _sessions.has(id)) {
      const s = _sessions.get(id);
      let got;
      try {
        got = await opts.api(`/api/code/dap/poll?session=${_q(id)}&since=${s.since}&seq=${seq}&wait_ms=${seq < 0 ? 0 : POLL_WAIT_MS}`);
      } catch (e) {
        if (g !== _gen) return;
        if (e.status === 404) { _gone(id); return; }
        await _sleep(2000);
        continue;
      }
      if (g !== _gen || !_sessions.has(id)) return;
      for (const o of got.output || []) _print(o.text, o.category);
      s.since = got.next;
      const before = s.info;
      s.info = got.session;
      seq = s.info.seq;
      const stoppedNow = s.info.status === 'stopped'
        && (before.status !== 'stopped' || JSON.stringify(before.stopped) !== JSON.stringify(s.info.stopped) || !s.frames.length);
      if (stoppedNow) {
        _current = id;
        await _loadStop(id);
      } else if (s.info.status !== 'stopped' && before.status === 'stopped') {
        s.frames = [];
        s.frame = null;
        s.scopes = [];
        opts.paintStop(null, null);
      }
      if (Object.keys(_bps).length && s.info.status !== 'starting') _refreshVerified();
      _paint();
      if (s.info.status === 'ended') {
        if (_current === id) opts.paintStop(null, null);
        await _sleep(4000);
        _sessions.delete(id);
        if (_current === id) _current = [..._sessions.keys()][0] || '';
        _paint();
        return;
      }
    }
  }

  let _verifiedAt = 0;
  async function _refreshVerified() {
    if (Date.now() - _verifiedAt < 3000) return;
    _verifiedAt = Date.now();
    const g = _gen;
    try {
      const got = await opts.api(`/api/code/dap/breakpoints?project=${_q(opts.project())}`);
      if (g !== _gen) return;
      _bps = (got && got.files) || {};
      for (const [rel, list] of Object.entries(_bps)) opts.paintBreakpoints(rel, list);
      _paintBreakpoints();
    } catch (_) { /* the next stop reads them again */ }
  }

  function _gone(id) {
    _sessions.delete(id);
    if (_current === id) { _current = [..._sessions.keys()][0] || ''; opts.paintStop(null, null); }
    _paint();
  }

  async function _req(command, args = {}, id = _current) {
    const got = await opts.api('/api/code/dap/request', { method: 'POST', body: { session: id, command, arguments: args } });
    return got ? got.body : null;
  }

  async function _loadStop(id) {
    const s = _sessions.get(id);
    if (!s) return;
    try {
      const body = await _req('stackTrace', { threadId: s.info.stopped.thread || undefined, startFrame: 0, levels: 50 }, id);
      s.frames = ((body && body.stackFrames) || []).map((f) => ({
        id: f.id, name: f.name || '', line: f.line || 0, column: f.column || 0,
        path: (f.pantheon && f.pantheon.path) || (f.source && f.source.name) || '',
        inside: !!(f.pantheon && f.pantheon.inside),
      }));
    } catch (e) {
      s.frames = [];
      _print(`The stack could not be read: ${e.message}\n`, 'stderr');
    }
    s.frame = pickFrame(s.frames);
    await _showFrame();
  }

  async function _showFrame() {
    const s = _sessions.get(_current);
    if (!s || !s.frame) { _paintVars(); _paintStack(); _paintWatches(); return; }
    if (s.frame.inside && s.frame.path) {
      await opts.open(s.frame.path, s.frame.line);
      opts.paintStop(s.frame.path, s.frame.line);
    } else {
      opts.paintStop(null, null);
    }
    try {
      const body = await _req('scopes', { frameId: s.frame.id });
      s.scopes = ((body && body.scopes) || []).filter((sc) => !/^registers?$/i.test(sc.name || ''));
    } catch (_) {
      s.scopes = [];
    }
    _paintStack();
    _paintVars();
    _paintWatches();
  }

  /* ── what the person does ── */

  async function start(config = null, label = '') {
    if (!opts.project()) { opts.status('Open a project first.', 'warn'); return; }
    let cfg = config;
    if (!cfg) {
      const c = _configs[Number(cfgSel.value)];
      if (!c) { opts.status(`No launch configuration. Add .vscode/launch.json, or install a debugger. ${await _debuggers()}`, 'warn'); return; }
      if (!c.found) { opts.status(`${c.name}: ${await _debuggers((c.config && c.config.type) || '')}`, 'warn'); return; }
      cfg = c.config;
    }
    const here = opts.cursor();
    state.textContent = `Starting ${label || cfg.name || 'the program'}…`;
    try {
      const got = await opts.api('/api/code/dap/start', {
        method: 'POST',
        body: { project: opts.project(), config: cfg, file: here ? here.path : '', line: here ? here.line : 0 },
      });
      out.textContent = '';
      _adopt(got.session);
      opts.show();
    } catch (e) {
      state.textContent = e.message;
      opts.status(e.message, 'error');
    }
  }

  async function attach() {
    let procs = [];
    try { procs = ((await opts.api('/api/code/dap/processes')) || {}).processes || []; } catch (e) { opts.status(e.message, 'error'); return; }
    const kinds = _configs.filter((c) => c.request === 'attach' && c.found);
    opts.pick((q) => procs
      .filter((p) => !q || p.command.toLowerCase().includes(q.toLowerCase()) || String(p.pid) === q)
      .slice(0, 80)
      .map((p) => ({
        label: p.command.slice(0, 120), detail: `pid ${p.pid}`,
        run: () => {
          const py = /python/.test(p.command);
          const base = (kinds.find((c) => (py ? c.adapter === 'python' : c.adapter !== 'python')) || kinds[0] || {}).config
            || { type: py ? 'debugpy' : 'gdb', request: 'attach' };
          _attachTo(base, p.pid, p.command);
        },
      })), 'Attach to which of your processes?');
  }

  async function _attachTo(base, pid, command) {
    const cfg = { ...base, name: `Attach to ${pid}`, request: 'attach', processId: '${command:pickProcess}' };
    try {
      const got = await opts.api('/api/code/dap/start', { method: 'POST', body: { project: opts.project(), config: cfg, process: pid } });
      _adopt(got.session);
    } catch (e) {
      opts.status(`Could not attach to ${command.slice(0, 60)}: ${e.message}`, 'error');
    }
  }

  async function runTask() {
    if (!opts.project()) { opts.status('Open a project first.', 'warn'); return; }
    let tasks = [];
    try {
      const got = await opts.api(`/api/code/dap/tasks?project=${_q(opts.project())}`);
      tasks = (got && got.tasks) || [];
      for (const p of (got && got.problems) || []) opts.status(p, 'warn');
    } catch (e) { opts.status(e.message, 'error'); return; }
    opts.pick((q) => tasks
      .filter((t) => !q || t.name.toLowerCase().includes(q.toLowerCase()))
      .map((t) => ({ label: t.name, detail: t.source, run: () => { if (!opts.runInTerminal(t.command)) opts.status('No terminal could start for that task.', 'error'); } })),
    tasks.length ? 'Run which task?' : 'This project has no tasks (package.json scripts, a Makefile or .vscode/tasks.json)');
  }

  const _cur = () => _sessions.get(_current);
  async function cont() {
    const s = _cur();
    if (!s) return start();
    if (s.info.status !== 'stopped') return;
    try { await _req('continue', {}); } catch (e) { opts.status(e.message, 'error'); }
  }
  async function pause() {
    const s = _cur();
    if (!s || s.info.status !== 'running') return;
    try { await _req('pause', { threadId: 0 }); } catch (e) { opts.status(e.message, 'error'); }
  }
  async function step(kind) {
    const s = _cur();
    if (!s || s.info.status !== 'stopped') return;
    try { await _req(kind, {}); } catch (e) { opts.status(e.message, 'error'); }
  }
  async function runToCursor() {
    const s = _cur();
    const here = opts.cursor();
    if (!s || !here) return;
    if (s.info.status !== 'stopped') { opts.status('Run to the cursor works while the program is paused.', 'warn'); return; }
    try {
      await opts.api('/api/code/dap/run_to', { method: 'POST', body: { session: _current, path: here.path, line: here.line } });
    } catch (e) { opts.status(e.message, 'error'); }
  }
  async function stop() {
    const s = _cur();
    if (!s) return;
    try { await opts.api('/api/code/dap/stop', { method: 'POST', body: { session: _current } }); } catch (e) { opts.status(e.message, 'error'); }
  }
  async function restart() {
    const s = _cur();
    if (!s) return start();
    if (s.info.capabilities && s.info.capabilities.supportsRestartRequest) {
      try { await _req('restart', {}); return; } catch (_) { /* stop and start instead */ }
    }
    await stop();
    await start();
  }

  async function _evaluate(text) {
    const s = _cur();
    const expr = String(text || '').trim();
    if (!expr) return;
    if (!s || s.info.status !== 'stopped') { _print('Evaluate works while the program is paused.\n', 'stderr'); return; }
    repl.value = '';
    _print(`> ${expr}\n`, 'input');
    try {
      const body = await _req('evaluate', { expression: expr, frameId: s.frame ? s.frame.id : undefined, context: 'repl' });
      _print(`${(body && body.result) || ''}\n`, 'result');
    } catch (e) {
      _print(`${e.message}\n`, 'stderr');
    }
  }

  function _print(text, category) {
    const span = _el('span', `cde-debug-o-${String(category || 'console').replace(/[^a-z]/g, '')}`, text);
    out.appendChild(span);
    while (out.childNodes.length > 3000) out.removeChild(out.firstChild);
    out.scrollTop = out.scrollHeight;
  }

  /* ── painting ── */

  function _paint() {
    const s = _cur();
    const live = [..._sessions.values()];
    tools.hidden = !live.length;
    sessSel.hidden = live.length < 2;
    sessSel.textContent = '';
    for (const x of live) {
      const o = _el('option', '', `${x.info.name} (${x.info.status})`);
      o.value = x.info.id;
      o.selected = x.info.id === _current;
      sessSel.appendChild(o);
    }
    const stopped = s && s.info.status === 'stopped';
    contBtn.disabled = !stopped;
    pauseBtn.disabled = !s || s.info.status !== 'running';
    for (const b of tools.querySelectorAll('button')) if (b !== contBtn && b !== pauseBtn) b.disabled = !s;
    state.textContent = s ? `${s.info.name}: ${stopWords(s.info, s.frame)}` : 'Not running. Pick a configuration and start, or set a breakpoint in the gutter first.';
    if (!s) { _paintVars(); _paintStack(); _paintWatches(); }
  }

  function _paintStack() {
    stackBox.textContent = '';
    const s = _cur();
    if (!s || !s.frames.length) { stackBox.appendChild(_el('p', 'cde-debug-dim', s && s.info.status === 'running' ? 'Running.' : 'Not paused.')); return; }
    const ul = _el('ul', 'cde-debug-list');
    for (const f of s.frames) {
      const li = _el('li', `cde-debug-row${f === s.frame ? ' is-on' : ''}${f.inside ? '' : ' is-outside'}`);
      const b = opts.btn(f.name || '(frame)', async () => { s.frame = f; await _showFrame(); }, 'cde-debug-link');
      b.setAttribute('aria-current', String(f === s.frame));
      li.appendChild(b);
      if (f.path) li.appendChild(_el('span', 'cde-debug-dim', `${f.path}:${f.line}`));
      ul.appendChild(li);
    }
    stackBox.appendChild(ul);
  }

  function _paintVars() {
    varsBox.textContent = '';
    const s = _cur();
    if (!s || !s.scopes.length) { varsBox.appendChild(_el('p', 'cde-debug-dim', 'Not paused.')); return; }
    const ul = _el('ul', 'cde-debug-tree');
    ul.setAttribute('aria-label', 'Variables');
    for (const sc of s.scopes) ul.appendChild(_varRow({ name: sc.name, value: '', variablesReference: sc.variablesReference }, !sc.expensive));
    varsBox.appendChild(ul);
  }

  function _varRow(v, open = false) {
    const li = _el('li', 'cde-debug-var');
    const head = _el('div', 'cde-debug-vhead');
    const kids = _el('ul', 'cde-debug-tree');
    kids.hidden = true;
    let twisty = null;
    let loaded = false;
    const toggle = async () => {
      if (!v.variablesReference) return;
      kids.hidden = !kids.hidden;
      if (twisty) twisty.setAttribute('aria-expanded', String(!kids.hidden));
      if (kids.hidden || loaded) return;
      loaded = true;
      try {
        const body = await _req('variables', { variablesReference: v.variablesReference });
        for (const c of ((body && body.variables) || []).slice(0, 500)) kids.appendChild(_varRow(c));
        if (!kids.childNodes.length) kids.appendChild(_el('li', 'cde-debug-dim', 'empty'));
      } catch (e) {
        kids.appendChild(_el('li', 'cde-debug-dim', e.message));
      }
    };
    if (v.variablesReference) {
      // `B2522`: the open-and-close button says what it opens, and whether it is open.
      twisty = opts.btn('', () => toggle(), 'cde-debug-twisty');
      twisty.setAttribute('aria-label', `Show what is in ${v.name}`);
      twisty.setAttribute('aria-expanded', 'false');
      head.appendChild(twisty);
    } else {
      head.appendChild(_el('span', 'cde-debug-twisty-pad'));
    }
    head.appendChild(_el('span', 'cde-debug-vname', v.name));
    if (v.value !== '') {
      const val = _el('span', 'cde-debug-vval', v.value);
      if (v.type) val.title = v.type;
      head.appendChild(val);
    }
    li.appendChild(head);
    li.appendChild(kids);
    if (open) toggle();
    return li;
  }

  const _watches = () => { try { return JSON.parse(_lsGet(WATCH_LS + opts.project()) || '[]'); } catch (_) { return []; } };
  const _setWatches = (list) => _lsSet(WATCH_LS + opts.project(), JSON.stringify(list.slice(0, 50)));

  async function _paintWatches() {
    watchList.textContent = '';
    const s = _cur();
    const list = _watches();
    for (const [i, expr] of list.entries()) {
      const li = _el('li', 'cde-debug-row');
      li.appendChild(_el('span', 'cde-debug-vname', expr));
      const val = _el('span', 'cde-debug-vval', s && s.info.status === 'stopped' ? '…' : '');
      li.appendChild(val);
      li.appendChild(opts.ibtn('x', 'Stop watching it', () => { const l = _watches(); l.splice(i, 1); _setWatches(l); _paintWatches(); }));
      watchList.appendChild(li);
      if (s && s.info.status === 'stopped') {
        _req('evaluate', { expression: expr, frameId: s.frame ? s.frame.id : undefined, context: 'watch' })
          .then((b) => { val.textContent = (b && b.result) || ''; })
          .catch((e) => { val.textContent = e.message; val.classList.add('is-error'); });
      }
    }
  }

  /* ── Testing ── */

  async function loadTests() {
    if (!opts.project()) { tstate.textContent = 'Open a project first.'; return; }
    const g = _gen;
    tstate.textContent = 'Finding the tests…';
    try {
      const got = await opts.api(`/api/code/tests?project=${_q(opts.project())}`);
      if (g !== _gen) return;
      _tests = got || { tests: [] };
      if (got && got.last) _results = got.last;
      const probs = Object.entries((got && got.problems) || {});
      tstate.textContent = !_tests.runners || !_tests.runners.length
        ? 'No test runner found here (pytest, go test, cargo test, vitest or jest).'
        : `${_tests.total} tests (${_tests.runners.join(', ')}).${probs.length ? ` ${probs.map(([r, t]) => `${r} said: ${t.slice(-200)}`).join(' ')}` : ''}`;
    } catch (e) {
      if (g === _gen) tstate.textContent = e.message;
    }
    _paintTests();
  }

  async function runTests({ ids = null, files = null } = {}) {
    if (!opts.project() || _testsBusy) return;
    _testsBusy = true;
    const g = _gen;
    tstate.textContent = 'Running the tests…';
    try {
      const got = await opts.api('/api/code/tests/run', { method: 'POST', body: { project: opts.project(), ids: ids || [], files: files || [] } });
      if (g !== _gen) return;
      _results = got;
      const c = got.counts || {};
      tstate.textContent = `${c.passed || 0} passed, ${c.failed || 0} failed, ${c.skipped || 0} skipped in ${got.seconds}s.`;
      const fails = (got.results || []).filter((r) => r.status === 'failed').length;
      opts.onTestFailures(fails);
      if (!got.results || !got.results.length) {
        const words = Object.values(got.output || {}).join('\n').trim();
        if (words) _print(`${words.slice(-3000)}\n`, 'stderr');
        tstate.textContent += ' No test results came back; the runner\'s output is in the debug console.';
      }
    } catch (e) {
      if (g === _gen) tstate.textContent = e.message;
    } finally {
      _testsBusy = false;
    }
    _paintTests();
  }

  function _paintTests() {
    tlist.textContent = '';
    const q = tfilter.value.trim().toLowerCase();
    const grouped = groupTests(_tests.tests, _results && _results.results);
    for (const [runner, files] of grouped) {
      const rli = _el('li', 'cde-tests-runner');
      rli.appendChild(_el('span', 'cde-tests-rname', runner));
      const ful = _el('ul', 'cde-debug-tree');
      for (const [file, tests] of files) {
        const shown = tests.filter((t) => !q || t.name.toLowerCase().includes(q) || file.toLowerCase().includes(q));
        if (!shown.length) continue;
        const fli = _el('li', 'cde-tests-file');
        const fh = _el('div', 'cde-debug-vhead');
        fh.appendChild(opts.btn(file || runner, () => { if (file && !file.includes('::') && /\.\w+$/.test(file)) opts.open(file, 1); }, 'cde-debug-link'));
        if (file && /\.\w+$/.test(file)) fh.appendChild(opts.ibtn('play', `Run the tests in ${file}`, () => runTests({ files: [file] })));
        fli.appendChild(fh);
        const tul = _el('ul', 'cde-debug-tree');
        for (const t of shown) tul.appendChild(_testRow(t));
        fli.appendChild(tul);
        ful.appendChild(fli);
      }
      rli.appendChild(ful);
      tlist.appendChild(rli);
    }
  }

  function _testRow(t) {
    const r = t.result;
    const li = _el('li', `cde-tests-row is-${r ? r.status : 'unrun'}`);
    const head = _el('div', 'cde-debug-vhead');
    const mark = _el('span', 'cde-tests-mark', r ? ({ passed: '✓', failed: '✗', skipped: '○' }[r.status] || '·') : '·');
    // `B2522`: the mark (and its colour) is read as a word.
    mark.setAttribute('role', 'img');
    mark.setAttribute('aria-label', r ? (r.status || 'not run') : 'not run');
    head.appendChild(mark);
    const line = (r && r.line) || t.line;
    head.appendChild(opts.btn(t.name, () => { if (t.file && /\.\w+$/.test(t.file)) opts.open(t.file, line || 1); }, 'cde-debug-link'));
    head.appendChild(opts.ibtn('play', 'Run this test', () => runTests({ ids: [t.id] })));
    const dbg = debugTestConfig(t);
    if (dbg) head.appendChild(opts.ibtn('bug', 'Debug this test', () => { opts.showRun(); start(dbg, dbg.name); }));
    li.appendChild(head);
    if (r && r.status === 'failed') {
      if (r.message) li.appendChild(_el('pre', 'cde-tests-msg', r.message.slice(0, 2000)));
      const acts = _el('div', 'cde-tests-acts');
      acts.appendChild(opts.btn('Fix with the agent', () => opts.handOver(r.handover || `The test ${t.name} failed:\n\n${r.message || ''}`), 'cde-btn-quiet'));
      li.appendChild(acts);
    }
    return li;
  }

  /** The window's debug keys; true when one was used. */
  function key(e) {
    const s = _cur();
    if (e.key === 'F5' && !e.shiftKey && !e.ctrlKey) { if (s && s.info.status === 'stopped') cont(); else if (!s) start(); return true; }
    if (e.key === 'F5' && e.shiftKey && e.ctrlKey) { restart(); return true; }
    if (e.key === 'F5' && e.shiftKey) { stop(); return true; }
    if (e.key === 'F6') { pause(); return true; }
    if (e.key === 'F10' && e.ctrlKey) { runToCursor(); return true; }
    if (e.key === 'F10' && !e.shiftKey) { step('next'); return true; }
    if (e.key === 'F11' && e.shiftKey) { step('stepOut'); return true; }
    if (e.key === 'F11') { step('stepIn'); return true; }
    if (e.key === 'F9') { const here = opts.cursor(); if (here) toggleBreakpoint(here.path, here.line); return true; }
    return false;
  }

  _paintBreakpoints();
  _paint();

  return {
    node, testNode,
    setProject, loadTests, runTests, start, attach, runTask, stop, cont, pause, step, runToCursor, restart,
    toggleBreakpoint, editBreakpoint, breakpointsFor, linesMoved, key,
    // `B2522`: F6 pauses only while something is being debugged; otherwise it moves between regions.
    running: () => !!_cur(),
    stopLine: () => { const s = _cur(); return s && s.frame && s.frame.inside ? { path: s.frame.path, line: s.frame.line } : null; },
    destroy: () => { _gen += 1; _sessions.clear(); },
  };
}

export default { createDebugPane, plainBreakpoint, stopWords, pickFrame, groupTests, debugTestConfig, debuggerWords };
