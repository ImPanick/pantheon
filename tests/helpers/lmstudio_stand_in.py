# SPDX-License-Identifier: AGPL-3.0-or-later
"""A stand-in LM Studio (0.4 and later) on one GPU, for the tests that measure
what Pantheon's model calls do to the model a person is chatting with.

What it copies from the real server, because the tests turn on it:

  * **One model fits.** Loading another evicts the one loaded (LM Studio's
    just-in-time loading with *auto-evict*, its default), and a load takes
    `load_s` seconds, during which nothing answers.
  * **One request at a time.** A second request waits for the first.
  * **Its lists**: the native `GET /api/v1/models` (`key`, `size_bytes`,
    `loaded_instances`), which `src/model_swap.py` reads, the OpenAI-style
    `GET /v1/models`, and `POST /api/v1/models/unload`.

Every request is recorded in `calls` (model, the first words of its system
prompt, when it started and ended) and every load in `loads`, so a test can say
which model was asked for what and how often the chat's model was put back.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Dict, List, Optional


class LMStudio:
    def __init__(self, models: Dict[str, int], *, loaded: str = "", load_s: float = 0.0,
                 gen_s: float = 0.0, answer: Optional[Callable[[str, list], str]] = None):
        self.sizes = dict(models)
        self.loaded = loaded
        self.load_s = load_s
        self.gen_s = gen_s
        self.answer = answer or (lambda model, messages: "Fine.")
        self.calls: List[dict] = []
        self.loads: List[str] = []
        self._gpu = threading.Lock()
        self._t0 = time.monotonic()
        self._srv: Optional[ThreadingHTTPServer] = None

    # ── the server's state ───────────────────────────────────────────────
    def now(self) -> float:
        return round(time.monotonic() - self._t0, 2)

    def _ensure_loaded(self, model: str) -> None:
        if self.loaded == model:
            return
        if self.load_s:
            time.sleep(self.load_s)
        self.loaded = model
        self.loads.append(model)

    # ── HTTP ─────────────────────────────────────────────────────────────
    def start(self) -> str:
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, obj, status=200):
                b = json.dumps(obj).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                if self.path.startswith("/api/v1/models"):
                    return self._json({"models": [
                        {"key": k, "type": "llm", "size_bytes": s,
                         "loaded_instances": [{"id": k}] if owner.loaded == k else []}
                        for k, s in owner.sizes.items()]})
                if self.path.startswith("/v1/models"):
                    return self._json({"object": "list",
                                       "data": [{"id": k, "object": "model"} for k in owner.sizes]})
                self._json({"error": "not found"}, 404)

            def do_POST(self):
                n = int(self.headers.get("content-length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                if self.path.startswith("/api/v1/models/unload"):
                    if owner.loaded == body.get("instance_id"):
                        owner.loaded = ""
                    return self._json({"ok": True})
                model = str(body.get("model") or "")
                messages = body.get("messages") or []
                system = next((str(m.get("content") or "") for m in messages
                               if m.get("role") == "system"), "")
                row = {"model": model, "system": system[:60], "asked": owner.now()}
                owner.calls.append(row)
                with owner._gpu:
                    row["started"] = owner.now()
                    owner._ensure_loaded(model)
                    if owner.gen_s:
                        time.sleep(owner.gen_s)
                    text = owner.answer(model, messages)
                    row["ended"] = owner.now()
                if body.get("stream"):
                    self.send_response(200)
                    self.send_header("content-type", "text/event-stream")
                    self.end_headers()
                    chunk = {"id": "x", "object": "chat.completion.chunk", "model": model,
                             "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}]}
                    end = {"id": "x", "object": "chat.completion.chunk", "model": model,
                           "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\ndata: {json.dumps(end)}\n\n"
                                     "data: [DONE]\n\n".encode())
                    return
                self._json({"id": "x", "object": "chat.completion", "model": model,
                            "choices": [{"index": 0, "finish_reason": "stop",
                                         "message": {"role": "assistant", "content": text}}],
                            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}})

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{self._srv.server_address[1]}"

    def stop(self) -> None:
        if self._srv:
            self._srv.shutdown()
            self._srv.server_close()
