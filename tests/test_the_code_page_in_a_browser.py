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
USER = "coder"
PASSWORD = "coder-pass-1"
TEN_MB = 10 * 1024 * 1024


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
const [BASE, PROJECT, USER, PASSWORD, SHARE, CAP] = process.argv.slice(2);
const SLOW_SHARE = Number(SHARE);
const CAP_MS = Number(CAP);
const route = (path) => BASE + '/#/code/' + encodeURIComponent(PROJECT) + '/' + path;
(async () => {
  const browser = await chromium.launch({ args: ['--no-sandbox'] });
  const context = await browser.newContext({ viewport: { width: 1400, height: 900 } });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(String((e && e.stack) || e)));
  const out = { errors };
  const creds = { username: USER, password: PASSWORD };
  await page.request.post(BASE + '/api/auth/setup', { data: creds });
  await page.request.post(BASE + '/api/auth/login', { data: { ...creds, remember: true } });

  const editorWith = async (needle, timeout = 60000) => page.waitForFunction((n) => {
    const els = [...document.querySelectorAll('.cm-content')];
    return els.some((el) => el.textContent.includes(n));
  }, needle, { timeout }).then(() => true, () => false);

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
      if (!sessionStorage.getItem('watchReload')) return;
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
                           str(SLOW_SHARE), str(CAP_MS)],
                          capture_output=True, text=True, timeout=600, cwd=str(ROOT), env=env)
    assert done.returncode == 0, done.stderr[-3000:] + "\n" + \
        served.log.read_text(encoding="utf-8")[-3000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_the_page_opens_a_file_from_its_address_with_no_script_error(run):
    assert run["opened"] is True
    mine = [e for e in run["errors"] if "/static/js/code" in e]
    assert mine == [], mine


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


def test_a_10mb_file_opens_and_keeps_up_with_typing(run):
    assert run["hugeOpened"] is True, run.get("hugeMiss")
    assert run["focusedHuge"] is True
    assert run["hugeTyped"] is True, "every key landed"
    got = run["huge"]
    assert got["slowWork"] <= got["keys"] * SLOW_SHARE, f"{got}; profile: {run.get('hugeProfile')}"
    assert got["worstWork"] < CAP_MS, f"{got}; profile: {run.get('hugeProfile')}"
