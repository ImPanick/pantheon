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

    def __init__(self):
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
                return (_plan(self.SLOW_STEPS, 2) if seen == 0
                        else _report("The logs are quiet; nothing needs doing."))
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
    model = _Model()
    data = tmp_path_factory.mktemp("apollo-click-through")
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
  return g ? { id: g.id, state: g.state, question: g.question, outcome: g.outcome, lead: g.lead_name,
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

/** No two things drawn over each other, nothing wider than the page, and the
 *  command line inside the window. */
const layout = () => page.evaluate(() => {
  const box = (el) => el.getBoundingClientRect();
  const vis = (el) => !!el && el.offsetParent !== null;
  const over = [];
  const stacks = ['.apo-deck-goals', '.apo-deck-needs-list', '.apo-deck-board', '.apo-control'];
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
  await first.request.post(BASE + '/api/model-endpoints', {
    form: { name: 'Scripted', base_url: MODEL_BASE, supports_tools: 'true', require_models: 'true' } });
  await first.close();
  await boot(context);

  // ── the switch, both ways, and New chat while Apollo is up ───────────────
  await toApollo();
  await toChat();
  await toApollo();
  await press('New chat in Apollo', click('#apollo-new-btn'), inApollo, null, 3000);
  await toChat();
  await toApollo();
  out.facts.switchLit = await page.evaluate(() => Array.from(document.querySelectorAll('#pan-mode-switch .pan-mode-btn'))
    .map((b) => [b.dataset.mode, b.getAttribute('aria-pressed')]));
  out.facts.docked = await page.evaluate(() => document.getElementById('apollo-control')?.parentElement?.id);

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
  await page.fill('.apo-deck-needs .apo-answer .apo-input', CARRY_ON);
  await press('Send an answer', byWords('.apo-deck-needs .apo-answer', 'Send'),
    () => !document.querySelector('.apo-deck-needs .apo-answer'), null, 6000);
  await until('the slow goal done', () => /^Done/.test(document.querySelector('.apo-board-h .apo-board-meta')?.textContent || ''));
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
  await sleep(600);
  await until('the talking goal asks again', asks, null, 30000);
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
    return out


def test_no_press_froze_the_page_and_every_press_showed_what_it_is_for(driven):
    assert driven["froze"] == [], f"the page hung after: {driven['froze']}"
    assert "fatal" not in driven, driven.get("fatal")
    assert driven["errors"] == [], driven["errors"]
    assert driven["unseen"] == [], (
        f"pressed and nothing showed in time: {driven['unseen']}; all presses: {driven['presses']}")
    pressed = {p[0] for p in driven["presses"]}
    for control in ("Chat to Apollo", "Apollo to Chat", "New chat in Apollo", "New goal", "Cancel", "Home",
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
    assert f["slow"]["state"] == "done" and f["slow"]["plan"] == [True, True], f["slow"]
    assert f["slow"]["outcome"] == "The logs are quiet; nothing needs doing."
    # A lead that only talked is never Done on its own word; the person takes it.
    assert f["talked"]["state"] == "needs_you"
    assert f["talked"]["question"].startswith("Goal lead answered without writing a plan or using a tool")
    assert f["talkedButtons"] == ["Run again", "Mark done"]
    assert f["goalsAfterRunAgain"][0] == f["goalsAfterRunAgain"][1], "Run again runs the same goal, never a copy"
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
