# SPDX-License-Identifier: AGPL-3.0-or-later
"""A stand-in OpenAI-compatible model that streams a long markdown answer at a
local model's pace, for the tests that measure what the page does while a reply
streams in (`tests/test_the_shell_keeps_up_in_a_browser.py`).

`tokens` words are sent one delta each, `delay` seconds apart (the default,
16 ms, is ~60 tokens a second: a 7900 XTX on a mid-size model). The answer has
what a real one has: paragraphs with bold, inline code and links, a list every
40 words and a fenced code block every 120. A request that does not stream (a
title, a summary) is answered at once with one word.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import List, Optional

MODEL = "stream-model"
_WORDS = ("Here is some **bold** text and `code` with a [link](https://example.com) "
          "and more words to read through.").split(" ")


def answer_words(tokens: int) -> List[str]:
    out = []
    for i in range(tokens):
        if i % 120 == 60:
            out.append("\n\n```python\ndef area(w, h):\n    return w * h\n\nprint(area(2, 3))\n```\n\n")
        elif i % 40 == 39:
            out.append("\n\n- a list item\n- another item\n\n")
        else:
            out.append(_WORDS[i % len(_WORDS)] + " ")
    return out


class StreamingModel:
    def __init__(self, tokens: int = 600, delay: float = 0.016):
        self.tokens = tokens
        self.delay = delay
        self.streams = 0
        self._srv: Optional[ThreadingHTTPServer] = None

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
                self._json({"object": "list", "data": [{"id": MODEL, "object": "model",
                                                         "context_length": 32768}]})

            def do_POST(self):
                n = int(self.headers.get("content-length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                if not body.get("stream"):
                    return self._json({"id": "x", "object": "chat.completion", "model": MODEL,
                                       "choices": [{"index": 0, "finish_reason": "stop",
                                                    "message": {"role": "assistant", "content": "Probe"}}],
                                       "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}})
                owner.streams += 1
                self.send_response(200)
                self.send_header("content-type", "text/event-stream")
                self.send_header("connection", "close")
                self.end_headers()
                for word in answer_words(owner.tokens):
                    chunk = {"id": "x", "object": "chat.completion.chunk", "model": MODEL,
                             "choices": [{"index": 0, "delta": {"content": word}, "finish_reason": None}]}
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                    self.wfile.flush()
                    time.sleep(owner.delay)
                end = {"id": "x", "object": "chat.completion.chunk", "model": MODEL,
                       "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
                self.wfile.write(f"data: {json.dumps(end)}\n\ndata: [DONE]\n\n".encode())
                self.wfile.flush()
                self.close_connection = True

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()
        return f"http://127.0.0.1:{self._srv.server_address[1]}"

    def stop(self) -> None:
        if self._srv:
            self._srv.shutdown()
            self._srv.server_close()
