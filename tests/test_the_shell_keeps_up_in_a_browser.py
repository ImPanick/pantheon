# SPDX-License-Identifier: AGPL-3.0-or-later
"""The main page, measured in a real browser: what it costs to open, to sit
idle, to open a long chat, to type, and to stream a reply.

The owner, 2026-12-23: *"Performance is horrible. Audit and fix."* The Code
page has had a browser budget since `code-ide` P38
(`tests/test_the_code_page_in_a_browser.py`); the shell around it, which every
other page lives in, had none. This boots the real app out of process with a
person's worth of history (300 chats of 30 messages and one of 600, markdown
and code in the replies) and a stand-in model that streams a 600-word markdown
answer at ~60 tokens a second (`tests/helpers/streaming_model.py`), and drives
the page with a headless Chromium through Playwright.

What it measures, and prints as one JSON line (`SHELL_PERF`) so a CI log is the
report:

  * **open**: the page to its composer, its requests and bytes, and the main
    thread's work (script, style, layout) by Chromium's own counters;
  * **idle**: ten seconds with nothing touched: the main thread's busy share,
    style recalculations, layouts, requests, and the functions that ran most;
  * **long chat**: the 600-message chat opened from the sidebar's address;
  * **typing**: 40 keys in the composer, by the browser's Event Timing;
  * **streaming**: one reply streamed in, its long tasks and busy share.

What it holds is the floor this audit brought the page to, with room for a CI
runner's spread (`BUDGET` below); the measured numbers are printed beside it.
Measured on CI's runner (two shared cores, no GPU), a 600-word reply at ~60
tokens a second, before and after the 2026-12-23 fixes:

  * the page's script while it streamed: 1,122 ms -> 257 ms (`hasBridge.js`
    searching the page each frame, the scroll sweeps searching it on each of
    the history's own scrolls);
  * its style work: 1,555-2,412 ms -> 554 ms (`body:has()` rules that answer
    no, each a walk of the page whenever what they style was restyled, which
    was every token: the worst was 2.5 ms an evaluation);
  * the main thread busy: 40-47% -> 31%; typing's style work 195 -> 51 ms.

The CI job `code-browser` installs the browser and runs this file with
`PANTHEON_REQUIRE_BROWSER=1`; elsewhere it skips where node, the `playwright`
package or its Chromium is missing.
"""
from __future__ import annotations

import json
import math
import os
import shutil
import signal
import socket
import subprocess
import sys
import textwrap
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from tests.helpers.streaming_model import MODEL, StreamingModel

ROOT = Path(__file__).resolve().parents[1]
#: What the page may cost on CI's runner, about twice what it measured after
#: the 2026-12-23 fixes and well under what it cost before them (docstring).
BUDGET = {
    ("streaming", "script_ms"): 700,     # was 1,122
    ("streaming", "style_ms"): 1300,     # was 1,555-2,412
    ("idle", "busy_pct"): 10,            # 2-3
    ("typing", "slow_work"): 4,          # 9 keys in 10 inside a frame (the Code page's line)
}
SELECTOR_CAP_MS = 50.0                   # was 313 (`body:has(.doc-version-panel:not(.hidden))`)
USER = "shell"
PASSWORD = "shell-pass-1"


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
REQUIRED = os.environ.get("PANTHEON_REQUIRE_BROWSER") == "1"
if NODE is None and REQUIRED:
    raise RuntimeError(f"PANTHEON_REQUIRE_BROWSER is set and {_SKIP}")
pytestmark = pytest.mark.skipif(NODE is None, reason=_SKIP or "")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


_SEED = textwrap.dedent('''
    import sys, uuid
    from core.session_manager import SessionManager
    from core.models import ChatMessage
    owner, chats, per = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    sm = SessionManager()
    code = "```python\\n" + "\\n".join(f"def f{i}(x):\\n    return x * {i}" for i in range(12)) + "\\n```\\n"
    para = ("An ordinary paragraph of **markdown** with `inline code` and a "
            "[link](https://example.com). ") * 4
    big = None
    for s in range(chats):
        sid = str(uuid.uuid4())
        sm.create_session(sid, f"Chat {s} about things", "http://127.0.0.1:9/v1", "m", owner=owner)
        # The long chat is made last, so it is the newest and in the list the
        # page opens on (the sidebar pages the rest in on demand).
        n = 600 if s == chats - 1 else per
        for m in range(n):
            if m % 2 == 0:
                body = f"Question {m}: how does this part work?"
                role = "user"
            else:
                body = para + "\\n\\n- one\\n- two\\n\\n" + (code if m % 4 == 1 else "") + para
                role = "assistant"
            sm.add_message(sid, ChatMessage(role=role, content=body))
        if s == chats - 1:
            big = sid
    print(big)
''')


