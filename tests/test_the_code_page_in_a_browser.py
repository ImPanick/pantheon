# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P38 (`B2604`): the Code page, end to end, in a real browser.

The owner's plan, P38: "A browser end-to-end suite in CI against a real dev
server with a stub workstation." This boots the real app out of process (its
own data folder, a free port, the built-in MCP servers off) with its
workstation pointed at the real daemon (`tests/helpers/workstation_daemon.py`,
whose homes are folders under the test's tmp directory), and drives the Code
page with a headless Chromium through Playwright. The CI job `code-browser`
(`.github/workflows/ci.yml`) installs both and runs this file; elsewhere it is
skipped, with the reason, where node, the `playwright` package or its
Chromium is missing.

What a person would see break, each checked in the browser:
  * the page opens a project's file from its address, with the file's text in
    the editor and no script error;
  * the page's own work on a keystroke fits in one frame (16 ms) for 9 keys
    in 10, and no key's takes 50 ms (the owner's line for CI, 2026-12-19), by the browser's Event Timing, in an ordinary file and in a 10 MB
    one; the time to the next paint, which on a CI runner without a GPU is
    mostly drawing, is reported beside it (`B2603`, the budget's whole keystroke; its state half is held
    under node by `tests/test_the_code_editor_keeps_up_with_typing.py`);
  * Ctrl+S writes the file in the workstation;
  * text typed and not saved is still there after the page reloads (`B2573`).
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

from src.workstation_client import account_for
from tests.helpers.workstation_daemon import running_workstation

ROOT = Path(__file__).resolve().parents[1]
FRAME_MS = 16.0   # one frame at 60 Hz; the Event Timing threshold is the same 16 ms
#: The owner, 2026-12-19, choosing how CI holds the keystroke budget on a
#: runner that draws without a GPU: "9 in 10, none over 50".
SLOW_SHARE = 0.10
CAP_MS = 50.0
#: `B2613`: selecting and moving, as (slow tasks per input, worst task in ms).
#: Hover holds the keystroke line. A drag and a click run the editor's own
#: selection work (where the pointer is in the text, the selection drawn, the
#: browser's own selection set), and on CI's runner, which draws without a GPU
#: on two shared cores, that takes 16 to 45 ms a move against the page's 15,000
#: selectors, and swings widely from run to run: after `B2609`–`B2612`, six
#: runs of the same drag gave 15 to 50 slow tasks in 80 moves, worst 29 to 45
#: ms; clicks and arrows 8 to 21, worst 73 to 104 ms. These hold that with
#: room for the spread, and fail it sliding back to where it was: a drag ran
#: 148 slow tasks in 80 moves, worst 93 ms; clicks and arrows 189, worst 138
#: to 174 ms.
POINTER = {"drag": (0.90, 70.0), "hover": (SLOW_SHARE, CAP_MS), "cursor": (0.50, 120.0)}
USER = "coder"
PASSWORD = "coder-pass-1"
TEN_MB = 10 * 1024 * 1024
LSP = ROOT / "tests" / "helpers" / "fake_lsp_server.py"
PAGE = """<!doctype html>
<html>
<head><link rel="stylesheet" href="css/site.css"><title>Shop</title></head>
<body>
  <main class="wrap">
    <h1 id="top">Welcome to the shop</h1>
    <p>Fresh every morning.</p>
  </main>
</body>
</html>
"""
#: A React component for the Design tab, with a stylesheet it imports and a
#: component of the project's own beside it.
WINFORMS = """namespace Demo
{
    partial class Form1
    {
        private System.ComponentModel.IContainer components = null;

        #region Windows Form Designer generated code

        private void InitializeComponent()
        {
            button1 = new Button();
            textBox1 = new TextBox();
            SuspendLayout();
            // 
            // button1
            // 
            button1.Location = new Point(12, 12);
            button1.Name = "button1";
            button1.Size = new Size(94, 29);
            button1.TabIndex = 0;
            button1.Text = "Press me";
            button1.UseVisualStyleBackColor = true;
            // 
            // textBox1
            // 
            textBox1.Location = new Point(12, 60);
            textBox1.Name = "textBox1";
            textBox1.Size = new Size(125, 27);
            textBox1.TabIndex = 1;
            // 
            // Form1
            // 
            AutoScaleDimensions = new SizeF(8F, 20F);
            AutoScaleMode = AutoScaleMode.Font;
            ClientSize = new Size(400, 300);
            Controls.Add(textBox1);
            Controls.Add(button1);
            Name = "Form1";
            Text = "Hello from WinForms";
            ResumeLayout(false);
            PerformLayout();
        }

        #endregion

        private Button button1;
        private TextBox textBox1;
    }
}
"""

XAML_WINDOW = """<Window xmlns="https://github.com/avaloniaui"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        x:Class="Demo.MainWindow" Title="Demo window" Width="480" Height="320">
  <Grid RowDefinitions="Auto,*" ColumnDefinitions="*,*" Margin="8">
    <TextBlock Text="Hello from XAML" Grid.ColumnSpan="2"/>
    <Border Grid.Row="1" Background="LightGray" Height="120"/>
  </Grid>
</Window>
"""

APP_JSX = """import './App.css';

export default function App() {
  return (
    <main className="shop">
      <h2>Hello from React</h2>
    </main>
  );
}
"""


def _medium_source() -> str:
    """About 1,500 lines of ordinary code: classes, nested blocks, brackets
    and calls, so sticky scroll, guides, bracket colours, breadcrumbs and the
    language server all have work on every move."""
    out = ["import math\n", "from dataclasses import dataclass\n", "\n"]
    for c in range(30):
        out.append(f"\n@dataclass\nclass Shape{c}:\n    width: float\n    height: float\n\n")
        for m in range(6):
            out.append(
                f"    def measure_{m}(self, scale: float = 1.0) -> dict:\n"
                f"        parts = [self.width * scale, self.height * scale, {m}]\n"
                f"        if scale > {m}:\n"
                f"            for i, part in enumerate(parts):\n"
                f"                parts[i] = math.sqrt(abs(part)) + (i * {c})\n"
                f"        return {{'area': parts[0] * parts[1], 'edge': (parts[0] + parts[1]) * 2}}\n\n")
    out.append("\nprint(Shape0(2.0, 3.0).measure_0())\n")
    return "".join(out)


def _browser():
    node = shutil.which("node")
    if not node:
        return None, "node binary not on PATH"
    probe = subprocess.run(
        [node, "-e",
         "const { chromium } = require('playwright');"
         "const fs = require('fs');"
         "const p = chromium.executablePath();"
         "process.stdout.write(fs.existsSync(p) ? p : '');"],
        capture_output=True, text=True, timeout=60, cwd=str(ROOT))
    if probe.returncode != 0:
        return None, "the playwright node package is not installed"
    if not probe.stdout.strip():
        return None, "playwright has no Chromium downloaded"
    return node, None


NODE, _SKIP = _browser()
#: The CI job that installs the browser sets this: there, a missing browser is
#: a broken job, not a reason to skip.
REQUIRED = os.environ.get("PANTHEON_REQUIRE_BROWSER") == "1"
if NODE is None and REQUIRED:
    raise RuntimeError(f"PANTHEON_REQUIRE_BROWSER is set and {_SKIP}")
