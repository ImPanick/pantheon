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
  * a keystroke is handled within one frame (16 ms at its 95th percentile,
    from the browser's input event to the editor having taken it and redrawn
    the line), in an ordinary file and in a 10 MB one (`B2603`, the budget's whole keystroke; its state half is held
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
FRAME_MS = 16.0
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
const [BASE, PROJECT, USER, PASSWORD] = process.argv.slice(2);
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

  // Times each key's handling in the page: from the browser's input event
  // (`beforeinput`, which comes with the key itself) to the main thread being
  // free again, which is after the editor has read the change, updated its
  // state and redrawn the line (all of it synchronous, or in the microtasks
  // its DOM observer runs in). Measured from keydown instead, the first run in
  // CI counted Playwright's own gap between the keydown and the character it
  // sends after it, about 20 ms of protocol, not of the page.
  const timeKeys = async (text) => {
    await page.evaluate(() => {
      window.__keys = [];
      const ch = new MessageChannel();
      let t0 = null;
      ch.port1.onmessage = () => { if (t0 != null) { window.__keys.push(performance.now() - t0); t0 = null; } };
      window.__before = (e) => {
        if (e.target && e.target.closest && e.target.closest('.cm-content')) {
          t0 = performance.now();
          ch.port2.postMessage(0);
        }
      };
      document.addEventListener('beforeinput', window.__before, true);
    });
    await page.keyboard.type(text, { delay: 40 });
    await page.waitForTimeout(300);
    const keys = await page.evaluate(() => {
      document.removeEventListener('beforeinput', window.__before, true);
      return window.__keys;
    });
    keys.sort((a, b) => a - b);
    return { n: keys.length, median: keys[Math.floor(keys.length / 2)] || null,
             p95: keys[Math.floor(keys.length * 0.95)] || null, max: keys[keys.length - 1] || null };
  };
  // The editor's own focus, as a click on its text gives it; says whether it took.
  const focusEditor = async (needle, end = 'Control+End') => {
    const el = page.locator('.cm-content', { hasText: needle }).first();
    await el.focus();
    await page.keyboard.press(end);
    return page.evaluate(() => !!(document.activeElement && document.activeElement.closest
      && document.activeElement.closest('.cm-content')));
  };

  // An ordinary file, from the page's address.
  await page.goto(route('small.py'), { waitUntil: 'load' });
  out.opened = await editorWith('return w * h');
  if (out.opened) {
    out.focusedSmall = await focusEditor('return w * h');
    // The page's own profile while it types, so a slow key names its cause
    // in the failure (the top functions by their own time).
    const cdp = await context.newCDPSession(page);
    await cdp.send('Profiler.enable');
    await cdp.send('Profiler.setSamplingInterval', { interval: 200 });
    await cdp.send('Profiler.start');
    out.small = await timeKeys('# typed in a real browser ');
    const { profile } = await cdp.send('Profiler.stop');
    const self = new Map();
    const dt = profile.timeDeltas || [];
    const byId = new Map(profile.nodes.map((n) => [n.id, n]));
    (profile.samples || []).forEach((id, i) => {
      const n = byId.get(id);
      const f = n.callFrame;
      const key = `${f.functionName || '(anon)'} ${(f.url || '').split('/').pop()}:${f.lineNumber + 1}`;
      self.set(key, (self.get(key) || 0) + (dt[i] || 0) / 1000);
    });
    out.profile = [...self.entries()].filter(([k]) => !/^\(idle\)/.test(k))
      .sort((a, b) => b[1] - a[1]).slice(0, 25).map(([k, ms]) => `${ms.toFixed(1)}ms ${k}`);
    await page.keyboard.press('Control+s');
    out.saved = await page.waitForFunction(async ([b, p]) => {
      const r = await fetch(b + '/api/code/file?project=' + encodeURIComponent(p) + '&path=small.py');
      const j = await r.json();
      return typeof j.text === 'string' && j.text.includes('# typed in a real browser');
    }, [BASE, PROJECT], { timeout: 20000, polling: 500 }).then(() => true, () => false);

    // Typed, not saved, and the page reloaded: the text is still there.
    out.refocused = await focusEditor('# typed in a real browser');   // the save may have moved the focus
    await page.keyboard.press('Escape');   // no completion list takes the Enter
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
    await page.reload({ waitUntil: 'load' });
    out.keptThroughReload = await editorWith('# kept through a reload');
    if (!out.keptThroughReload) {
      out.afterReload = await page.evaluate(() => ({ hash: location.hash,
        editors: [...document.querySelectorAll('.cm-content')].map((el) => el.textContent.slice(0, 300)) }));
      const r = await page.request.get(BASE + '/api/code/file?project=' + encodeURIComponent(PROJECT) + '&path=small.py');
      out.onDisk = (await r.json()).text;
      const k = await page.request.get(BASE + '/api/code/live/kept?project=' + encodeURIComponent(PROJECT));
      out.kept = await k.json();
    }
  }

  // A 10 MB file.
  await page.goto(route('huge.py'), { waitUntil: 'load' });
  out.hugeOpened = await editorWith('value_0000000 = compute', 90000);
  if (out.hugeOpened) {
    out.focusedHuge = await focusEditor('value_0000000 = compute', 'Control+Home');
    out.huge = await timeKeys('# typed at the top of 10 MB ');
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
    done = subprocess.run([NODE, str(script), served.url, str(served.project), USER, PASSWORD],
                          capture_output=True, text=True, timeout=600, cwd=str(ROOT), env=env)
    assert done.returncode == 0, done.stderr[-3000:] + "\n" + \
        served.log.read_text(encoding="utf-8")[-3000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_the_page_opens_a_file_from_its_address_with_no_script_error(run):
    assert run["opened"] is True
    mine = [e for e in run["errors"] if "/static/js/code" in e]
    assert mine == [], mine


def test_a_keystroke_lands_within_a_frame(run):
    assert run["focusedSmall"] is True
    got = run["small"]
    assert got["n"] >= 20, got
    assert got["p95"] < FRAME_MS, f"input event to handled: {got}; profile: {run.get('profile')}"


def test_ctrl_s_writes_the_file_in_the_workstation(run, served):
    assert run["saved"] is True
    assert "# typed in a real browser" in (served.project / "small.py").read_text()


def test_unsaved_text_survives_a_reload(run):
    assert run["refocused"] is True
    assert run["typedBeforeReload"] is True, run.get("focusBeforeReload")
    assert run["keptThroughReload"] is True, {k: run.get(k) for k in ("afterReload", "onDisk", "kept")}


def test_a_10mb_file_opens_and_keeps_up_with_typing(run):
    assert run["hugeOpened"] is True
    assert run["focusedHuge"] is True
    got = run["huge"]
    assert got["n"] >= 20, got
    assert got["p95"] < FRAME_MS, f"input event to handled: {got}"
