# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every Apollo control is pressed in a real browser, and none freezes the page.

The owner's brief (2026-11-25), on proving Apollo: "browser tests that click
through every Apollo control and navigation path without a freeze", and the
quality bar it is held to: "no overlaps, no clipped composer, no duplicate
labels, no frozen tabs, every control does something visible within a second".
The freeze was real: New chat and the Chat / Apollo switch "locked up the
entire Pantheon system" (his test, 2026-11-25).

This boots the real app on a throwaway data folder against a scripted
OpenAI-compatible model on loopback, signs in, and drives headless Chromium the
way a person would: the Chat / Apollo switch both ways, New goal, the goals
rail and Home, a lead's approval card, Stop, Run again, Mark done, an answer
under Needs you, the goal's row in the thread, Apollo's bar (New chat, Earlier,
spaces, the pane, settings), the pane's views and their Back, the person's other
chats and back to Apollo, and the same page at a phone's width.

After every press the page must still answer (a page that hangs fails by name,
with the press that hung it), and each press must show what it is for. Three
goals run on the scripted model while this happens: one waits on an approval
card and finishes when it is allowed, one is stopped and then told to carry
on, one answers without doing anything and is taken as done.

Skipped, with the reason, where node, the `playwright` package or its Chromium
is not installed.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODEL = "scripted-local"
CREDS = {"username": "clickthrough", "password": "apollo-pass-1"}

TIDY = "Tidy the notes folder and say what you kept"
SLOW = "Slow walk through the logs"
TALK = "Talk me through the answer to everything"
COMMAND = "echo apollo-click-through"
CARRY_ON = "Finish it now"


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
        capture_output=True, text=True, timeout=60)
    if probe.returncode != 0:
        return None, "the playwright node package is not installed"
    if not probe.stdout.strip():
        return None, "playwright has no Chromium downloaded"
    return node, None


NODE, _SKIP = _browser()
pytestmark = pytest.mark.skipif(NODE is None, reason=_SKIP or "")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)
    return ""


def _plan(steps, done):
    return {"name": "update_plan", "arguments": {
        "plan": "\n".join(f"- [{'x' if i < done else ' '}] {s}" for i, s in enumerate(steps))}}


def _report(line):
    return {"content": f"## Report\n- {line}\n\n## Carry forward\nnothing"}