pytestmark = pytest.mark.skipif(NODE is None, reason=_SKIP or "")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def served(tmp_path_factory):
    """The workstation daemon, a project in the person's home, and the app."""
    tmp = tmp_path_factory.mktemp("code-browser")
    with running_workstation(tmp, with_screen=False) as ws:
        home = ws.root / account_for(USER)
        project = home / "projects" / "demo"
        project.mkdir(parents=True)
        (project / "small.py").write_text(
            "def area(w, h):\n    return w * h\n\n\nprint(area(2, 3))\n")
        line = "value_%07d = compute(alpha, beta, gamma)  # a line of ordinary code\n"
        (project / "huge.py").write_text(
            "".join(line % n for n in range(TEN_MB // len(line % 0) + 1))[:TEN_MB])
        (project / "medium.py").write_text(_medium_source())
        (project / "together.py").write_text("station = 'OSL'\nlocal_time = True\n")
        # `code-ide` P32: a page for the Design tab, with a stylesheet of its own.
        (project / "css").mkdir()
        (project / "css" / "site.css").write_text("h1 { color: rebeccapurple; }\n")
        (project / "page.html").write_text(PAGE)
        (project / "src" / "components").mkdir(parents=True)
        (project / "src" / "App.jsx").write_text(APP_JSX)
        (project / "src" / "App.css").write_text(".shop h2 { color: teal; }\n")
        (project / "src" / "components" / "Badge.jsx").write_text(
            "export default function Badge() { return <span>New</span>; }\n")
        # `code-ide` P35: an Avalonia window for the XAML designer.
        (project / "MainWindow.axaml").write_text(XAML_WINDOW)
        # `code-ide` P36: a WinForms form for its designer.
        (project / "Form1.Designer.cs").write_text(WINFORMS)
        # A language server, as a person who has one installed has: the small
        # real one the tests use, found under pyright's name on the PATH where
        # `pip install --user` puts it. It answers hints, semantic colours and
        # fixes, so the editor does on screen what it does for the owner.
        bin_dir = home / ".local" / "bin"
        bin_dir.mkdir(parents=True)
        shutil.copy(LSP, bin_dir / "pyright-langserver")
        (bin_dir / "pyright-langserver").chmod(0o755)

        data = tmp / "app"
        data.mkdir()
        port = _free_port()
        env = dict(os.environ, PANTHEON_DATA_DIR=str(data), APP_PORT=str(port),
                   APP_BIND="127.0.0.1", PANTHEON_DISABLE_MCP="1",
                   DATABASE_URL=f"sqlite:///{data / 'app.db'}",
                   PANTHEON_WORKSTATION_URL=ws.url, PANTHEON_WORKSTATION_TOKEN=ws.token)
        log = open(data / "app.log", "w", encoding="utf-8")
        proc = subprocess.Popen([sys.executable, "app.py"], cwd=ROOT, env=env, stdout=log,
                                stderr=subprocess.STDOUT, start_new_session=True)
        url = f"http://127.0.0.1:{port}"
        try:
            deadline = time.monotonic() + 120
            while True:
                if proc.poll() is not None:
                    log.flush()
                    pytest.fail("the app exited during start-up:\n"
                                + (data / "app.log").read_text(encoding="utf-8")[-3000:])
                try:
                    with urllib.request.urlopen(url + "/login", timeout=2) as res:
                        if res.status == 200:
                            break
                except (urllib.error.URLError, OSError):
                    pass
                if time.monotonic() > deadline:
                    pytest.fail("the app did not answer /login within 120 s")
                time.sleep(0.5)
            yield type("Served", (), {"url": url, "project": project, "log": data / "app.log"})
        finally:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=20)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            log.close()


_SCRIPT = r"""
const { chromium } = require('playwright');
const [BASE, PROJECT, USER, PASSWORD, SHARE, CAP, POINTER_JSON] = process.argv.slice(2);
const POINTER = JSON.parse(POINTER_JSON || '{}');
const SLOW_SHARE = Number(SHARE);
const CAP_MS = Number(CAP);
const route = (path) => BASE + '/#/code/' + encodeURIComponent(PROJECT) + '/' + path;
(async () => {
  const browser = await chromium.launch({ args: ['--no-sandbox'] });
  const context = await browser.newContext({ viewport: { width: 1400, height: 900 } });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(String((e && e.stack) || e)));
  const out = { errors, initialLists: 0 };
  let provisioned = false;
  page.on('request', r => {
    if (!provisioned && r.url() === BASE + '/api/code/projects') out.initialLists++;
  });
  page.on('response', r => {
    if (r.url() === BASE + '/api/code/projects' && r.ok()) provisioned = true;
  });
  const creds = { username: USER, password: PASSWORD };
  await page.request.post(BASE + '/api/auth/setup', { data: creds });
  await page.request.post(BASE + '/api/auth/login', { data: { ...creds, remember: true } });

  const editorWith = async (needle, timeout = 60000) => page.waitForFunction((n) => {
    const els = [...document.querySelectorAll('.cm-content')];
    return els.some((el) => el.textContent.includes(n));
  }, needle, { timeout }).then(() => true, (error) => {
    (out.readinessFailures ||= []).push({ needle, timeout, name: error.name, message: error.message });
    return false;
  });

  // Times the keys with the browser's own Event Timing (\`PerformanceObserver\`,
  // type 'event'): for each key event that took 16 ms or more from the key to
  // the next paint, its \`processingStart\`..\`processingEnd\` is the page's own
  // work on it (handlers, the editor's update, any layout they forced). An
  // event under 16 ms to paint is not reported, and its work was under a
  // frame too. What is held is the page's work; the time to paint on a CI
  // runner drawing without a GPU is reported, not held.
  const timeKeys = async (text) => {
    await page.evaluate(() => {
      window.__ev = [];
      window.__po = new PerformanceObserver((list) => {
        for (const e of list.getEntries()) {
          if (!['keydown', 'keypress', 'keyup', 'beforeinput', 'input'].includes(e.name)) continue;
          window.__ev.push({ name: e.name, dur: e.duration, work: e.processingEnd - e.processingStart });
        }
      });
      window.__po.observe({ type: 'event', durationThreshold: 16, buffered: false });
    });
    await page.keyboard.type(text, { delay: 60 });
    await page.waitForTimeout(600);
    const ev = await page.evaluate(() => { window.__po.disconnect(); return window.__ev; });
    const work = ev.map((e) => e.work).sort((a, b) => a - b);
    return { keys: text.length, slowWork: ev.filter((e) => e.work >= 16).length,
             slow: ev.filter((e) => e.work >= 16).map((e) => `${e.name} ${e.work.toFixed(0)}ms`),
             worstWork: work.length ? work[work.length - 1] : 0,
             slowToPaint: ev.filter((e) => e.name === 'keydown').length,
             worstToPaint: Math.max(0, ...ev.map((e) => e.dur)) };
  };
  // The editor's own focus, as a click on its text gives it; says whether it took.
  const focusEditor = async (needle, end = 'Control+End') => {
    let el = page.locator('.cm-content', { hasText: needle }).first();
    if (!(await el.count())) {
      // Say what the editors held instead, and focus the one there is.
      out.focusMiss = (out.focusMiss || []).concat([{ needle, editors: await page.evaluate(
        () => [...document.querySelectorAll('.cm-content')].map((e) => e.textContent.slice(-200))) }]);
      el = page.locator('.cm-content').first();
    }
    await el.focus({ timeout: 10000 }).catch(() => {});
    await page.keyboard.press(end);
    return page.evaluate(() => !!(document.activeElement && document.activeElement.closest
      && document.activeElement.closest('.cm-content')));
  };

  // The page's own profile while it types, so a slow key names its cause in
  // the failure: the top functions by their own time, the script behind the
  // browser's own work, and Pantheon's code modules by their whole time (with
  // what they call). A sampling profiler slows every key it watches, so the
  // keys that are held are timed without it; this runs on a second pass, and
  // only when the first missed the budget.
  const profiled = async (name, fn) => {
    const cdp = await context.newCDPSession(page);
    await cdp.send('Profiler.enable');
    await cdp.send('Profiler.setSamplingInterval', { interval: 200 });
    await cdp.send('Profiler.start');
    const got = await fn();
    const { profile } = await cdp.send('Profiler.stop');
    const self = new Map();
    const whole = new Map();
    const callers = new Map();
    const dt = profile.timeDeltas || [];
    const byId = new Map(profile.nodes.map((n) => [n.id, n]));
    const parent = new Map();
    for (const n of profile.nodes) for (const c of n.children || []) parent.set(c, n.id);
    const keyOf = (n) => `${n.callFrame.functionName || '(anon)'} ${(n.callFrame.url || '').split('/').pop().split('?')[0]}:${n.callFrame.lineNumber + 1}`;
    (profile.samples || []).forEach((id, i) => {
      const ms = (dt[i] || 0) / 1000;
      const k = keyOf(byId.get(id));
      self.set(k, (self.get(k) || 0) + ms);
      // Native work (layout, style, rects) is charged to the script that asked for it.
      if (!byId.get(id).callFrame.url) {
        for (let at = parent.get(id); at != null; at = parent.get(at)) {
          const n = byId.get(at);
          if (!n.callFrame.url) continue;
          const c = `${k} <- ${keyOf(n)}`;
          callers.set(c, (callers.get(c) || 0) + ms);
          break;
        }
      }
      const seen = new Set();
      for (let at = id; at != null; at = parent.get(at)) {
        const n = byId.get(at);
        if (!/\/static\/js\/code[A-Z]/.test(n.callFrame.url || '')) continue;
        const key = keyOf(n);
        if (seen.has(key)) continue;
        seen.add(key);
        whole.set(key, (whole.get(key) || 0) + ms);
      }
    });
    const top = (m, n) => [...m.entries()].filter(([k]) => !/^\(idle\)/.test(k))
      .sort((a, b) => b[1] - a[1]).slice(0, n).map(([k, ms]) => `${ms.toFixed(1)}ms ${k}`);
    out[name] = { self: top(self, 15), callers: top(callers, 10), ours: top(whole, 15) };
    return got;
  };

  const missed = (t) => t.slowWork > t.keys * SLOW_SHARE || t.worstWork >= CAP_MS;

  // An ordinary file, from the page's address.
  await page.goto(route('small.py'), { waitUntil: 'load' });
  out.opened = await editorWith('return w * h');
  if (out.opened) {
    out.focusedSmall = await focusEditor('return w * h');
    out.small = await timeKeys('# typed in a real browser, one key at a time, as a person types ');
    if (missed(out.small)) await profiled('profile', () => timeKeys('# the same keys again, profiled '));
    await page.keyboard.press('Control+s');
    out.saved = await page.waitForFunction(async ([b, p]) => {
      const r = await fetch(b + '/api/code/file?project=' + encodeURIComponent(p) + '&path=small.py');
      const j = await r.json();
      return typeof j.text === 'string' && j.text.includes('# typed in a real browser, one key at a time');
    }, [BASE, PROJECT], { timeout: 20000, polling: 500 }).then(() => true, () => false);

    // Typed, not saved, and the page reloaded: the text is still there.
    out.refocused = await focusEditor('# typed in a real browser');   // the save may have moved the focus
    await page.keyboard.press('Enter');
    await page.keyboard.type('# kept through a reload', { delay: 20 });
    out.typedBeforeReload = await editorWith('# kept through a reload', 5000);
    if (!out.typedBeforeReload) {
      out.focusBeforeReload = await page.evaluate(() => {
        const a = document.activeElement;
        return { focus: a ? `${a.tagName}.${a.className}` : null,
                 editors: [...document.querySelectorAll('.cm-content')].map((el) => el.textContent.slice(-200)) };
      });
    }
    await page.waitForTimeout(3000);
    const live = [];
    const onResp = async (r) => {
      if (!r.url().includes('/api/code/live/')) return;
      let body = '';
      try { body = (await r.text()).slice(0, 400); } catch (_) { /* gone with the page */ }
      live.push(`${r.request().method()} ${r.url().split('/api/code/')[1].split('?')[0]} ${r.status()} ${body}`);
    };
    page.on('response', onResp);
    // Whether the kept line is ever on the page after the reload, and when it goes.
    // Only on the one reload: its observer runs on every change to the page,
    // and left on it would add its own work to the keys timed after it.
    await page.evaluate(() => sessionStorage.setItem('watchReload', '1'));
    await page.addInitScript(() => {
      // The page itself only: a sandboxed frame (the Design tab's canvas) has
      // no storage, and reading it there throws.
      if (window !== window.top) return;
      let on = false;
      try { on = !!sessionStorage.getItem('watchReload'); } catch (_) { return; }
      if (!on) return;
      window.__seen = [];
      const tick = () => {
        const els = [...document.querySelectorAll('.cm-content')];
        const has = els.some((e) => e.textContent.includes('# kept through a reload'));
        const key = `${has}/${els.length}`;
        if (window.__lastKey !== key) {
          window.__lastKey = key;
          window.__seen.push({ t: Math.round(performance.now()), has, n: els.length,
            status: (document.querySelector('.cde-status') || {}).textContent || '' });
        }
      };
      window.__mo = new MutationObserver(tick);
      window.__mo.observe(document, { subtree: true, childList: true, characterData: true });
      const f = window.fetch.bind(window);
      window.__fetch = f;
      window.fetch = (u, o) => {
        const url = String(u && u.url ? u.url : u).replace(/^https?:\/\/[^/]+/, '').split('?')[0];
        window.__seen.push({ t: Math.round(performance.now()), fetch: `${(o && o.method) || 'GET'} ${url}` });
        return f(u, o).then((r) => { window.__seen.push({ t: Math.round(performance.now()), done: url, status: r.status }); return r; });
      };
    });
    await page.reload({ waitUntil: 'load' });
    out.keptThroughReload = await editorWith('# kept through a reload');
    page.off('response', onResp);
    const seen = await page.evaluate(() => {
      sessionStorage.removeItem('watchReload');
      if (window.__mo) window.__mo.disconnect();
      if (window.__fetch) window.fetch = window.__fetch;
      return (window.__seen || []).filter((x) => x.t > 1500).slice(0, 80);
    });
    if (!out.keptThroughReload) {
      out.afterReload = await page.evaluate(() => ({
        editors: [...document.querySelectorAll('.cm-content')].map((el) => el.textContent.slice(-200)),
        status: (document.querySelector('.cde-status') || {}).textContent || null }));
      out.liveCalls = live.map((x) => x.slice(0, 160));
      out.seen = seen;
      const r = await page.request.get(BASE + '/api/code/file?project=' + encodeURIComponent(PROJECT) + '&path=small.py');
      out.onDisk = (await r.json()).text;
      const k = await page.request.get(BASE + '/api/code/live/kept?project=' + encodeURIComponent(PROJECT));
      out.kept = await k.json();
    }
  }

  // Pointer and cursor work: a person selecting, hovering and moving the
  // cursor in an ordinary file with a language server attached. Continuous
  // input (mouse moves) is outside Event Timing, so this reads the browser's
  // own trace: every task the page's main thread ran while the input went
  // on, and, inside the slow ones, what the time went to (script by function,
  // style, layout, paint), so a slow run names its cause in the failure.
  const traced = async (fn) => {
    const cdp = await context.newCDPSession(page);
    const events = [];
    cdp.on('Tracing.dataCollected', (e) => { for (const v of e.value) events.push(v); });
    const complete = new Promise((r) => cdp.once('Tracing.tracingComplete', r));
    await cdp.send('Tracing.start', { transferMode: 'ReportEvents', traceConfig: {
      recordMode: 'recordAsMuchAsPossible',
      includedCategories: ['devtools.timeline', 'disabled-by-default-devtools.timeline',
        'disabled-by-default-devtools.timeline.invalidationTracking'] } });
    const inputs = await fn();
    await page.waitForTimeout(300);
    await cdp.send('Tracing.end');
    await complete;
    await cdp.detach();
    // The page's main thread: the renderer main thread that worked the most.
    const mains = events.filter((e) => e.ph === 'M' && e.name === 'thread_name'
      && e.args && e.args.name === 'CrRendererMain').map((e) => `${e.pid}:${e.tid}`);
    const busy = new Map();
    for (const e of events) {
      if (e.name !== 'RunTask' || e.ph !== 'X') continue;
      const k = `${e.pid}:${e.tid}`;
      if (mains.includes(k)) busy.set(k, (busy.get(k) || 0) + (e.dur || 0));
    }
    const main = [...busy.entries()].sort((a, b) => b[1] - a[1])[0];
    if (!main) return { inputs, tasks: 0, slowWork: 0, worstWork: 0, slow: [], causes: ['no main thread in the trace'] };
    const [pid, tid] = main[0].split(':').map(Number);
    const mine = events.filter((e) => e.pid === pid && e.tid === tid && e.ph === 'X');
    const tasks = mine.filter((e) => e.name === 'RunTask').map((e) => ({ ts: e.ts, end: e.ts + (e.dur || 0), ms: (e.dur || 0) / 1000 }));
    const slow = tasks.filter((t) => t.ms >= 16);
    const causes = new Map();
    const keyOf = (e) => {
      const d = (e.args && e.args.data) || {};
      if (e.name === 'FunctionCall') return `script ${d.functionName || '(anon)'} ${String(d.url || '').split('/').pop().split('?')[0]}:${(d.lineNumber || 0) + 1}`;
      if (e.name === 'EventDispatch') return `event ${d.type || ''}`;
      if (e.name === 'TimerFire' || e.name === 'FireAnimationFrame' || e.name === 'FireIdleCallback') return e.name;
      if (['Layout', 'UpdateLayoutTree', 'Paint', 'PrePaint', 'Layerize', 'HitTest', 'ParseAuthorStyleSheet',
           'IntersectionObserverController::computeIntersections', 'Commit', 'UpdateLayer', 'ScrollLayer'].includes(e.name)) return e.name;
      return null;
    };
    for (const e of mine) {
      const k = keyOf(e);
      if (!k) continue;
      if (!slow.some((t) => e.ts >= t.ts && e.ts < t.end)) continue;
      causes.set(k, (causes.get(k) || 0) + (e.dur || 0) / 1000);
    }
    // What made the page work out its styles again: the elements each
    // recalculation styled, and the changes that asked for it, by reason,
    // element and selector.
    const styled = mine.filter((e) => e.name === 'UpdateLayoutTree');
    const counts = styled.map((e) => (e.args && (e.args.elementCount || (e.args.endData && e.args.endData.elementCount))) || 0);
    const asked = new Map();
    for (const e of events) {
      if (e.pid !== pid || !/InvalidationTracking/.test(e.name)) continue;
      const d = (e.args && e.args.data) || {};
      const sel = (d.selectors || []).map((x) => x.selector || '').filter(Boolean).slice(0, 2).join(' | ')
        || (d.invalidationList || []).map((x) => (x.classes || []).concat(x.id ? ['#' + x.id] : []).join('.')).join(' | ');
      const k = `${e.name.replace('InvalidationTracking', '')} ${d.reason || ''} <${String(d.nodeName || '').slice(0, 60)}> ${String(sel).slice(0, 120)}`;
      asked.set(k, (asked.get(k) || 0) + 1);
    }
    return { inputs, tasks: tasks.length, slowWork: slow.length,
             busyPerInput: +(tasks.reduce((n, t) => n + t.ms, 0) / Math.max(1, inputs)).toFixed(1),
             restyles: styled.length, styledMost: Math.max(0, ...counts),
             styledAll: counts.reduce((a, b) => a + b, 0),
             restyledBy: [...asked.entries()].sort((a, b) => b[1] - a[1]).slice(0, 20).map(([k, n]) => `${n} ${k}`),
             worstWork: Math.max(0, ...tasks.map((t) => t.ms)),
             // Each slow task with the input it ran for and its biggest part.
             slow: slow.map((t) => {
               const inside = mine.filter((e) => e.ts >= t.ts && e.ts < t.end && e.name !== 'RunTask');
               const kinds = [...new Set(inside.filter((e) => e.name === 'EventDispatch')
                 .map((e) => ((e.args && e.args.data) || {}).type).filter(Boolean))].slice(0, 3).join('/');
               const big = inside.map((e) => [keyOf(e), (e.dur || 0) / 1000]).filter(([k]) => k && !k.startsWith('event '))
                 .sort((x, y) => y[1] - x[1])[0];
               return `${t.ms.toFixed(0)}ms ${kinds || 'frame'}${big ? ` (${big[0]} ${big[1].toFixed(0)}ms)` : ''}`;
             }).slice(0, 30),
             causes: [...causes.entries()].sort((a, b) => b[1] - a[1]).slice(0, 15).map(([k, ms]) => `${ms.toFixed(1)}ms ${k}`) };
  };
  const lineBoxes = () => page.evaluate(() => {
    const content = [...document.querySelectorAll('.cm-content')].find((el) => el.textContent.includes('class Shape0'));
    if (!content) return [];
    const host = content.closest('.cm-scroller').getBoundingClientRect();
    return [...content.querySelectorAll('.cm-line')].map((l) => l.getBoundingClientRect())
      .filter((r) => r.height > 0 && r.top >= host.top && r.bottom <= host.bottom)
      .map((r) => ({ x: r.left, y: r.top + r.height / 2, w: Math.min(r.width, 420) }));
  });

  await page.goto(route('medium.py'), { waitUntil: 'load' });
  out.mediumOpened = await editorWith('class Shape0', 60000);
  if (!out.mediumOpened) {
    const waitFailure = out.readinessFailures?.at(-1);
    let timer;
    try {
      const snapshot = await Promise.race([
        page.evaluate(() => ({
          hash: location.hash, root: document.documentElement.className,
          status: document.querySelector('.cde-status')?.textContent || '',
          selected: [...document.querySelectorAll('.cde-tab-name[aria-selected="true"]')].map(e => e.textContent),
          editors: [...document.querySelectorAll('.cm-content')].map(e => ({text: e.textContent.slice(0, 300), scroll: e.closest('.cm-scroller')?.scrollTop}))
        })),
        new Promise(resolve => { timer = setTimeout(() => resolve({ diagnosticTimedOutMs: 3000 }), 3000); }),
      ]);
      out.mediumMiss = { url: page.url(), waitFailure, snapshot };
    } catch (error) {
      out.mediumMiss = { url: page.url(), waitFailure, diagnosticError: { name: error.name, message: error.message } };
    } finally {
      clearTimeout(timer);
    }
  }
  if (out.mediumOpened) {
    out.focusedMedium = await focusEditor('class Shape0', 'Control+Home');
    // The language server's colours and hints are on screen first.
    out.mediumServer = await page.waitForFunction(() => !!document.querySelector('.cm-content [class*="cde-sem"], .cm-content .cde-hint, .cm-editor .cde-lens'),
      null, { timeout: 20000 }).then(() => true, () => false);
    await page.waitForTimeout(1500);
    const boxes = await lineBoxes();
    out.mediumLines = boxes.length;
    if (boxes.length >= 12) {
      const a = boxes[2];
      const b = boxes[Math.min(boxes.length - 2, 24)];
      // A selection dragged down the lines, across them and back.
      const drag = async () => {
        await page.mouse.move(a.x + 4, a.y);
        await page.mouse.down();
        await page.mouse.move(b.x + b.w * 0.8, b.y, { steps: 50 });
        await page.mouse.move(a.x + a.w * 0.6, boxes[6].y, { steps: 30 });
        await page.mouse.up();
        return 80;
      };
      out.drag = await traced(drag);
      const over = (what, t) => t.slowWork > t.inputs * POINTER[what][0] || t.worstWork >= POINTER[what][1];
      if (over('drag', out.drag)) {
        await profiled('dragProfile', drag);
        out.drag.profile = out.dragProfile;
      }
      // The pointer passing over the text with no button down.
      out.hover = await traced(async () => {
        await page.mouse.move(a.x + 2, a.y);
        await page.mouse.move(b.x + b.w, b.y, { steps: 40 });
        await page.mouse.move(a.x + a.w, boxes[4].y, { steps: 40 });
        return 80;
      });
      // A click on a line, a triple click to take the whole line, then the
      // arrows and Shift+arrows a person moves with.
      const cursor = async () => {
        for (let i = 3; i < 13; i += 1) {
          await page.mouse.click(boxes[i].x + 30, boxes[i].y);
          await page.waitForTimeout(40);
        }
        for (let i = 3; i < 8; i += 1) {
          await page.mouse.click(boxes[i].x + 30, boxes[i].y, { clickCount: 3 });
          await page.waitForTimeout(40);
        }
        for (let i = 0; i < 30; i += 1) await page.keyboard.press('ArrowDown', { delay: 20 });
        for (let i = 0; i < 25; i += 1) await page.keyboard.press('Shift+ArrowDown', { delay: 20 });
        for (let i = 0; i < 10; i += 1) await page.keyboard.press('Shift+ArrowRight', { delay: 20 });
        return 80;
      };
      out.cursor = await traced(cursor);
      if (over('cursor', out.cursor)) {
        await page.keyboard.press('Control+Home');
        await profiled('cursorProfile', cursor);
        out.cursor.profile = out.cursorProfile;
      }
      // Which of the page's \`:has()\` rules make a change inside the editor
      // cost the page a restyle: the change an editor makes on each move (a
      // span added to a line and taken off, a line's class, the cursor's
      // place), timed with every \`:has()\` rule switched off, then with each
      // one alone switched back on.
      const anyMissed = over('drag', out.drag) || over('cursor', out.cursor) || over('hover', out.hover);
      if (anyMissed) out.hasCost = await page.evaluate(() => {
        const rules = [];
        const walk = (list) => {
          for (const r of list) {
            if (r.cssRules && !(r instanceof CSSStyleRule)) walk(r.cssRules);
            if (r instanceof CSSStyleRule && r.selectorText.includes(':has(')) rules.push({ r, sel: r.selectorText });
          }
        };
        for (const sh of document.styleSheets) {
          let list = null;
          try { list = sh.cssRules; } catch (_) { list = null; }
          if (list) walk(list);
        }
        // What runs an animation on the page now: each running one asks for
        // the page's styles again on every frame.
        const animations = document.getAnimations().filter((a) => a.playState === 'running').map((a) => {
          const t = a.effect && a.effect.target;
          return `${a.animationName || a.constructor.name} on <${t ? t.tagName.toLowerCase() : '?'} class="${t ? String(t.className && t.className.baseVal !== undefined ? t.className.baseVal : t.className).slice(0, 80) : ''}"> ${t && t.isConnected && t.getClientRects().length ? 'shown' : 'not shown'}`;
        }).slice(0, 30);
        const content = document.querySelector('.cm-focused .cm-content') || [...document.querySelectorAll('.cm-content')].find((el) => el.textContent.includes('Shape'));
        if (!content) return { rules: rules.length, animations, error: 'no editor' };
        const lines = [...content.querySelectorAll('.cm-line')].slice(0, 20);
        const work = (n) => {
          const t0 = performance.now();
          for (let i = 0; i < n; i += 1) {
            const span = document.createElement('span');
            span.className = 'cm-probe';
            span.textContent = 'x';
            lines[i % lines.length].appendChild(span);
            lines[(i + 3) % lines.length].classList.toggle('cm-probeLine');
            getComputedStyle(span).color;
            span.remove();
            getComputedStyle(lines[0]).color;
          }
          return (performance.now() - t0) / n;
        };
        const off = (x) => { x.r.selectorText = '.pantheon-probe-off'; };
        const on = (x) => { x.r.selectorText = x.sel; };
        work(10);
        const all = work(40);
        rules.forEach(off);
        const none = work(40);
        const each = [];
        for (const x of rules) {
          on(x);
          const ms = work(15);
          off(x);
          each.push([ms - none, x.sel]);
        }
        rules.forEach(on);
        // And the other way: all on, each one switched off alone, for rules
        // that cost only together (one makes the browser watch every change,
        // another makes a change restyle a whole subtree).
        const without = [];
        work(5);
        const again = work(10);
        for (const x of rules) {
          off(x);
          const ms = work(5);
          on(x);
          without.push([again - ms, x.sel]);
        }
        without.sort((a, b) => b[0] - a[0]);
        // Rules whose \`:has()\` is asked of the page itself (\`html\`, \`:root\`,
        // \`body\`) look through the whole page each time they are asked.
        const top = rules.filter((x) => /(^|,\s*)(html|:root|body)[^\s,>+~]*:has\(/.test(x.sel));
        top.forEach(off);
        work(5);
        const withoutTop = work(20);
        top.forEach(on);
        // Rules whose \`:has()\` can match any element or any inline style
        // (a bare \`*\` or \`:not()\`, \`[style\`, a bare tag): the browser then
        // checks them on every change anywhere, an editor's included.
        const watchAll = (sel) => {
          const out = [];
          let i = 0;
          while ((i = sel.indexOf(':has(', i)) >= 0) {
            let k = i + 5;
            let d = 1;
            while (d && k < sel.length) { if (sel[k] === '(') d += 1; else if (sel[k] === ')') d -= 1; k += 1; }
            out.push(sel.slice(i + 5, k - 1));
            i = k;
          }
          return out.some((a) => /\[style/.test(a) || /(^|[\s>+~(,])(\*|:not\()/.test(a)
            || /(^|[\s>+~(,])(div|span|svg|input|textarea|label|button)(?![\w-])/.test(a));
        };
        // A fresh nest of elements in the editor, made while the page-wide
        // rules are off: a \`:has()\` asked of the page marks every element it
        // looked through, for good, so only a subtree they never saw shows
        // what an editor change costs without them.
        const fresh = (n) => {
          let at = lines[0];
          for (let d = 0; d < 6; d += 1) { const c = document.createElement('span'); c.className = 'cm-probeNest'; at.appendChild(c); at = c; }
          const leaf = at;
          const t0 = performance.now();
          for (let i = 0; i < n; i += 1) {
            const span = document.createElement('span');
            span.className = 'cm-probe';
            leaf.appendChild(span);
            leaf.classList.toggle('cm-probeLine');
            getComputedStyle(span).color;
            span.remove();
            getComputedStyle(leaf).color;
          }
          const ms = (performance.now() - t0) / n;
          lines[0].querySelectorAll(':scope > .cm-probeNest').forEach((x) => x.remove());
          return ms;
        };
        const freshAll = fresh(20);
        top.forEach(off);
        getComputedStyle(lines[0]).color;
        const freshWithoutTop = fresh(20);
        top.forEach(on);
        // Switched back on a few at a time, from none, in the order the page
        // has them and the other way round: where the cost comes in names it.
        const buildUp = (order) => {
          rules.forEach(off);
          work(3);
          const steps = [];
          for (let i = 0; i < order.length; i += 5) {
            order.slice(i, i + 5).forEach(on);
            steps.push([i + 5, +work(6).toFixed(1), order.slice(i, i + 5).map((x) => x.sel.slice(0, 90))]);
          }
          rules.forEach(on);
          let jump = null;
          for (let i = 1; i < steps.length; i += 1) {
            if (!jump || steps[i][1] - steps[i - 1][1] > jump[0]) jump = [+(steps[i][1] - steps[i - 1][1]).toFixed(1), steps[i]];
          }
          return { curve: steps.map((x) => `${x[0]}:${x[1]}`).join(' '), biggestStep: jump };
        };
        const forward = buildUp(rules.slice());
        const backward = buildUp(rules.slice().reverse());
        const broad = rules.filter((x) => watchAll(x.sel));
        broad.forEach(off);
        work(5);
        const withoutBroad = work(20);
        broad.forEach(on);
        lines.forEach((l) => l.classList.remove('cm-probeLine'));
        each.sort((a, b) => b[0] - a[0]);
        return { rules: rules.length, animations, msPerChangeAll: +all.toFixed(2), msPerChangeNone: +none.toFixed(2),
                 worst: each.slice(0, 25).map(([ms, sel]) => `${ms.toFixed(2)}ms ${sel.slice(0, 160)}`),
                 topRules: top.map((x) => x.sel.slice(0, 120)), msPerChangeWithoutTop: +withoutTop.toFixed(2),
                 forward, backward,
                 msFreshAll: +freshAll.toFixed(2), msFreshWithoutTop: +freshWithoutTop.toFixed(2),
                 broadRules: broad.map((x) => x.sel.slice(0, 120)), msPerChangeWithoutBroad: +withoutBroad.toFixed(2),
                 savedWithout: without.slice(0, 25).map(([ms, sel]) => `${ms.toFixed(2)}ms ${sel.slice(0, 160)}`) };
      });
    }
  }

  // `code-ide` P32: the Design tab. The page drawn beside its code, an
  // element picked on the canvas selects its source, a card dragged from the
  // palette lands in the file, and a class set in the panel is written there.
  const designCalls = [];
  page.on('response', (r) => { if (r.url().includes('/api/code/design/')) designCalls.push(`${r.request().method()} ${r.url().replace(/^https?:\/\/[^/]+/, '').slice(0, 60)} ${r.status()}`); });
  /** What the Design tab shows when its canvas did not draw. */
  const designMiss = async () => {
    const got = await page.evaluate(() => {
      const f = document.querySelector('.cde-design-frame');
      const r = f ? f.getBoundingClientRect() : null;
      return { note: (document.querySelector('.cde-design-note') || {}).textContent || '',
               frames: document.querySelectorAll('.cde-design-frame').length,
               src: f ? f.getAttribute('src') : null, box: r ? [r.width, r.height] : null };
    });
    const frs = page.frames().filter((x) => x.url().includes('/api/code/design/page/'));
    const fr = frs[frs.length - 1];
    got.frameCount = frs.length;
    got.frameUrl = fr ? fr.url().replace(/^https?:\/\/[^/]+/, '') : null;
    got.frameHtml = fr ? (await fr.content().catch((e) => String(e)))
      .replace(/<(script|style)[\s\S]*?<\/\1>/g, '').slice(0, 900) : null;
    if (fr) got.frameBox = await fr.evaluate(() => [innerWidth, innerHeight, document.body ? document.body.children.length : -1]).catch((e) => String(e));
    got.calls = designCalls.slice(-6);
    return got;
  };
  try {
    await page.goto(route('page.html'), { waitUntil: 'load' });
    out.pageOpened = await editorWith('Welcome to the shop', 60000);
    if (out.pageOpened) {
      const designBtn = page.locator('[data-focus="design"]').first();
      out.designButton = await designBtn.count() > 0;
      if (out.designButton) {
        // Joining the shared source is asynchronous. Establish that state
        // before testing that opening/focusing Design preserves it.
        await page.locator('.cde-live-strip:not([hidden])').waitFor({ state: 'visible', timeout: 20000 });
        await page.locator('.cde-live-foot:not([hidden])').waitFor({ state: 'visible', timeout: 20000 });
        await designBtn.click();
        const canvas = page.frameLocator('.cde-design-frame');
        out.canvasDrawn = await canvas.locator('h1').waitFor({ timeout: 20000 }).then(() => true, () => false);
        if (!out.canvasDrawn) out.designMiss = await designMiss();
        if (out.canvasDrawn) {
          out.canvasStyled = await canvas.locator('h1').evaluate((h) => getComputedStyle(h).color);
          await canvas.locator('h1').click();
          await page.waitForTimeout(400);
          out.pickedSource = await page.evaluate(() => {
            const sel = window.getSelection();
            const tag = document.querySelector('.cde-design-tag');
            return { tag: tag ? tag.textContent : null };
          });
          // A card from the palette, dropped below the paragraph.
          await page.locator('.cde-design-item[data-item="card"]').scrollIntoViewIfNeeded();
          const item = await page.locator('.cde-design-item[data-item="card"]').boundingBox();
          const para = await canvas.locator('p').boundingBox();
          const sharedFileControls = () => page.evaluate(() => ({
            live: !!document.querySelector('.cde-live-strip:not([hidden])'),
            revisions: !!document.querySelector('.cde-live-foot:not([hidden])'),
          }));
          out.designSharedBefore = await sharedFileControls();
          if (item && para) {
            await page.mouse.move(item.x + item.width / 2, item.y + item.height / 2);
            await page.mouse.down();
            // Let the focus-triggered workspace paint run: Design must keep
            // its source file's controls, rather than move the canvas here.
            await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
            out.designSharedAfter = await sharedFileControls();
            await page.mouse.move(para.x + para.width / 2, para.y + para.height - 2, { steps: 12 });
            await page.waitForTimeout(150);
            await page.mouse.move(para.x + para.width / 2, para.y + para.height - 1, { steps: 2 });
            await page.waitForTimeout(150);
            await page.mouse.up();
          }
          out.dropped = await editorWith('Card title', 5000);
          if (!out.dropped) out.dropMiss = { item, para, ...(await designMiss()) };
          out.droppedDrawn = await canvas.locator('article h3').waitFor({ timeout: 5000 }).then(() => true, () => false);
          // A class on the heading, set in the properties panel.
          await canvas.locator('h1').click();
          await page.waitForTimeout(300);
          const classes = page.locator('.cde-design-field', { hasText: 'Classes' }).locator('input');
          if (await classes.count()) {
            await classes.fill('hero');
            await classes.press('Enter');
          }
          out.classWritten = await editorWith('<h1 id="top" class="hero">', 5000);
          await page.waitForFunction(() => document.querySelector('.cde-snapshot')?.textContent.includes('Shared'));
          await page.locator('.cde-undo-mine').click();
          out.designUndoWorked = await editorWith('<h1 id="top">', 5000);
          // Save from Design must address the same shared source file too.
          await page.locator('.cde-design-item[data-item="card"]').focus();
          const saved = page.waitForResponse(r => r.url().endsWith('/api/code/live/save') && r.request().method() === 'POST');
          await page.locator('.cde-live-save').click();
          const response = await saved;
          out.designSaveWorked = response.ok() && response.request().postDataJSON().path === 'page.html';
          out.designErrors = errors.slice();
        }
      }
    }
  } catch (e) {
    out.designThrew = String((e && e.message) || e).slice(0, 600);
  }

  try {
    // A React component: drawn as the markup it returns, with the stylesheet it
    // imports, and a component of the project's own added from the palette
    // with its import.
    await page.goto(route('src/App.jsx'), { waitUntil: 'load' });
    out.jsxOpened = await editorWith('Hello from React', 60000);
    if (out.jsxOpened) {
      // The Design button of the side showing App.jsx: the page's own design
      // may still be open on the other side.
      const designBtn = page.locator('.cde-group', { has: page.locator('.cm-content', { hasText: 'Hello from React' }) })
        .locator('[data-focus="design"]').first();
      out.jsxDesignButton = await designBtn.count() > 0;
      if (out.jsxDesignButton) {
        await designBtn.click();
        const canvas = page.frameLocator('.cde-design-frame');
        out.jsxDrawn = await canvas.locator('main h2').waitFor({ timeout: 20000 }).then(() => true, () => false);
        if (!out.jsxDrawn) out.jsxMiss = await designMiss();
        if (out.jsxDrawn) out.jsxStyled = await canvas.locator('main h2').evaluate((h) => getComputedStyle(h).color);
        const badge = page.locator('.cde-design-item[data-item="c:Badge"]');
        out.jsxComponentOffered = await badge.waitFor({ timeout: 10000 }).then(() => true, () => false);
        if (out.jsxComponentOffered) {
          await canvas.locator('main').click({ position: { x: 4, y: 4 } });
          await page.waitForTimeout(300);
          await badge.click();
          out.jsxComponentAdded = await editorWith('<Badge />', 5000);
          out.jsxImportAdded = await editorWith("import Badge from './components/Badge';", 5000);
          out.jsxComponentDrawn = await canvas.locator('[data-pd-component="Badge"]').waitFor({ timeout: 5000 })
            .then(() => true, () => false);
        }
      }
      out.jsxErrors = errors.slice();
    }
  } catch (e) {
    out.jsxThrew = String((e && e.message) || e).slice(0, 600);
  }

  try {
    // `code-ide` P35: an Avalonia window drawn by Pantheon, a Button dropped
    // into a cell of its Grid (its row and column written), and a TextBlock's
    // text set in the properties panel.
    await page.goto(route('MainWindow.axaml'), { waitUntil: 'load' });
    out.xamlOpened = await editorWith('Hello from XAML', 60000);
    if (out.xamlOpened) {
      const designBtn = page.locator('.cde-group', { has: page.locator('.cm-content', { hasText: 'Hello from XAML' }) })
        .locator('[data-focus="design"]').first();
      out.xamlDesignButton = await designBtn.count() > 0;
      if (out.xamlDesignButton) {
        await designBtn.click();
        const canvas = page.frameLocator('.cde-design-frame');
        out.xamlDrawn = await canvas.locator('.xw-window .xw-grid').waitFor({ timeout: 20000 }).then(() => true, () => false);
        if (!out.xamlDrawn) out.xamlMiss = await designMiss();
        if (out.xamlDrawn) {
          out.xamlTitle = await canvas.locator('.xw-title').textContent();
          await page.locator('.cde-design-item[data-item="x-button"]').scrollIntoViewIfNeeded();
          const item = await page.locator('.cde-design-item[data-item="x-button"]').boundingBox();
          await canvas.locator('.xw-grid').scrollIntoViewIfNeeded();
          const grid = await canvas.locator('.xw-grid').boundingBox();
          if (item && grid) {
            // The second column of the second row: right of the Border.
            const x = grid.x + grid.width * 0.75;
            const y = grid.y + grid.height * 0.6;
            await page.mouse.move(item.x + item.width / 2, item.y + item.height / 2);
            await page.mouse.down();
            await page.mouse.move(x, y, { steps: 12 });
            await page.waitForTimeout(150);
            await page.mouse.move(x + 1, y + 1, { steps: 2 });
            await page.waitForTimeout(150);
            await page.mouse.up();
          }
          out.xamlDropped = await editorWith('<Button Grid.Row="1" Grid.Column="1" Content="Button"/>', 5000);
          if (!out.xamlDropped) {
            out.xamlDropMiss = { item, grid, viewport: page.viewportSize(), ...(await designMiss()) };
            out.xamlDropMiss.source = await page.evaluate(() => [...document.querySelectorAll('.cm-content')].map((e) => e.textContent).find((t) => t.includes('Hello from XAML')) || null);
          }
          await canvas.locator('text=Hello from XAML').click();
          await page.waitForTimeout(300);
          out.xamlPicked = await page.evaluate(() => (document.querySelector('.cde-design-tag') || {}).textContent || null);
          const text = page.locator('.cde-design-field', { hasText: 'Text' }).first().locator('input');
          if (await text.count()) {
            await text.fill('Hi there');
            await text.press('Enter');
          }
          out.xamlTextWritten = await editorWith('<TextBlock Text="Hi there"', 5000);
          out.xamlErrors = errors.slice();
        }
      }
    }
  } catch (e) {
    out.xamlThrew = String((e && e.message) || e).slice(0, 600);
  }

  try {
    // `code-ide` P36: a WinForms form drawn from InitializeComponent, a button
    // dragged to a new place (its Location rewritten), a Label added from the
    // palette, and a TextBox's text set in the panel.
    await page.goto(route('Form1.Designer.cs'), { waitUntil: 'load' });
    // The editor draws only the lines in view: the class's line is near the top.
    out.wfOpened = await editorWith('partial class Form1', 60000);
    if (out.wfOpened) {
      const designBtn = page.locator('.cde-group', { has: page.locator('.cm-content', { hasText: 'partial class Form1' }) })
        .locator('[data-focus="design"]').first();
      out.wfDesignButton = await designBtn.count() > 0;
      if (out.wfDesignButton) {
        await designBtn.click();
        const btn = page.locator('.cde-wf-ctl[data-wf-name="button1"]');
        out.wfDrawn = await btn.waitFor({ timeout: 20000 }).then(() => true, () => false);
        if (out.wfDrawn) {
          out.wfTitle = await page.locator('.cde-wf-title').textContent();
          out.wfButtonText = await btn.textContent();
          await btn.scrollIntoViewIfNeeded();
          const box = await btn.boundingBox();
          await page.mouse.move(box.x + 10, box.y + 10);
          await page.mouse.down();
          await page.mouse.move(box.x + 30, box.y + 20, { steps: 6 });
          await page.mouse.move(box.x + 50, box.y + 30, { steps: 6 });
          await page.mouse.up();
          // What the panel shows is read back from the code the move wrote.
          out.wfMoved = await page.waitForFunction(() => {
            const f = [...document.querySelectorAll('.cde-wf .cde-design-field')];
            const v = (name) => { const r = f.find((x) => x.textContent.trim().startsWith(name)); return r ? r.querySelector('input').value : null; };
            return v('X') === '52' && v('Y') === '32';
          }, null, { timeout: 5000 }).then(() => true, () => false);
          if (!out.wfMoved) out.wfMoveMiss = { box, viewport: page.viewportSize(), note: await page.locator('.cde-design-note').first().textContent().catch(() => null) };
          await page.locator('.cde-design-item[data-item="Label"]').click();
          out.wfAdded = await editorWith('label1 = new Label();', 5000);   // the creations are at the top
          out.wfAddedDrawn = await page.locator('.cde-wf-ctl[data-wf-name="label1"]').waitFor({ timeout: 5000 }).then(() => true, () => false);
          await page.locator('.cde-wf-ctl[data-wf-name="textBox1"]').click();
          const text = page.locator('.cde-design-field', { hasText: 'Text' }).first().locator('input');
          if (await text.count()) {
            await text.fill('typed');
            await text.press('Enter');
          }
          out.wfTextWritten = await page.locator('.cde-wf-ctl[data-wf-name="textBox1"]', { hasText: 'typed' })
            .waitFor({ timeout: 5000 }).then(() => true, () => false);
          out.wfErrors = errors.slice();
        }
      }
    }
  } catch (e) {
    out.wfThrew = String((e && e.message) || e).slice(0, 600);
  }

  // A 10 MB file.
  await page.goto(route('huge.py'), { waitUntil: 'load' });
  out.hugeOpened = await editorWith('value_0000000 = compute', 90000);
  if (!out.hugeOpened) {
    // What the page shows instead, and what the server said about the file.
    out.hugeMiss = await page.evaluate(() => ({
      url: location.hash,
      editors: [...document.querySelectorAll('.cm-content')].map((el) => el.textContent.slice(0, 120)),
      tabs: [...document.querySelectorAll('.cde-tab')].map((el) => el.textContent.trim()).slice(0, 10),
      status: (document.querySelector('.cde-status') || {}).textContent || null }));
    const r = await page.request.get(BASE + '/api/code/file?project=' + encodeURIComponent(PROJECT) + '&path=huge.py');
    out.hugeMiss.server = `${r.status()} ${String(r.headers()['content-length'] || '')}`;
  }
  if (out.hugeOpened) {
    out.focusedHuge = await focusEditor('value_0000000 = compute', 'Control+Home');
    out.huge = await timeKeys('# typed at the top of 10 MB, one key at a time, as a person types ');
    if (missed(out.huge)) await profiled('hugeProfile', () => timeKeys('# the same keys again, profiled '));
    out.hugeTyped = await editorWith('# typed at the top of 10 MB', 5000);
  }
  // Two independent clients of one real document. The account is the same
  // here. The route tests also exercise different people and role changes.
  try {
    // A previously restored live tab can be visible before the requested
    // file. Only type into the actual file under test.
    const editor = '.cde-host .cm-content:visible';
    // Inlay hints can render `station: str = ...`; the active file, not its
    // decorated text, identifies the editor throughout the shared session.
    const sharedEditor = p => p.locator('.cde-group').filter({
      has: p.locator('[role="tab"][aria-selected="true"][data-focus="tab:together.py"]'),
    }).locator(editor).filter({ hasText: 'OSL' }).first();
    const join = async p => {
      await p.goto(route('together.py'), { waitUntil: 'load', timeout: 60000 });
      await sharedEditor(p).waitFor({ timeout: 90000 });
      await p.locator('.cde-live-strip:visible').waitFor({ timeout: 90000 });
    };
    const made = await page.request.post(BASE + '/api/session', { form: {
      name: 'Station notes', model: 'm', endpoint_url: 'http://127.0.0.1:9/v1', skip_validation: 'true',
    } });
    const chatId = (await made.json()).id;
    await join(page);
    const agent = page.locator('[data-conversation="agent"]');
    await agent.click();
    const rect = (selector) => page.locator(selector).first().boundingBox();
    const rail = await rect('#icon-rail'), chat = await rect('.cde-project-agent'), work = await rect('#code-page');
    out.stationSplit = !!(rail && chat && work && rail.x + rail.width <= chat.x + 1
      && chat.x + chat.width <= work.x + 1 && work.width > chat.width);
    await page.locator('.cde-chat-input:visible').first().fill('draft for the agent');
    await page.keyboard.press('F6');
    out.agentToBar = await page.locator('.cde-bar :focus').count() === 1;
    await page.keyboard.press('Shift+F6');
    out.barToAgent = await page.locator('.cde-chat-input:focus').count() === 1;
    await page.locator('[data-conversation="chat"]').click();
    await page.locator('.chat-top-bar:visible').waitFor();
    await page.locator('#message:visible').focus();
    await page.keyboard.press('F6');
    out.chatToBar = await page.locator('.cde-bar :focus').count() === 1;
    await page.keyboard.press('Shift+F6');
    out.barToChat = await page.locator('#message:focus').count() === 1;
    await agent.click();
    out.stationDraft = await page.locator('.cde-chat-input:visible').first().inputValue();
    const second = await browser.newContext({
      viewport: { width: 1280, height: 800 },
      storageState: { cookies: await context.cookies(), origins: [] },
    });
    const other = await second.newPage();
    other.on('pageerror', e => errors.push(String(e.stack || e)));
    await join(other);
    await sharedEditor(other).focus();
    await other.keyboard.press('Control+Home');
    await other.keyboard.press('End');
    await other.keyboard.insertText('  # from the other view');
    await page.locator('.cm-line', { hasText: '# from the other view' }).first().waitFor();
    await page.locator('.cde-peer-name:visible').first().waitFor();
    await sharedEditor(page).focus();
    await page.keyboard.press('Control+End');
    await page.keyboard.insertText('# my edit');
    await other.locator('.cm-line', { hasText: '# my edit' }).first().waitFor();
    await page.locator('.cde-undo-mine').click();
    await other.locator('.cm-line', { hasText: '# my edit' }).first().waitFor({ state: 'hidden' });
    out.otherKept = await other.locator('.cm-line', { hasText: '# from the other view' }).first().isVisible();
    await page.locator('[data-conversation="team"]').click();
    await other.locator('[data-conversation="team"]').click();
    await page.locator('.cde-team-write textarea').fill('Keep <b>literal</b> in this file');
    await page.locator('.cde-team-write textarea').press('Enter');
    await other.locator('.cde-team-log p', { hasText: '<b>literal</b>' }).waitFor();
    out.teamText = await other.locator('.cde-team-log p b').count() === 0;
    await second.close();
    await page.setViewportSize({ width: 390, height: 844 });
    await page.locator('.cde-team-compact:visible').click();
    await page.locator('.cde-discussion-back:visible').click();
    await page.locator('.cde-side-toggle:visible').click();
    await page.locator('.cde-side:visible').waitFor();
    await page.keyboard.press('Escape');
    await page.locator('.cde-side').waitFor({ state: 'hidden' });
    out.compactReturn = await page.locator(editor).first().isVisible() && page.url().endsWith('/together.py');

    // Use real pointer input. A visible drawer can still pass clicks to the
    // underlying conversation when the phone sidebar is collapsed.
    // Enter through a phone-sized page, with the site's phone sidebar
    // collapsed. A resize alone leaves the desktop sidebar setting intact.
    await page.goto('about:blank');
    await join(page);
    const address = page.url();
    await page.locator('.cde-open-conversation:visible').click();
    await page.locator('.cde-discussion-title [aria-label="Show or hide navigation"]').click();
    const row = page.locator('#sidebar .list-item[data-session-id="' + chatId + '"]').first();
    if (!await row.isVisible()) await page.locator('#chats-section-title').click({ timeout: 5000 });
    await row.click({ timeout: 5000 });
    await page.waitForFunction(id => window.__pantheonLastSelectedSessionId === id
      && !document.documentElement.hasAttribute('data-code-drawer'), chatId, { timeout: 8000 });
    await page.locator('.cde-discussion-back:visible').click();
    await sharedEditor(page).waitFor({ timeout: 8000 });
    out.phoneChat = page.url() === address;
  } catch (e) {
    out.stationFailure = String(e.stack || e);
  }
  await browser.close();
  console.log(JSON.stringify(out));
})().catch((e) => { console.error(e); process.exit(1); });
"""


@pytest.fixture(scope="module")
def run(served, tmp_path_factory):
    d = tmp_path_factory.mktemp("code-browser-script")
    script = d / "code_page.js"
    script.write_text(_SCRIPT, encoding="utf-8")
    env = dict(os.environ, NODE_PATH=str(ROOT / "node_modules"))
    done = subprocess.run([NODE, str(script), served.url, str(served.project), USER, PASSWORD,
                           str(SLOW_SHARE), str(CAP_MS), json.dumps(POINTER)],
                          capture_output=True, text=True, timeout=600, cwd=str(ROOT), env=env)
    assert done.returncode == 0, done.stderr[-3000:] + "\n" + \
        served.log.read_text(encoding="utf-8")[-3000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_the_page_opens_a_file_from_its_address_with_no_script_error(run):
    assert run["opened"] is True
    mine = [e for e in run["errors"] if "/static/js/code" in e]
    assert mine == [], mine


def test_first_project_lists_do_not_provision_the_workstation_twice(run):
    assert run.get("initialLists") == 1


def test_workstation_retains_both_conversations_and_the_editor(run):
    assert run.get("stationSplit"), run.get("stationFailure")
    assert run.get("stationDraft") == "draft for the agent", run.get("stationFailure")
    assert run.get("chatToBar") and run.get("barToChat"), run.get("stationFailure")
    assert run.get("agentToBar") and run.get("barToAgent"), run.get("stationFailure")
    assert run.get("compactReturn"), run.get("stationFailure")


def test_phone_chat_drawer_accepts_input_and_returns_to_the_same_file(run):
    assert run.get("phoneChat"), run.get("stationFailure")


def test_file_discussion_and_independent_undo_reach_the_other_view(run):
    assert run.get("otherKept"), run.get("stationFailure")
    assert run.get("teamText"), run.get("stationFailure")


def test_a_keystroke_lands_within_a_frame(run):
    """The page's own work on a key under a frame for 9 keys in 10, and none
    over 50 ms: every key typed landed (the save after it found the text), the
    key events whose work took a frame or more are at most one in ten, and
    the slowest is under 50 ms."""
    assert run["focusedSmall"] is True
    got = run["small"]
    assert run["saved"] is True, "every key landed: the saved file has the typed text"
    assert got["slowWork"] <= got["keys"] * SLOW_SHARE, f"{got}; profile: {run.get('profile')}"
    assert got["worstWork"] < CAP_MS, f"{got}; profile: {run.get('profile')}"


def test_ctrl_s_writes_the_file_in_the_workstation(run, served):
    assert run["saved"] is True
    assert "# typed in a real browser" in (served.project / "small.py").read_text()


def test_unsaved_text_survives_a_reload(run):
    assert not run.get("focusMiss"), run.get("focusMiss")
    assert run["refocused"] is True
    assert run["typedBeforeReload"] is True, run.get("focusBeforeReload")
    if run["keptThroughReload"] is not True:
        for k in ("afterReload", "kept", "liveCalls", "seen"):
            print(k, json.dumps(run.get(k), indent=1))
    assert run["keptThroughReload"] is True


@pytest.mark.parametrize("what", ["drag", "hover", "cursor"])
def test_selecting_and_moving_in_a_file_keeps_up(run, what):
    """The owner, 2026-12-19: highlighting a line in the editor was "EXTREMELY
    laggy... very very choppy". Selecting by drag, passing the pointer over
    the text, clicking, triple-clicking and moving with the arrows, in an
    ordinary file with a language server: the page's main thread holds each
    run to its line in `POINTER`."""
    assert run["mediumOpened"] is True, run.get("mediumMiss")
    assert run["focusedMedium"] is True
    assert run["mediumLines"] >= 12, run["mediumLines"]
    got = run[what]
    print(what, json.dumps(got, indent=1), "server on screen:", run.get("mediumServer"))
    print("has() cost", json.dumps(run.get("hasCost"), indent=1))
    assert got["tasks"] > 0, got
    share, cap = POINTER[what]
    assert got["slowWork"] <= got["inputs"] * share, got
    assert got["worstWork"] < cap, got


def test_the_design_tab_draws_the_page_and_edits_its_file(run):
    """`code-ide` P32: the page drawn beside its code with its own stylesheet,
    a pick on the canvas selecting its source, a palette card dropped into the
    file, and a class from the properties panel written into the tag."""
    assert not run.get("designThrew"), run.get("designThrew")
    assert run.get("pageOpened") is True
    assert run.get("designButton") is True, "the Design button shows for an .html file"
    assert run.get("canvasDrawn") is True, json.dumps(run.get("designMiss"))
    assert run.get("canvasStyled") == "rgb(102, 51, 153)", "the project's stylesheet is drawn inline"
    assert (run.get("pickedSource") or {}).get("tag") == "<h1>", run.get("pickedSource")
    assert run.get("designSharedBefore") == {"live": True, "revisions": True}, run.get("designSharedBefore")
    assert run.get("designSharedAfter") == {"live": True, "revisions": True}, run.get("designSharedAfter")
    assert run.get("dropped") is True, json.dumps(run.get("dropMiss"))
    assert run.get("droppedDrawn") is True, "and on the canvas"
    assert run.get("classWritten") is True, "the class set in the panel is written into the tag"
    assert run.get("designUndoWorked") is True, "Undo mine reverses the real property edit after Enter and blur"
    assert run.get("designSaveWorked") is True, "Design saves its own shared source file"
    assert not run.get("designErrors"), run.get("designErrors")


def test_the_design_tab_draws_a_react_component_and_adds_the_projects_own(run):
    """`code-ide` P32: a `.jsx` file drawn as the markup it returns, with the
    stylesheet it imports, and a component of the project's own offered in
    the palette and added to the file with its import."""
    assert not run.get("jsxThrew"), run.get("jsxThrew")
    assert run.get("jsxOpened") is True
    assert run.get("jsxDesignButton") is True, "the Design button shows for a .jsx file"
    assert run.get("jsxDrawn") is True, json.dumps(run.get("jsxMiss"))
    assert run.get("jsxStyled") == "rgb(0, 128, 128)", "the stylesheet the component imports is drawn"
    assert run.get("jsxComponentOffered") is True, "the project's Badge is in the palette"
    assert run.get("jsxComponentAdded") is True
    assert run.get("jsxImportAdded") is True, "and its import with it"
    assert run.get("jsxComponentDrawn") is True, "drawn as a labelled box"
    assert not run.get("jsxErrors"), run.get("jsxErrors")


def test_the_design_tab_draws_a_xaml_window_and_writes_xaml(run):
    """`code-ide` P35: an Avalonia window drawn by Pantheon, a control dropped
    into a Grid cell written with its Grid.Row and Grid.Column, and a
    property set in the panel written into the tag."""
    assert not run.get("xamlThrew"), run.get("xamlThrew")
    assert run.get("xamlOpened") is True
    assert run.get("xamlDesignButton") is True, "the Design button shows for an .axaml file"
    assert run.get("xamlDrawn") is True, json.dumps(run.get("xamlMiss"))
    assert run.get("xamlTitle") == "Demo window"
    assert run.get("xamlDropped") is True, json.dumps(run.get("xamlDropMiss"))
    assert run.get("xamlPicked") == "<TextBlock>", run.get("xamlPicked")
    assert run.get("xamlTextWritten") is True
    assert not run.get("xamlErrors"), run.get("xamlErrors")


def test_the_winforms_designer_draws_the_form_and_writes_its_code(run):
    """`code-ide` P36: a Form1.Designer.cs drawn from InitializeComponent; a
    drag rewrites a control's Location, the palette adds a control as Visual
    Studio would, and the panel sets a property."""
    assert not run.get("wfThrew"), run.get("wfThrew")
    assert run.get("wfOpened") is True
    assert run.get("wfDesignButton") is True, "the Design button shows for a .Designer.cs file"
    assert run.get("wfDrawn") is True
    assert run.get("wfTitle") == "Hello from WinForms"
    assert run.get("wfButtonText") == "Press me"
    assert run.get("wfMoved") is True, json.dumps(run.get("wfMoveMiss"))
    assert run.get("wfAdded") is True and run.get("wfAddedDrawn") is True
    assert run.get("wfTextWritten") is True
    assert not run.get("wfErrors"), run.get("wfErrors")


def test_a_10mb_file_opens_and_keeps_up_with_typing(run):
    assert run["hugeOpened"] is True, run.get("hugeMiss")
    assert run["focusedHuge"] is True
    assert run["hugeTyped"] is True, "every key landed"
    got = run["huge"]
    assert got["slowWork"] <= got["keys"] * SLOW_SHARE, f"{got}; profile: {run.get('hugeProfile')}"
    assert got["worstWork"] < CAP_MS, f"{got}; profile: {run.get('hugeProfile')}"


@pytest.fixture
def navigation_served(tmp_path_factory):
    """A fresh app/workstation for the ordered Save and incoming-link race."""
    yield from served.__wrapped__(tmp_path_factory)


_SAVE_NAVIGATION_SCRIPT = r"""
const { chromium } = require('playwright');
const [BASE, PROJECT, USER, PASSWORD] = process.argv.slice(2);
(async () => {
  const browser = await chromium.launch({ args: ['--no-sandbox'] });
  const context = await browser.newContext({ viewport: { width: 1400, height: 900 } });
  const page = await context.newPage();
  const out = {};
  const route = path => BASE + '/#/code/' + encodeURIComponent(PROJECT) + '/' + path;
  // Hold consumption of the real Save result, not the server's write or its
  // response headers. This puts the late callback at a known incoming link.
  await page.addInitScript(() => {
    const original = window.fetch;
    window.fetch = async function(...args) {
      const response = await Reflect.apply(original, this, args);
      if (String(args[0]).endsWith('/api/code/live/save')) {
        const json = response.json.bind(response);
        response.json = async () => {
          const data = await json();
          await new Promise(resolve => { window.__releaseSaveResult = resolve; });
          return data;
        };
      }
      return response;
    };
  });
  const creds = { username: USER, password: PASSWORD };
  await page.request.post(BASE + '/api/auth/setup', { data: creds });
  await page.request.post(BASE + '/api/auth/login', { data: { ...creds, remember: true } });
  await page.goto(route('page.html'), { waitUntil: 'load' });
  const html = page.locator('.cm-content', { hasText: 'Welcome to the shop' });
  await html.waitFor();
  await html.click();
  await page.keyboard.press('Control+End');
  await page.keyboard.type('\n<!-- saved before following another file -->');
  await page.waitForFunction(() => document.querySelector('.cde-snapshot')?.textContent.includes('Shared'));
  await page.locator('[data-focus="design"]').first().click();
  await page.frameLocator('.cde-design-frame').locator('h1').waitFor();
  await page.locator('.cde-design-item[data-item="card"]').focus();
  const saving = page.waitForResponse(r => r.url().endsWith('/api/code/live/save') && r.request().method() === 'POST');
  await page.locator('.cde-live-save').click();
  const saved = await saving;
  out.savedHTML = saved.ok() && saved.request().postDataJSON().path === 'page.html';
  await page.waitForFunction(() => typeof window.__releaseSaveResult === 'function');
  // Let the incoming route begin, but keep its source pending while the old
  // Save completes. A status repaint must not replace that incoming address.
  let releaseFile;
  const fileReady = new Promise(resolve => { releaseFile = resolve; });
  const fileRequested = page.waitForRequest(r => r.url().includes('/api/code/file?') && new URL(r.url()).searchParams.get('path') === 'src/App.jsx');
  await page.route('**/api/code/file?**', async r => {
    if (new URL(r.request().url()).searchParams.get('path') === 'src/App.jsx') {
      await fileReady;
    }
    await r.continue();
  });
  await page.goto(route('src/App.jsx'), { waitUntil: 'load' });
  await fileRequested;
  out.incomingRequested = true;
  await page.evaluate(() => window.__releaseSaveResult());
  await page.waitForFunction(() => document.querySelector('.cde-status')?.textContent.includes('Saved page.html'));
  out.incomingRetained = page.url() === route('src/App.jsx');
  releaseFile();
  const jsx = page.locator('.cm-content', { hasText: 'Hello from React' });
  await jsx.waitFor();
  out.jsxOpened = true;
  // Clicking another already-visible editor and editing it must still make
  // its file the address. Async status paint and user edits are distinct.
  await html.click();
  await page.keyboard.press('Control+End');
  await page.keyboard.type('\n<!-- edited in the other split -->');
  out.splitHTML = await page.waitForFunction(() => location.hash.endsWith('/page.html')).then(() => true, () => false);
  const appSource = page.locator('.cm-content', { hasText: 'Hello from React' });
  await appSource.click();
  await page.keyboard.press('Control+End');
  await page.keyboard.type('\n// edited in the React split');
  out.splitJSX = await page.waitForFunction(() => location.hash.endsWith('/src/App.jsx')).then(() => true, () => false);
  const group = page.locator('.cde-group', { has: jsx });
  await group.locator('[data-focus="design"]').click();
  const heading = page.frameLocator('.cde-design-frame').locator('main h2');
  await heading.waitFor();
  out.jsxDrawn = await heading.textContent() === 'Hello from React';
  await browser.close();
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""


def test_a_late_save_preserves_an_incoming_file_and_split_edits_follow(navigation_served, tmp_path):
    script = tmp_path / 'save_navigation.js'
    script.write_text(_SAVE_NAVIGATION_SCRIPT, encoding='utf-8')
    done = subprocess.run(
        [NODE, str(script), navigation_served.url, str(navigation_served.project), USER, PASSWORD],
        capture_output=True, text=True, timeout=180, cwd=ROOT,
        env=dict(os.environ, NODE_PATH=str(ROOT / 'node_modules')))
    assert done.returncode == 0, done.stderr[-3000:] + navigation_served.log.read_text()[-3000:]
    report = json.loads(done.stdout.strip().splitlines()[-1])
    print('SAVE_NAVIGATION', json.dumps(report))
    assert report['savedHTML'] and report['incomingRequested'], report
    assert report['incomingRetained'], report
    assert report['jsxOpened'] and report['jsxDrawn'], report
    assert report['splitHTML'] and report['splitJSX'], report


# A real collaborative update must not choose the file during navigation.
_REMOTE_NAVIGATION_SCRIPT=r"""
const {chromium}=require('playwright');
const [BASE,PROJECT,USER,PASSWORD]=process.argv.slice(2);
(async()=>{
 const browser=await chromium.launch({args:['--no-sandbox']});
 const ctx=await browser.newContext({viewport:{width:1400,height:900}});
 const page=await ctx.newPage(),peer=await ctx.newPage();
 const route=p=>BASE+'/#/code/'+encodeURIComponent(PROJECT)+'/'+p;
 await page.addInitScript(()=>{window.__writes=[];for(const k of ['replaceState','pushState']){const f=history[k];history[k]=function(...a){window.__writes.push({k,url:a[2],stack:new Error().stack});return f.apply(this,a);};}});
 const creds={username:USER,password:PASSWORD};
 await page.request.post(BASE+'/api/auth/setup',{data:creds});
 await page.request.post(BASE+'/api/auth/login',{data:{...creds,remember:true}});
 for(const p of [page,peer]) {
  await p.goto(route('small.py'),{waitUntil:'load'});
  await p.locator('.cm-content',{hasText:'return w * h'}).waitFor();
  await p.waitForFunction(()=>document.querySelector('.cde-snapshot')?.textContent.includes('Shared'));
 }
 let release; const pending=new Promise(r=>release=r);
 await page.route('**/api/code/file?**',async r=>{if(new URL(r.request().url()).searchParams.get('path')==='medium.py')await pending;await r.continue();});
 const requested=page.waitForRequest(r=>r.url().includes('/api/code/file?')&&new URL(r.url()).searchParams.get('path')==='medium.py');
 await page.goto(route('medium.py'),{waitUntil:'load'});await requested;
 const source=peer.locator('.cm-content',{hasText:'return w * h'});
 await source.click();await peer.keyboard.press('Control+End');await peer.keyboard.type('\n# real peer update while medium is pending');
 await page.waitForFunction(()=>[...document.querySelectorAll('.cm-content')].some(e=>e.textContent.includes('real peer update while medium is pending')));
 const out={incomingRequested:true,remoteApplied:true,retained:page.url()===route('medium.py'),address:page.url().split('/#/')[1]};
 out.writes=await page.evaluate(()=>window.__writes.slice(-12));
 release();
 out.opened=await page.waitForFunction(()=>[...document.querySelectorAll('.cm-content')].some(e=>e.textContent.includes('class Shape0')),null,{timeout:60000}).then(()=>true,()=>false);
 await browser.close();console.log(JSON.stringify(out));
})().catch(e=>{console.error(e);process.exit(1)});
"""

def test_a_real_remote_edit_retains_the_incoming_medium_route(navigation_served,tmp_path):
    p=tmp_path/'remote-route.cjs';p.write_text(_REMOTE_NAVIGATION_SCRIPT)
    r=subprocess.run([NODE,str(p),navigation_served.url,str(navigation_served.project),USER,PASSWORD],cwd=ROOT,env=dict(os.environ,NODE_PATH=str(ROOT/'node_modules')),text=True,capture_output=True,timeout=180)
    assert r.returncode==0,r.stderr[-3000:]
    out=json.loads(r.stdout.strip().splitlines()[-1]);print('REMOTE_MEDIUM '+json.dumps(out))
    assert out['retained'] is True,out
    assert out['opened'] is True,out