@pytest.fixture(scope="module")
def served(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("shell-browser")
    data = tmp / "app"
    data.mkdir()
    env = dict(os.environ, PANTHEON_DATA_DIR=str(data),
               DATABASE_URL=f"sqlite:///{data / 'app.db'}", PANTHEON_DISABLE_MCP="1")
    seeded = subprocess.run([sys.executable, "-c", _SEED, USER, "300", "30"], cwd=ROOT, env=env,
                            capture_output=True, text=True, timeout=900)
    assert seeded.returncode == 0, seeded.stderr[-3000:]
    big = seeded.stdout.strip().splitlines()[-1]
    model = StreamingModel(tokens=600, delay=0.016)
    model_url = model.start()
    port = _free_port()
    env.update(APP_PORT=str(port), APP_BIND="127.0.0.1")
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
        yield type("Served", (), {"url": url, "big": big, "model": model_url + "/v1",
                                  "log": data / "app.log", "pid": proc.pid})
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
        model.stop()


_SCRIPT = r"""
const { chromium } = require('playwright');
const [BASE, BIG, MODEL_URL, MODEL, USER, PASSWORD] = process.argv.slice(2);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  const browser = await chromium.launch({ args: ['--no-sandbox'] });
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  const cdp = await context.newCDPSession(page);
  await cdp.send('Performance.enable');
  const errors = [];
  page.on('pageerror', (e) => errors.push(String((e && e.message) || e).slice(0, 300)));
  const requests = [];
  page.on('request', (r) => requests.push({ url: r.url(), at: Date.now() }));
  const creds = { username: USER, password: PASSWORD };
  await page.request.post(BASE + '/api/auth/setup', { data: creds });
  await page.request.post(BASE + '/api/auth/login', { data: { ...creds, remember: true } });
  // The streaming chat: an endpoint for the stand-in model and a chat on it.
  await page.request.post(BASE + '/api/model-endpoints', { multipart: { name: 'stream', base_url: MODEL_URL } });
  const made = await (await page.request.post(BASE + '/api/session', {
    multipart: { name: 'Streaming probe', endpoint_url: MODEL_URL, model: MODEL } })).json();
  const STREAM = made.id;

  const metrics = async () => {
    const { metrics: m } = await cdp.send('Performance.getMetrics');
    const o = {}; for (const { name, value } of m) o[name] = value; return o;
  };
  const delta = (a, b) => ({
    task_ms: Math.round((b.TaskDuration - a.TaskDuration) * 1000),
    script_ms: Math.round((b.ScriptDuration - a.ScriptDuration) * 1000),
    style_ms: Math.round((b.RecalcStyleDuration - a.RecalcStyleDuration) * 1000),
    layout_ms: Math.round((b.LayoutDuration - a.LayoutDuration) * 1000),
    style_n: b.RecalcStyleCount - a.RecalcStyleCount,
    layout_n: b.LayoutCount - a.LayoutCount,
    heap_mb: Math.round(b.JSHeapUsedSize / 1048576),
    nodes: b.Nodes,
  });
  const longTasks = async () => page.evaluate(() => {
    const t = (window.__lt || []).splice(0);
    return { n: t.length, total_ms: Math.round(t.reduce((a, x) => a + x, 0)),
             worst_ms: Math.round(Math.max(0, ...t)) };
  });
  await page.addInitScript(() => {
    window.__lt = [];
    try {
      new PerformanceObserver((l) => { for (const e of l.getEntries()) window.__lt.push(e.duration); })
        .observe({ type: 'longtask', buffered: true });
    } catch (_) {}
  });
  const profileTop = async (fn) => {
    await cdp.send('Profiler.enable');
    await cdp.send('Profiler.setSamplingInterval', { interval: 200 });
    await cdp.send('Profiler.start');
    await fn();
    const { profile } = await cdp.send('Profiler.stop');
    const self = new Map();
    const dt = profile.timeDeltas || [];
    const byId = new Map(profile.nodes.map((n) => [n.id, n]));
    const parent = new Map();
    for (const n of profile.nodes) for (const c of n.children || []) parent.set(c, n.id);
    const where = (f) => `${f.functionName || '(anon)'} ${String(f.url).replace(BASE, '')}:${f.lineNumber + 1}`;
    (profile.samples || []).forEach((id, i) => {
      const n = byId.get(id); if (!n) return;
      const f = n.callFrame;
      if (['(idle)', '(program)', '(root)'].includes(f.functionName)) return;
      let k = where(f);
      // A native call (querySelectorAll, getBoundingClientRect) is named with
      // the page's own function that made it, which is what can be changed.
      if (!f.url) {
        let p = parent.get(id), hops = 0;
        while (p != null && hops < 12) {
          const pf = byId.get(p).callFrame;
          if (pf.url) { k = `${f.functionName || '(native)'} <- ${where(pf)}`; break; }
          p = parent.get(p); hops++;
        }
      }
      self.set(k, (self.get(k) || 0) + (dt[i] || 0));
    });
    return [...self.entries()].sort((a, b) => b[1] - a[1]).slice(0, 25)
      .map(([k, us]) => `${(us / 1000).toFixed(0)}ms ${k}`);
  };
  const out = { errors };

  // ── open ────────────────────────────────────────────────────────────────
  const m0 = await metrics();
  const t0 = Date.now();
  let composerMs = -1;
  const openTop = await profileTop(async () => {
    await page.goto(BASE + '/', { waitUntil: 'load' });
    await page.waitForSelector('#message', { state: 'visible', timeout: 60000 });
    composerMs = Date.now() - t0;
    await sleep(1500);
  });
  const nav = await page.evaluate(() => {
    const n = performance.getEntriesByType('navigation')[0];
    const res = performance.getEntriesByType('resource');
    return { dcl_ms: Math.round(n.domContentLoadedEventEnd), load_ms: Math.round(n.loadEventEnd),
             resources: res.length,
             transfer_kb: Math.round(res.reduce((a, r) => a + (r.transferSize || 0), 0) / 1024),
             decoded_kb: Math.round(res.reduce((a, r) => a + (r.decodedBodySize || 0), 0) / 1024),
             biggest: res.slice().sort((a, b) => (b.decodedBodySize || 0) - (a.decodedBodySize || 0)).slice(0, 12)
               .map((r) => `${Math.round((r.decodedBodySize || 0) / 1024)}KB ${r.name.replace(location.origin, '').split('?')[0]}`) };
  });
  out.open = { composer_ms: composerMs, ...nav, ...delta(m0, await metrics()), long: await longTasks(), top: openTop };

  // ── idle ────────────────────────────────────────────────────────────────
  await sleep(3000);
  await longTasks();
  const reqBefore = requests.length;
  const m1 = await metrics();
  const idleTop = await profileTop(() => sleep(10000));
  const m2 = await metrics();
  const idleReqs = requests.slice(reqBefore).map((r) => r.url.replace(BASE, '').split('?')[0]);
  const reqCount = {}; for (const u of idleReqs) reqCount[u] = (reqCount[u] || 0) + 1;
  out.idle = { seconds: 10, ...delta(m1, m2), busy_pct: Math.round((m2.TaskDuration - m1.TaskDuration) * 10),
               requests: idleReqs.length, request_paths: reqCount, long: await longTasks(), top: idleTop };

  // ── long chat ───────────────────────────────────────────────────────────
  const m3 = await metrics();
  const t3 = Date.now();
  let shownMs = -1;
  const chatTop = await profileTop(async () => {
    await page.evaluate((id) => { window.location.hash = id; }, BIG);
    const ok = await page.waitForFunction(() => document.querySelectorAll('#chat-history .msg').length >= 20,
      null, { timeout: 60000 }).then(() => true, () => false);
    shownMs = ok ? Date.now() - t3 : -1;
    await sleep(2000);
  });
  const bubbles = await page.evaluate(() => document.querySelectorAll('#chat-history .msg').length);
  out.long_chat = { shown_ms: shownMs, bubbles, ...delta(m3, await metrics()), long: await longTasks(), top: chatTop };

  // scroll it
  const m4 = await metrics();
  await page.mouse.move(800, 450);
  for (let i = 0; i < 30; i++) { await page.mouse.wheel(0, -600); await sleep(50); }
  await sleep(500);
  out.scroll = { ...delta(m4, await metrics()), long: await longTasks() };

  // ── typing ──────────────────────────────────────────────────────────────
  await page.click('#message');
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
  const m5 = await metrics();
  await page.keyboard.type('the quick brown fox jumps over the lazy d', { delay: 60 });
  await sleep(600);
  const ev = await page.evaluate(() => { window.__po.disconnect(); return window.__ev; });
  out.typing = { keys: 40, slow_work: ev.filter((e) => e.work >= 16).length,
                 worst_work_ms: Math.round(Math.max(0, ...ev.map((e) => e.work))),
                 worst_to_paint_ms: Math.round(Math.max(0, ...ev.map((e) => e.dur))),
                 ...delta(m5, await metrics()), long: await longTasks() };
  await page.fill('#message', '');

  // ── streaming ───────────────────────────────────────────────────────────
  await page.evaluate((id) => { window.location.hash = id; }, STREAM);
  await sleep(2500);
  await longTasks();
  await page.click('#message');
  await page.fill('#message', 'Tell me about areas.');
  const finished = page.waitForEvent('requestfinished', {
    predicate: (r) => r.url().includes('/api/chat_stream'), timeout: 120000 }).catch(() => null);
  const m6 = await metrics();
  const t6 = Date.now();
  let streamTop = [];
  // The logo's wave moves while the reply streams and rests once it is done.
  await page.evaluate(() => { window.__waveMoved = false;
    window.__waveObs = new MutationObserver(() => { if (document.documentElement.classList.contains('ck-working')) window.__waveMoved = true; });
    window.__waveObs.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] }); });
  streamTop = await profileTop(async () => {
    await page.keyboard.press('Enter');
    await finished;
  });
  const streamMs = Date.now() - t6;
  await sleep(1000);
  const m7 = await metrics();
  out.streaming = { ms: streamMs, ...delta(m6, m7),
                    busy_pct: Math.round(100 * (m7.TaskDuration - m6.TaskDuration) / ((Date.now() - t6) / 1000)),
                    long: await longTasks(), top: streamTop,
                    wave: await page.evaluate(() => { window.__waveObs.disconnect();
                      return { moved_while_streaming: window.__waveMoved,
                               rests_after: !document.documentElement.classList.contains('ck-working') }; }),
                    rendered_chars: await page.evaluate(() => {
                      const b = [...document.querySelectorAll('#chat-history .msg')].pop();
                      return b ? b.textContent.length : 0; }) };
  // The same reply again with reduced motion, which turns the word fade off:
  // what the fade itself costs is the difference.
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.click('#message');
  await page.fill('#message', 'And again, please.');
  const finished2 = page.waitForEvent('requestfinished', {
    predicate: (r) => r.url().includes('/api/chat_stream'), timeout: 120000 }).catch(() => null);
  const m8 = await metrics();
  const t8 = Date.now();
  await page.keyboard.press('Enter');
  await finished2;
  await sleep(1000);
  const m9 = await metrics();
  out.streaming_reduced_motion = { ms: Date.now() - t8, ...delta(m8, m9),
    busy_pct: Math.round(100 * (m9.TaskDuration - m8.TaskDuration) / ((Date.now() - t8) / 1000)),
    long: await longTasks() };
  // Which selectors the style work goes to while a reply streams: one more
  // reply under a trace with Chromium's selector statistics.
  try {
    await page.emulateMedia({ reducedMotion: 'no-preference' });
    await page.click('#message');
    await page.fill('#message', 'Once more.');
    const finished3 = page.waitForEvent('requestfinished', {
      predicate: (r) => r.url().includes('/api/chat_stream'), timeout: 120000 }).catch(() => null);
    await browser.startTracing(page, { categories: ['disabled-by-default-blink.debug', 'devtools.timeline',
                                                    'disabled-by-default-devtools.timeline'] });
    await page.keyboard.press('Enter');
    await sleep(4000);
    const buf = await browser.stopTracing();
    await finished3;
    const trace = JSON.parse(buf.toString());
    const events = trace.traceEvents || trace;
    const bySel = new Map();
    let recalcUs = 0, recalcN = 0;
    for (const e of events) {
      if (e.name === 'UpdateLayoutTree' || e.name === 'RecalculateStyles') { recalcUs += e.dur || 0; recalcN++; }
      const st = e.args && (e.args.selector_stats || (e.args.data && e.args.data.selector_stats));
      if (!st || !st.selector_timings) continue;
      for (const t of st.selector_timings) {
        const k = t.selector;
        const cur = bySel.get(k) || { us: 0, attempts: 0, matches: 0 };
        cur.us += t['elapsed (us)'] || t.elapsed || 0;
        cur.attempts += t.match_attempts || 0;
        cur.matches += t.match_count || 0;
        bySel.set(k, cur);
      }
    }
    out.selectors = { recalc_ms: Math.round(recalcUs / 1000), recalcs: recalcN, distinct: bySel.size,
      top: [...bySel.entries()].sort((a, b) => b[1].us - a[1].us).slice(0, 30)
        .map(([k, v]) => `${(v.us / 1000).toFixed(1)}ms ${v.attempts}x ${v.matches}m ${k.slice(0, 160)}`) };
  } catch (e) {
    out.selectors = { error: String(e).slice(0, 300) };
  }
  process.stdout.write('SHELL_PERF ' + JSON.stringify(out) + '\n');
  await browser.close();
})().catch((e) => { process.stdout.write('SHELL_PERF_ERROR ' + String(e && e.stack || e) + '\n'); process.exit(1); });
"""


def test_the_shell_reports_what_it_costs(served, tmp_path):
    script = tmp_path / "shell_perf.js"
    script.write_text(_SCRIPT, encoding="utf-8")
    env = dict(os.environ, NODE_PATH=str(ROOT / "node_modules"))
    done = subprocess.run([NODE, str(script), served.url, served.big, served.model, MODEL, USER, PASSWORD],
                          cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=600)
    line = next((ln for ln in done.stdout.splitlines() if ln.startswith("SHELL_PERF ")), None)
    print(done.stdout[-20000:])
    print(done.stderr[-4000:])
    assert line, f"the probe did not finish:\n{done.stdout[-4000:]}\n{done.stderr[-4000:]}"
    report = json.loads(line[len("SHELL_PERF "):])
    print("SHELL_PERF_PRETTY\n" + json.dumps(report, indent=1))
    over = []
    for (step, key), cap in BUDGET.items():
        got = report.get(step, {}).get(key)
        if isinstance(got, (int, float)) and got > cap:
            over.append(f"{step}.{key} = {got}, over {cap}")
    # A selector that walks the page (a `:has()` answering no) costs tens of
    # milliseconds in the traced reply on its own; every other selector costs
    # under two. Held only where Chromium gave its selector statistics.
    sel = report.get("selectors") or {}
    for row in (sel.get("top") or [])[:1]:
        ms = float(row.split("ms", 1)[0])
        if ms > SELECTOR_CAP_MS:
            over.append(f"one selector took {row} while a reply streamed (cap {SELECTOR_CAP_MS} ms)")
    wave = (report.get("streaming") or {}).get("wave") or {}
    if not wave.get("moved_while_streaming"):
        over.append(f"the logo's wave did not move while the reply streamed: {wave}")
    if not wave.get("rests_after"):
        over.append(f"the logo's wave kept moving after the reply finished: {wave}")
    assert not over, "the shell slid back:\n" + "\n".join(over)


# ── Menus and hover (the owner, 2026-12-25) ─────────────────────────────────
#
# *"Navigating menus is slow. Mouseover selection lags behind the cursor, it
# feels far from snappy."* The pointer is moved down each menu and list the
# way a person reads one (a move a frame, to the middle of each item), and
# each surface is opened and closed. What is measured, per surface:
#
#   * hover: every pointer event whose time from input to the next painted
#     frame passed a frame (Event Timing, `durationThreshold` 16), the worst
#     of those, and the frames the page missed while the pointer moved;
#   * where the time went: Chromium's own trace of the sweep split into
#     style, layout, paint, raster and compositing;
#   * open and close: click to the first frame drawn with it shown, and back.
#
# Each surface is swept twice: as shipped, and with every blur, filter,
# transition and animation turned off by an injected sheet, so the cost of
# the effects alone is the difference. CI's Chromium draws on the CPU
# (SwiftShader, no GPU): blur and compositing cost more there than on a free
# GPU, about what they cost on a GPU that a local model is keeping busy.
_HOVER_SCRIPT = r"""
const { chromium } = require('playwright');
const [BASE, USER, PASSWORD] = process.argv.slice(2);
const IDLE_ONLY = ['idle', 'idle-no-hover', 'idle-ready-refresh'].includes(process.argv[5]);
const READY_REFRESH = process.argv[5] === 'idle-ready-refresh';
const NO_HOVER_TARGETS = process.argv[5] === 'idle-no-hover';
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const SURFACES = [
  { name: 'rail', items: '#icon-rail [id^="rail-"]:not(#rail-resize-handle)' },
  { name: 'sidebar', reveal: ['.hamburger-btn', '#rail-chats', '#sidebar-toggle'], items: '#sidebar .session-item' },
  { name: 'composer_menu', open: '#overflow-plus-btn', ready: '#overflow-menu', items: '#overflow-menu .overflow-menu-item', close: 'Escape' },
  { name: 'model_picker', open: '#model-picker-btn', ready: '#model-picker-menu', items: '#model-picker-menu button, #model-picker-list > *', close: 'Escape' },
  { name: 'settings', open: '#rail-settings', ready: '#settings-modal .modal-content', within: '#settings-modal', items: '.settings-sidebar button, .settings-sidebar [role="tab"], .settings-sidebar a', close: 'Escape' },
  { name: 'agents', open: '#rail-agents', ready: '#agents-modal .agents-content', within: 'top', close: 'Escape' },
  { name: 'boards', open: '#rail-boards', ready: '.bd-view:visible', within: '.bd-view', pageClass: 'boards-paged', close: 'Escape' },
  { name: 'code', open: '#rail-code', within: '#code-page',
    ready: 'html.code-paged[data-code-layout] #code-page:not([hidden]) .cde-content', pageClass: 'code-paged', close: 'Escape' },
  { name: 'apollo', open: '#rail-assistant', within: '#chat-container',
    ready: 'html.apollo-view #apollo-deck', close: 'Escape' },
];
const ALL = '*, *::before, *::after';
const MODES = {
  shipped: '',
  no_backdrop: `${ALL} { backdrop-filter: none !important; -webkit-backdrop-filter: none !important; }`,
  no_filter: `${ALL} { filter: none !important; }`,
  no_transition: `${ALL} { transition: none !important; }`,
  no_animation: `${ALL} { animation: none !important; }`,
  // the logo's wave alone at rest: the one animation left that never stops
  wave_still: '.ck-wave i { animation: none !important; }',
  effects_off: `${ALL} { backdrop-filter: none !important; -webkit-backdrop-filter: none !important;
    filter: none !important; transition: none !important; animation: none !important; }`,
};
// The one-effect-at-a-time modes sweep the surfaces that measured heaviest.
const HEAVY = new Set(['rail', 'composer_menu', 'settings', 'agents', 'apollo']);
(async () => {
  const browser = await chromium.launch({ args: ['--no-sandbox'] });
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  await page.addInitScript(() => {
    window.__readyEntrances = 0;
    document.addEventListener('animationstart', e => {
      if (e.animationName === 'ck-in' && e.target.matches('.ck-pf')) window.__readyEntrances++;
    });
  });
  const cdp = await context.newCDPSession(page);
  await cdp.send('Performance.enable');
  const errors = [];
  page.on('pageerror', (e) => errors.push(String((e && e.message) || e).slice(0, 300)));
  await page.request.post(BASE + '/api/auth/setup', { data: { username: USER, password: PASSWORD } });
  await page.request.post(BASE + '/api/auth/login', { data: { username: USER, password: PASSWORD, remember: true } });
  await page.goto(BASE + '/', { waitUntil: 'load' });
  await page.waitForSelector('#message', { state: 'visible', timeout: 60000 });
  await sleep(3000);
  const gpu = await page.evaluate(() => {
    try {
      const gl = document.createElement('canvas').getContext('webgl');
      const ext = gl && gl.getExtension('WEBGL_debug_renderer_info');
      return ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : (gl ? 'webgl' : 'none');
    } catch (_) { return 'unknown'; }
  });
  const metrics = async () => {
    const { metrics: m } = await cdp.send('Performance.getMetrics');
    const o = {}; for (const { name, value } of m) o[name] = value; return o;
  };
  // The hover targets: the surface's own list, or, for a page or window,
  // what a person points at in whatever opened on top.
  const targets = async (s) => NO_HOVER_TARGETS ? [] : page.evaluate(({ items, within }) => {
    const shown = (el) => { const r = el.getBoundingClientRect();
      return r.width > 4 && r.height > 4 && r.bottom > 0 && r.right > 0 && r.top < innerHeight && r.left < innerWidth
        && getComputedStyle(el).visibility !== 'hidden'; };
    let root = document;
    if (within === 'top') {
      const wins = [...document.querySelectorAll('.modal:not(.hidden):not(.modal-minimized) .modal-content, #code-page, #boards-page, #apollo-pane-modal .modal-content')]
        .filter(shown);
      root = wins.pop() || document.querySelector('main') || document;
    } else if (within) root = [...document.querySelectorAll(within)].find(shown);
    if (!root) return [];
    const sel = items || 'button, a, [role="menuitem"], [role="tab"], [role="button"], .list-item, li';
    const seen = new Set();
    const out = [];
    for (const el of root.querySelectorAll(sel)) {
      if (!shown(el)) continue;
      const r = el.getBoundingClientRect();
      const x = Math.round(r.left + r.width / 2), y = Math.round(r.top + r.height / 2);
      const k = `${Math.round(x / 8)}:${Math.round(y / 8)}`;
      if (seen.has(k)) continue;
      seen.add(k); out.push([x, y]);
      if (out.length >= 25) break;
    }
    return out;
  }, s);
  const sweep = async (pts) => {
    await page.evaluate(() => {
      window.__hv = []; window.__fr = []; let last = performance.now();
      window.__hvpo = new PerformanceObserver((l) => { for (const e of l.getEntries()) {
        if (/^(pointer|mouse)(over|out|enter|leave|move)$/.test(e.name)) window.__hv.push(e.duration); } });
      window.__hvpo.observe({ type: 'event', durationThreshold: 16, buffered: false });
      window.__frOn = true;
      const tick = (t) => { window.__fr.push(t - last); last = t; if (window.__frOn) requestAnimationFrame(tick); };
      requestAnimationFrame(tick);
    });
    await browser.startTracing(page, { categories: ['devtools.timeline', 'disabled-by-default-devtools.timeline', 'gpu', 'cc', 'viz'] });
    const m0 = await metrics();
    for (let pass = 0; pass < 2; pass++) {
      for (const [x, y] of (pass ? [...pts].reverse() : pts)) { await page.mouse.move(x, y, { steps: 3 }); await sleep(16); }
    }
    await sleep(300);
    const m1 = await metrics();
    const buf = await browser.stopTracing();
    const got = await page.evaluate(() => { window.__frOn = false; window.__hvpo.disconnect();
      return { hv: window.__hv, fr: window.__fr.slice(2) }; });
    const ev = (JSON.parse(buf.toString()).traceEvents) || [];
    const sum = {};
    const KIND = { UpdateLayoutTree: 'style', RecalculateStyles: 'style', Layout: 'layout', Paint: 'paint', PrePaint: 'paint',
      RasterTask: 'raster', 'GPUTask': 'gpu', 'Graphics.Pipeline.DrawAndSwap': 'gpu', CompositeLayers: 'composite',
      'LayerTreeHostImpl::PrepareToDraw': 'composite', 'Display::DrawAndSwap': 'composite', UpdateLayerTree: 'layerize', Layerize: 'layerize' };
    for (const e of ev) { const k = KIND[e.name]; if (k && e.dur) sum[k] = (sum[k] || 0) + e.dur; }
    for (const k of Object.keys(sum)) sum[k] = Math.round(sum[k] / 1000);
    const hv = got.hv.sort((a, b) => a - b);
    const fr = got.fr;
    return { points: pts.length * 2, slow_hover: hv.length, worst_hover_ms: Math.round(hv.length ? hv[hv.length - 1] : 0),
             p90_slow_ms: Math.round(hv.length ? hv[Math.floor(hv.length * 0.9)] : 0),
             frames: fr.length, missed_frames: fr.filter((d) => d > 25).length, worst_frame_ms: Math.round(Math.max(0, ...fr)),
             style_ms: Math.round((m1.RecalcStyleDuration - m0.RecalcStyleDuration) * 1000),
             style_n: m1.RecalcStyleCount - m0.RecalcStyleCount,
             layout_ms: Math.round((m1.LayoutDuration - m0.LayoutDuration) * 1000),
             task_ms: Math.round((m1.TaskDuration - m0.TaskDuration) * 1000), trace_ms: sum };
  };
  const openClose = async (s) => {
    if (!s.open) return {};
    if (!s.ready) throw new Error('Opened surface has no readiness marker: ' + s.name);
    if (s.name === 'apollo' && !await page.evaluate(() =>
      !document.documentElement.classList.contains('code-paged')
      && !document.documentElement.hasAttribute('data-code-layout')
      && !document.getElementById('code-ide-modal'))) {
      throw new Error('Apollo probe requires Code to be closed first');
    }
    if (s.name === 'code') await page.evaluate(() => {
      // A wide Code page keeps the native conversation mounted and visible,
      // including while the page/dock layout is being committed.
      const chat = document.getElementById('chat-container');
      window.__codeVisibility = { frames: 0, hidden: 0 };
      const tick = () => {
        window.__codeVisibility.frames++;
        if (!chat || !chat.getClientRects().length || getComputedStyle(chat).display === 'none') window.__codeVisibility.hidden++;
        window.__codeVisibilityFrame = requestAnimationFrame(tick);
      };
      window.__codeVisibilityFrame = requestAnimationFrame(tick);
    });
    const shownAfter = async (fn) => { const t = Date.now(); await fn();
      await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
      return Date.now() - t; };
    const open_ms = await shownAfter(async () => {
      await page.click(s.open, { timeout: 5000 });
      await page.waitForSelector(s.ready, { state: 'visible', timeout: 60000 });
    });
    await sleep(900);
    const conversation = s.name === 'code' ? await page.evaluate(() => {
      cancelAnimationFrame(window.__codeVisibilityFrame);
      return window.__codeVisibility;
    }) : null;
    return { open_ms, surface_ready: await page.locator(s.ready).isVisible(), conversation,
      standalone: s.name === 'apollo' ? await page.evaluate(() =>
        !document.documentElement.hasAttribute('data-code-layout')
        && !document.getElementById('code-ide-modal')) : undefined };
  };
  const close = async (s) => {
    if (!s.close) return 0;
    const t = Date.now();
    await page.keyboard.press(s.close);
    await page.evaluate(() => new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))));
    const ms = Date.now() - t;
    await sleep(400);
    // Code's target container is independent of how its window is closed.
    // Escape may only dismiss its project picker. Close through its own
    // control and wait for teardown before measuring standalone Apollo.
    if (s.name === 'code') {
      const button = page.locator('#code-ide-modal .cde-header > .close-btn');
      if (await button.isVisible()) await button.click();
      await page.waitForSelector('#code-ide-modal', { state: 'detached', timeout: 10000 });
      await page.waitForFunction(() => !document.documentElement.classList.contains('code-paged')
        && !document.documentElement.hasAttribute('data-code-layout'), null, { timeout: 10000 });
    }
    // Pages (Code, Boards) stay open on Escape: back to the chat for the next.
    if (s.pageClass) {
      await page.evaluate(() => { if (location.hash.startsWith('#/')) location.hash = ''; });
      await page.waitForFunction(cls => !document.documentElement.classList.contains(cls), s.pageClass, { timeout: 10000 });
      await sleep(600);
    }
    return ms;
  };
  // What keeps animating with nobody touching the page: each running
  // animation, by name and the element it moves. An endless one makes the
  // compositor draw every frame for as long as it runs.
  const running = async () => page.evaluate(() => {
    const desc = (el) => {
      if (!el || !el.tagName) return String(el);
      const id = el.id ? '#' + el.id : '';
      const cls = typeof el.className === 'string' && el.className ? '.' + el.className.trim().split(/\s+/).slice(0, 3).join('.') : '';
      const r = el.getBoundingClientRect();
      const seen = r.width > 0 && r.height > 0 && getComputedStyle(el).visibility !== 'hidden';
      return `${el.tagName.toLowerCase()}${id}${cls}${seen ? '' : ' (not shown)'}`;
    };
    const rows = {};
    for (const a of document.getAnimations()) {
      if (a.playState !== 'running') continue;
      const t = a.effect && a.effect.getTiming ? a.effect.getTiming() : {};
      const k = `${a.animationName || a.transitionProperty || a.constructor.name} on ${desc(a.effect && a.effect.target)}`
        + (t.iterations === Infinity ? ' (endless)' : '');
      rows[k] = (rows[k] || 0) + 1;
    }
    return Object.entries(rows).sort((x, y) => y[1] - x[1]).slice(0, 40).map(([k, n]) => n > 1 ? `${n}x ${k}` : k);
  });
  // Does the highlight land with the pointer? Move onto a row, read its
  // colour on the next frame and again once any fade is over: the same colour
  // means the lit row is never behind the cursor.
  const land = async (s, pts) => {
    if (!s.items || pts.length < 3) return null;
    const [x, y] = pts[Math.min(3, pts.length - 1)];
    await page.mouse.move(x - 40, y - 60, { steps: 1 }); await sleep(400);
    await page.mouse.move(x, y, { steps: 1 });
    const read = () => page.evaluate(({ x, y, items }) => new Promise((r) => requestAnimationFrame(() => {
      const hit = document.elementFromPoint(x, y);
      const el = hit && (hit.closest(items) || hit);
      const cs = getComputedStyle(el);
      const tag = el.tagName.toLowerCase() + (el.id ? '#' + el.id : '') + (typeof el.className === 'string' && el.className ? '.' + el.className.trim().split(/\s+/).slice(0, 2).join('.') : '');
      r({ on: tag, colour: cs.backgroundColor + ' / ' + cs.color });
    })), { x, y, items: s.items });
    const first = await read();
    await sleep(600);
    const settled = await read();
    return { on: first.on, first_frame: first.colour, settled: settled.colour, landed: first.colour === settled.colour };
  };
  const idleDraw = async () => {
    // Count actual preflight-node replacements during the same three-second
    // frame sample. Value updates may repaint; they must not replay entry.
    await page.evaluate(refresh => {
      const grid = document.querySelector('.ck-preflight');
      const before = grid ? [...grid.querySelectorAll('.ck-pf')] : [];
      let removed = 0, starts = 0, refreshes = 0;
      const observer = new MutationObserver(records => {
        for (const r of records) for (const n of r.removedNodes) {
          if (n.nodeType === 1 && n.matches('.ck-pf')) removed++;
        }
      });
      if (grid) observer.observe(grid, { childList: true, subtree: true });
      const entry = e => { if (e.animationName === 'ck-in' && e.target.matches('.ck-pf')) starts++; };
      document.addEventListener('animationstart', entry);
      // The model warmup writes the same title too. Deliberately exercise
      // that input independently of when a background response happens.
      const timer = refresh && document.documentElement.classList.contains('code-paged') ? setInterval(() => {
        const label = document.getElementById('model-picker-label');
        if (label) { label.title = label.title; refreshes++; }
      }, 250) : null;
      window.__finishReadySample = () => {
        if (timer != null) clearInterval(timer);
        observer.disconnect(); document.removeEventListener('animationstart', entry);
        const after = grid ? [...grid.querySelectorAll('.ck-pf')] : [];
        return { cells: before.length, removed, animation_starts: starts, refreshes,
          same_nodes: before.length === after.length && before.every((b, i) => b === after[i]) };
      };
    }, READY_REFRESH);
    const start = performance.now();
    await browser.startTracing(page, { categories: ['devtools.timeline', 'disabled-by-default-devtools.timeline', 'cc', 'viz'] });
    await sleep(3000);
    const ev = (JSON.parse((await browser.stopTracing()).toString()).traceEvents) || [];
    let draw = 0, frames = 0;
    for (const e of ev) {
      if (['Paint', 'RasterTask', 'Display::DrawAndSwap', 'CompositeLayers'].includes(e.name) && e.dur) draw += e.dur;
      if (e.name === 'Display::DrawAndSwap') frames++;
    }
    const ready_cells = await page.evaluate(() => window.__finishReadySample());
    return { draw_ms_in_3s: Math.round(draw / 1000), frames_drawn_in_3s: frames,
      measured_ms: Math.round(performance.now() - start), ready_cells };
  };
  const out = { gpu, errors, idle_home: { running: await running(), ...(await idleDraw()) } };
  let sheet = null;
  for (const mode of (IDLE_ONLY ? ['shipped'] : Object.keys(MODES))) {
    out[mode] = {};
    if (sheet) { await sheet.evaluate((el) => el.remove()); sheet = null; }
    if (MODES[mode]) sheet = await page.addStyleTag({ content: MODES[mode] });
    await sleep(300);
    for (const s of SURFACES) {
      if (IDLE_ONLY && !['code', 'apollo'].includes(s.name)) continue;
      if (mode !== 'shipped' && mode !== 'effects_off' && !HEAVY.has(s.name)) continue;
      try {
        const oc = await openClose(s);
        if (READY_REFRESH && s.name === 'code') {
          await page.evaluate(() => {
            window.__readyButtonsBefore = [...document.querySelectorAll('.ck-pf')];
            document.getElementById('workspace-indicator-name').textContent = 'Fixture workspace';
            document.getElementById('workspace-indicator-btn').style.display = '';
          });
          await page.waitForFunction(() => document.querySelector('.ck-pf[data-cell="workspace"] .v')?.textContent === 'Fixture workspace');
          oc.ready_control = await page.evaluate(() => ({
            entrances: window.__readyEntrances,
            value_updated: document.querySelector('.ck-pf[data-cell="workspace"] .v').textContent,
            same_nodes: window.__readyButtonsBefore.every((b, i) => b === document.querySelectorAll('.ck-pf')[i]),
          }));
        }
        let pts = await targets(s);
        // The chat list may be put away: open it the way a person would.
        for (const r of (pts.length ? [] : (s.reveal || []))) {
          const did = await page.evaluate((sel) => { const el = document.querySelector(sel);
            if (!el || !el.getClientRects().length) return false; el.click(); return true; }, r);
          if (!did) continue;
          await sleep(700);
          pts = await targets(s);
          if (pts.length) { oc.revealed_by = r; break; }
        }
        // Hover discovery and an opened surface's idle sample are separate.
        // An empty list can skip the sweep, never the frame measurement.
        const r = pts.length ? await sweep(pts) : { points: 0, hover_skipped: 'nothing to point at' };
        if (mode === 'shipped') { r.running = await running(); r.lands = await land(s, pts); if (s.open) r.idle_open = await idleDraw(); }
        if (READY_REFRESH && s.name === 'code') {
          // Retained cells must still operate their existing controls.
          // A preceding streaming test may already have configured a model.
          const noModel = await page.locator('.ck-pf[data-cell="model"] .v').textContent() === 'No model yet';
          const opened = noModel ? '#settings-modal .modal-content' : '#model-picker-menu';
          await page.locator('.ck-pf[data-cell="model"]').click();
          await page.waitForSelector(opened, { state: 'visible', timeout: 10000 });
          oc.ready_control.action_worked = true;
          oc.ready_control.action = noModel ? 'settings' : 'model-picker';
          if (noModel) await page.locator('#settings-modal .modal-header > .close-btn').click();
          else await page.keyboard.press('Escape');
          await page.waitForSelector(opened, { state: 'hidden', timeout: 10000 });
        }
        const close_ms = await close(s);
        out[mode][s.name] = { ...oc, close_ms, ...r };
      } catch (e) {
        out[mode][s.name] = { error: String(e).slice(0, 200) };
        try { await page.keyboard.press('Escape'); } catch (_) {}
      }
    }
  }
  process.stdout.write('HOVER_PERF ' + JSON.stringify(out) + '\n');
  await browser.close();
})().catch((e) => { process.stdout.write('HOVER_PERF_ERROR ' + String(e && e.stack || e) + '\n'); process.exit(1); });
"""


# Hover and menu limits (CI renders in software, which is roughly what a GPU
# busy with a local model leaves for the browser).
LANDS_WITH_THE_POINTER = ("rail", "composer_menu", "settings")
# The tour halo's glow runs on the compositor while a tour points at
# something; nothing else may run forever with nobody touching the page (the
# logo's wave rests unless Pantheon is working: the owner, 2026-12-25).
ENDLESS_ALLOWED = ("ck-halo-glow on ",)
SETTINGS_IDLE_DRAW_CAP_MS = 1200
# The home page at rest drew a frame every 16 ms (180 in 3 s) while anything
# animated forever; at rest it draws only what changes.
HOME_IDLE_FRAMES_CAP = 30
# Each surface left open and untouched (Settings aside: the first-run tour's
# glow is over it). Apollo's orb breathes at twelve frames a second, 36 in 3 s.
OPEN_IDLE_FRAMES_CAP = 60
OPEN_IDLE_SURFACES = ("composer_menu", "model_picker", "agents", "boards", "code", "apollo")


def _cpu_and_memory(pid: int, seconds: float) -> dict:
    """The app's own CPU over *seconds* and its resident memory, from /proc
    (Linux only, where CI runs): the host's share, apart from the browser's."""
    def ticks():
        with open(f"/proc/{pid}/stat") as f:
            parts = f.read().rsplit(")", 1)[1].split()
        return int(parts[11]) + int(parts[12])   # utime + stime
    try:
        hz = os.sysconf("SC_CLK_TCK")
        t0, a = time.monotonic(), ticks()
        time.sleep(seconds)
        t1, b = time.monotonic(), ticks()
        with open(f"/proc/{pid}/status") as f:
            rss = next((int(ln.split()[1]) for ln in f if ln.startswith("VmRSS:")), 0)
        return {"cpu_pct": round(100.0 * (b - a) / hz / (t1 - t0), 1), "rss_mb": round(rss / 1024)}
    except (OSError, ValueError, StopIteration):
        return {}


def _hover_report(served, tmp_path, *, idle_only=False, without_hover=False, ready_refresh=False):
    script = tmp_path / "hover_perf.js"
    script.write_text(_HOVER_SCRIPT, encoding="utf-8")
    env = dict(os.environ, NODE_PATH=str(ROOT / "node_modules"))
    mode = "idle-ready-refresh" if ready_refresh else "idle-no-hover" if without_hover else "idle" if idle_only else "all"
    done = subprocess.run([NODE, str(script), served.url, USER, PASSWORD, mode],
                          cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=900)
    line = next((ln for ln in done.stdout.splitlines() if ln.startswith("HOVER_PERF ")), None)
    print(done.stdout[-20000:])
    print(done.stderr[-4000:])
    assert done.returncode == 0, done.stderr[-3000:]
    assert line, f"the hover probe did not finish:\n{done.stdout[-4000:]}\n{done.stderr[-4000:]}"
    report = json.loads(line[len("HOVER_PERF "):])
    print("HOVER_PERF_PRETTY\n" + json.dumps(report, indent=1))
    (tmp_path / "hover-report.json").write_text(json.dumps(report, indent=2))
    return report


def _open_idle_frames(shipped, names=OPEN_IDLE_SURFACES):
    frames = {}
    for name in names:
        surface = shipped.get(name) or {}
        assert not surface.get("skipped") and not surface.get("error"), f"{name} was not measured: {surface}"
        assert surface.get("surface_ready") is True, f"{name} did not reach its surface: {surface}"
        idle = surface.get("idle_open") or {}
        got = idle.get("frames_drawn_in_3s")
        assert type(got) is int and got >= 0, f"{name} has no real frame measurement: {idle}"
        duration = idle.get("measured_ms")
        assert isinstance(duration, (int, float)) and math.isfinite(duration) and duration >= 2900, f"{name} did not run the three-second probe: {idle}"
        assert got <= OPEN_IDLE_FRAMES_CAP, f"{name} open and untouched drew {got} frames in 3 s"
        frames[name] = got
    return frames


@pytest.mark.parametrize("broken", [
    {}, {"skipped": "nothing to point at"}, {"error": "surface did not open"},
    {"surface_ready": False, "points": 2},
    {"surface_ready": True, "points": 0},
    {"surface_ready": True, "points": 2, "idle_open": {}},
    {"surface_ready": True, "points": 2, "idle_open": {"frames_drawn_in_3s": 0}},
    {"surface_ready": True, "points": 2, "idle_open": {"frames_drawn_in_3s": 0, "measured_ms": 0}},
    {"surface_ready": True, "points": 2, "idle_open": {"frames_drawn_in_3s": 61, "measured_ms": 3000}},
])
def test_an_unmeasured_or_over_budget_apollo_is_never_zero(broken):
    with pytest.raises(AssertionError):
        _open_idle_frames({"apollo": broken}, ("apollo",))


def test_a_real_zero_frame_measurement_is_allowed():
    surface = {"surface_ready": True, "points": 0, "hover_skipped": "nothing to point at",
               "idle_open": {"frames_drawn_in_3s": 0, "measured_ms": 3000}}
    assert _open_idle_frames({"apollo": surface}, ("apollo",)) == {"apollo": 0}


@pytest.mark.parametrize("repeat", range(3))
def test_code_and_apollo_are_really_measured_at_rest(served, tmp_path, repeat):
    report = _hover_report(served, tmp_path, idle_only=True)
    shipped = report.get("shipped", {})
    frames = _open_idle_frames(shipped, ("code", "apollo"))
    assert shipped["apollo"].get("standalone") is True
    conversation = shipped["code"].get("conversation") or {}
    assert conversation.get("frames", 0) > 0 and conversation.get("hidden") == 0, conversation
    print("IDLE_REPEAT " + json.dumps({"repeat": repeat, "frames": frames,
                                      "conversation": conversation, "apollo_standalone": True}))


def test_code_and_apollo_are_measured_without_hover_targets(served, tmp_path):
    report = _hover_report(served, tmp_path, without_hover=True)
    shipped = report.get("shipped", {})
    frames = _open_idle_frames(shipped, ("code", "apollo"))
    for name in ("code", "apollo"):
        assert shipped[name]["points"] == 0 and shipped[name].get("hover_skipped")
    assert shipped["apollo"].get("standalone") is True
    print("IDLE_WITHOUT_HOVER " + json.dumps({"frames": frames, "apollo_standalone": True}))


def test_ready_cells_update_without_remounting_or_replaying_entry(served, tmp_path):
    report = _hover_report(served, tmp_path, ready_refresh=True)
    shipped = report.get("shipped", {})
    frames = _open_idle_frames(shipped, ("code", "apollo"))
    control = shipped["code"].get("ready_control") or {}
    assert control.get("entrances", 0) >= 6, "the real entry animations must still run"
    assert control.get("value_updated") == "Fixture workspace", control
    assert control.get("same_nodes") is True and control.get("action_worked") is True, control
    sample = shipped["code"]["idle_open"].get("ready_cells") or {}
    assert sample.get("cells") == 6 and sample.get("refreshes", 0) >= 4, sample
    assert sample.get("removed") == 0 and sample.get("same_nodes") is True, sample
    assert sample.get("animation_starts") == 0, sample
    assert shipped["apollo"].get("standalone") is True
    print("READY_REFRESH " + json.dumps({"frames": frames, "control": control, "sample": sample}))


def test_menus_and_hover_report_what_they_cost(served, tmp_path):
    host_idle = _cpu_and_memory(served.pid, 15)
    report = _hover_report(served, tmp_path)
    report["host_idle_no_page"] = host_idle

    shipped = report.get("shipped", {})
    # The lit row is the one under the pointer: its colour on the next frame
    # is the colour it settles on (it used to ease in over 160-260 ms).
    for name in LANDS_WITH_THE_POINTER:
        got = (shipped.get(name) or {}).get("lands")
        assert got and got["landed"], f"{name}: the highlight was still changing a frame after the pointer arrived: {got}"
    # Nothing animates forever at rest but what is allowed to: an endless
    # animation makes the compositor draw every frame for as long as it runs.
    for where, rows in [("home", report["idle_home"]["running"])] + [
            (n, r.get("running") or []) for n, r in shipped.items() if isinstance(r, dict)]:
        endless = [row for row in rows if "(endless)" in row and not any(ok in row for ok in ENDLESS_ALLOWED)]
        assert not endless, f"{where}: endless animations at rest: {endless}"
    # Settings open, nobody touching it (the tour's halo over it): it drew
    # 2,261 ms in 3 s when the halo moved box-shadow over the blurred window.
    frames = report["idle_home"].get("frames_drawn_in_3s", 0)
    assert frames <= HOME_IDLE_FRAMES_CAP, f"the home page drew {frames} frames in 3 s with nobody touching it"
    _open_idle_frames(shipped)
    assert shipped["apollo"].get("standalone") is True
    idle = (shipped.get("settings") or {}).get("idle_open") or {}
    assert idle.get("draw_ms_in_3s", 0) <= SETTINGS_IDLE_DRAW_CAP_MS, f"Settings at rest drew {idle}"