class _Model:
    """A scripted model: what a lead says is decided by which goal it leads and
    how many tool results it has seen (`Law 16`: loopback only). The Slow goal's
    lead holds its second turn open until it is stopped."""

    TIDY_STEPS = ["Look at the notes folder", "Say what was kept"]
    SLOW_STEPS = ["Read the logs", "Say what they show"]

    def __init__(self, sample):
        self.sample = sample
        self.read_sample = False
        self.calls = 0
        self.closing = threading.Event()
        model = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _json(self, obj, code=200):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path.rstrip("/").endswith("/models"):
                    self._json({"object": "list", "data": [
                        {"id": MODEL, "object": "model", "max_model_len": 131072}]})
                    return
                self._json({"error": "not found"}, 404)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads(self.rfile.read(length) or b"{}")
                except ValueError:
                    body = {}
                model.calls += 1
                out = model.decide(body)
                if out.get("hold"):
                    # Held open like a model that is still thinking, until the
                    # run is stopped (the app drops the connection) or the test ends.
                    for _ in range(600):
                        if model.closing.is_set():
                            break
                        time.sleep(0.2)
                    out = {"content": ""}
                content = out.get("content") or ""
                calls = [{"index": 0, "id": "call_" + uuid.uuid4().hex[:12], "type": "function",
                          "function": {"name": out["name"], "arguments": json.dumps(out["arguments"])}}
                         ] if out.get("name") else []
                usage = {"prompt_tokens": 400, "completion_tokens": 40, "total_tokens": 440}
                if not body.get("stream"):
                    msg = {"role": "assistant", "content": content}
                    if calls:
                        msg["tool_calls"] = [{k: v for k, v in c.items() if k != "index"} for c in calls]
                    self._json({"id": "c-" + uuid.uuid4().hex[:8], "object": "chat.completion", "model": MODEL,
                                "usage": usage, "choices": [{"index": 0, "message": msg,
                                                             "finish_reason": "tool_calls" if calls else "stop"}]})
                    return
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    cid = "c-" + uuid.uuid4().hex[:8]

                    def send(delta, finish=None, use=None):
                        frame = {"id": cid, "object": "chat.completion.chunk", "model": MODEL,
                                 "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
                        if use:
                            frame["usage"] = use
                        self.wfile.write(b"data: " + json.dumps(frame).encode() + b"\n\n")
                        self.wfile.flush()
                    send({"role": "assistant"})
                    if content:
                        send({"content": content})
                    if calls:
                        send({"tool_calls": calls})
                    send({}, "tool_calls" if calls else "stop", usage)
                    self.wfile.write(b"data: [DONE]\n\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                self.close_connection = True

        self.port = _free_port()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self.httpd.daemon_threads = True
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def decide(self, body) -> dict:
        msgs = body.get("messages") or []
        tools = [t.get("function", {}).get("name") for t in (body.get("tools") or [])]
        system = "\n".join(_text(m.get("content")) for m in msgs if m.get("role") == "system")
        everything = "\n".join(_text(m.get("content")) for m in msgs)
        seen = sum(1 for m in msgs if m.get("role") == "tool")
        if "leading a goal" not in system or not tools:
            return {"content": "Noted."}
        if SLOW in everything:
            if CARRY_ON in everything:
                # B3103. Ticking a plan alone sends the lead back to work.
                # Require a real read of this run's temporary log before the
                # scripted lead can report a result.
                if seen == 0:
                    return {"name": "read_file", "arguments": {"path": self.sample.name}}
                if seen == 1:
                    self.read_sample = any(self.sample.read_text().strip() in _text(m.get("content"))
                                           for m in msgs if m.get("role") == "tool")
                    return _plan(self.SLOW_STEPS, 2)
                if self.read_sample:
                    return _report("The logs are quiet; nothing needs doing.")
                return _report("I could not read the sample log.")
            return _plan(self.SLOW_STEPS, 0) if seen == 0 else {"hold": True}
        if TALK in everything:
            return {"content": "It is 42."}
        if seen == 0:
            return _plan(self.TIDY_STEPS, 0)
        if seen == 1:
            return {"name": "bash", "arguments": {"command": COMMAND}}
        if seen == 2:
            return _plan(self.TIDY_STEPS, 2)
        return _report("The notes folder is tidy; every note was kept.")

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def stop(self):
        self.closing.set()
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    data = tmp_path_factory.mktemp("apollo-click-through")
    from workstation.protocol import project_folder
    sample = data / "projects" / project_folder(CREDS["username"]) / "sample.log"
    sample.parent.mkdir(parents=True)
    sample.write_text(f"No warnings in batch {uuid.uuid4().hex}.", encoding="utf-8")
    model = _Model(sample)
    port = _free_port()
    env = dict(os.environ, PANTHEON_DATA_DIR=str(data), APP_BIND="127.0.0.1", APP_PORT=str(port),
               PANTHEON_DISABLE_MCP="1", DATABASE_URL=f"sqlite:///{data / 'app.db'}")
    log = open(data / "app.log", "w", encoding="utf-8")
    proc = subprocess.Popen([sys.executable, "app.py"], cwd=ROOT, env=env, stdout=log,
                            stderr=subprocess.STDOUT, start_new_session=True)
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 240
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
                pytest.fail("the app did not answer /login within 240 s")
            time.sleep(0.5)
        yield url, model, data
    finally:
        model.closing.set()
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
const [BASE, MODEL_BASE, TIDY, SLOW, TALK, COMMAND, CARRY_ON] = process.argv.slice(2);
const creds = { username: 'clickthrough', password: 'apollo-pass-1' };
const out = { errors: [], presses: [], froze: [], unseen: [], facts: {} };

let page = null;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** The page still answers. A hung tab never does. */
async function alive(what) {
  const ok = await Promise.race([page.evaluate(() => true).catch(() => false), sleep(5000).then(() => false)]);
  if (!ok) { out.froze.push(what); throw new Error('the page froze after: ' + what); }
}

/** Press something, then wait to see what it is for. `seen` runs in the page. */
async function press(what, act, seen, arg, within = 1000) {
  const t0 = Date.now();
  await act();
  let shown = true;
  try { await page.waitForFunction(seen, arg, { timeout: within, polling: 50 }); } catch (_) { shown = false; }
  out.presses.push([what, Date.now() - t0, shown]);
  if (!shown) out.unseen.push(what);
  await alive(what);
}

const click = (sel) => () => page.click(sel, { timeout: 5000 });
const byWords = (root, words) => () => page.evaluate(([r, w]) => {
  const b = Array.from(document.querySelectorAll(r + ' button')).find((x) => (x.textContent || '').trim() === w && x.offsetParent !== null);
  if (!b) throw new Error('no button "' + w + '" in ' + r);
  b.click();
}, [root, words]);

async function until(what, fn, arg, timeout = 60000) {
  try { await page.waitForFunction(fn, arg, { timeout, polling: 200 }); return true; } catch (_) {
    out.errors.push('never happened: ' + what); return false;
  }
}

const goalState = (title) => page.evaluate(async (t) => {
  const r = await (await fetch('/api/apollo/tasks?space=all', { credentials: 'same-origin' })).json();
  const g = (r.tasks || []).find((x) => x.title === t && !x.parent_id);
  return g ? { id: g.id, state: g.state, runs: (g.progress || {}).runs, question: g.question, outcome: g.outcome, lead: g.lead_name,
               plan: ((g.progress || {}).plan || []).map((s) => s.done), tokens: (g.progress || {}).tokens } : null;
}, title);

async function newGoal(title) {
  await press('New goal', click('.apo-newgoal-b'), () => { const f = document.querySelector('.apo-newgoal'); return f && !f.hidden; });
  await page.fill('.apo-newgoal input.apo-input', title);
  // Staffing takes a second or two; the button says "Starting…" at once.
  const opened = (t) => { const h = document.querySelector('.apo-deck-board .apo-board-t'); return !!h && h.textContent.includes(t); };
  await press('Start it: ' + title, click('.apo-newgoal button[type=submit]'),
    (t) => { const b = document.querySelector('.apo-newgoal button[type=submit]'); const h = document.querySelector('.apo-deck-board .apo-board-t');
             return (!!b && b.textContent === 'Starting…') || (!!h && h.textContent.includes(t)); }, title);
  await until('the board opens on ' + title, opened, title, 10000);
}

// Check the actual goal and the scheduler records on both sides of a reload.
// An unchanged global count would also pass if the old goal were replaced.
async function repeatStopped(id) {
  const path = '/api/apollo/tasks/' + encodeURIComponent(id) + '/run?attempts=1';
  const records = () => page.evaluate(async url => {
    const r = await (await fetch(url)).json();
    return { goal: r.task_id, rows: r.attempts.map(a => [a.run_id, a.status]) };
  }, path);
  const before = await records();
  await press('Run again on the stopped goal', byWords('.apo-board-h', 'Run again'), (goal) => {
    const h = document.querySelector('.apo-board-h');
    return h?.dataset.taskId === goal && h.dataset.state === 'working';
  }, id, 6000);
  await page.waitForFunction(async ([url, old]) => {
    const live = await (await fetch(url.split('?')[0])).json();
    return live.run_id && live.run_id !== old && live.status === 'going' && live.steps.length > 0;
  }, [path, before.rows[0][0]], { polling: 250, timeout: 20000 });
  await press('Stop the second attempt', byWords('.apo-board-h', 'Stop'),
    () => /^Needs you/.test(document.querySelector('.apo-board-h .apo-board-meta')?.textContent || ''), null, 6000);
  const stopped = await records();
  await page.reload({ waitUntil: 'load' });
  // A transient Apollo chat deliberately leaves the regular chat URL
  // alone. Return through the switch, without reselecting the goal.
  await page.waitForFunction(() => window.__pantheonAppStarted === true && !document.getElementById('app-loader'),
    null, { timeout: 90000 });
  if (!await page.evaluate(inApollo)) await toApollo();
  await page.waitForFunction(goal => document.querySelector('.apo-board-h')?.dataset.taskId === goal, id,
    { timeout: 60000 });
  const restored = await records();
  const roots = await page.evaluate(async title => {
    const { tasks } = await (await fetch('/api/apollo/tasks?space=all')).json();
    return tasks.filter(t => !t.parent_id && t.title === title).map(t => t.id);
  }, SLOW);
  const history = page.locator('.apo-attempt-toggle');
  await history.press('Enter');
  await page.waitForFunction(() => document.querySelectorAll('#apo-attempt-list li').length === 2);
  const shown = await page.locator('#apo-attempt-list li span[title]').evaluateAll(nodes => nodes.map(n => n.title));
  await history.press('Escape');
  return { before, stopped, restored, roots, shown };
}

/** No two things drawn over each other, nothing wider than the page, and the
 *  command line inside the window. */
const layout = () => page.evaluate(() => {
  const box = (el) => el.getBoundingClientRect();
  const vis = (el) => !!el && el.offsetParent !== null;
  const over = [];
  const stacks = ['.apo-deck-goals', '.apo-deck-needs-list', '.apo-deck-board', '.apo-control',
                  '.apo-strip', '.apo-board-secs', '.apo-board-col'];
  for (const sel of stacks) {
    for (const host of document.querySelectorAll(sel)) {
      const kids = Array.from(host.children).filter((k) => vis(k) && getComputedStyle(k).position !== 'sticky');
      for (let i = 0; i + 1 < kids.length; i++) {
        const a = box(kids[i]), b = box(kids[i + 1]);
        if (a.bottom > b.top + 1.5 && a.right > b.left + 1 && b.right > a.left + 1) over.push(sel + ': ' + kids[i].className + ' over ' + kids[i + 1].className);
      }
    }
  }
  // A card's own lines stay inside the card.
  for (const card of document.querySelectorAll('.apo-goal, .apo-need, button.apo-card')) {
    if (!vis(card)) continue;
    const c = box(card);
    for (const k of card.children) { const r = box(k); if (vis(k) && r.bottom > c.bottom + 1.5) over.push('spills out of ' + card.className + ': ' + k.className); }
  }
  // The top bar's controls: Apollo's name and space, its buttons, the chat's
  // menu, the Chat / Apollo switch and (on a phone) the hamburger beside them.
  const drawn = (el) => { const r = box(el); return getComputedStyle(el).display !== 'none' && r.width > 1 && r.height > 1; };
  const name = (el) => el.id || el.className;
  const ctl = Array.from(document.querySelectorAll('.chat-top-bar .apo-bar-mark, .chat-top-bar .apo-bar-name, '
    + '.chat-top-bar .apo-space-b, .chat-top-bar .apo-bar-btn, .chat-top-bar #export-dl-btn, .chat-top-bar .pan-modes, .hamburger-btn')).filter(drawn);
  for (let i = 0; i < ctl.length; i++) {
    const a = box(ctl[i]);
    if (a.left < -1 || a.right > window.innerWidth + 1) over.push('top bar: ' + name(ctl[i]) + ' runs off the side');
    for (let j = i + 1; j < ctl.length; j++) {
      const c = box(ctl[j]);
      if (a.left < c.right - 1 && c.left < a.right - 1 && a.top < c.bottom - 1 && c.top < a.bottom - 1) over.push('top bar: ' + name(ctl[i]) + ' over ' + name(ctl[j]));
    }
  }
  const bar = document.querySelector('.chat-input-bar');
  const b = bar ? box(bar) : null;
  return { over, controls: ctl.length, wide: document.documentElement.scrollWidth - window.innerWidth,
           composerInView: !!b && b.top >= 0 && b.bottom <= window.innerHeight + 1 && b.height > 20 };
});

/** The deck with room for its columns: a wide window, the workspace tucked. */
async function wide(w, h) {
  await page.setViewportSize({ width: w, height: h });
  await page.evaluate(() => window.pantheonCockpit.toggleWorkspace(true));
  await sleep(800);
}
/** Back to the window the rest of this drives: the workspace open beside the page. */
async function usual() {
  await page.evaluate(() => window.pantheonCockpit.toggleWorkspace(false));
  await page.setViewportSize({ width: 1440, height: 900 });
  await sleep(800);
}

/** How the deck, the handle under it, the conversation and the command line
 *  share Apollo's column, in real pixels. */
const split = () => page.evaluate(() => {
  const r = (sel) => { const el = document.querySelector(sel); if (!el || el.offsetParent === null) return null;
    const b = el.getBoundingClientRect(); return { top: Math.round(b.top), bottom: Math.round(b.bottom), height: Math.round(b.height), width: Math.round(b.width) }; };
  const h = document.getElementById('chat-history');
  const deck = document.querySelector('.apo-deck').getBoundingClientRect();
  const board = document.querySelector('.apo-deck-board');
  const needs = document.querySelector('.apo-deck-needs').getBoundingClientRect();
  const pane = document.getElementById('apollo-control');
  const edge = pane.getBoundingClientRect().right;
  const acts = Array.from(document.querySelectorAll('.apo-deck-needs .apo-acts button')).filter((b) => b.offsetParent !== null);
  return { window: window.innerHeight, column: r('#chat-container'), deck: r('.apo-deck'), board: r('.apo-deck-board'), strip: r('.apo-strip'), head: r('.apo-board-h'),
           needs: r('.apo-deck-needs'), bar: r('.apo-split'), earlier: r('#apollo-earlier'), thread: r('#chat-history'), composer: r('.chat-input-bar'),
           gap: Math.round(h.scrollHeight - h.scrollTop - h.clientHeight), threadScrolls: h.scrollHeight > h.clientHeight + 1,
           boardScrolls: board.scrollHeight > board.clientHeight + 1,
           buttons: acts.length,
           buttonsCut: acts.filter((b) => { const x = b.getBoundingClientRect(); return x.top < needs.top - 1 || x.bottom > needs.bottom + 1 || x.bottom > deck.bottom + 1; }).length,
           paneCut: Array.from(pane.querySelectorAll('button')).filter((b) => b.offsetParent !== null && b.getBoundingClientRect().right > edge + 1).length,
           grip: (() => { const b = document.querySelector('.apo-split'); return !!b && b.offsetParent !== null && getComputedStyle(b).visibility !== 'hidden'; })(),
           cursor: (() => { const b = document.querySelector('.apo-split'); return b && b.offsetParent !== null ? getComputedStyle(b).cursor : null; })(),
           labels: Array.from(document.querySelectorAll('.apo-strip .apo-deck-sec-t, .apo-deck-needs > .apo-deck-sec-t')).filter((e) => e.offsetParent !== null)
             .map((e) => Math.round(e.getBoundingClientRect().top)),
           waiting: document.querySelectorAll('.apo-deck-needs .apo-need').length,
           cols: Array.from(document.querySelectorAll('.apo-board-secs > .apo-board-col')).filter((e) => e.offsetParent !== null)
             .map((e) => { const b = e.getBoundingClientRect(); return [Math.round(b.left), Math.round(b.right), Math.round(b.top)]; }),
           actsBeside: (() => { const t = document.querySelector('.apo-board-h .apo-board-top'), a = document.querySelector('.apo-board-h .apo-acts');
             if (!t || !a || a.offsetParent === null) return null;
             const x = t.getBoundingClientRect(), y = a.getBoundingClientRect(); return y.left >= x.right - 1 && Math.abs(y.top - x.top) <= 8; })(),
           saved: localStorage.getItem('pantheon.apollo.deckCap') };
});

async function boot(context) {
  page = await context.newPage();
  page.on('pageerror', (e) => out.errors.push('pageerror: ' + String((e && e.message) || e)));
  await page.goto(BASE + '/', { waitUntil: 'load' });
  await page.waitForFunction(() => window.__pantheonAppStarted === true, null, { timeout: 90000 });
  await page.waitForTimeout(1500);
}

const inApollo = () => document.documentElement.classList.contains('apollo-view') && !!document.getElementById('apollo-deck');
const inChat = () => !document.documentElement.classList.contains('apollo-view') && !document.getElementById('apollo-deck');
const toApollo = () => press('Chat to Apollo', click('#pan-mode-switch .pan-mode-btn[data-mode="apollo"]'), inApollo, null, 3000);
const toChat = () => press('Apollo to Chat', click('#pan-mode-switch .pan-mode-btn[data-mode="chat"]'), inChat, null, 3000);

(async () => {
  const browser = await chromium.launch({ args: ['--no-sandbox'] });
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const first = await context.newPage();
  await first.request.post(BASE + '/api/auth/setup', { data: creds });
  await first.request.post(BASE + '/api/auth/login', { data: { ...creds, remember: true } });
  // Reproduce a scheduler that seeds the empty chat before the owner
  // connects the first provider. Never rely on an implicit model choice.
  const pinned = await (await first.request.get(BASE + '/api/assistant/session')).json();
  await first.request.post(BASE + '/api/model-endpoints', {
    form: { name: 'Scripted', base_url: MODEL_BASE, supports_tools: 'true', require_models: 'true' } });
  await first.close();
  await boot(context);

  // ── the switch, both ways, and New chat while Apollo is up ───────────────
  await toApollo();
  const historyOf = async id => (await page.request.get(BASE + '/api/history/' + id + '?limit=1')).json();
  const modelVisible = () => window.sessionModule.getCurrentModel() === 'scripted-local'
    && document.getElementById('model-picker-btn')?.textContent.includes('scripted-local');
  if ((await historyOf(pinned.session_id)).model || await page.evaluate(() => window.sessionModule.getCurrentModel())) {
    throw new Error('The unassigned Apollo chat already had a model.');
  }
  await press('Choose a local model', click('#model-picker-btn'), () =>
    Array.from(document.querySelectorAll('.model-switch-item .mp-model-name'))
      .some(n => n.textContent === 'scripted-local' && n.offsetWidth), null, 10000);
  await press('Use the sample model', () => page.locator('.model-switch-item:visible')
    .getByText('scripted-local', { exact: true }).first().click({ timeout: 5000 }), modelVisible, null, 5000);
  await page.evaluate(() => window.__pantheonModelSwitchPromise);
  const chosen = await historyOf(pinned.session_id);
  if (chosen.model !== 'scripted-local' || new URL(chosen.endpoint_url).origin !== new URL(MODEL_BASE).origin) {
    throw new Error('The local choice did not persist on this Apollo chat.');
  }
  await toChat();
  await toApollo();
  await until('the new Apollo chat shows its own model', modelVisible, null, 10000);
  await press('New chat in Apollo', click('#apollo-new-btn'), inApollo, null, 3000);
  await toChat();
  await toApollo();
  out.facts.switchLit = await page.evaluate(() => Array.from(document.querySelectorAll('#pan-mode-switch .pan-mode-btn'))
    .map((b) => [b.dataset.mode, b.getAttribute('aria-pressed')]));
  out.facts.docked = await page.evaluate(() => document.getElementById('apollo-control')?.parentElement?.id);
  // Nothing said yet, nothing running: no handle, and the command line at the
  // foot of the page, in the wide window and in the usual one.
  await wide(1920, 1000);
  out.facts.splitEmpty = await split();
  out.facts.layoutEmpty = await layout();
  await usual();
  out.facts.splitEmptyUsual = await split();

  // ── New goal: open, cancel, open, start ──────────────────────────────────
  await press('New goal', click('.apo-newgoal-b'), () => !document.querySelector('.apo-newgoal').hidden);
  await press('Cancel', byWords('.apo-newgoal', 'Cancel'), () => document.querySelector('.apo-newgoal').hidden);
  await newGoal(TIDY);

  // The lead plans, then its command waits on a card that shows the command.
  await until('the approval card', () => !!document.querySelector('.apo-deck-needs .apo-need-what'));
  // The card is drawn first; the board says what it waits on at its next read.
  await until('the board says it waits on the card', () => /^Waiting for your OK/.test(document.querySelector('.apo-board-h .apo-board-meta')?.textContent || '')
    && document.querySelectorAll('.apo-deck-board .apo-tick').length === 2, null, 8000);
  out.facts.card = await page.evaluate(() => {
    const c = document.querySelector('.apo-deck-needs .apo-need-what').closest('.apo-need');
    return { ask: c.querySelector('.apo-q').textContent, what: c.querySelector('.apo-need-what').textContent,
             buttons: Array.from(c.querySelectorAll('.apo-acts button')).map((b) => b.textContent) };
  });
  out.facts.waiting = await page.evaluate(() => ({
    head: document.querySelector('.apo-board-h .apo-board-meta').textContent,
    ticks: document.querySelectorAll('.apo-deck-board .apo-tick').length,
    spend: document.querySelector('.apo-board-spend').textContent,
    onIt: Array.from(document.querySelectorAll('#chat-history .msg .body')).some((b) => b.textContent.startsWith('On it:')),
  }));
  out.facts.layoutWaiting = await layout();
  // A little wider, with the pane in the sidebar, Needs you is a column beside
  // the board: the card and its buttons are shown whole there.
  await wide(1280, 900);
  out.facts.bandCard = await split();
  out.facts.layoutBand = await layout();
  // Narrower still, Needs you is a strip over the board, and the waiting card
  // has 168px of the deck before the board has any.
  await wide(1090, 900);
  out.facts.stripCard = await split();
  out.facts.layoutStrip = await layout();
  await usual();
  // Home with the card still waiting, in the usual window: one column, the deck
  // scrolls, and the card is not scrolled out of it to show the board.
  await press('Home', click('.apo-home'), () => !document.querySelector('.apo-deck-board .apo-board-h'));
  await sleep(400);
  const cardAndBoard = () => page.evaluate(() => {
    const at = (sel) => { const b = document.querySelector(sel).getBoundingClientRect(); return [Math.round(b.top), Math.round(b.bottom)]; };
    const deck = document.querySelector('.apo-deck');
    return { deck: at('.apo-deck'), card: at('.apo-deck-needs .apo-need'), what: at('.apo-deck-needs .apo-need-what'), board: at('.apo-deck-board'),
             scrolls: deck.scrollHeight > deck.clientHeight + 1, column: Math.round(document.getElementById('chat-container').getBoundingClientRect().width) };
  });
  out.facts.cardHome = await cardAndBoard();
  await press('A goal in the rail', click('.apo-goal'), () => !!document.querySelector('.apo-deck-board .apo-board-h'), null, 3000);
  // The same from the foot of the goal's board: Home's head lands in view under
  // the deck's edge, and the card above it is not left half out of the deck.
  await page.evaluate(() => { const d = document.querySelector('.apo-deck'); d.scrollTop = d.scrollHeight; });
  await sleep(200);
  out.facts.cardFoot = await page.evaluate(() => Math.round(document.querySelector('.apo-deck').scrollTop));
  await press('Home', click('.apo-home'), () => !document.querySelector('.apo-deck-board .apo-board-h'));
  await sleep(400);
  out.facts.cardHomeFromFoot = await cardAndBoard();
  await press('A goal in the rail', click('.apo-goal'), () => !!document.querySelector('.apo-deck-board .apo-board-h'), null, 3000);
  await press('Allow once', byWords('.apo-deck-needs', 'Allow once'),
    () => !document.querySelector('.apo-deck-needs .apo-need-what'), null, 6000);
  await until('the tidy goal done', () => /^Done/.test(document.querySelector('.apo-board-h .apo-board-meta')?.textContent || ''));
  out.facts.tidy = await goalState(TIDY);
  out.facts.tidyBoard = await page.evaluate(() => ({
    ticks: Array.from(document.querySelectorAll('.apo-deck-board .apo-tick')).map((li) => li.classList.contains('is-done')),
    outcome: document.querySelector('.apo-deck-outcome')?.textContent || '',
    buttons: Array.from(document.querySelectorAll('.apo-board-h .apo-acts button')).map((b) => b.textContent),
  }));
  await until('the Done line in the thread', () => Array.from(document.querySelectorAll('#chat-history .msg .body')).some((b) => b.textContent.startsWith('Done:')), null, 20000);

  // ── Home, the rail, and the goal's row in the thread ─────────────────────
  await press('Home', click('.apo-home'), () => !document.querySelector('.apo-deck-board .apo-board-h'));
  await press('A goal in the rail', click('.apo-goal'), () => !!document.querySelector('.apo-deck-board .apo-board-h'), null, 3000);
  await press('Home', click('.apo-home'), () => !document.querySelector('.apo-deck-board .apo-board-h'));
  out.facts.rows = await page.evaluate(() => Array.from(document.querySelectorAll('#chat-history .apo-line-goal')).map((r) => r.textContent));
  await press('The goal row in the thread', click('#chat-history .apo-line-goal'),
    () => !!document.querySelector('.apo-deck-board .apo-board-h'), null, 3000);

  // ── Stop, an answer under Needs you, and the lead carries on ─────────────
  await newGoal(SLOW);
  await until('Stop on the slow goal', () => Array.from(document.querySelectorAll('.apo-board-h .apo-acts button')).some((b) => b.textContent === 'Stop'), null, 20000);
  await until('the slow goal has a plan', () => document.querySelectorAll('.apo-deck-board .apo-tick').length === 2, null, 20000);
  await press('Stop', byWords('.apo-board-h', 'Stop'),
    () => /^Needs you/.test(document.querySelector('.apo-board-h .apo-board-meta')?.textContent || ''), null, 6000);
  out.facts.stopped = await goalState(SLOW);
  out.facts.stoppedButtons = await page.evaluate(() => Array.from(document.querySelectorAll('.apo-board-h .apo-acts button')).map((b) => b.textContent));
  out.facts.repeatStopped = await repeatStopped(out.facts.stopped.id);
  await page.fill('.apo-deck-needs .apo-answer .apo-input', CARRY_ON);
  await press('Send an answer', byWords('.apo-deck-needs .apo-answer', 'Send'),
    () => !document.querySelector('.apo-deck-needs .apo-answer'), null, 6000);
  if (!await until('the slow goal done', id => {
    const h = document.querySelector('.apo-board-h');
    return h?.dataset.taskId === id && h.dataset.state === 'done'
      && /^Done/.test(h.querySelector('.apo-board-meta')?.textContent || '');
  }, out.facts.stopped.id)) throw new Error('The resumed goal did not reach Done. Check its plan and tool result.');
  out.facts.slow = await goalState(SLOW);

  // ── a lead that only talked: Run again, then Mark done ──────────────────
  await newGoal(TALK);
  const asks = () => Array.from(document.querySelectorAll('.apo-board-h .apo-acts button')).some((b) => b.textContent === 'Mark done');
  await until('Mark done on the talking goal', asks, null, 30000);
  out.facts.talked = await goalState(TALK);
  out.facts.talkedButtons = await page.evaluate(() => Array.from(document.querySelectorAll('.apo-board-h .apo-acts button')).map((b) => b.textContent));
  const callsBefore = await page.evaluate(async () => (await (await fetch('/api/apollo/tasks?space=all', { credentials: 'same-origin' })).json()).tasks.length);
  await press('Run again', byWords('.apo-board-h', 'Run again'),
    () => /lead is on it/.test(document.getElementById('toast')?.textContent || '')
      || !/^Needs you/.test(document.querySelector('.apo-board-h .apo-board-meta')?.textContent || ''), null, 6000);
  // Seeing the old question while the next run opens isn't a new answer.
  await until('the talking goal asks again', ({ id, runs }) => {
    const h = document.querySelector('.apo-board-h');
    return h?.dataset.taskId === id && Number(h.dataset.runs) > runs && h.dataset.state === 'needs_you'
      && Array.from(h.querySelectorAll('.apo-acts button')).some((b) => b.textContent === 'Mark done' && b.offsetParent !== null);
  }, out.facts.talked, 30000);
  out.facts.goalsAfterRunAgain = [callsBefore, await page.evaluate(async () => (await (await fetch('/api/apollo/tasks?space=all', { credentials: 'same-origin' })).json()).tasks.length)];
  await press('Mark done', byWords('.apo-board-h', 'Mark done'),
    () => /^Done/.test(document.querySelector('.apo-board-h .apo-board-meta')?.textContent || ''), null, 6000);
  out.facts.talk = await goalState(TALK);
  // A done goal offers nothing that could only refuse.
  out.facts.talkButtons = await page.evaluate(() => Array.from(document.querySelectorAll('.apo-board-h .apo-acts button')).filter((b) => b.offsetParent !== null).map((b) => b.textContent));
  // The lead's own chat on the board takes words.
  out.facts.leadChat = await page.evaluate(() => !!document.querySelector('.apo-deck-board .apo-chat'));
  out.facts.layoutBoard = await layout();

  // ── Apollo's bar ──────────────────────────────────────────────────────────
  await press('Earlier', click('#apollo-earlier-btn'), () => { const e = document.getElementById('apollo-earlier'); return !!e && !e.hidden && e.offsetParent !== null; });
  await press('Earlier again', click('#apollo-earlier-btn'), () => { const e = document.getElementById('apollo-earlier'); return !e || e.hidden || e.offsetParent === null; });
  await press('Spaces', click('#apollo-bar .apo-space-b'), () => { const m = document.querySelector('#apollo-bar .apo-space-menu'); return !!m && !m.hidden; });
  await press('Spaces again', click('#apollo-bar .apo-space-b'), () => { const m = document.querySelector('#apollo-bar .apo-space-menu'); return !m || m.hidden; });
  await press("Apollo's pane", click('#apollo-pane-btn'), () => { const p = document.getElementById('apollo-pane-modal'); return !!p && p.offsetParent !== null && !!p.querySelector('.apo-profile'); }, null, 4000);
  out.facts.pane = await page.evaluate(() => {
    const p = document.getElementById('apollo-pane-modal');
    const st = p.querySelector('.apo-status').getBoundingClientRect();
    return { docked: p.classList.contains('ck-docked'), statusDrawn: st.width > 2 && st.height > 2,
             chip: document.querySelector('.ck-pane .ck-holder')?.textContent || '',
             talk: Array.from(p.querySelectorAll('.apo-talk button')).map((b) => b.textContent),
             sections: Array.from(p.querySelectorAll('.apo-sec-t')).map((h) => h.textContent) };
  });
  await press('Text', byWords('#apollo-pane-modal .apo-talk', 'Text'), () => document.activeElement && document.activeElement.id === 'message');
  await press('An activity row', click('#apollo-pane-modal .apo-row-b'), () => !!document.querySelector('#apollo-pane-modal .apo-task-h'), null, 4000);
  out.facts.paneTask = await page.evaluate(() => {
    const p = document.getElementById('apollo-pane-modal');
    return { facts: Array.from(p.querySelectorAll('.apo-fact')).map((f) => [f.querySelector('.apo-fact-k').textContent, f.querySelector('.apo-fact-v').textContent]),
             acts: Array.from(p.querySelectorAll('.apo-task-acts button')).map((b) => b.textContent) };
  });
  await press('Back', click('#apollo-pane-modal .apo-back'), () => !!document.querySelector('#apollo-pane-modal .apo-profile'), null, 4000);
  await press('What Apollo knows', byWords('#apollo-pane-modal', 'What Apollo knows'), () => !document.querySelector('#apollo-pane-modal .apo-profile') && !!document.querySelector('#apollo-pane-modal .apo-back'), null, 4000);
  await press('Back', click('#apollo-pane-modal .apo-back'), () => !!document.querySelector('#apollo-pane-modal .apo-profile'), null, 4000);
  await press('Briefings and check-ins', byWords('#apollo-pane-modal', 'Briefings and check-ins'), () => !document.querySelector('#apollo-pane-modal .apo-profile') && !!document.querySelector('#apollo-pane-modal .apo-back'), null, 4000);
  await press('Back', click('#apollo-pane-modal .apo-back'), () => !!document.querySelector('#apollo-pane-modal .apo-profile'), null, 4000);
  out.facts.layoutPane = await layout();
  await press("Apollo's pane again", click('#apollo-pane-btn'), () => { const p = document.getElementById('apollo-pane-modal'); return !p || p.offsetParent === null; }, null, 3000);

  // ── another chat from the control pane, and back ─────────────────────────
  const others = await page.evaluate(() => document.querySelectorAll('#apollo-control .apo-ctl-chats .apo-nav[data-session-id]').length);
  out.facts.otherChats = others;
  if (others) {
    await press('A chat in the control pane', click('#apollo-control .apo-ctl-chats .apo-nav[data-session-id]'), inChat, null, 5000);
    await toApollo();
  }
  await toChat();
  out.facts.leftBehind = await page.evaluate(() => ({ rows: document.querySelectorAll('.apo-line-goal').length,
    control: !!document.getElementById('apollo-control'), docked: document.documentElement.classList.contains('apollo-docked') }));
  await toApollo();
  // Back on Apollo's page with a thread longer than its box: on its newest line.
  await sleep(1200);
  out.facts.entered = await split();

  // ── the split between the deck and the conversation ──────────────────────
  // The owner's arrangement: a wide window, the pane in the sidebar, a
  // conversation under the deck. Nothing running: the board is a strip.
  await wide(1920, 1000);
  await press('Home', click('.apo-home'), () => !document.querySelector('.apo-deck-board .apo-board-h'));
  await sleep(600);
  out.facts.splitHome = await split();
  out.facts.layoutWideHome = await layout();
  // The person is on the newest line; a goal's board, longer than its share,
  // takes room from the conversation, which stays on that line.
  await page.evaluate(() => { const h = document.getElementById('chat-history'); h.scrollTop = h.scrollHeight; });
  await sleep(300);
  await press('A goal in the rail', click('.apo-goal'), () => !!document.querySelector('.apo-deck-board .apo-board-h'), null, 3000);
  await sleep(700);
  out.facts.splitGoal = await split();
  out.facts.layoutWideGoal = await layout();
  // The handle: a drag gives the board more of the page, an arrow key moves
  // it a step, Enter gives the split back.
  const deckTall = () => page.evaluate(() => Math.round(document.querySelector('.apo-deck').getBoundingClientRect().height));
  const grip = await page.evaluate(() => { const b = document.querySelector('.apo-split');
    if (!b || b.offsetParent === null || getComputedStyle(b).visibility === 'hidden') return null;
    const r = b.getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; });
  const handle = { shown: !!grip, start: await deckTall() };
  // Which of its twelve rows are its own to press, top to foot (whole pixels, where a pointer is).
  handle.rows = await page.evaluate(() => { const b = document.querySelector('.apo-split'); const r = b.getBoundingClientRect();
    let own = ''; for (let dy = 0; dy < Math.round(r.height); dy++) own += document.elementFromPoint(r.left + r.width * 0.3, Math.ceil(r.top) + dy) === b ? '1' : '0';
    return own; });
  if (grip) {
    await page.mouse.move(grip.x, grip.y);
    await page.mouse.down();
    await page.mouse.move(grip.x, grip.y + 40, { steps: 3 });
    await page.mouse.move(grip.x, grip.y + 120, { steps: 5 });
    await page.mouse.up();
    await sleep(300);
    handle.dragged = await deckTall();
    handle.saved = await page.evaluate(() => localStorage.getItem('pantheon.apollo.deckCap'));
    handle.layout = await layout();
    await page.focus('.apo-split');
    await page.keyboard.press('ArrowUp');
    await sleep(250);
    handle.stepped = await deckTall();
    // Under the keyboard: where the focus ring is drawn.
    handle.ring = await page.evaluate(() => { const b = document.querySelector('.apo-split');
      return { keyboard: b.matches(':focus-visible'), bar: getComputedStyle(b).outlineStyle,
               gripWide: Math.round(parseFloat(getComputedStyle(b, '::after').width)) }; });
    await page.keyboard.press('Enter');
    await sleep(300);
    handle.reset = await deckTall();
    handle.savedAfterReset = await page.evaluate(() => localStorage.getItem('pantheon.apollo.deckCap'));
    handle.said = await page.evaluate(() => { const b = document.querySelector('.apo-split');
      return [b.getAttribute('role'), b.getAttribute('aria-orientation'), b.getAttribute('aria-valuetext')]; });
  }
  out.facts.handle = handle;
  // A reader a few lines above the end. The board takes room, the newest lines
  // go further under the fold, and the page's jump-to-latest button says so.
  await press('Home', click('.apo-home'), () => !document.querySelector('.apo-deck-board .apo-board-h'));
  await sleep(500);
  await page.evaluate(() => { const h = document.getElementById('chat-history'); h.scrollTop = Math.max(0, h.scrollHeight - h.clientHeight - 150); });
  await sleep(500);
  const jump = () => page.evaluate(() => { const h = document.getElementById('chat-history'); const b = document.getElementById('scroll-bottom-btn');
    return { gap: Math.round(h.scrollHeight - h.scrollTop - h.clientHeight), top: Math.round(h.scrollTop), shown: !!b && b.classList.contains('show') }; });
  out.facts.jumpBefore = await jump();
  await press('A goal in the rail', click('.apo-goal'), () => !!document.querySelector('.apo-deck-board .apo-board-h'), null, 3000);
  await sleep(900);
  out.facts.jumpAfter = await jump();
  // Scrolled up to read: the board changing height moves nothing.
  await page.evaluate(() => { document.getElementById('chat-history').scrollTop = 0; });
  await sleep(300);
  await press('Home', click('.apo-home'), () => !document.querySelector('.apo-deck-board .apo-board-h'));
  await sleep(500);
  await press('A goal in the rail', click('.apo-goal'), () => !!document.querySelector('.apo-deck-board .apo-board-h'), null, 3000);
  await sleep(700);
  out.facts.readingStays = await page.evaluate(() => Math.round(document.getElementById('chat-history').scrollTop));
  // Earlier opens between the handle and the conversation, in the conversation's room.
  await press('Earlier', click('#apollo-earlier-btn'), () => { const e = document.getElementById('apollo-earlier'); return !!e && !e.hidden && e.offsetParent !== null; });
  await sleep(300);
  out.facts.splitEarlier = await split();
  // A long list of earlier chats scrolls in its own box; it does not take the
  // conversation's room. (The rows are put on the page here: this account has one.)
  out.facts.earlierLong = await page.evaluate(() => { const e = document.getElementById('apollo-earlier'); const made = [];
    const like = e.querySelector('.apo-earlier-row');
    for (let i = 0; i < 40; i++) { const b = document.createElement('button'); b.type = 'button'; b.className = 'apo-earlier-row'; b.textContent = 'An earlier chat ' + i;
      (like ? like.parentNode : e).appendChild(b); made.push(b); }
    const cc = document.getElementById('chat-container').getBoundingClientRect(); const h = document.getElementById('chat-history').getBoundingClientRect();
    const bar = document.querySelector('.chat-input-bar').getBoundingClientRect();
    const got = { box: Math.round(e.getBoundingClientRect().height), holds: e.scrollHeight, column: Math.round(cc.height), thread: Math.round(h.height),
                  composerFoot: Math.round(bar.bottom), window: window.innerHeight };
    for (const b of made) b.remove();
    return got; });
  await press('Earlier again', click('#apollo-earlier-btn'), () => { const e = document.getElementById('apollo-earlier'); return !e || e.hidden || e.offsetParent === null; });
  // Seen once, and nothing has moved since: Home is two lines, shorter than
  // the least the handle sets, and all of it is on show. (The share saved here
  // is the least the handle sets; it is read when the deck is next mounted,
  // and is for the short window below.)
  await page.evaluate(() => localStorage.setItem('pantheon.apollo.deckCap', '0.12'));
  await toChat();
  await toApollo();
  await press('Home', click('.apo-home'), () => !document.querySelector('.apo-deck-board .apo-board-h'));
  await sleep(700);
  out.facts.splitIdle = await split();
  // Home lists a goal or two in a readout: still one band with Needs you. A
  // third, and the quiet line is not stretched down beside the list.
  out.facts.idleRows = await page.evaluate(async () => {
    const sec = document.querySelector('.apo-strip .apo-deck-sec');
    const r = (sel) => { const b = document.querySelector(sel).getBoundingClientRect(); return { top: Math.round(b.top), bottom: Math.round(b.bottom), height: Math.round(b.height) }; };
    const made = []; const got = [];
    for (let i = 0; i < 3; i++) {
      const b = document.createElement('button'); b.type = 'button'; b.className = 'apo-row'; b.textContent = 'A goal ' + i + ' · Goal lead';
      sec.appendChild(b); made.push(b);
      await new Promise((ok) => requestAnimationFrame(() => requestAnimationFrame(ok)));
      got.push({ board: r('.apo-deck-board'), needs: r('.apo-deck-needs') });
    }
    for (const b of made) b.remove();
    return got; });
  // A narrower window, where Needs you is still a column beside the board but
  // the board is too narrow for the strip to be a row: its readouts stack.
  await wide(1186, 1000);
  out.facts.idleStacked = await split();
  // The least the handle sets, saved in a tall window, in a short one: the
  // deck is still a deck, not a strip cut through the board's own heading.
  await wide(1920, 620);
  await press('A goal in the rail', click('.apo-goal'), () => !!document.querySelector('.apo-deck-board .apo-board-h'), null, 3000);
  await sleep(600);
  out.facts.savedFloor = await split();
  await page.focus('.apo-split');
  await page.keyboard.press('Enter');
  await sleep(300);
  out.facts.savedFloorReset = await split();
  // Dragged as far down as it goes in this short window: the conversation still has a few lines.
  { const g = await page.evaluate(() => { const r = document.querySelector('.apo-split').getBoundingClientRect(); return { x: r.left + r.width / 2, y: r.top + r.height / 2 }; });
    await page.mouse.move(g.x, g.y); await page.mouse.down();
    await page.mouse.move(g.x, g.y + 200, { steps: 4 }); await page.mouse.move(g.x, g.y + 420, { steps: 4 });
    await page.mouse.up(); await sleep(300); }
  out.facts.tallShare = await split();
  await page.focus('.apo-split');
  await page.keyboard.press('Enter');
  await sleep(300);
  await press('Home', click('.apo-home'), () => !document.querySelector('.apo-deck-board .apo-board-h'));

  // ── a column too short for everything in it: the deck is what gives way ──
  // A short window and a long draft: the command line is still whole.
  await wide(1024, 400);
  await page.fill('#message', Array.from({ length: 40 }, (_, i) => `line ${i + 1} of a long message`).join('\n'));
  await sleep(600);
  out.facts.shortDraft = await split();
  out.facts.layoutShortDraft = await layout();
  await page.fill('#message', '');
  await sleep(300);
  // A window 720 to 768px wide has the phone's split, and its panels fill the deck as they did.
  await page.setViewportSize({ width: 768, height: 1024 });
  await sleep(1000);
  out.facts.tablet = await split();
  // Narrower still the board is the page's one column, and wide enough for the
  // strip and the two columns: it has neither, as it never did.
  await page.setViewportSize({ width: 700, height: 1024 });
  await sleep(1000);
  out.facts.oneWideColumn = await page.evaluate(() => {
    const board = document.querySelector('.apo-deck-board');
    const lay = (sel) => { const el = board.querySelector(sel); return el ? getComputedStyle(el).display : null; };
    return { board: Math.round(board.getBoundingClientRect().width), strip: lay('.apo-strip'), secs: lay('.apo-board-secs') };
  });
  // Nothing said yet, a goal open, a short window: Earlier is shown whole.
  await wide(1280, 560);
  await press('A goal in the rail', click('.apo-goal'), () => !!document.querySelector('.apo-deck-board .apo-board-h'), null, 3000);
  const previousChat = await page.evaluate(() => window.sessionModule.getCurrentSessionId());
  await press('New chat in Apollo', click('#apollo-new-btn'),
    (old) => document.documentElement.classList.contains('apollo-view')
      && window.sessionModule.getCurrentSessionId() && window.sessionModule.getCurrentSessionId() !== old
      && document.getElementById('chat-container').classList.contains('welcome-active')
      && !document.querySelector('#chat-history .msg'), previousChat, 3000);
  await sleep(500);
  out.facts.emptyGoal = await split();
  await press('Earlier', click('#apollo-earlier-btn'), () => { const e = document.getElementById('apollo-earlier'); return !!e && !e.hidden && e.offsetParent !== null; });
  await sleep(500);
  out.facts.earlierEmpty = await page.evaluate(() => { const e = document.getElementById('apollo-earlier'); const cc = document.getElementById('chat-container');
    const bar = document.querySelector('.chat-input-bar').getBoundingClientRect();
    return { box: Math.round(e.clientHeight), holds: Math.round(e.scrollHeight), rows: e.querySelectorAll('.apo-earlier-row').length,
             column: Math.round(cc.getBoundingClientRect().height), welcome: cc.classList.contains('welcome-active'),
             goalOpen: !!document.querySelector('.apo-deck-board .apo-board-h'),
             deck: Math.round(document.querySelector('.apo-deck').getBoundingClientRect().height),
             deckHolds: Math.round(document.querySelector('.apo-deck-board').scrollHeight),
             composerFoot: Math.round(bar.bottom), window: window.innerHeight }; });
  await press('Earlier again', click('#apollo-earlier-btn'), () => { const e = document.getElementById('apollo-earlier'); return !e || e.hidden || e.offsetParent === null; });

  // ── a phone's width: one column, nothing wider than the page ─────────────
  await page.close();
  const phone = await browser.newContext({ viewport: { width: 390, height: 844 }, isMobile: true, hasTouch: true, deviceScaleFactor: 2 });
  await phone.addCookies(await context.cookies());
  await boot(phone);
  // Every card above was answered long ago: a page opened now is offered none of them.
  await page.waitForTimeout(2500);
  out.facts.staleAsk = await page.evaluate(() => { const t = document.getElementById('toast');
    return !!t && t.classList.contains('show') && /waiting for your yes/.test(t.textContent || '') ? t.textContent : ''; });
  await toApollo();
  await page.waitForTimeout(1200);
  out.facts.phone = await layout();
  out.facts.phoneSplit = await split();
  out.facts.phoneDeck = await page.evaluate(() => {
    const r = (sel) => { const el = document.querySelector(sel); if (!el || el.offsetParent === null) return null; const b = el.getBoundingClientRect(); return [Math.round(b.left), Math.round(b.right)]; };
    const deck = document.querySelector('.apo-deck');
    // Each panel is as tall as what is in it; the deck is the one scroller.
    const cut = ['.apo-deck-needs', '#apollo-control'].filter((sel) => { const el = document.querySelector(sel); return !!el && el.scrollHeight > el.clientHeight + 2 && getComputedStyle(el).maxHeight === 'none'; });
    return { control: r('#apollo-control'), board: r('.apo-deck-board'), needs: r('.apo-deck-needs'), width: window.innerWidth, cut,
             scrolls: deck.scrollHeight > deck.clientHeight, controlIn: document.getElementById('apollo-control')?.parentElement?.id };
  });
  await press('New goal on a phone', click('.apo-newgoal-b'), () => !document.querySelector('.apo-newgoal').hidden);
  await press('Cancel on a phone', byWords('.apo-newgoal', 'Cancel'), () => document.querySelector('.apo-newgoal').hidden);
  // On a phone the board sits under the goals: a goal pressed there must bring it into view.
  await press('A goal on a phone', click('.apo-goal'), () => {
    const h = document.querySelector('.apo-deck-board .apo-board-h'); const d = document.querySelector('.apo-deck');
    if (!h || !d) return false;
    const a = h.getBoundingClientRect(), b = d.getBoundingClientRect();
    return a.top >= b.top - 2 && a.top < b.top + b.height / 2;
  }, null, 3000);
  out.facts.phoneBoard = await layout();
  await press('Spaces on a phone', click('#apollo-space-switcher .apo-space-b'), () => { const m = document.querySelector('#apollo-space-switcher .apo-space-menu'); return !!m && !m.hidden; });
  out.facts.phoneSpaces = await page.evaluate(() => { const b = document.querySelector('#apollo-space-switcher .apo-space-menu').getBoundingClientRect(); return [Math.round(b.left), Math.round(b.right), window.innerWidth]; });
  await press('Spaces again on a phone', click('#apollo-space-switcher .apo-space-b'), () => { const m = document.querySelector('#apollo-space-switcher .apo-space-menu'); return !m || m.hidden; });
  await press("Apollo's pane on a phone", click('#apollo-pane-btn'), () => { const p = document.getElementById('apollo-pane-modal');
    return !!p && getComputedStyle(p).display !== 'none' && p.getBoundingClientRect().height > 100 && !!p.querySelector('.apo-profile'); }, null, 4000);
  out.facts.phonePane = await page.evaluate(() => { const c = document.querySelector('#apollo-pane-modal .apo-content') || document.getElementById('apollo-pane-modal');
    const b = c.getBoundingClientRect(); return { left: Math.round(b.left), right: Math.round(b.right), top: Math.round(b.top), bottom: Math.round(b.bottom), w: window.innerWidth, h: window.innerHeight }; });
  await press('Close the pane on a phone', click('#apollo-pane-modal .close-btn'), () => !document.getElementById('apollo-pane-modal'), null, 3000);
  // A phone with a conversation on its page: the split it had.
  for (const line of ['A first line from the phone.', 'A second, to make a conversation of it.', 'And a third, so it is longer than its box.']) {
    const had = await page.evaluate(() => document.querySelectorAll('#chat-history .msg').length);
    await page.fill('#message', line);
    await page.click('.send-btn', { timeout: 5000 });
    // The empty reply bubble appears before a word has arrived. While the
    // reply is still streaming, the same button is Stop, not Send.
    await until('a reply on the phone', ({ had, line }) => {
      const rows = Array.from(document.querySelectorAll('#chat-history .msg'));
      return rows.length >= had + 2 && !window.__pantheonChatBusy
        && rows.slice(had).some((r) => r.textContent.includes(line))
        && rows.at(-1).querySelector('.body')?.textContent.includes('Noted.');
    }, { had, line }, 20000);
    await sleep(700);
  }
  await sleep(800);
  out.facts.phoneTalk = await split();
  await toChat();

  await browser.close();
  process.stdout.write(JSON.stringify(out));
})().catch((e) => {
  out.fatal = String((e && e.stack) || e);
  process.stdout.write(JSON.stringify(out));
  process.exit(0);
});
"""


@pytest.fixture(scope="module")
def driven(app):
    url, model, data = app
    script = data / "click-through.js"
    script.write_text(_SCRIPT, encoding="utf-8")
    proc = subprocess.run([NODE, str(script), url, model.base, TIDY, SLOW, TALK, COMMAND, CARRY_ON],
                          cwd=ROOT, capture_output=True, text=True, timeout=900)
    assert proc.returncode == 0, proc.stderr[-3000:]
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    out["model_calls"] = model.calls
    out["read_sample"] = model.read_sample
    return out


def test_no_press_froze_the_page_and_every_press_showed_what_it_is_for(driven):
    assert driven["froze"] == [], f"the page hung after: {driven['froze']}"
    assert "fatal" not in driven, driven.get("fatal")
    assert driven["errors"] == [], driven["errors"]
    assert driven["unseen"] == [], (
        f"pressed and nothing showed in time: {driven['unseen']}; all presses: {driven['presses']}")
    pressed = {p[0] for p in driven["presses"]}
    for control in ("Chat to Apollo", "Apollo to Chat", "Choose a local model", "Use the sample model",
                    "New chat in Apollo", "New goal", "Cancel", "Home",
                    "A goal in the rail", "The goal row in the thread", "Allow once", "Stop", "Send an answer",
                    "Mark done", "Run again", "Earlier", "Spaces", "Apollo's pane", "Text", "An activity row",
                    "Back", "What Apollo knows", "Briefings and check-ins", "Apollo's pane on a phone"):
        assert control in pressed, f"{control} was never pressed"


def test_a_press_that_stays_on_the_page_shows_within_a_second(driven):
    """The ones that ask the server nothing: a form, a menu, a view."""
    local = {"New goal", "Cancel", "Home", "Earlier", "Earlier again", "Spaces", "Spaces again", "Text",
             "New goal on a phone", "Cancel on a phone", "Spaces on a phone", "Spaces again on a phone"}
    slow = [(what, ms) for what, ms, _shown in driven["presses"]
            if (what in local or what.startswith("Start it")) and ms > 1000]
    assert slow == [], slow
    assert sum(1 for what, _ms, _shown in driven["presses"] if what.startswith("Start it")) == 3


def test_the_switch_goes_both_ways_and_leaves_nothing_of_apollo_on_the_chat_page(driven):
    f = driven["facts"]
    assert f["switchLit"] == [["chat", "false"], ["apollo", "true"]]
    assert f["docked"] == "sidebar", "on a desktop the control pane takes the sidebar's place"
    assert f["leftBehind"] == {"rows": 0, "control": False, "docked": False}


def test_a_goal_ran_end_to_end_under_the_presses(driven):
    f = driven["facts"]
    assert driven["model_calls"] >= 8, "tokens went through the model"
    # Its command waited on a card that names the lead and shows the command.
    assert f["card"]["ask"] == "Goal lead wants your OK to run this command."
    assert f["card"]["what"] == COMMAND and f["card"]["buttons"] == ["Allow once", "Deny"]
    assert f["waiting"]["head"].startswith("Waiting for your OK · Led by Goal lead"), f["waiting"]
    assert f["waiting"]["ticks"] == 2 and f["waiting"]["onIt"] is True
    assert "tokens so far" in f["waiting"]["spend"], "the board counts a local model's tokens while it works"
    # Allowed once, it finished: plan ticked, outcome on the board, a row in the thread.
    assert f["tidy"]["state"] == "done" and f["tidy"]["plan"] == [True, True], f["tidy"]
    assert f["tidy"]["outcome"] == "The notes folder is tidy; every note was kept."
    assert f["tidy"]["tokens"] > 0
    assert f["tidyBoard"]["ticks"] == [True, True]
    assert "The notes folder is tidy" in f["tidyBoard"]["outcome"]
    assert f["tidyBoard"]["buttons"] == [], "a done goal offers no run: the server would only refuse it"
    assert f["rows"] == ["Goal lead · Done · 2 of 2 doneOpen"]


def test_an_answered_card_is_not_offered_again_on_the_next_page(driven):
    """The lead's card was allowed on the board within seconds, before the page
    read the notice queued for it. The next page to open was offered it again:
    "… is waiting for your yes" with an Answer button, half a minute long, over
    the Chat / Apollo switch."""
    assert driven["facts"]["staleAsk"] == ""


def test_stop_an_answer_and_mark_done_each_move_their_goal(driven):
    f = driven["facts"]
    assert f["stopped"]["state"] == "needs_you" and f["stopped"]["question"] == "You stopped it. Run it again?"
    assert f["stoppedButtons"] == ["Run again", "Mark done"]
    goal = f["stopped"]["id"]
    retry = f["repeatStopped"]
    assert retry["roots"] == [goal] and f["slow"]["id"] == goal
    assert retry["before"]["goal"] == retry["stopped"]["goal"] == goal
    (first, status), = retry["before"]["rows"]
    assert first and status == "aborted"
    (second, later), previous = retry["stopped"]["rows"]
    assert second and second != first and later == "aborted" and previous == [first, status]
    assert retry["restored"] == retry["stopped"] and retry["shown"] == [second, first]
    assert driven["read_sample"], "The resumed lead never received the log it reported on."
    assert f["slow"]["state"] == "done" and f["slow"]["plan"] == [True, True], f["slow"]
    assert f["slow"]["outcome"] == "The logs are quiet; nothing needs doing."
    # A lead that only talked is never Done on its own word; the person takes it.
    assert f["talked"]["state"] == "needs_you"
    assert f["talked"]["question"] == (
        "Goal lead only answered, with no plan and no tool, even when sent back to it: “It is 42.” "
        "Is that answer enough, or what should it do instead?")
    assert f["talkedButtons"] == ["Run again", "Mark done"]
    assert f["goalsAfterRunAgain"][0] == f["goalsAfterRunAgain"][1], "Run again runs the same goal, never a copy"
    assert f["talked"]["id"] == f["talk"]["id"] and f["talk"]["runs"] > f["talked"]["runs"]
    assert f["talk"]["state"] == "done" and f["talk"]["outcome"] == "It is 42."
    assert f["talkButtons"] == []
    assert f["leadChat"] is True


def test_nothing_overlaps_and_the_command_line_stays_in_the_window(driven):
    f = driven["facts"]
    for where in ("layoutWaiting", "layoutBoard", "layoutPane", "phone", "phoneBoard"):
        got = f[where]
        assert got["over"] == [], f"{where}: {got['over']}"
        assert got["controls"] >= 8, f"{where}: the top bar's controls were not all found to measure"
        assert got["wide"] <= 0, f"{where}: the page is {got['wide']}px wider than the window"
        assert got["composerInView"] is True, f"{where}: the command line is not wholly in the window"


def test_an_idle_board_is_a_strip_and_the_conversation_has_the_page(driven):
    """The owner's test, 2026-12-02: "we have a chat mode but then the goals box
    above takes up 90% of the real estate on screen". The deck took every pixel
    the command line left, whatever it held, and the conversation had 22% of
    the window. Measured where he was looking: a wide window, the control pane
    in the sidebar, a conversation under the deck, nothing running."""
    f = driven["facts"]
    home = f["splitHome"]
    assert home["column"]["width"] >= 1100, f"not the wide layout: {home['column']}"
    assert home["threadScrolls"] is True or home["thread"]["height"] > 0
    assert home["deck"]["height"] * 2 < home["thread"]["height"], (
        f"an idle deck is {home['deck']['height']}px over a {home['thread']['height']}px conversation")
    assert home["deck"]["height"] <= 0.4 * home["column"]["height"] + 2
    assert home["board"]["height"] - home["strip"]["height"] <= 40, (
        f"the board is a panel of empty glass: {home['board']['height']}px for a {home['strip']['height']}px strip")
    assert home["paneCut"] == 0, "the control pane's rows run past the sidebar's edge"
    # Nothing needs the person: Needs you beside the strip is the strip's row,
    # ending on its line, and the three labels start on one line. (The strip was
    # 12px the taller and its labels 4px the lower: review, 2026-12-03.)
    idle = f["splitIdle"]
    assert idle["waiting"] == 0 and idle["column"]["width"] >= 1100, idle
    assert abs(idle["needs"]["bottom"] - idle["board"]["bottom"]) <= 1 and abs(idle["needs"]["top"] - idle["board"]["top"]) <= 1, (
        f"the strip is {idle['board']} and Needs you beside it {idle['needs']}")
    assert len(idle["labels"]) == 3 and max(idle["labels"]) - min(idle["labels"]) <= 1, (
        f"Running now, Since you last looked and Needs you start at {idle['labels']}")
    # A goal or two listed in a readout is still that one band. A third makes
    # the board a column, and an idle strip whose readouts are stacked (a
    # column under 922px) is one too: beside those the quiet line stays one
    # quiet line. Stretched down the board's side it was the column of empty
    # glass an idle panel is not to be (review, 2026-12-03).
    one, two, three = f["idleRows"]
    for few in (one, two):
        assert abs(few["needs"]["bottom"] - few["board"]["bottom"]) <= 1 and few["board"]["height"] > idle["board"]["height"], (
            f"a strip of {few['board']} and Needs you beside it {few['needs']}")
    assert three["needs"]["height"] < 90 < three["board"]["height"], (
        f"Nothing needs you is {three['needs']['height']}px tall beside a {three['board']['height']}px board")
    stacked = f["idleStacked"]
    assert 900 <= stacked["column"]["width"] < 922 and stacked["waiting"] == 0, stacked["column"]
    assert stacked["needs"]["top"] < stacked["board"]["bottom"] and stacked["needs"]["width"] < stacked["column"]["width"] / 2, (
        f"Needs you is not a column beside the board here: {stacked['needs']}")
    assert stacked["strip"]["height"] > 100, f"the strip is a row here: {stacked['strip']}"
    assert stacked["needs"]["height"] < 90, (
        f"Nothing needs you is {stacked['needs']['height']}px tall beside a stacked strip of {stacked['board']['height']}px")
    for where in ("layoutWideHome", "layoutWideGoal", "layoutBand", "layoutEmpty"):
        got = f[where]
        assert got["over"] == [], f"{where}: {got['over']}"
        assert got["wide"] <= 0, f"{where}: the page is {got['wide']}px wider than the window"
        assert got["composerInView"] is True, f"{where}: the command line is not wholly in the window"


def test_a_long_board_stops_at_its_share_and_the_conversation_keeps_its_newest_line(driven):
    f = driven["facts"]
    goal = f["splitGoal"]
    column = goal["column"]["height"]
    assert goal["boardScrolls"] is True, "the board is longer than its share here; otherwise this proves nothing"
    assert abs(goal["deck"]["height"] - 0.4 * column) <= 2, f"the deck is {goal['deck']['height']}px of {column}px"
    assert goal["thread"]["height"] >= 120
    assert goal["paneCut"] == 0
    assert goal["grip"] is True, "a board longer than its share, and no grip to give it more"
    # The deck grew by more than a screenful of lines; the person was on the
    # newest line and still is.
    assert f["splitHome"]["thread"]["height"] - goal["thread"]["height"] > 150
    assert goal["threadScrolls"] is True and goal["gap"] < 80, f"the newest line is {goal['gap']}px under the fold"
    # Coming to Apollo's page from the chat, the deck takes its room from a
    # thread that was drawn without it: the thread was left at its top.
    entered = f["entered"]
    assert entered["threadScrolls"] is True and entered["gap"] < 80, (
        f"switching to Apollo left the thread {entered['gap']}px short of its newest line")
    assert f["readingStays"] == 0, "someone reading further up was moved when the board changed height"
    # A reader between the two (not at the end, not far enough up for the
    # jump-to-latest button): left where they are, and told. The button reads
    # only on a scroll or a new line, and the board growing is neither.
    before, after = f["jumpBefore"], f["jumpAfter"]
    assert 80 <= before["gap"] < 300 and before["shown"] is False, f"not a reader a few lines above the end: {before}"
    assert after["top"] == before["top"], "the reader was moved"
    assert after["gap"] >= 300, f"the board took too little room for this to prove anything: {after}"
    assert after["shown"] is True, f"the newest lines are {after['gap']}px under the fold and nothing says so"


def test_the_handle_sets_the_boards_share_and_gives_it_back(driven):
    h = driven["facts"]["handle"]
    assert h["shown"] is True, "no handle between the deck and the conversation"
    assert abs(h["dragged"] - (h["start"] + 120)) <= 3, h
    assert 0.12 <= float(h["saved"]) <= 0.72, "the share is kept for the next visit"
    assert h["layout"]["over"] == [] and h["layout"]["composerInView"] is True
    assert abs(h["stepped"] - (h["dragged"] - 24)) <= 2, h
    assert h["reset"] == h["start"] and h["savedAfterReset"] is None, h
    assert h["said"] == ["separator", "horizontal", "Automatic"]
    # Every row of its box is its own: the conversation painted over the lower five.
    assert h["rows"] == "1" * 12, f"rows of the handle that take a press, top to foot: {h['rows']}"
    # Under the keyboard it has the page's one focus ring, and its grip is lit.
    ring = h["ring"]
    assert ring["keyboard"] is True, "the arrow key did not leave the handle under the keyboard"
    assert ring["bar"] == "solid" and ring["gripWide"] > 60, ring
    # In one column the deck scrolls and its last rows are buttons: the handle is under it, not over them.
    entered = driven["facts"]["entered"]
    assert entered["column"]["width"] <= 719, f"not the one-column layout: {entered['column']}"
    assert entered["bar"]["top"] >= entered["deck"]["bottom"] - 1, (entered["bar"], entered["deck"])


def test_the_grip_is_offered_only_where_it_can_change_something(driven):
    """An idle Home is two lines tall, shorter than the least the handle sets,
    and shows all it holds: no drag and no key could change it, so the grip is
    not shown there. It keeps its box, so the conversation does not move when
    it comes back."""
    f = driven["facts"]
    idle = f["splitIdle"]
    assert idle["thread"]["height"] > 0 and idle["threadScrolls"] is True, "not a page with a conversation on it"
    assert idle["deck"]["height"] < 0.12 * idle["column"]["height"] + 24, f"not an idle deck: {idle['deck']}"
    assert idle["boardScrolls"] is False
    assert idle["bar"] is not None and idle["bar"]["height"] == 12, idle["bar"]
    assert idle["grip"] is False, "a grip that could change nothing"
    # More than the share shows (a goal's board): the grip is there.
    assert f["splitGoal"]["boardScrolls"] is True and f["splitGoal"]["grip"] is True
    # And its pointer says which way it goes: either way while the deck holds
    # something back, up only where all it holds is on show (a drag down there
    # lit the grip and did nothing).
    assert f["splitGoal"]["cursor"] == "row-resize", f["splitGoal"]["cursor"]
    assert f["splitHome"]["boardScrolls"] is False and f["splitHome"]["cursor"] == "n-resize", f["splitHome"]["cursor"]


def test_in_a_column_too_short_for_everything_the_deck_is_what_gives_way(driven):
    """The deck used to have only what was left over, so everything else kept
    its room. As tall as what it holds, it shared the squeeze: the Earlier list
    was cut to its heading while the board kept a thousand pixels, and the
    conversation's floor pushed the command line's foot out of a short window.
    Found by the review of 2026-12-02, with these measurements."""
    f = driven["facts"]
    draft = f["shortDraft"]
    assert draft["composer"]["height"] > 200, f"not a long draft: {draft['composer']}"
    assert draft["composer"]["bottom"] <= draft["window"] + 1, (
        f"the command line's foot is {draft['composer']['bottom'] - draft['window']}px under the window")
    assert f["layoutShortDraft"]["composerInView"] is True and f["layoutShortDraft"]["over"] == []
    earlier = f["earlierEmpty"]
    assert earlier["welcome"] is True and earlier["goalOpen"] is True, earlier
    assert earlier["deckHolds"] + earlier["holds"] > earlier["column"] - 190, f"nothing was squeezed here: {earlier}"
    # Whole, or held to its own third of the page: never squeezed under that.
    assert earlier["box"] >= min(earlier["holds"], int(0.34 * earlier["column"]) - 2) - 1, (
        f"Earlier has {earlier['box']}px for {earlier['holds']}px of list, beside a {earlier['deck']}px deck")
    assert earlier["composerFoot"] <= earlier["window"] + 1
    # Dragged as far as the handle goes in a short window, the deck still gives
    # way to a few lines of conversation.
    tall = f["tallShare"]
    assert tall["saved"] == "0.72" and tall["column"]["height"] <= 620, tall
    assert tall["thread"]["height"] >= 100, f"the conversation has {tall['thread']['height']}px under a {tall['deck']['height']}px deck"
    assert tall["composer"]["bottom"] <= tall["window"] + 1


def test_a_card_waiting_in_the_strip_leaves_the_board_its_room(driven):
    """Where Needs you is a strip over the board, a waiting card takes 168px of
    the deck first. At 40% of a 900px page the plan had 65px under the goal's
    header (it had 166px before the deck stopped taking the page).

    And the conversation keeps more than it had: the first answer to that was
    56% of the page for the deck, which is the page the owner sent back with a
    conversation 7px shorter (review, 2026-12-03). Half the page each."""
    f = driven["facts"]
    strip = f["stripCard"]
    assert 720 <= strip["column"]["width"] <= 899, f"not the band this is about: {strip['column']}"
    assert strip["needs"]["bottom"] <= strip["board"]["top"] + 1, "Needs you is not a strip over the board here"
    assert strip["buttons"] == 2
    under = strip["board"]["height"] - strip["head"]["height"]
    assert under >= 120, f"{under}px of board under its header: {strip['board']} {strip['head']}"
    before = round(0.22 * strip["window"])
    assert strip["thread"]["height"] >= before + 40, (
        f"the conversation has {strip['thread']['height']}px; it had {before}px when the deck took the page")
    assert f["layoutStrip"]["over"] == [] and f["layoutStrip"]["composerInView"] is True


def test_home_with_a_card_waiting_keeps_the_card_in_the_deck(driven):
    """In one column the deck scrolls, and Home scrolls it to the board's head.
    Held to its share (360px here, where it had 464px), the deck then showed
    Allow once and Deny with the command they are about above its edge. Where
    the card and the board's head both fit, the card stays whole."""
    c = driven["facts"]["cardHome"]
    assert c["column"] <= 719 and c["scrolls"] is True, f"not a deck that scrolls in one column: {c}"
    assert c["card"][0] >= c["deck"][0] - 1, f"the card starts {c['deck'][0] - c['card'][0]}px above the deck's edge"
    assert c["what"][1] <= c["deck"][1] + 1, "the command being approved is under the deck's foot"
    assert c["board"][0] <= c["deck"][1] - 40, f"the board that was pressed for is not in the deck: {c}"
    # And from the foot of a goal's board, where Home's head lands in view by
    # itself and the card was left half above the deck's edge (review,
    # 2026-12-03: Allow once and Deny, and no command over them).
    assert driven["facts"]["cardFoot"] > 100, "the deck was not scrolled down the goal's board"
    foot = driven["facts"]["cardHomeFromFoot"]
    assert foot["card"][0] >= foot["deck"][0] - 1, f"the card starts {foot['deck'][0] - foot['card'][0]}px above the deck's edge"
    assert foot["what"][1] <= foot["deck"][1] + 1 and foot["board"][0] <= foot["deck"][1] - 40, foot


def test_a_window_as_wide_as_a_tablet_looks_as_it_did(driven):
    """720 to 768px wide, the page has the phone's split (the deck fills what
    the conversation leaves) but is wide enough for the desktop's rule that a
    panel is only as tall as what it holds: 300px of the deck was blank."""
    tablet = driven["facts"]["tablet"]
    assert 720 <= tablet["column"]["width"] <= 768, tablet["column"]
    assert tablet["bar"] is None, "a handle at a phone's width"
    assert tablet["deck"]["bottom"] - tablet["board"]["bottom"] <= 40, (
        f"the board stops {tablet['deck']['bottom'] - tablet['board']['bottom']}px short of the deck's foot")
    assert tablet["thread"]["height"] <= round(0.22 * tablet["window"]) + 1
    # At 700px the board is one column of 560px and more. Home's strip and a
    # goal's two columns start where the new split does (review, 2026-12-03).
    narrow = driven["facts"]["oneWideColumn"]
    assert narrow["board"] >= 560, f"not a board wide enough to tell: {narrow}"
    assert [narrow["strip"], narrow["secs"]].count("flex") == 1 and "grid" not in (narrow["strip"], narrow["secs"]), narrow


def test_a_share_saved_in_a_tall_window_keeps_its_floor_in_a_short_one(driven):
    """The least the handle sets is 12% of the page, or 96px where 12% is less.
    Saved as 12% in a tall window, it was applied as 12% of a 620px one: 74px
    of deck, the board 50px tall under a 90px heading."""
    f = driven["facts"]
    short = f["savedFloor"]
    assert short["saved"] == "0.12" and short["column"]["height"] <= 620, short
    assert short["boardScrolls"] is True, "the board fits; this proves nothing"
    assert 95 <= short["deck"]["height"] <= 97, f"the deck is {short['deck']['height']}px"
    # Enter on the handle gives the split back, here as anywhere.
    assert f["savedFloorReset"]["saved"] is None
    assert f["savedFloorReset"]["deck"]["height"] > short["deck"]["height"] + 100


def test_before_anything_is_said_the_command_line_stays_at_the_foot(driven):
    f = driven["facts"]
    for where in ("splitEmpty", "splitEmptyUsual"):
        empty = f[where]
        assert empty["bar"] is None, f"{where}: a handle with no conversation to share the page with"
        assert empty["window"] - empty["composer"]["bottom"] <= 40, (
            f"{where}: the command line rose off the foot: {empty['composer']}")
        assert empty["deck"]["bottom"] <= empty["composer"]["top"] + 1, where
    # An idle deck is a strip here too; the room under it is the conversation's to fill.
    assert f["splitEmpty"]["deck"]["height"] < 0.25 * f["splitEmpty"]["column"]["height"], f["splitEmpty"]["deck"]


def test_a_phone_keeps_the_split_it_had(driven):
    """Nothing about a phone's page was asked to change: its deck has what the
    conversation leaves, the conversation at most 22% of the window, and there
    is no handle."""
    got = driven["facts"]["phoneSplit"]
    assert got["bar"] is None and got["grip"] is False, "a handle on a phone"
    assert got["thread"]["height"] <= round(0.22 * got["window"]) + 1, got["thread"]
    assert abs(got["deck"]["bottom"] - got["thread"]["top"]) <= 1, got
    assert abs(got["thread"]["bottom"] - got["composer"]["top"]) <= 1, got
    assert got["deck"]["height"] >= 0.4 * got["window"], f"the deck no longer fills what the thread leaves: {got['deck']}"
    # With a conversation on the page: the conversation has its 22% and the
    # deck everything the command line leaves, with nothing blank under either.
    talk = driven["facts"]["phoneTalk"]
    assert talk["bar"] is None and talk["threadScrolls"] is True, f"not a phone with a conversation longer than its box: {talk}"
    assert abs(talk["thread"]["height"] - round(0.22 * talk["window"])) <= 1, talk["thread"]
    assert abs(talk["deck"]["bottom"] - talk["thread"]["top"]) <= 1 and abs(talk["thread"]["bottom"] - talk["composer"]["top"]) <= 1, talk
    assert talk["window"] - talk["composer"]["bottom"] <= 40, f"the command line is off the foot of the phone: {talk['composer']}"
    assert talk["deck"]["height"] > 0.4 * talk["window"] + 20, f"the deck is held to a share on a phone: {talk['deck']}"


def test_a_long_list_of_earlier_chats_scrolls_in_its_own_box(driven):
    long = driven["facts"]["earlierLong"]
    assert long["holds"] > long["box"] + 200, f"not a list longer than its box: {long}"
    assert long["box"] <= 0.34 * long["column"] + 2, f"Earlier has {long['box']}px of a {long['column']}px page"
    assert long["thread"] >= 100 and long["composerFoot"] <= long["window"] + 1, long


def test_a_goals_sections_sit_in_two_columns_with_its_buttons_beside_its_name(driven):
    """Width before height: on a board with room, what is to be done and who is
    doing it are side by side, and the goal's buttons are beside its name, not
    on a row of their own."""
    goal = driven["facts"]["splitGoal"]
    assert goal["board"]["width"] >= 560, goal["board"]
    cols = goal["cols"]
    assert len(cols) == 2 and cols[1][0] >= cols[0][1] and abs(cols[0][2] - cols[1][2]) <= 1, f"the board's columns: {cols}"
    # A goal with something to press (Stop, while it waits on its card).
    band = driven["facts"]["bandCard"]
    assert band["board"]["width"] >= 560 and len(band["cols"]) == 2 and band["cols"][1][0] >= band["cols"][0][1], band["cols"]
    assert band["actsBeside"] is True, "the goal's buttons are on a row of their own"


def test_before_anything_is_said_a_goals_board_may_have_the_page(driven):
    """No conversation to keep room for: the deck is not held to its share, so
    a goal's board is not cut at 40% over an empty thread."""
    got = driven["facts"]["emptyGoal"]
    assert got["bar"] is None and got["thread"]["height"] <= 2, f"not an empty conversation: {got['thread']}"
    assert got["deck"]["height"] > 0.4 * got["column"]["height"] + 20, (
        f"the deck is {got['deck']['height']}px of a {got['column']['height']}px page with nothing under it")
    assert got["composer"]["bottom"] <= got["window"] + 1


def test_earlier_opens_between_the_handle_and_the_conversation(driven):
    got = driven["facts"]["splitEarlier"]
    assert got["earlier"] is not None, "Earlier did not open"
    assert got["bar"]["bottom"] <= got["earlier"]["top"] + 8, got
    assert got["earlier"]["bottom"] <= got["thread"]["top"] + 8, got
    assert got["thread"]["height"] >= 120 and got["thread"]["bottom"] <= got["composer"]["top"] + 1, got


def test_needs_you_beside_the_board_shows_its_card_whole(driven):
    """Between 900 and 1099px of column, with the pane in the sidebar, Needs you
    is a column beside the board, and took the 168px cap meant for the strip it
    is in narrower layouts: Allow once and Deny were inside a scroller."""
    band = driven["facts"]["bandCard"]
    assert 900 <= band["column"]["width"] <= 1099, f"not the band this is about: {band['column']}"
    assert band["buttons"] == 2 and band["buttonsCut"] == 0, band
    assert band["paneCut"] == 0


def test_the_pane_says_its_status_once_and_names_the_lead(driven):
    f = driven["facts"]
    assert f["pane"]["docked"] is True and f["pane"]["statusDrawn"] is False
    assert f["pane"]["chip"], "the dock's header carries the status the pane no longer draws twice"
    assert f["pane"]["talk"] == ["Call", "Text"]
    assert ["Lead", "Goal lead"] in f["paneTask"]["facts"], f["paneTask"]
    assert not any(v.startswith("goal-") for _k, v in f["paneTask"]["facts"])


def test_at_a_phones_width_the_deck_is_one_column_and_the_pane_is_a_full_sheet(driven):
    f = driven["facts"]
    deck = f["phoneDeck"]
    assert deck["controlIn"] == "apollo-deck", "on a phone the control pane is the deck's own, not the sidebar's"
    for part in ("control", "board", "needs"):
        left, right = deck[part]
        assert left >= 0 and right <= deck["width"] + 1, f"{part} runs off the side: {deck[part]}"
    assert deck["cut"] == [], "a panel cut off inside its own scroller; the deck is the one that scrolls"
    left, right, width = f["phoneSpaces"]
    assert left >= 0 and right <= width, f"the space menu opens off the side of the page: {f['phoneSpaces']}"
    pane = f["phonePane"]
    assert pane["left"] <= 0 and pane["right"] >= pane["w"], f"the pane is not a full-width sheet: {pane}"
