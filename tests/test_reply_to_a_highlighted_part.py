# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2260`–`B2263`. Reply to a highlighted part of an earlier message.

Panick (2026-12-03): highlighting any portion of a prior message, the person's
own or the model's, should bring up a reply-to box that carries the
highlighted words as the context for the next message.

What it was: selecting words in the chat did nothing; to point the model at a
line of its answer the person had to copy it into the box by hand.

The halves here: `static/js/replyQuotes.js` run in node (the words the model
is sent, and reading them back from a saved message), and the real app booted
out of process and driven in Chromium against a stand-in OpenAI-compatible
model, so the Reply button, the tray, the request and the bubble are the
shipped ones, before and after a reload.
"""

import json
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from test_the_command_palette_in_a_browser import NODE as PW_NODE, _SKIP as PW_SKIP  # noqa: E402
from test_the_command_palette_in_a_browser import app_url  # noqa: E402,F401  (fixture)

ROOT = Path(__file__).resolve().parent.parent
MODULE = ROOT / "static" / "js" / "replyQuotes.js"


# ── the words the model is sent ─────────────────────────────────────────────

def _node(script: str, tmp_path) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node binary not on PATH")
    shutil.copy(MODULE, tmp_path / "replyQuotes.js")
    (tmp_path / "case.mjs").write_text(script, encoding="utf-8")
    out = subprocess.run([node, "case.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_the_preamble_says_what_is_replied_to_and_reads_back(tmp_path):
    out = _node(r"""
