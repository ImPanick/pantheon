#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""first_message_cost — what a first message, and an ordinary question, cost the model.

On a local server every token of a request is time a person waits before the
first word, so this measures what Pantheon really sends. It starts the app on a
throwaway data folder, points it at a stand-in model server that records each
request, signs in as an admin and as a member, sends the messages the way the
chat page does, and counts what arrived:

    python3 scripts/first_message_cost.py                         # the table
    python3 scripts/first_message_cost.py --json cost.json        # and the rows
    python3 scripts/first_message_cost.py --tokenizer tokenizer.json
    python3 scripts/first_message_cost.py --quick                 # one window, one person

Token counts are only as good as the counter. `--tokenizer` takes a file you
already have: a Hugging Face `tokenizer.json` (needs the `tokenizers` package)
or a `*.tiktoken` vocabulary (needs `tiktoken`). Nothing is downloaded. Without
one the count is characters over four, and the table says so.

Three installs are measured, each on its own fresh folder:

  * `plain`    a new install with no MCP server
  * `browser`  the same, with a stand-in for the built-in browser server
               (35 tools, about the size of the real one's definitions)
  * `loaded`   the browser, plus a person who has used it for a year: long
               saved memories, many skills, several MCP servers of their own
               and a long system prompt

and in each, three local models: one that reports a 32k window, one that
reports 8k, and one that reports nothing. `fits` asks whether the request plus
1,024 tokens for the reply is inside the window.

Nothing here reaches past this machine.
"""
from __future__ import annotations

import argparse
import base64
import http.client
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = "Throwaway-horse-9battery"
REPLY_ROOM = 1024

WINDOWS = {"32k": 32768, "8k": 8192, "unknown": 0}

#: What is typed, by name. A list is a conversation: each line is one turn.
MESSAGES = {
    "hello": ["hello"],
    "good morning": ["good morning"],
    "hola": ["hola"],
    "hey, quick question": ["hey, quick question"],
    "capital of France": ["What is the capital of France?"],
    "read notes.txt": ["read notes.txt and fix the typo"],
    "my own project": ["What did we agree about the supplier for project number 7?"],
    "4 turns": ["hello", "What is the capital of France?",
                "write a python script that prints the first ten primes",
                "add lunch with Sam to my calendar tomorrow at noon"],
    "4 plain turns": ["What is the capital of France?", "And of Spain?",
                      "Which of the two is older?", "Thanks, and how do people there say good evening?"],
}


# ── the stand-in model server ────────────────────────────────────────────────

class _Model(BaseHTTPRequestHandler):
    """`/<window>/v1`: lists one model, answers every request, keeps the bodies."""

    protocol_version = "HTTP/1.1"
    kept: list = []

    def log_message(self, *a):
        pass

    def _json(self, body, code=200):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _window(self):
        name = self.path.strip("/").split("/", 1)[0]
        return name if name in WINDOWS else None

    def do_GET(self):
        window = self._window()
        if window and self.path.endswith("/models"):
            row = {"id": f"stand-in-{window}", "object": "model"}
            if WINDOWS[window]:
                row["context_length"] = WINDOWS[window]
            return self._json({"object": "list", "data": [row]})
        self._json({"error": "not found"}, 404)

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(size) or b"{}")
        except ValueError:
            body = {}
        if not self.path.endswith("/chat/completions"):
            return self._json({"error": "not found"}, 404)
        self.kept.append(body)
        text = "All right."
        if not body.get("stream"):
            return self._json({"id": "x", "object": "chat.completion", "choices": [
                {"index": 0, "message": {"role": "assistant", "content": text},
                 "finish_reason": "stop"}]})
        frames = [{"choices": [{"index": 0, "delta": {"role": "assistant", "content": text}}]},
                  {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}]
        raw = "".join(f"data: {json.dumps(f)}\n\n" for f in frames) + "data: [DONE]\n\n"
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw.encode())


# ── the stand-in MCP server (newline-delimited JSON-RPC over stdio) ───────────

_MCP_JS = r"""
const pick = process.argv.includes('--tools') ? process.argv[process.argv.indexOf('--tools') + 1] : '';
const browser = ['close','resize','console_messages','handle_dialog','emulate_media','evaluate','file_upload',
  'drop','find','fill_form','press_key','type','mouse_move_xy','mouse_click_xy','mouse_drag_xy','mouse_down',
  'mouse_up','mouse_wheel','navigate','navigate_back','network_requests','network_request','run_code_unsafe',
  'take_screenshot','snapshot','click','drag','hover','select_option','tabs','wait_for','pdf_save',
  'storage_state','tracing_start','tracing_stop'];
const names = pick ? Array.from({length: Number(pick.split(':')[1])}, (_, i) => `${pick.split(':')[0]}_${i + 1}`)
                   : browser.map(n => `browser_${n}`);
const prop = d => ({type: 'string', description: d});
const args = {
  target: prop('Exact target element reference from the page snapshot, or a unique element selector'),
  element: prop('Human-readable element description used to obtain permission to interact with the element'),
  filename: prop('Where to save the result. If not given, the result is returned as text in the answer.'),
  text: prop('Text to put into the element, exactly as it should appear on the page'),
  options: prop('Choices to apply, one to a line, in the order the page offers them'),
  timeout: prop('How long to wait for the page to settle before answering, in seconds')};
// Real servers mix one-line tools with long ones, and so does this: 0 to 6 arguments.
const tools = names.map((n, i) => { const keys = Object.keys(args).slice(0, (i * 3) % 7);
  return {name: n, description: `Perform ${n.replace(/_/g, ' ')} on the current page and return what changed.`,
    inputSchema: {type: 'object', additionalProperties: false, required: keys.slice(0, 1),
      properties: Object.fromEntries(keys.map(k => [k, args[k]]))}}; });
let buf = '';
process.stdin.on('data', d => { buf += d; let i;
  while ((i = buf.indexOf('\n')) >= 0) { const line = buf.slice(0, i); buf = buf.slice(i + 1);
    if (!line.trim()) continue; const m = JSON.parse(line); if (m.id === undefined) continue;
    const result = m.method === 'initialize'
      ? {protocolVersion: m.params.protocolVersion, capabilities: {tools: {}}, serverInfo: {name: 'stand-in', version: '1'}}
      : m.method === 'tools/list' ? {tools}
      : m.method === 'tools/call' ? {content: [{type: 'text', text: 'ok'}]} : {};
    process.stdout.write(JSON.stringify({jsonrpc: '2.0', id: m.id, result}) + '\n'); } });
process.stdin.on('end', () => process.exit(0));
"""


# ── counting ─────────────────────────────────────────────────────────────────

def counter(path: str | None):
    """`(count(text), what it is)`."""
    if not path:
        return (lambda text: (len(text) + 3) // 4), "characters / 4 (an estimate; pass --tokenizer for a real count)"
    name = Path(path).name
    if name.endswith(".tiktoken"):
        import tiktoken
        ranks = {}
        for line in Path(path).read_bytes().splitlines():
            if line:
                token, rank = line.split()
                ranks[base64.b64decode(token)] = int(rank)
        enc = tiktoken.Encoding(
            name=name, mergeable_ranks=ranks, special_tokens={},
            pat_str=(r"(?i:'s|'t|'re|'ve|'m|'ll|'d)|[^\r\n\p{L}\p{N}]?\p{L}+|\p{N}| ?[^\s\p{L}\p{N}]+[\r\n]*"
                     r"|\s*[\r\n]+|\s+(?!\S)|\s+"))
        return (lambda text: len(enc.encode_ordinary(text))), f"{name} (tiktoken)"
    from tokenizers import Tokenizer
    tok = Tokenizer.from_file(path)
    return (lambda text: len(tok.encode(text, add_special_tokens=False).ids)), f"{name} (tokenizers)"


def measure(body: dict, count) -> dict:
    def text_of(content):
        if isinstance(content, str):
            return content
        return "\n".join(str(p.get("text") or "") for p in content or [] if isinstance(p, dict))
    messages = body.get("messages") or []
    tools = body.get("tools") or []
    said = sum(count(text_of(m.get("content"))) for m in messages)
    schemas = count(json.dumps(tools)) if tools else 0
    names = [(t.get("function") or {}).get("name") or "" for t in tools]
    return {"tokens": said + schemas, "messages": said, "schemas": schemas, "tools": len(tools),
            "browser_tools": sum(n.startswith("mcp__builtin_browser__") for n in names),
            "tool_names": names, "max_tokens": body.get("max_tokens"),
            "thinking_off": (body.get("chat_template_kwargs") or {}).get("enable_thinking") is False}


# ── one person's browser ─────────────────────────────────────────────────────

class Person:
    _open = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def __init__(self, base):
        self.base, self.cookies = base, {}

    def call(self, method, path, *, body=None, form=None, timeout=120):
        headers = {"Cookie": "; ".join(f"{k}={v}" for k, v in self.cookies.items())}
        data = None
        if form is not None:
            data = urllib.parse.urlencode(form).encode()
        elif body is not None:
            data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with self._open.open(req, timeout=timeout) as resp:
                for line in resp.headers.get_all("Set-Cookie") or []:
                    name, _, rest = line.partition("=")
                    self.cookies[name.strip()] = rest.split(";", 1)[0]
                return resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            raise SystemExit(f"{method} {path} answered {exc.code}: {exc.read().decode('utf-8', 'replace')[:400]}")

    def json(self, *a, **k):
        return json.loads(self.call(*a, **k) or "null")


class Install:
    """A throwaway Pantheon, running until `stop`."""

    def __init__(self, kind: str, port: int, model_port: int, keep_logs: str | None = None,
                 tool_calling: str = "auto"):
        self.kind, self.model_port, self.tool_calling = kind, model_port, tool_calling
        self.dir = Path(tempfile.mkdtemp(prefix=f"first-message-{kind}-"))
        self.base = f"http://127.0.0.1:{port}"
        self.keep_logs = keep_logs
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("PANTHEON_", "DATABASE_URL")) and "proxy" not in k.lower()}
        for sub in ("data", "home", "tmp", "node/@playwright/mcp"):
            (self.dir / sub).mkdir(parents=True)
        self.server_js = self.dir / "stand-in.js"
        self.server_js.write_text(_MCP_JS, encoding="utf-8")
        env.update(PANTHEON_DATA_DIR=str(self.dir / "data"), HOME=str(self.dir / "home"),
                   TMPDIR=str(self.dir / "tmp"), NO_PROXY="127.0.0.1,localhost",
                   DATABASE_URL=f"sqlite:///{self.dir / 'data' / 'app.db'}",
                   PANTHEON_NODE_MODULES=str(self.dir / "node"), ANONYMIZED_TELEMETRY="false")
        if kind == "plain":
            env["PANTHEON_DISABLE_MCP"] = "1"
        else:
            shutil.copy(self.server_js, self.dir / "node/@playwright/mcp/cli.js")
        self.log = open(self.dir / "app.log", "w", encoding="utf-8")
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(port)],
            cwd=ROOT, env=env, stdout=self.log, stderr=subprocess.STDOUT)
        try:
            self._first_day()
        except BaseException:
            self.stop()
            raise

    def _first_day(self):
        deadline = time.time() + 180
        while True:
            try:
                urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                    self.base + "/api/version", timeout=3).read()
                break
            except (OSError, http.client.HTTPException):
                if self.proc.poll() is not None or time.time() > deadline:
                    raise SystemExit("the app did not start; its log ends:\n"
                                     + (self.dir / "app.log").read_text(encoding="utf-8")[-3000:])
                time.sleep(0.5)
        admin, member = Person(self.base), Person(self.base)
        admin.call("POST", "/api/auth/setup", body={"username": "ada", "password": PASSWORD})
        admin.call("POST", "/api/auth/login", body={"username": "ada", "password": PASSWORD})
        admin.call("POST", "/api/auth/users", body={"username": "ben", "password": PASSWORD})
        member.call("POST", "/api/auth/login", body={"username": "ben", "password": PASSWORD})
        self.people = {"admin": admin, "member": member}
        for window in WINDOWS:
            admin.call("POST", "/api/model-endpoints", form={
                "name": f"stand-in {window}",
                "supports_tools": "true" if self.tool_calling == "native" else "",
                "base_url": f"http://127.0.0.1:{self.model_port}/{window}/v1"})
        rows = admin.json("GET", "/api/model-endpoints")
        rows = rows if isinstance(rows, list) else rows.get("endpoints") or []
        self.endpoints = {w: next(r["id"] for r in rows if r.get("name") == f"stand-in {w}") for w in WINDOWS}
        if self.kind == "loaded":
            self._a_year_later(admin)
            self._a_year_later(member, servers=False)
        if self.kind != "plain":
            self._wait_for_browser(admin)

    def _a_year_later(self, person, servers=True):
        for i in range(60):
            person.call("POST", "/api/memory/add", body={
                "category": "fact", "text": f"Fact {i}: " + f"on project number {i} the agreed supplier, "
                f"budget and review date were settled in meeting {i * 7} and written to folder {i}. " * 4})
        for i in range(40):
            person.call("POST", "/api/skills/add", body={
                "name": f"house-procedure-{i}", "description": f"How we do house procedure number {i}, end to end.",
                "when_to_use": f"When somebody asks for procedure {i}.", "status": "published",
                "procedure": [f"Open checklist {i}.", "Work through it.", "Report what changed."]})
        if not servers:
            return
        for i in range(5):
            person.call("POST", "/api/mcp/servers", form={
                "name": f"Tracker {i}", "transport": "stdio", "command": "node",
                "args": json.dumps([str(self.server_js), "--tools", f"tracker{i}:12"])})
        person.call("POST", "/api/presets/custom", body={
            "name": "House", "enabled": True, "temperature": 0.7, "max_tokens": 0,
            "system_prompt": "Always follow the house style. " + (
                "Write plainly, name the source of every figure, and never round a total. " * 60)})

    def _wait_for_browser(self, admin):
        for _ in range(120):
            if "mcp__builtin_browser__" in admin.call("GET", "/api/mcp/tools") or \
                    "browser_navigate" in admin.call("GET", "/api/mcp/tools"):
                return
            time.sleep(0.5)
        raise SystemExit("the stand-in browser server never connected")

    def ask(self, who, window, mode, turns, web=None):
        """Send a conversation; the main request of each turn, and the side ones."""
        person = self.people[who]
        made = person.json("POST", "/api/session", form={
            "name": "", "endpoint_id": self.endpoints[window], "model": f"stand-in-{window}",
            "skip_validation": "true"})
        sid = made.get("id") or made.get("session_id")
        web = (mode == "agent") if web is None else web
        out = []
        for text in turns:
            _Model.kept.clear()
            form = {"message": text, "session": sid, "mode": mode, "plan_mode": "false",
                    "allow_bash": "true" if mode == "agent" else "false", "use_rag": "false"}
            if mode == "agent":
                form["allow_web_search"] = "true" if web else "false"
            elif web:
                form["use_web"] = "true"
            if self.kind == "loaded" and who == "admin":
                form["preset_id"] = "custom"
            said = person.call("POST", "/api/chat_stream", form=form)
            time.sleep(0.4)       # the title is asked for after the reply
            kept = list(_Model.kept)
            main = next((b for b in kept if b.get("stream")), None)
            error = "" if main else next(
                (ln for ln in said.splitlines() if ln.startswith("data:") and "error" in ln), said[-200:])
            out.append({"text": text, "main": main, "side": [b for b in kept if b is not main], "error": error})
        return out

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(20)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(10)
        self.log.close()
        if self.keep_logs:
            Path(self.keep_logs).mkdir(parents=True, exist_ok=True)
            shutil.copy(self.dir / "app.log", Path(self.keep_logs) / f"{self.kind}.log")
        shutil.rmtree(self.dir, ignore_errors=True)


def shared_prefix(before: dict | None, now: dict | None) -> float | None:
    """How much of `now` a server that cached `before` need not read again. Tools
    are rendered ahead of the talk by the common chat templates, so they count first."""
    if not before or not now:
        return None
    def flat(body):
        return json.dumps(body.get("tools") or []) + "".join(
            "\n" + str(m.get("role")) + ":" + json.dumps(m.get("content")) for m in body.get("messages") or [])
    a, b = flat(before), flat(now)
    same = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
    return round(same / max(1, len(b)), 3)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--tokenizer", help="a tokenizer.json or *.tiktoken file")
    ap.add_argument("--json", help="write every row here")
    ap.add_argument("--port", type=int, default=7170, help="first of two free ports (default 7170)")
    ap.add_argument("--installs", default="plain,browser,loaded")
    ap.add_argument("--windows", default=",".join(WINDOWS))
    ap.add_argument("--people", default="admin,member")
    ap.add_argument("--modes", default="chat,agent")
    ap.add_argument("--tool-calling", choices=("auto", "native"), default="auto",
                    help="the endpoint's Tool calling setting; auto is what a new endpoint gets")
    ap.add_argument("--quick", action="store_true", help="32k window, admin, plain and browser installs only")
    ap.add_argument("--logs", help="keep each install's log in this folder")
    args = ap.parse_args()
    if args.quick:
        args.installs, args.windows, args.people = "plain,browser", "32k", "admin"
    installs, windows, people, modes = (
        [x.strip() for x in v.split(",") if x.strip()]
        for v in (args.installs, args.windows, args.people, args.modes))
    if any(k != "plain" for k in installs) and not shutil.which("node"):
        ap.error("the stand-in browser server needs node; use --installs plain")
    count, counted_with = counter(args.tokenizer)

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))   # stop the install on the way out
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", args.port)) == 0:
            ap.error(f"port {args.port} is in use; pick another with --port")
    model = ThreadingHTTPServer(("127.0.0.1", args.port + 1), _Model)
    threading.Thread(target=model.serve_forever, daemon=True).start()
    rows = []
    print(f"tokens counted with: {counted_with}\n")
    print(f"{'install':8} {'who':7} {'window':8} {'mode':6} {'message':32} "
          f"{'tokens':>7} {'talk':>6} {'tools':>12} {'side':>6}  fits  reused")
    try:
        for kind in installs:
            install = Install(kind, args.port, args.port + 1, args.logs, args.tool_calling)
            try:
                for who in people:
                    for window in windows:
                        for mode in modes:
                            for name, turns in MESSAGES.items():
                                before = None
                                for i, turn in enumerate(install.ask(who, window, mode, turns), 1):
                                    main_body = turn["main"]
                                    row = {"install": kind, "who": who, "window": window, "mode": mode,
                                           "message": name, "turn": i, "text": turn["text"],
                                           "error": turn["error"]}
                                    if main_body:
                                        row.update(measure(main_body, count))
                                        side = [measure(b, count)["tokens"] for b in turn["side"]]
                                        row.update(side_calls=len(side), side_tokens=sum(side),
                                                   reused=shared_prefix(before, main_body))
                                        size = WINDOWS[window]
                                        row["fits"] = None if not size else row["tokens"] + REPLY_ROOM <= size
                                    before = main_body
                                    rows.append(row)
                                    label = name if len(turns) == 1 else f"{i}/{len(turns)} {turn['text']}"
                                    head = f"{kind:8} {who:7} {window:8} {mode:6} {label[:32]:32} "
                                    if not main_body:
                                        print(head + "no request: " + turn["error"][:90], flush=True)
                                        continue
                                    tools = f"{row['schemas']} ({row['tools']})"
                                    fits = {True: "yes", False: "NO", None: "-"}[row["fits"]]
                                    reused = "" if row["reused"] is None else f"{row['reused']:.0%}"
                                    print(head + f"{row['tokens']:7} {row['messages']:6} {tools:>12} "
                                          f"{row['side_tokens']:6}  {fits:4}  {reused}", flush=True)
            finally:
                install.stop()
    finally:
        model.shutdown()
        if args.json:
            Path(args.json).write_text(json.dumps(
                {"counted_with": counted_with, "reply_room": REPLY_ROOM, "rows": rows}, indent=1),
                encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
