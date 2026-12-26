# SPDX-License-Identifier: AGPL-3.0-or-later
"""The real app over HTTP with a scripted model, for a message passed on to
Apollo (`src/apollo/passback.py`): the app boots out of process as it is run
(`python app.py`), a person signs in, and every turn, steer, answer and press
is the request the page makes.

The model is a stand-in for an OpenAI-compatible server. It answers the looks
from `reads` (a message's words, or a part of them, to `(first, second)`, and a
third when it isn't PLAIN), and every other request with `says`: a list of `(what the request holds, what
the model says)`, the first that fits. What it was asked is in `asked`.
"""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from src.apollo.passback import FIRST_LOOK, NAMED_LOOK, SECOND_LOOK, THIRD_LOOK

ROOT = Path(__file__).resolve().parents[2]
MODEL = "scripted-model"
USER, PASSWORD = "ada", "correct-horse-battery"


def _text(messages: List[Dict[str, Any]]) -> str:
    out = []
    for m in messages:
        c = m.get("content")
        out.append(c if isinstance(c, str) else json.dumps(c))
    return "\n".join(out)


class ScriptedModel:
    def __init__(self):
        self.reads: Dict[str, Tuple[str, str]] = {}
        self.says: List[Tuple[str, str]] = []
        self.asked: List[Dict[str, Any]] = []
        self.slow: Dict[str, float] = {}      # what a request holds: seconds each word takes
        self.look_delay = 0.0

    def looks(self) -> List[str]:
        return [_text(a["messages"]) for a in self.asked if a["look"]]

    def turns(self, holds: str = "") -> List[str]:
        return [_text(a["messages"]) for a in self.asked if not a["look"] and holds in _text(a["messages"])]

    def _answer(self, body) -> Tuple[str, float, bool]:
        text = _text(body.get("messages") or [])
        look = 0 if FIRST_LOOK[:60] in text else 1 if SECOND_LOOK[:60] in text else (
            2 if THIRD_LOOK[:60] in text else 3 if NAMED_LOOK[:60] in text else None)
        self.asked.append({"messages": body.get("messages") or [], "look": look is not None,
                           "tools": [t.get("function", {}).get("name") for t in body.get("tools") or []]})
        if look is not None:
            time.sleep(self.look_delay)
            said = text.rsplit("The message:\n", 1)[1]
            return next(((*r, *("PLAIN", "CALLS")[len(r) - 2:])[look] for words, r in self.reads.items() if words in said),
                        ("AGENT", "YES", "PLAIN", "CALLS")[look]), 0.0, True
        wait = next((s for words, s in self.slow.items() if words in text), 0.0)
        return next((s for words, s in self.says if words in text), "Noted."), wait, False

    def start(self) -> str:
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _json(self, obj):
                body = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self._json({"object": "list", "data": [{"id": MODEL, "object": "model", "context_length": 65536}]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)) or b"{}")
                said, wait, _ = owner._answer(body)
                usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
                if not body.get("stream"):
                    return self._json({"id": "x", "object": "chat.completion", "model": MODEL, "usage": usage,
                                       "choices": [{"index": 0, "finish_reason": "stop",
                                                    "message": {"role": "assistant", "content": said}}]})
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("connection", "close")
                self.end_headers()
                try:
                    for word in said.split(" "):
                        chunk = {"id": "x", "object": "chat.completion.chunk", "model": MODEL,
                                 "choices": [{"index": 0, "delta": {"content": word + " "}, "finish_reason": None}]}
                        self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                        self.wfile.flush()
                        time.sleep(wait)
                    end = {"id": "x", "object": "chat.completion.chunk", "model": MODEL, "usage": usage,
                           "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
                    self.wfile.write(f"data: {json.dumps(end)}\n\ndata: [DONE]\n\n".encode())
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass
                self.close_connection = True

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._srv.daemon_threads = True
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{self._srv.server_address[1]}/v1"

    def stop(self):
        self._srv.shutdown()
        self._srv.server_close()


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class App:
    """The app, a person signed in to it, and their model."""

    def __init__(self, data: Path):
        self.data = data
        self.model = ScriptedModel()
        self.model_url = self.model.start()
        self.proc: Optional[subprocess.Popen] = None
        self.port = _port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.http = httpx.Client(base_url=self.url, timeout=60)

    def boot(self) -> "App":
        env = dict(os.environ, PANTHEON_DATA_DIR=str(self.data), PANTHEON_DISABLE_MCP="1",
                   DATABASE_URL=f"sqlite:///{self.data / 'app.db'}", APP_PORT=str(self.port), APP_BIND="127.0.0.1")
        self.log = open(self.data / "app.log", "a", encoding="utf-8")
        self.proc = subprocess.Popen([sys.executable, "app.py"], cwd=ROOT, env=env, stdout=self.log,
                                     stderr=subprocess.STDOUT, start_new_session=True)
        end = time.monotonic() + 180
        while True:
            assert self.proc.poll() is None, (self.data / "app.log").read_text(encoding="utf-8")[-4000:]
            try:
                if self.http.get("/login").status_code == 200:
                    return self
            except httpx.HTTPError:
                pass
            assert time.monotonic() < end, "the app did not answer within 180 s"
            time.sleep(0.4)

    def halt(self, how=signal.SIGTERM):
        try:
            os.killpg(self.proc.pid, how)
            self.proc.wait(timeout=20)
        except ProcessLookupError:
            pass
        except subprocess.TimeoutExpired:
            os.killpg(self.proc.pid, signal.SIGKILL)
        self.log.close()

    def stop(self):
        self.halt()
        self.model.stop()

    def sign_in(self) -> "App":
        creds = {"username": USER, "password": PASSWORD}
        self.http.post("/api/auth/setup", json=creds)
        r = self.http.post("/api/auth/login", json={**creds, "remember": True})
        assert r.status_code == 200, r.text
        r = self.http.post("/api/model-endpoints", data={"name": "scripted", "base_url": self.model_url})
        assert r.status_code == 200, r.text
        self.apollo = self.http.get("/api/assistant/session").json()["session_id"]
        self.on_model(self.apollo)
        return self

    # ── what the page does ──

    def on_model(self, sid: str) -> None:
        r = self.http.patch(f"/api/session/{sid}", data={"model": MODEL, "endpoint_url": self.model_url})
        assert r.status_code == 200, r.text

    def chat(self, name: str = "a chat") -> str:
        r = self.http.post("/api/session", data={"name": name, "endpoint_url": self.model_url, "model": MODEL})
        assert r.status_code == 200, r.text
        return r.json()["id"]

    def say(self, sid: str, words: str, **form) -> List[Any]:
        """One turn, as the composer sends it: the events of its stream."""
        data = {"message": words, "session": sid, "mode": "agent", "allow_bash": "false", **form}
        with self.http.stream("POST", "/api/chat_stream", data=data) as r:
            assert r.status_code == 200, r.read()
            return events(r.iter_lines())

    def saying(self, sid: str, words: str, **form):
        """The same, in the background: `(thread, events)`."""
        out: List[Any] = []
        t = threading.Thread(target=lambda: out.extend(self.say(sid, words, **form)), daemon=True)
        t.start()
        return t, out

    def history(self, sid: str) -> List[Dict[str, Any]]:
        r = self.http.get(f"/api/history/{sid}", params={"limit": 80})
        assert r.status_code == 200, r.text
        return r.json()["history"]

    def lines(self, sid: str) -> List[Tuple[str, str]]:
        return [(m["role"], m["content"]) for m in self.history(sid)]

    def until(self, what, seconds: float = 25.0):
        end = time.monotonic() + seconds
        while True:
            got = what()
            if got:
                return got
            assert time.monotonic() < end, "it did not happen in time"
            time.sleep(0.15)

    def sql(self, statement: str, *values) -> None:
        """A row as a run would have left it."""
        import sqlite3
        db = sqlite3.connect(self.data / "app.db", timeout=20)
        with db:
            db.execute(statement, values)
        db.close()

    def quiet(self, sid: str) -> None:
        self.until(lambda: self.http.get(f"/api/chat/resume/{sid}").status_code == 404 or not self.http.get(
            f"/api/chat/stream_status/{sid}").json().get("status") == "streaming")

    def press(self, pid: str, what: str) -> Dict[str, Any]:
        r = self.http.post(f"/api/apollo/passbacks/{pid}/{what}")
        assert r.status_code == 200, r.text
        return r.json()

    def state(self, pid: str) -> Dict[str, Any]:
        return self.http.get("/api/apollo/passbacks", params={"ids": pid}).json()["passbacks"][0]


def events(lines) -> List[Any]:
    out = []
    for line in lines:
        if line.startswith("data: "):
            data = line[6:].strip()
            out.append("[DONE]" if data == "[DONE]" else json.loads(data))
    return out


def note(evs) -> Optional[Dict[str, Any]]:
    return next((e for e in evs if isinstance(e, dict) and e.get("type") == "apollo_passback"), None)


def said(evs) -> str:
    return "".join(e["delta"] for e in evs if isinstance(e, dict) and "delta" in e and not e.get("thinking"))