import q from './replyQuotes.js';
const quotes = [
  { role: 'assistant', text: 'Build the tree from those tokens.\n\nOne rule per line.' },
  { role: 'user', text: 'I asked for a parser' },
];
const sent = q.withQuotes('Why one rule per line?\n> this line is mine', quotes);
const crlf = sent.replace(/\n/g, '\r\n');
console.log(JSON.stringify({
  sent,
  back: q.splitQuotes(sent),
  backCrlf: q.splitQuotes(crlf),
  plain: q.splitQuotes('> a quote I typed\n\nhello'),
  none: q.withQuotes('hello', []),
  onlyQuotes: q.withQuotes('', [{ role: 'assistant', text: 'x' }]),
  queue: q.queueLabel(sent),
  queuePlain: q.queueLabel('hello'),
  long: q.cleanQuote('a'.repeat(q.MAX_QUOTE_CHARS + 50)).length,
  tidy: q.cleanQuote('  one  \r\n\r\n\r\n\r\ntwo  '),
}));
""", tmp_path)
    assert out["sent"] == (
        "↪ Replying to this part of your reply:\n"
        "> Build the tree from those tokens.\n"
        ">\n"
        "> One rule per line.\n"
        "\n"
        "↪ Replying to this part of my message:\n"
        "> I asked for a parser\n"
        "\n"
        "Why one rule per line?\n> this line is mine"
    )
    want = {"quotes": [{"role": "assistant", "text": "Build the tree from those tokens.\n\nOne rule per line."},
                       {"role": "user", "text": "I asked for a parser"}],
            "body": "Why one rule per line?\n> this line is mine"}
    assert out["back"] == want
    # A form post sends CRLF line ends, and the saved message keeps them.
    assert out["backCrlf"] == want
    # A message the person wrote with a `>` of their own is theirs, whole.
    assert out["plain"] == {"quotes": [], "body": "> a quote I typed\n\nhello"}
    assert out["none"] == "hello"
    assert out["onlyQuotes"] == "↪ Replying to this part of your reply:\n> x"
    assert out["queue"] == "↪ Why one rule per line?\n> this line is mine"
    assert out["queuePlain"] == "hello"
    assert out["long"] == 4000
    assert out["tidy"] == "one\n\ntwo"


# ── in a real browser, against the real app ─────────────────────────────────

REPLY = ("Here is the plan for the parser.\n\n"
         "1. **Tokenise** the input into words and symbols.\n"
         "2. **Build the tree** from those tokens, one rule per grammar line.\n"
         "3. **Validate** the tree and report the first error.\n\n"
         "The tokeniser needs the most care.")


class _StandIn(BaseHTTPRequestHandler):
    """An OpenAI-compatible model that answers every chat with `REPLY` and
    keeps the last person turn of each streamed request it was sent."""
    seen = []

    def log_message(self, *a):
        pass

    def _json(self, obj):
        b = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        if self.path.endswith("/models"):
            return self._json({"object": "list", "data": [{"id": "stand-in-7b", "object": "model"}]})
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        n = int(self.headers.get("content-length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        if not body.get("stream"):
            return self._json({"id": "x", "object": "chat.completion", "model": "stand-in-7b",
                               "choices": [{"index": 0, "finish_reason": "stop",
                                            "message": {"role": "assistant", "content": "NONE"}}],
                               "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}})
        people = [m for m in body.get("messages") or [] if m.get("role") == "user"]
        if people:
            content = people[-1].get("content")
            if isinstance(content, list):
                content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
            type(self).seen.append(str(content))
        self.send_response(200)
        self.send_header("content-type", "text/event-stream")
        self.end_headers()
        for word in REPLY.split(" "):
            chunk = {"id": "x", "object": "chat.completion.chunk", "model": "stand-in-7b",
                     "choices": [{"index": 0, "delta": {"content": word + " "}, "finish_reason": None}]}
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        end = {"id": "x", "object": "chat.completion.chunk", "model": "stand-in-7b",
               "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
        self.wfile.write(f"data: {json.dumps(end)}\n\ndata: [DONE]\n\n".encode())


@pytest.fixture(scope="module")
def stand_in():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _StandIn)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/v1"
    srv.shutdown()


_DRIVE = r"""
const { chromium } = require('playwright');
const [BASE, MODEL] = process.argv.slice(2);
(async () => {
  const browser = await chromium.launch({ args: ['--no-sandbox'] });
  const page = await (await browser.newContext({ viewport: { width: 1280, height: 860 } })).newPage();
  const errors = [];
  page.on('pageerror', (e) => errors.push(String(e)));
  const creds = { username: 'quoter', password: 'quoter-pass-1' };
  await page.request.post(BASE + '/api/auth/setup', { data: creds });
  await page.request.post(BASE + '/api/auth/login', { data: creds });
  await page.request.post(BASE + '/api/model-endpoints', { multipart: { name: 'Stand-in', base_url: MODEL } });
  await page.goto(BASE + '/', { waitUntil: 'load' });
  await page.waitForFunction(() => window.__pantheonAppStarted === true, null, { timeout: 60000 });
  await page.waitForTimeout(2500);
  const out = { errors };
  const replies = () => page.evaluate(() => document.querySelectorAll('#chat-history .msg-ai:not(.streaming)').length);
  const waitReplies = async (n) => {
    for (let i = 0; i < 240 && (await replies()) < n; i++) await page.waitForTimeout(250);
    await page.waitForTimeout(1500);
  };
  // `B2263`: the pills (Reply, and Fork beside it) sit in one bar, which is
  // what is shown and hidden.
  const popShown = () => page.evaluate(() => {
    const p = document.querySelector('.reply-quote-bar');
    return !!p && !p.hidden && !!document.querySelector('.reply-quote-bar .reply-quote-pop');
  });
  // Select a node's words the way a drag does, and let go of the mouse.
  const selectIn = async (selector, index) => {
    const at = await page.evaluate(([sel, i]) => {
      const node = document.querySelectorAll(sel)[i];
      const r = document.createRange();
      r.selectNodeContents(node);
      const s = getSelection(); s.removeAllRanges(); s.addRange(r);
      const b = node.getBoundingClientRect();
      return { x: b.x + 4, y: b.y + b.height / 2 };
    }, [selector, index]);
    await page.mouse.move(at.x, at.y);
    await page.mouse.up();
    await page.waitForTimeout(500);
  };
  const tray = () => page.evaluate(() => {
    const t = document.getElementById('reply-quotes');
    return { hidden: t.hidden, chips: [...t.querySelectorAll('.reply-quote-chip')].map((c) => ({
      who: c.querySelector('.reply-quote-who').textContent, text: c.querySelector('.reply-quote-text').textContent })) };
  });

  await page.click('#message');
  await page.keyboard.type('Help me plan a parser');
  await page.keyboard.press('Enter');
  await waitReplies(1);
  out.trayAtStart = await tray();

  // Words across two messages offer nothing; words in one reply do.
  await page.evaluate(() => {
    const msgs = document.querySelectorAll('#chat-history .msg');
    const r = document.createRange();
    r.setStart(msgs[0].querySelector('.body'), 0);
    r.setEnd(msgs[1].querySelector('.body'), 1);
    const s = getSelection(); s.removeAllRanges(); s.addRange(r);
  });
  await page.waitForTimeout(500);
  out.popAcrossTwo = await popShown();

  await selectIn('#chat-history .msg-ai .body li', 1);
  out.popOnReply = await popShown();
  await page.click('.reply-quote-pop');
  await page.waitForTimeout(300);
  out.popAfterPress = await popShown();
  out.selectionAfterPress = await page.evaluate(() => String(getSelection()));
  out.focusAfterPress = await page.evaluate(() => document.activeElement && document.activeElement.id);

  // A second passage, from the person's own message; then a third, removed.
  await selectIn('#chat-history .msg-user .body', 0);
  await page.click('.reply-quote-pop');
  await selectIn('#chat-history .msg-ai .body li', 2);
  await page.click('.reply-quote-pop');
  await page.waitForTimeout(300);
  out.trayThree = await tray();
  await page.click('#reply-quotes .reply-quote-chip:nth-child(3) .reply-quote-remove');
  await page.waitForTimeout(200);
  out.trayTwo = await tray();

  await page.click('#message');
  await page.keyboard.type('Why one rule per grammar line?');
  await page.keyboard.press('Enter');
  await waitReplies(2);
  out.trayAfterSend = await tray();
  const bubble = () => page.evaluate(() => {
    const u = [...document.querySelectorAll('#chat-history .msg-user')].pop();
    return {
      cards: [...u.querySelectorAll('.reply-quote')].map((c) => ({
        role: c.dataset.role, who: c.querySelector('.reply-quote-who').textContent,
        text: c.querySelector('.reply-quote-text').textContent })),
      words: [...u.querySelector('.body').childNodes]
        .filter((n) => !(n.classList && n.classList.contains('reply-quote-cards')))
        .map((n) => n.textContent).join('').trim(),
    };
  });
  out.live = await bubble();
  await page.reload({ waitUntil: 'load' });
  await page.waitForFunction(() => window.__pantheonAppStarted === true, null, { timeout: 60000 });
  for (let i = 0; i < 60; i++) {
    if (await page.evaluate(() => document.querySelectorAll('#chat-history .msg-user').length >= 2)) break;
    await page.waitForTimeout(250);
  }
  await page.waitForTimeout(800);
  out.reloaded = await bubble();
  console.log(JSON.stringify(out));
  await browser.close();
})().catch((e) => { console.error(e); process.exit(1); });
"""


@pytest.mark.skipif(PW_NODE is None, reason=PW_SKIP or "")
def test_highlight_reply_send_and_reload_in_the_real_app(app_url, stand_in, tmp_path):  # noqa: F811
    script = tmp_path / "drive.js"
    script.write_text(_DRIVE, encoding="utf-8")
    proc = subprocess.run([PW_NODE, str(script), app_url, stand_in],
                          capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, proc.stderr[-3000:]
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["errors"] == []
    assert out["trayAtStart"] == {"hidden": True, "chips": []}

    # The button: only for words inside one message, gone once pressed, and
    # the box is where the person writes next.
    assert out["popAcrossTwo"] is False
    assert out["popOnReply"] is True
    assert out["popAfterPress"] is False
    assert out["selectionAfterPress"] == ""
    assert out["focusAfterPress"] == "message"

    tree = "Build the tree from those tokens, one rule per grammar line."
    assert out["trayThree"]["hidden"] is False
    assert [c["who"] for c in out["trayThree"]["chips"]] == ["The reply", "Your message", "The reply"]
    assert out["trayTwo"]["chips"] == [{"who": "The reply", "text": tree},
                                       {"who": "Your message", "text": "Help me plan a parser"}]

    # The model is sent what is replied to, before what is said.
    sent = _StandIn.seen[-1].replace("\r\n", "\n")
    assert sent == ("↪ Replying to this part of your reply:\n> " + tree + "\n\n"
                    "↪ Replying to this part of my message:\n> Help me plan a parser\n\n"
                    "Why one rule per grammar line?")

    # The tray empties with the box; the bubble draws the quotes as cards,
    # and a reload draws the same.
    assert out["trayAfterSend"] == {"hidden": True, "chips": []}
    want = {"cards": [{"role": "assistant", "who": "The reply", "text": tree},
                      {"role": "user", "who": "Your message", "text": "Help me plan a parser"}],
            "words": "Why one rule per grammar line?"}
    assert out["live"] == want
    assert out["reloaded"] == want
