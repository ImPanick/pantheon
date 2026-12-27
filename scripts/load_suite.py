#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""How many people can use one Pantheon server at once, and what gives way first.

Starts the app the way the container does (`Dockerfile`'s command: one plain
uvicorn process; `docker/entrypoint.sh`'s `setup.py` first; SQLite as
`docker-compose.yml` sets it) on a folder of its own that it deletes, makes an
account for each person, and steps the number of people up:

    python scripts/load_suite.py --out load.json
    python scripts/load_suite.py --steps 1,10,50 --kinds api
    python scripts/load_suite.py --url http://pantheon.lan:7000 --admin you \\
        --password-file pw.txt --model-host 192.168.1.20

The model is a stand-in this script runs as a process of its own (`--as-model`).
It speaks the OpenAI API with a first-token delay, a speed and a reply length
that are settings, so what is measured is Pantheon and not a model. Every reply
it gives can be written out again from its reference alone, so a reply is
counted as whole only when the browser's end and the saved chat both hold it
word for word.

What a person does here is what a browser was recorded doing (`PAGE_OPEN`,
`AFTER_REPLY`, `POLLS`): sign in, open the page, then over and over read
something else for a moment and send a message, with the page's own polls running
all along. There is no push channel to hold open: an open Pantheon tab that is
doing nothing asks again on a timer, so that is what an idle connection is here.

Two kinds of endpoint, measured apart because they fail apart:

  * `api`: an endpoint that takes many requests at once. Pantheon sends every
    turn straight on, so the ladder finds where *Pantheon* gives way.
  * `local`: one GPU. Pantheon sends such an endpoint one request at a time on
    purpose (`src.llm_core._local_model_slot`), so people wait for each other's
    replies long before Pantheon is busy. Each person sends one message; the
    time the model spent on somebody else is reported as waiting in line, and
    kept out of the time Pantheon added.

Whether the server **carries N people** is decided by `CARRIES` below, written
before anything was run. The printed table and the JSON say which line failed.

Against a server you name (`--url`) it makes accounts called `load-…` and one
endpoint, and removes them at the end. Sign-ins there are paced to the server's
own limit (15 a minute for one address), which is never raised: 100 people take
seven minutes to come in. On its own server each person has an address of their
own (127.1.x.y), as people on a network do; that needs Linux.

Standard library only.
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import datetime
import getpass
import gzip
import json
import math
import os
import platform
import random
import re
import secrets
import shutil
import signal
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]

# ── what "carries N people" means ───────────────────────────────────────────
#: (key in a step's result, the most it may be, how the table says it).
CARRIES: List[Tuple[str, float, str]] = [
    ("failed_requests", 0, "no request failed"),
    ("bad_replies", 0, "every reply arrived whole and was saved"),
    ("db_locked", 0, "no 'database is locked'"),
    ("first_word_added_p95", 1.0, "Pantheon adds under 1 s to the first word (p95)"),
    ("chat_list_p95", 1.0, "the chat list answers in under 1 s (p95)"),
    ("sign_in_p95", 2.0, "signing in takes under 2 s (p95)"),
    ("page_open_p95", 3.0, "the page has its chats in under 3 s (p95)"),
    ("stalled_share", 0.01, "at most 1 reply in 100 stops for over 1 s midway"),
]

#: A gap this long between two words, beyond the model's own, is a stall.
STALL_S = 1.0

# ── what the page asks for, as Chromium recorded it against this tree ───────
#: After `GET /`: every request the page makes on its own as it opens. The
#: first wave is asked for together, the rest as the page's modules arrive.
PAGE_OPEN = [
    "/api/version", "/api/sessions", "/api/prefs/theme", "/api/img/mode",
    "/api/prefs/custom-themes", "/api/auth/settings", "/api/prefs/reactions_enabled",
    "/api/tools", "/api/notifications?unread=true", "/api/calendar/calendars",
    "/api/workstation/watchers", "/api/default-chat", "/api/auth/status",
    "/api/auth/features", "/api/prefs/conversation", "/api/upload/context-budget",
    "/api/presets/templates", "/api/chat/agent-limits", "/api/research/active",
    "/api/presets", "/api/stt/stats", "/api/skills", "/api/skills/collections",
    "/api/fonts/custom", "/api/tts/stats", "/api/prefs/keybinds",
    "/api/boards/dates?start={start}&end={end}",
    "/api/calendar/events?start={start}&end={end}", "/api/workstation/status",
    "/api/memory", "/api/skills", "/api/documents/library?limit=1",
    "/api/email/pending", "/api/notes", "/api/research/library?sort=recent&limit=20",
    "/api/boards", "/api/skills/slash-catalog", "/api/prefs",
    "/api/skills/audit-all/status", "/api/notes/shared", "/api/research/resumable",
    "/api/tasks/notifications", "/api/document-folders/plans",
    "/api/workflows/waiting", "/api/tasks/waiting", "/api/email/urgency-state",
    "/api/email/unread-state?folder=INBOX", "/api/email/accounts",
    "/api/models?background=false", "/api/assistant/settings", "/api/apollo/spaces",
]
#: Opening one chat.
OPEN_CHAT = [
    "/api/history/{sid}?limit=24", "/api/session/{sid}/approval-mode",
    "/api/session/{sid}/context?mode=chat", "/api/tool-approval-grants/{sid}",
    "/api/research/status/{sid}", "/api/chat/stream_status/{sid}",
]
#: What an open page asks again on a timer: (method, path, every so many seconds).
POLLS = [
    ("POST", "/api/activity/heartbeat", 15), ("GET", "/api/workstation/watchers", 15),
    ("GET", "/api/research/active", 20), ("GET", "/api/tasks/notifications", 30),
    ("GET", "/api/notifications?unread=true", 60), ("GET", "/api/boards", 60),
    ("GET", "/api/email/unread-state?folder=INBOX", 60), ("GET", "/api/email/urgency-state", 60),
    ("GET", "/api/email/pending", 60),
]
#: And while it shows the start screen, before the first message.
START_SCREEN = [("GET", path, 60) for path in (
    "/api/default-chat", "/api/workstation/status", "/api/memory", "/api/skills", "/api/documents/library?limit=1")]
#: Side trips between two messages, each a list of requests made one after another.
SIDE_TRIPS = {
    "chat list": ["/api/sessions"],
    "notes": ["/api/notes", "/api/notes/shared"],
    "boards": ["/api/boards"],
    "scroll": [],   # an older chat of the person's own, a page at a time
}

QUESTIONS = ["Why do tides come twice a day", "What should I cook with leeks and rice",
             "Explain what a hash table is", "How do I prune an old apple tree",
             "Give me three names for a small boat", "What makes bread rise"]
TOOL_QUESTION = "What is on my notes list right now?"
WORDS = ("the sea moves because water answers a pull and every shore keeps its own time while "
         "small boats wait for depth over sand that was dry an hour ago and nobody hurries it").split()
_REF = re.compile(r"\(ref ([0-9a-f]{12})\)")


def reply_for(ref: str, words: int) -> List[str]:
    """The stand-in's whole reply to `ref`, a word at a time."""
    rng = random.Random(ref)
    return [f"Reply {ref}: "] + [rng.choice(WORDS) + " " for _ in range(max(words - 2, 1))] + [f"end-{ref}"]


# ── the stand-in model ──────────────────────────────────────────────────────

async def serve_model(args) -> None:
    """An OpenAI-shaped model with fixed timing. `GET /calls` gives what it did."""
    calls: List[Dict[str, Any]] = []
    busy = {"now": 0, "most": 0, "left": time.monotonic()}

    async def pace(began: float, n: int) -> None:
        await asyncio.sleep(max(0.0, began + n / args.speed - time.monotonic()))

    async def answer(body: Dict[str, Any], w: asyncio.StreamWriter) -> None:
        messages = body.get("messages") or []
        ref, after = "", 0   # `after`: how many messages follow the person's last one
        for i in range(len(messages) - 1, -1, -1):
            found = _REF.findall(json.dumps(messages[i].get("content"))) if messages[i].get("role") == "user" else []
            if found:
                ref, after = found[-1], len(messages) - 1 - i
                break
        call = {"ref": ref, "main": bool(body.get("stream")), "came": time.time(), "tool": False,
                "first": None, "done": None, "gap": 0.0, "size": len(json.dumps(body))}
        calls.append(call)
        busy["now"] += 1
        busy["most"] = max(busy["most"], busy["now"])
        try:
            await asyncio.sleep(args.first_token)
            if not body.get("stream"):
                await asyncio.sleep(args.side_words / args.speed)
                call["first"] = call["done"] = time.time()
                send_json(w, {"id": "x", "object": "chat.completion", "model": "load-model", "choices": [
                    {"index": 0, "message": {"role": "assistant", "content": "Tides and small boats"},
                     "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 40, "completion_tokens": 5, "total_tokens": 45}})
                return
            names = [(t.get("function") or t).get("name") for t in body.get("tools") or []]
            call["tool"] = args.tools and "manage_notes" in names and after == 0
            w.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n")

            def event(delta, why=None, **more):
                data = {"id": "x", "object": "chat.completion.chunk", "model": "load-model",
                        "choices": [{"index": 0, "delta": delta, "finish_reason": why}], **more}
                line = f"data: {json.dumps(data)}\n\n".encode()
                w.write(b"%x\r\n%s\r\n" % (len(line), line))
            if call["tool"]:
                call["first"] = time.time()
                event({"role": "assistant", "tool_calls": [{"index": 0, "id": "call_" + ref, "type": "function", "function": {
                    "name": "manage_notes", "arguments": '{"action": "list"}'}}]})
                event({}, "tool_calls")
            else:
                began, last = time.monotonic(), None
                for n, word in enumerate(reply_for(ref, args.words)):
                    await pace(began, n)
                    now = time.time()
                    call["first"] = call["first"] or now
                    call["gap"] = max(call["gap"], now - (last or now))
                    last = now
                    event({"content": word})
                    await w.drain()
                event({}, "stop", usage={"prompt_tokens": 900, "completion_tokens": args.words,
                                         "total_tokens": 900 + args.words})
            w.write(b"e\r\ndata: [DONE]\n\n\r\n0\r\n\r\n")
            await w.drain()
            call["done"] = time.time()
        finally:
            call["done"] = call["done"] or time.time()
            busy["now"] -= 1
            busy["left"] = time.monotonic()

    def send_json(w, data, status="200 OK"):
        raw = json.dumps(data).encode()
        w.write(f"HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {len(raw)}\r\n\r\n".encode() + raw)

    async def serve(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
        try:
            while True:
                head = (await r.readuntil(b"\r\n\r\n")).decode("latin-1").split("\r\n")
                method, path = head[0].split(" ")[:2]
                size = next((int(h.split(":", 1)[1]) for h in head if h.lower().startswith("content-length:")), 0)
                raw = await r.readexactly(size) if size else b""
                if path.endswith("/models"):
                    send_json(w, {"object": "list", "data": [{"id": "load-model", "object": "model"}]})
                elif path == "/calls":
                    send_json(w, {"calls": [c for c in calls if c["done"]], "most_at_once": busy["most"]})
                    calls[:], busy["most"] = [c for c in calls if not c["done"]], busy["now"]
                elif path == "/busy":
                    send_json(w, {"idle_for": 0 if busy["now"] else time.monotonic() - busy["left"]})
                elif method == "POST" and path.endswith("/chat/completions"):
                    await answer(json.loads(raw or b"{}"), w)
                else:
                    send_json(w, {"error": "not here"}, "404 Not Found")
                await w.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass   # the other end hung up
        finally:
            w.close()

    server = await asyncio.start_server(serve, args.model_bind, args.model_port)
    async with server:
        await server.serve_forever()


# ── a small HTTP client: one person's browser ───────────────────────────────

class CannotStart(Exception):
    """The run cannot begin, or go on; the text says why."""


class Failed(Exception):
    """A request that did not get its answer; the text is its kind."""


class Browser:
    """One person's connections: six at most, kept open and used again, cookies kept."""

    def __init__(self, base: str, address: Optional[str] = None):
        url = urllib.parse.urlsplit(base)
        self.host, self.tls = url.hostname, url.scheme == "https"
        self.port = url.port or (443 if self.tls else 80)
        self.root, self.address = url.path.rstrip("/"), address
        self.cookies: Dict[str, str] = {}
        self.idle: List[Tuple[asyncio.StreamReader, asyncio.StreamWriter]] = []
        self.slots = asyncio.Semaphore(6)

    async def _connect(self):
        return await asyncio.open_connection(
            self.host, self.port, ssl=ssl.create_default_context() if self.tls else None,
            local_addr=(self.address, 0) if self.address else None, limit=2 ** 22)

    async def _send(self, method: str, path: str, body: bytes, kind: str):
        """The answer's status, headers and connection. A kept connection the
        server closed meanwhile is replaced once, as a browser does."""
        head = [f"{method} {self.root}{path} HTTP/1.1", f"Host: {self.host}:{self.port}", "Accept-Encoding: gzip",
                "User-Agent: pantheon-load-suite", f"Content-Length: {len(body)}"]
        if kind:
            head.append(f"Content-Type: {kind}")
        if self.cookies:
            head.append("Cookie: " + "; ".join(f"{k}={v}" for k, v in self.cookies.items()))
        raw = ("\r\n".join(head) + "\r\n\r\n").encode() + body
        while True:
            kept = bool(self.idle)
            r, w = self.idle.pop() if kept else await self._connect()
            try:
                if kept and r.at_eof():
                    raise ConnectionResetError
                w.write(raw)
                await w.drain()
                lines = (await r.readuntil(b"\r\n\r\n")).decode("latin-1").split("\r\n")
            except (ConnectionError, asyncio.IncompleteReadError) as exc:
                w.close()
                if kept and not getattr(exc, "partial", b""):
                    continue
                raise
            except BaseException:
                w.close()
                raise
            headers: Dict[str, str] = {}
            for line in lines[1:]:
                name, _, value = line.partition(":")
                name = name.strip().lower()
                if name == "set-cookie":
                    key, _, val = value.strip().split(";")[0].partition("=")
                    self.cookies[key] = val
                elif name:
                    headers[name] = value.strip()
            return int(lines[0].split(" ")[1]), headers, r, w

    @staticmethod
    async def _chunks(r: asyncio.StreamReader, headers: Dict[str, str]):
        if headers.get("transfer-encoding", "").lower() == "chunked":
            while True:
                size = int((await r.readuntil(b"\r\n")).split(b";")[0], 16)
                data = await r.readexactly(size + 2)
                if not size:
                    return
                yield data[:-2]
        elif int(headers.get("content-length", 0)):
            yield await r.readexactly(int(headers["content-length"]))

    async def ask(self, method: str, path: str, data: Any = None, form: bool = False,
                  timeout: float = 60.0) -> Tuple[int, bytes]:
        body, kind = b"", ""
        if data is not None:
            body = (urllib.parse.urlencode(data) if form else json.dumps(data)).encode()
            kind = "application/x-www-form-urlencoded" if form else "application/json"
        try:
            async with self.slots, asyncio.timeout(timeout):
                status, headers, r, w = await self._send(method, path, body, kind)
                try:
                    out = b"".join([c async for c in self._chunks(r, headers)])
                except BaseException:
                    w.close()
                    raise
                self._keep(headers, r, w)
        except TimeoutError:
            raise Failed(f"no answer in {timeout:.0f} s") from None
        except (OSError, asyncio.IncompleteReadError) as exc:
            raise Failed(type(exc).__name__) from None
        return status, gzip.decompress(out) if headers.get("content-encoding") == "gzip" and out else out

    async def stream(self, path: str, data: Optional[Dict[str, str]], quiet: float = 60.0):
        """`(when, event)` for each server-sent event. Fails when the line goes
        quiet: Pantheon says something every ten seconds while a reply waits."""
        w = None
        try:
            async with asyncio.timeout(quiet):
                status, headers, r, w = await self._send(
                    "POST" if data else "GET", path, urllib.parse.urlencode(data or {}).encode(),
                    "application/x-www-form-urlencoded" if data else "")
            if status != 200:
                async with asyncio.timeout(quiet):
                    said = b"".join([c async for c in self._chunks(r, headers)])
                raise Failed(f"HTTP {status} {said[:120].decode(errors='replace')}")
            rest, chunks = b"", self._chunks(r, headers)
            while True:
                try:
                    async with asyncio.timeout(quiet):
                        rest += await anext(chunks)
                except StopAsyncIteration:
                    break
                now = time.time()
                *events, rest = rest.split(b"\n\n")
                for event in events:
                    yield now, event
            self._keep(headers, r, w)
            w = None
        except TimeoutError:
            raise Failed(f"stream quiet for {quiet:.0f} s") from None
        except (OSError, asyncio.IncompleteReadError) as exc:
            raise Failed("stream cut: " + type(exc).__name__) from None
        finally:
            if w:
                w.close()

    def _keep(self, headers, r, w) -> None:
        if headers.get("connection", "").lower() == "close" or len(self.idle) >= 6:
            w.close()
        else:
            self.idle.append((r, w))

    def close(self) -> None:
        for _, w in self.idle:
            w.close()
        self.idle.clear()


# ── what one step saw ───────────────────────────────────────────────────────

def percentile(values: List[float], share: float) -> Optional[float]:
    """Nearest rank: a value that was measured, never one between two."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(math.ceil(share * len(ordered)) - 1, 0)]


def spread(values: List[float]) -> Dict[str, Any]:
    return {"n": len(values), **{f"p{int(q * 100)}": round(v, 4) if (v := percentile(values, q)) is not None else None
                                 for q in (0.5, 0.95, 0.99)}, "most": round(max(values), 4) if values else None}


def waited_in_line(start: float, end: float, others: List[Tuple[float, float]]) -> float:
    """How much of start..end the model spent on other calls."""
    total, reached = 0.0, start
    for a, b in sorted(others):
        a, b = max(a, reached), min(b, end)
        if b > a:
            total, reached = total + b - a, b
    return total


class Step:
    def __init__(self, people: int, kind: str):
        self.people, self.kind = people, kind
        self.times: Dict[str, List[float]] = collections.defaultdict(list)
        self.errors: collections.Counter = collections.Counter()
        self.requests = 0
        self.turns: List[Dict[str, Any]] = []
        self.samples: List[Dict[str, float]] = []
        self.probe: List[float] = []
        self.driver_lag: List[float] = []
        self.began = time.time()
        self.busy_until = self.began

    def result(self, calls: List[Dict[str, Any]], log: Dict[str, Any]) -> Dict[str, Any]:
        by_ref: Dict[str, List[Dict[str, Any]]] = collections.defaultdict(list)
        for call in calls:
            by_ref[call["ref"]].append(call)
        spans = [(c["came"], c["done"], c) for c in calls]
        added, line, stalls, model_calls = [], [], 0, []
        why: collections.Counter = collections.Counter()
        for turn in self.turns:
            mine = by_ref.get(turn["ref"], [])
            main = sorted((c for c in mine if c["main"]), key=lambda c: c["came"])
            model_calls.append(len(mine))
            if turn["error"]:
                why[turn["error"]] += 1
            elif not turn["whole"]:
                why["reply arrived in pieces missing"] += 1
            elif not turn["saved"]:
                why["reply not saved as it was sent"] += 1
            if turn["first"] and main:
                model = sum((c["done"] if c["tool"] else c["first"]) - c["came"] for c in main)
                waited = 0.0
                if self.kind == "local":
                    others = [(a, b) for a, b, c in spans if not any(c is m for m in main)]
                    waited = waited_in_line(turn["sent"], main[-1]["came"], others)
                    line.append(waited)
                added.append(max(turn["first"] - turn["sent"] - model - waited, 0.0))
                if turn["gap"] > STALL_S + main[-1]["gap"]:
                    stalls += 1
        took = max(self.busy_until - self.began, 0.001)
        app = [s["cpu"] for s in self.samples if "cpu" in s]
        out: Dict[str, Any] = {
            "people": self.people, "kind": self.kind, "seconds": round(took, 1),
            "requests": self.requests, "requests_per_second": round(self.requests / took, 1),
            "failed_requests": sum(self.errors.values()), "errors": dict(self.errors.most_common()),
            "replies": len(self.turns), "replies_per_minute": round(60 * len(self.turns) / took, 1),
            "bad_replies": sum(why.values()), "bad_replies_why": dict(why),
            "stalled": stalls, "stalled_share": round(stalls / max(len(self.turns), 1), 4),
            "first_word_added": spread(added), "waited_in_line": spread(line),
            "model_calls_per_message": round(sum(model_calls) / max(len(model_calls), 1), 1),
            "times": {k: spread(v) for k, v in sorted(self.times.items())},
            "server_answers": spread(self.probe), "driver_lag": spread(self.driver_lag),
            "app": {"cpu_cores_mean": round(sum(app) / len(app), 2), "cpu_cores_most": round(max(app), 2),
                    "memory_mb_most": round(max(s["memory"] for s in self.samples) / 1e6),
                    "open_files_most": max(int(s["files"]) for s in self.samples),
                    "threads_most": max(int(s["threads"]) for s in self.samples)} if app else None,
            **log,
        }
        for key, name in (("chat_list_p95", "chat list"), ("sign_in_p95", "sign in"), ("page_open_p95", "page open")):
            out[key] = (out["times"].get(name) or {}).get("p95")
        out["first_word_added_p95"] = out["first_word_added"]["p95"]
        out["misses"] = [f"{words}: {out[key]}" for key, most, words in CARRIES
                         if out.get(key) is not None and out[key] > most]
        out["holds"] = not out["misses"]
        return out


class Watch:
    """The app process and its children, from /proc, once a second."""

    def __init__(self, pid: Optional[int]):
        self.pid = pid if pid and Path(f"/proc/{pid}/stat").exists() else None
        self.last: Optional[Tuple[float, float]] = None

    def _tree(self) -> List[int]:
        out, todo = [], [self.pid]
        while todo:
            pid = todo.pop()
            out.append(pid)
            for kids in Path(f"/proc/{pid}/task").glob("*/children"):
                try:
                    todo += [int(k) for k in kids.read_text().split()]
                except OSError:
                    continue   # that thread ended while it was being read
        return out

    def look(self) -> Optional[Dict[str, float]]:
        if not self.pid:
            return None
        ticks = memory = 0.0
        try:
            for pid in self._tree():
                parts = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
                ticks += int(parts[11]) + int(parts[12])
                memory += int(parts[21]) * os.sysconf("SC_PAGE_SIZE")
                threads = int(parts[17]) if pid == self.pid else threads   # noqa: F821 — the app is read first
            files = len(os.listdir(f"/proc/{self.pid}/fd"))
        except OSError:
            return None
        now, cpu = time.monotonic(), ticks / os.sysconf("SC_CLK_TCK")
        before, self.last = self.last, (now, cpu)
        seen = {"memory": memory, "files": files, "threads": threads}
        if before and now > before[0]:
            seen["cpu"] = max(cpu - before[1], 0) / (now - before[0])
        return seen


# ── a person ────────────────────────────────────────────────────────────────

class Person:
    def __init__(self, world: "World", n: int):
        self.world, self.n = world, n
        self.name, self.password = f"{world.prefix}{n:03d}", secrets.token_urlsafe(18)
        self.rng = random.Random(f"{world.args.seed}:{n}")
        address = f"127.1.{n // 250}.{n % 250 + 1}" if world.own_addresses else None
        self.web = Browser(world.url, address)
        self.chats: List[str] = []       # older ones, to scroll
        self.chat: Optional[str] = None  # the one being written in
        self.sent_here = 0
        self.sending = False

    async def ask(self, label: str, method: str, path: str, data: Any = None, form: bool = False) -> Optional[bytes]:
        """One request, timed and counted in the step it began in."""
        step = self.world.step
        step.requests += 1
        began = time.perf_counter()
        where = re.sub(r"[0-9a-f-]{32,36}", "{id}", path.split("?")[0])
        try:
            status, body = await self.web.ask(method, path, data, form)
        except Failed as failed:
            step.errors[f"{method} {where}: {failed}"] += 1
            return None
        step.times[label].append(time.perf_counter() - began)
        if status >= 400:
            step.errors[f"{method} {where}: HTTP {status}"] += 1
            return None
        return body

    async def sign_in(self) -> bool:
        await self.world.pace_sign_in()
        return await self.ask("sign in", "POST", "/api/auth/login",
                              {"username": self.name, "password": self.password}) is not None

    async def open_page(self) -> None:
        """`GET /`, then what the page asks for, six at a time like a browser. On a
        first visit its files come before that; afterwards the browser has them."""
        step, began = self.world.step, time.perf_counter()
        first_visit = self.rng.random() < self.world.args.first_visits
        await self.ask("page", "GET", "/")
        kind = "page open"
        if first_visit:
            kind = "first visit"
            await asyncio.gather(*(self.ask("page's files", "GET", f) for f in self.world.static))
        today = datetime.date.today()
        dates = {"start": today - datetime.timedelta(30), "end": today + datetime.timedelta(16)}

        async def one(path: str) -> None:
            label = "chat list" if path == "/api/sessions" else "page's own requests"
            got = await self.ask(label, "GET", path.format(**dates))
            if path == "/api/sessions" and got is not None:
                step.times[kind].append(time.perf_counter() - began)
        await asyncio.gather(*(one(p) for p in PAGE_OPEN))
        step.times["page settled"].append(time.perf_counter() - began)

    async def polls(self) -> None:
        async def one(method: str, path: str, every: float, at_start: bool = False) -> None:
            await asyncio.sleep(self.rng.random() * every)
            while not (at_start and self.chat):
                await self.ask("polls", method, path, {"idle": True} if method == "POST" else None)
                await asyncio.sleep(every)
        await asyncio.gather(*(one(*p) for p in POLLS), *(one(*p, True) for p in START_SCREEN))

    async def side_trip(self) -> None:
        trip = self.rng.choice(list(SIDE_TRIPS))
        for path in SIDE_TRIPS[trip]:
            await self.ask(trip, "GET", path)
        if trip == "scroll" and self.chats:
            sid = self.rng.choice(self.chats)
            await asyncio.gather(*(self.ask("open a chat", "GET", p.format(sid=sid)) for p in OPEN_CHAT))
            for offset in (12, 0):
                await self.ask("scroll", "GET", f"/api/history/{sid}?limit=12&offset={offset}")

    async def new_chat(self, name: str = "New chat") -> Optional[str]:
        end = self.world.endpoint
        got = await self.ask("new chat", "POST", "/api/session", {
            "name": name, "endpoint_url": end["url"], "model": "load-model",
            "skip_validation": "true", "endpoint_id": end["id"]}, form=True)
        return json.loads(got)["id"] if got else None

    async def send(self) -> None:
        """Send a message, read the reply to its end, then ask what the page asks."""
        step, args = self.world.step, self.world.args
        if self.chat is None or self.sent_here >= args.messages_a_chat:
            self.chat, self.sent_here = await self.new_chat(), 0
        if not self.chat:
            return
        self.sent_here += 1
        sid, ref = self.chat, f"{self.rng.getrandbits(48):012x}"
        tool = self.rng.random() < args.tool_share
        text = f"{TOOL_QUESTION if tool else self.rng.choice(QUESTIONS)} (ref {ref})"
        end = self.world.endpoint
        turn = {"ref": ref, "sid": sid, "sent": time.time(), "first": None, "gap": 0.0, "error": "", "whole": False,
                "saved": False, "tool": tool, "who": self}
        step.turns.append(turn)
        step.requests += 1
        said, last, over, watcher = [], None, False, None
        self.sending = True
        try:
            async with asyncio.timeout(args.longest_reply):
                async for now, event in self.web.stream("/api/chat_stream", {
                        "message": text, "session": sid, "selected_model": "load-model",
                        "selected_endpoint_url": end["url"], "selected_endpoint_id": end["id"],
                        "mode": "agent" if tool else "chat", "plan_mode": "false", "allow_bash": "false",
                        "use_rag": "false"}):
                    if event.startswith(b"event: error"):
                        raise Failed("error event: " + event[13:140].decode(errors="replace"))
                    if not event.startswith(b"data: "):
                        continue
                    if event == b"data: [DONE]":
                        over = True
                        continue
                    data = json.loads(event[6:])
                    if data.get("delta") and not data.get("thinking"):
                        if last:
                            turn["gap"] = max(turn["gap"], now - last)
                        elif self.rng.random() < args.second_screen:
                            watcher = asyncio.create_task(self.watch_too(sid, ref))
                        turn["first"], last = turn["first"] or now, now
                        said.append(data["delta"])
        except Failed as failed:
            turn["error"] = str(failed)
        except TimeoutError:
            turn["error"] = f"no whole reply in {args.longest_reply:.0f} s"
        finally:
            self.sending = False
        turn["whole"] = over and "".join(said).strip() == "".join(reply_for(ref, args.words)).strip()
        step.times["whole reply"].append(time.time() - turn["sent"])
        if watcher and not await watcher and not turn["error"]:
            turn["error"] = "the second screen did not get the whole reply"
        if not turn["error"]:
            await asyncio.gather(
                self.ask("after a reply", "GET", f"/api/session/{sid}/context?mode=chat"),
                self.ask("after a reply", "POST", "/api/chat/next-step", {"session_id": sid})
                if args.next_step else asyncio.sleep(0),
                self.ask("chat list", "GET", "/api/sessions"))

    async def watch_too(self, sid: str, ref: str) -> bool:
        """The same chat open on another screen: it reads the same reply."""
        said = []
        try:
            async with asyncio.timeout(self.world.args.longest_reply):
                async for _, event in self.web.stream(f"/api/chat/resume/{sid}", None):
                    if event.startswith(b"data: {"):
                        data = json.loads(event[6:])
                        if data.get("delta") and not data.get("thinking"):
                            said.append(data["delta"])
        except (Failed, TimeoutError):
            return False
        return "".join(said).strip() == "".join(reply_for(ref, self.world.args.words)).strip()

    async def live(self, comes_in: float, once: bool) -> None:
        """Arrive if new, then use Pantheon until the step says to stop."""
        world = self.world
        await asyncio.sleep(comes_in)
        if self not in world.here:
            if not self.web.cookies and not await self.sign_in():
                return
            await self.open_page()
            world.here[self] = asyncio.create_task(self.polls())
            if not self.sent_here:
                await asyncio.sleep(self.rng.random() * world.args.think / 2)
        while not world.stop.is_set():
            if once:
                return await self.send()
            for do in (self.side_trip, self.send):
                try:
                    await asyncio.wait_for(world.stop.wait(), world.args.think / 2 * (0.5 + self.rng.random()))
                    return
                except TimeoutError:
                    await do()


# ── the whole run ───────────────────────────────────────────────────────────

class World:
    def __init__(self, args):
        self.args = args
        self.spawned = not args.url
        self.url = args.url.rstrip("/") if args.url else f"http://127.0.0.1:{args.port}"
        self.own_addresses = self.spawned and sys.platform.startswith("linux")
        self.prefix = f"load-{secrets.token_hex(2)}-"
        self.here: Dict[Person, asyncio.Task] = {}
        self.stop = asyncio.Event()
        self.step = Step(0, "setup")
        self.people: List[Person] = []
        self.static: List[str] = []
        self.endpoints: Dict[str, Dict[str, str]] = {}
        self.endpoint: Dict[str, str] = {}
        self.app: Optional[subprocess.Popen] = None
        self.model: Optional[subprocess.Popen] = None
        self.folder: Optional[Path] = None
        self.log_path: Optional[Path] = Path(args.log) if args.log else None
        self.log_at = 0
        self.pid = args.pid
        self.next_sign_in = 0.0
        self.admin = Browser(self.url)
        self.model_at = Browser(f"http://127.0.0.1:{args.model_port}")
        self.notes: List[str] = []

    # ---- starting things ----
    def start_model(self) -> None:
        a = self.args
        self.model = subprocess.Popen([
            sys.executable, str(Path(__file__).resolve()), "--as-model", "--model-port", str(a.model_port),
            "--model-bind", a.model_bind, "--first-token", str(a.first_token), "--speed", str(a.speed),
            "--words", str(a.words), "--side-words", str(a.side_words)] + (["--no-tools"] if a.tool_share <= 0 else []))

    def start_app(self) -> None:
        self.folder = Path(tempfile.mkdtemp(prefix="pantheon-load-"))
        data = self.folder / "data"
        for sub in ("data", "home"):
            (self.folder / sub).mkdir()
        self.admin_name, self.admin_password = "admin", secrets.token_urlsafe(18)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PANTHEON_", "DATABASE_URL", "OPENAI", "LLM_"))}
        env.update(PANTHEON_DATA_DIR=str(data), HOME=str(self.folder / "home"), AUTH_ENABLED="true",
                   DATABASE_URL=self.args.database_url or f"sqlite:///{data}/app.db",
                   PANTHEON_ADMIN_USER=self.admin_name, PANTHEON_ADMIN_PASSWORD=self.admin_password,
                   NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost")
        self.log_path = self.folder / "app.log"
        with open(self.log_path, "wb") as log:
            subprocess.run([sys.executable, "setup.py"], cwd=ROOT, env=env, stdout=log, stderr=log, check=True,
                           stdin=subprocess.DEVNULL)
            self.app = subprocess.Popen([sys.executable, "-m", "uvicorn", "app:app", "--host", "127.0.0.1",
                                         "--port", str(self.args.port)], cwd=ROOT, env=env, stdout=log, stderr=log)
        self.pid = self.app.pid

    async def ready(self) -> None:
        for _ in range(180):
            try:
                if json.loads((await self.admin.ask("GET", "/api/ready"))[1]).get("ready"):
                    return
            except (Failed, ValueError):
                pass   # not up yet
            if self.app and self.app.poll() is not None:
                break
            await asyncio.sleep(1)
        raise CannotStart(f"{self.url} did not become ready." + (f" Its log: {self.log_path}" if self.log_path else ""))

    async def as_admin(self, method: str, path: str, data: Any = None, form: bool = False) -> Any:
        status, body = await self.admin.ask(method, path, data, form)
        if status >= 400:
            raise CannotStart(f"{method} {path} answered {status}: {body[:300].decode(errors='replace')}")
        return json.loads(body or b"{}")

    async def pace_sign_in(self) -> None:
        """Inside the server's sign-in limit when everyone shares one address."""
        if self.own_addresses:
            return
        now = time.monotonic()
        at = max(self.next_sign_in, now)
        self.next_sign_in = at + 4.3
        await asyncio.sleep(at - now)

    async def prepare(self) -> None:
        a = self.args
        if not self.spawned:
            self.admin_name = a.admin
            self.admin_password = Path(a.password_file).read_text().splitlines()[0] if a.password_file else (
                getpass.getpass(f"Password for {a.admin}: "))
        await self.pace_sign_in()
        await self.as_admin("POST", "/api/auth/login", {"username": self.admin_name, "password": self.admin_password})
        host = a.model_host or "127.0.0.1"
        for n, kind in enumerate(a.kinds):
            # Two addresses for one stand-in, so that each kind is an endpoint of its own.
            base = f"http://{host}:{a.model_port}/load-{kind}/v1"
            got = await self.as_admin("POST", "/api/model-endpoints", {
                "name": f"Load suite, {kind}", "base_url": base, "endpoint_kind": kind, "api_key": "none"}, form=True)
            if not got.get("online"):
                raise CannotStart(f"Pantheon cannot reach the stand-in model at {base}. Say where it can with --model-host.")
            self.endpoints[kind] = {"id": got["id"], "url": base + "/chat/completions"}
        self.endpoint = self.endpoints[a.kinds[0]]
        gate = asyncio.Semaphore(4)

        async def make(p: Person) -> None:
            async with gate:
                await self.as_admin("POST", "/api/auth/users", {"username": p.name, "password": p.password})
                if not await p.sign_in():
                    raise CannotStart(f"{p.name} could not sign in: {dict(self.step.errors)}")
                for c in range(a.chats):
                    sid = await p.new_chat(f"Older chat {c + 1}")
                    said = [{"role": ("user", "assistant")[i % 2],
                             "content": " ".join(p.rng.choice(WORDS) for _ in range((12, 120)[i % 2]))} for i in range(24)]
                    await p.ask("add messages", "POST", f"/api/session/{sid}/inject_messages", {"messages": said})
                    p.chats.append(sid)
                for c in range(a.notes):
                    await p.ask("setup", "POST", "/api/notes", {"title": f"Note {c + 1}", "content": "Leeks, rice, a lemon"})
                await p.ask("setup", "POST", "/api/boards", {"name": "Garden"})
                p.web.close()
                if self.own_addresses:
                    p.web.cookies.clear()   # signs in again when it arrives
        await asyncio.gather(*(make(p) for p in self.people))
        if self.folder and a.memories:
            # Written as the file they all share: through the app, each one would rewrite it.
            rng, now, path = random.Random(a.seed), int(time.time()), self.folder / "data" / "memory.json"
            path.write_text(json.dumps(json.loads(path.read_text()) + [
                {"id": secrets.token_hex(16), "text": " ".join(rng.choice(WORDS) for _ in range(14)), "source": "auto",
                 "timestamp": now - rng.randrange(10 ** 7), "category": "fact", "owner": p.name}
                for p in self.people for _ in range(a.memories)]))
        if self.step.errors:
            raise CannotStart(f"Setting up failed: {dict(self.step.errors)}")
        self.static = await self.page_files()

    async def page_files(self) -> List[str]:
        """Every file the page loads, followed from its HTML through its modules."""
        async def text(path: str) -> str:
            status, body = await self.people[0].web.ask("GET", path)
            return body.decode(errors="replace") if status == 200 else ""
        await self.people[0].sign_in()
        page, seen, todo = await text("/"), [], []
        todo = re.findall(r"""(?:src|href)=["'](/static/[^"']+\.(?:js|css|mjs|woff2|svg|png)[^"']*)""", page)
        while todo:
            path = todo.pop(0).replace("&amp;", "&")
            if path in seen:
                continue
            seen.append(path)
            if re.search(r"\.m?js(\?|$)", path):
                for found in re.findall(r"""^\s*(?:import|export)\b[^;'"()]*["']((?:\.{1,2}/|/static/)[^"']+\.m?js[^"']*)["']""", await text(path), re.M):
                    todo.append(urllib.parse.urljoin(path, found))
        self.people[0].web.close()
        self.people[0].web.cookies.clear()
        return seen

    # ---- one step ----
    def read_log(self) -> Dict[str, Any]:
        """What the app's own log said since the last step."""
        if not self.log_path or not self.log_path.exists():
            return {"db_locked": None, "log_errors": None}
        with open(self.log_path, "rb") as f:
            f.seek(self.log_at)
            new = f.read().decode(errors="replace")
            self.log_at = f.tell()
        lines = collections.Counter(re.sub(r"[0-9a-f]{8,}[0-9a-f-]*|\d+", "#", line.split(" - ", 1)[-1])[:200]
                                    for line in new.splitlines() if re.search(r" - (ERROR|CRITICAL) - |^\w*Error\b", line))
        return {"db_locked": len(re.findall(r"database (?:table )?is locked", new)), "log_errors": dict(lines.most_common(8))}

    async def watch_step(self, step: Step) -> None:
        watch, probe, n = Watch(self.pid), Browser(self.url), 0
        while True:
            began = time.perf_counter()
            try:
                await probe.ask("GET", "/api/health", timeout=30)
                step.probe.append(time.perf_counter() - began)
            except Failed as failed:
                step.errors[f"GET /api/health: {failed}"] += 1
            due = time.perf_counter() + 0.25
            await asyncio.sleep(0.25)
            step.driver_lag.append(time.perf_counter() - due)
            n += 1
            if n % 4 == 0 and (seen := watch.look()):
                step.samples.append(seen)

    async def run_step(self, people: int, kind: str) -> Dict[str, Any]:
        a, once = self.args, kind == "local"
        self.endpoint = self.endpoints[kind]
        self.stop.clear()
        self.read_log()
        await self.model_at.ask("GET", "/calls")
        step = self.step = Step(people, kind)
        watching = asyncio.create_task(self.watch_step(step))
        crowd = self.people[:people]
        for p in [p for p in self.here if p not in crowd]:
            self.here.pop(p).cancel()
        new = [p for p in crowd if p not in self.here]
        comes_in = {p: n * a.arrive_every for n, p in enumerate(new)}
        spy = self.profile(f"{kind}-{people}", len(new) * a.arrive_every + a.steady)
        lives = [asyncio.create_task(p.live(comes_in.get(p, 0.0), once)) for p in crowd]
        if once:
            await asyncio.wait(lives, timeout=a.longest_reply)
        else:
            await asyncio.wait(lives, timeout=len(new) * a.arrive_every + a.steady)
            step.busy_until = time.time()
            self.stop.set()
            await asyncio.wait(lives, timeout=a.longest_reply)
        if once:
            step.busy_until = time.time()
        for task in lives:
            if not task.done():
                task.cancel()
            elif task.exception():
                raise task.exception()
        watching.cancel()
        if spy:
            await asyncio.to_thread(spy.wait)
        quiet = self.step = Step(people, "checking")   # what follows is this script's, not a person's
        await self.model_quiet()
        await self.check_saved(step)
        calls = json.loads((await self.model_at.ask("GET", "/calls"))[1])
        out = step.result(calls["calls"], self.read_log())
        out["model_at_once_most"] = calls["most_at_once"]
        if quiet.errors:
            out["checking_errors"] = dict(quiet.errors)
        return out

    async def model_quiet(self) -> None:
        """Let what follows a reply (its title, tags, memories) finish."""
        until = time.monotonic() + 90
        while time.monotonic() < until:
            if json.loads((await self.model_at.ask("GET", "/busy"))[1])["idle_for"] >= self.args.rest:
                return
            await asyncio.sleep(0.5)

    async def check_saved(self, step: Step) -> None:
        """Read every chat back and look for each reply, word for word."""
        wanted: Dict[str, List[Dict[str, Any]]] = collections.defaultdict(list)
        gate = asyncio.Semaphore(8)
        for turn in step.turns:
            wanted[turn["sid"]].append(turn)

        async def one(sid: str, turns: List[Dict[str, Any]]) -> None:
            async with gate:
                got = await turns[0]["who"].ask("checking", "GET", f"/api/history/{sid}?limit=100")
            kept = {str(m.get("content")).strip() for m in json.loads(got)["history"]} if got else set()
            for turn in turns:
                turn["saved"] = "".join(reply_for(turn["ref"], self.args.words)).strip() in kept
        await asyncio.gather(*(one(s, t) for s, t in wanted.items()))

    def everybody_leaves(self) -> None:
        for p, polls in self.here.items():
            polls.cancel()
            p.web.close()
            p.chat, p.sent_here = None, 0
            if self.own_addresses:
                p.web.cookies.clear()
        self.here.clear()

    # ---- a profile, when py-spy is there ----
    def profile(self, name: str, lasts: float) -> Optional[subprocess.Popen]:
        if not self.args.profile or not self.pid:
            return None
        out = Path(self.args.profile)
        out.mkdir(parents=True, exist_ok=True)
        return subprocess.Popen([self.args.py_spy, "record", "--pid", str(self.pid), "--rate", "50", "--threads",
                                 "--gil", "--duration", str(int(lasts)), "--format", "raw",
                                 "--output", str(out / f"{name}.txt")], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # ---- the end ----
    async def finish(self) -> None:
        self.everybody_leaves()
        if not self.spawned and not self.args.keep:
            for end in self.endpoints.values():
                await self.admin.ask("DELETE", f"/api/model-endpoints/{end['id']}")
            for p in self.people:
                try:
                    status, _ = await self.admin.ask("DELETE", "/api/auth/users", {"username": p.name})
                except Failed as failed:
                    status = str(failed)
                if status != 200:
                    self.notes.append(f"{p.name} was not removed ({status})")
        for child in (self.app, self.model):
            if child and child.poll() is None:
                child.send_signal(signal.SIGTERM)
                try:
                    await asyncio.to_thread(child.wait, 20)
                except subprocess.TimeoutExpired:
                    child.kill()
        if self.folder:
            if self.args.keep:
                self.notes.append(f"kept: {self.folder}")
            else:
                shutil.rmtree(self.folder, ignore_errors=True)


def hot(path: Path, most: int = 12) -> List[Tuple[str, float]]:
    """From a py-spy file: the functions the interpreter lock was held under,
    as a share of all samples. A stack counts each function once."""
    under: collections.Counter = collections.Counter()
    total = 0
    for line in path.read_text().splitlines():
        stack, _, n = line.rpartition(" ")
        if not n.isdigit():
            continue
        total += int(n)
        for frame in {f for f in stack.split(";") if str(ROOT) in f or re.search(r"\((app|src|routes|core|services)[/.]", f)}:
            under[frame] += int(n)
    return [(f, round(n / total, 3)) for f, n in under.most_common(most)] if total else []


# ── saying it ───────────────────────────────────────────────────────────────

def machine() -> Dict[str, Any]:
    def text(path: str, pattern: str) -> Optional[str]:
        try:
            found = re.search(pattern, Path(path).read_text())
        except OSError:
            return None
        return found[1].strip() if found else None

    def git(*args: str) -> Optional[str]:
        try:
            return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            return None
    memory = text("/proc/meminfo", r"MemTotal:\s+(\d+)")
    return {"system": platform.platform(), "processor": text("/proc/cpuinfo", r"model name\s*:\s*(.+)") or platform.processor(),
            "cores": os.cpu_count(), "memory_gb": round(int(memory) / 1048576, 1) if memory else None,
            "python": platform.python_version(), "commit": git("rev-parse", "HEAD"),
            "changed_files": len((git("status", "--porcelain", "--untracked-files=no") or "").splitlines()),
            "load_before": [round(v, 2) for v in os.getloadavg()] if hasattr(os, "getloadavg") else None}


def seconds(value: Optional[float]) -> str:
    return "-" if value is None else f"{value * 1000:.0f} ms" if value < 1 else f"{value:.1f} s"


def table(report: Dict[str, Any]) -> str:
    out = []
    for kind in dict.fromkeys(s["kind"] for s in report["steps"]):
        steps = [s for s in report["steps"] if s["kind"] == kind]
        rows = [["people", *(str(s["people"]) for s in steps)],
                ["holds", *("yes" if s["holds"] else "NO" for s in steps)],
                ["requests (per second)", *(f"{s['requests']} ({s['requests_per_second']:.0f})" for s in steps)],
                ["failed requests", *(str(s["failed_requests"]) for s in steps)],
                ["replies (not whole or not saved)", *(f"{s['replies']} ({s['bad_replies']})" for s in steps)],
                ["replies that stalled", *(str(s["stalled"]) for s in steps)]]
        for name, get in (
                ("added to first word", lambda s: s["first_word_added"]), ("sign in", lambda s: s["times"].get("sign in")),
                ("page open, chats shown", lambda s: s["times"].get("page open")),
                ("page open, first visit", lambda s: s["times"].get("first visit")),
                ("page settled", lambda s: s["times"].get("page settled")),
                ("chat list", lambda s: s["times"].get("chat list")), ("open a chat", lambda s: s["times"].get("open a chat")),
                ("notes", lambda s: s["times"].get("notes")), ("polls", lambda s: s["times"].get("polls")),
                ("/api/health", lambda s: s["server_answers"])):
            rows.append([name + " p50/p95/p99", *(
                " / ".join(seconds(v[q]) for q in ("p50", "p95", "p99")) if (v := get(s)) and v["n"] else "-" for s in steps)])
        if kind == "local":
            rows.append(["waited in line p50/p95/most", *(
                " / ".join(seconds(s["waited_in_line"][q]) for q in ("p50", "p95", "most")) for s in steps)])
        rows += [["model calls at once, most", *(str(s["model_at_once_most"]) for s in steps)],
                 ["app: cores mean/most", *(f"{s['app']['cpu_cores_mean']} / {s['app']['cpu_cores_most']}" if s["app"] else "-" for s in steps)],
                 ["app: memory, open files", *(f"{s['app']['memory_mb_most']} MB, {s['app']['open_files_most']}" if s["app"] else "-" for s in steps)],
                 ["database locked", *("-" if s["db_locked"] is None else str(s["db_locked"]) for s in steps)],
                 ["this script late by p99", *(seconds(s["driver_lag"]["p99"]) for s in steps)]]
        wide = [max(len(r[i]) for r in rows) for i in range(len(steps) + 1)]
        out.append({"api": "Endpoint that takes many requests at once", "local": "One local model, one request at a time"}[kind])
        out += ["  ".join(c.ljust(w) for c, w in zip(r, wide)).rstrip() for r in rows]
        for s in steps:
            out += [f"  {s['people']}: {m}" for m in s["misses"]]
            out += [f"  {s['people']}: {n} x {e}" for e, n in list({**s["errors"], **s["bad_replies_why"]}.items())[:6]]
        out.append(report["verdict"][kind])
        out.append("")
    return "\n".join(out)


def verdict(steps: List[Dict[str, Any]], kind: str) -> str:
    """The highest step up to which every step held."""
    held, broke = 0, None
    for s in (s for s in steps if s["kind"] == kind):
        if not s["holds"]:
            broke = s
            break
        held = s["people"]
    what = f"Carries {held} people." if held else "Does not carry the first step."
    if kind == "local":
        what = what[:-1] + ", who wait for the one model in turn."
    return what + (f" At {broke['people']} it misses: " + "; ".join(broke["misses"]) + "." if broke else
                   " Every step held, so the limit is above the last one.")


async def run(args) -> int:
    world = World(args)
    report: Dict[str, Any] = {"made": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                              "machine": machine(), "target": args.url or "its own, started as the container starts it",
                              "settings": {k: v for k, v in vars(args).items() if k not in ("password_file", "admin", "as_model")},
                              "carries_when": [w for _, _, w in CARRIES], "steps": [], "notes": world.notes}
    steps = {"api": args.steps, "local": args.local_steps}
    began = time.monotonic()
    try:
        most = max(max(steps[k]) for k in args.kinds)
        world.people = [Person(world, n) for n in range(most)]
        world.start_model()
        if world.spawned:
            world.start_app()
        await world.ready()
        if world.log_path and world.log_path.exists() and "No fastembed lane" in world.log_path.read_text(errors="replace"):
            world.notes.append("No embedding model on this machine: searching memories by meaning was off, so its cost is not in here.")
        print(f"Making {most} accounts…", flush=True)
        await world.prepare()
        report["setup"] = {k: spread(v) for k, v in world.step.times.items()}
        print(f"[{time.monotonic() - began:5.0f} s] ready", flush=True)
        if world.spawned:
            world.log_at = 0
        for kind in args.kinds:
            for people in steps[kind]:
                got = await world.run_step(people, kind)
                report["steps"].append(got)
                print(f"[{time.monotonic() - began:5.0f} s] {kind} {people}: {'holds' if got['holds'] else 'MISSES ' + '; '.join(got['misses'])}", flush=True)
                if args.profile and (file := Path(args.profile) / f"{kind}-{people}.txt").exists():
                    got["interpreter_time_under"] = hot(file)
                if got["errors"] and sum(got["errors"].values()) > got["requests"] / 2:
                    world.notes.append(f"Stopped the {kind} steps at {people}: most requests failed.")
                    break
            world.everybody_leaves()
        report["verdict"] = {k: verdict(report["steps"], k) for k in args.kinds}
    finally:
        await world.finish()
    report["took_seconds"] = round(time.monotonic() - began)
    if args.out:
        Path(args.out).write_text(json.dumps(report, indent=2, default=str) + "\n")
    m = report["machine"]
    print(f"\n{m['processor']}, {m['cores']} cores, {m['memory_gb']} GB; load before {m['load_before']}; commit "
          f"{(m['commit'] or '?')[:12]}{' + changes' if m['changed_files'] else ''}; seed {args.seed}\n"
          f"Each person thinks about {args.think:.0f} s between messages; the model takes {args.first_token} s to its first word "
          f"and writes {args.words} words at {args.speed:.0f} a second.\n"
          "Carries N people means: " + "; ".join(report["carries_when"]) + ".\n")
    print(table(report))
    for note in world.notes:
        print("Note:", note)
    return 0


def numbers(text: str) -> List[int]:
    return sorted({int(n) for n in text.split(",") if int(n) > 0})


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    p.add_argument("--steps", type=numbers, default="1,5,10,25,50,100,200", help="people at once, on the api endpoint")
    p.add_argument("--local-steps", type=numbers, default="1,5,10,25", help="people at once, on the one local model")
    p.add_argument("--kinds", type=lambda t: [k for k in ("local", "api") if k in t.split(",")], default="local,api")
    p.add_argument("--arrive-every", type=float, default=1.0, help="a newcomer signs in and opens the page every so many seconds")
    p.add_argument("--steady", type=float, default=60, help="seconds a step goes on after the last one came in")
    p.add_argument("--think", type=float, default=30, help="seconds a person takes between a reply and the next message, on average")
    p.add_argument("--first-visits", type=float, default=0.1, help="share of page openings with nothing cached, which fetch every file")
    p.add_argument("--tool-share", type=float, default=0.2, help="share of messages sent in agent mode, where the model calls a tool first")
    p.add_argument("--second-screen", type=float, default=0.1, help="share of replies also read from a second screen")
    p.add_argument("--messages-a-chat", type=int, default=5)
    p.add_argument("--chats", type=int, default=6, help="older chats each person has, 24 messages in each")
    p.add_argument("--memories", type=int, default=30, help="memories each person has (its own server only)")
    p.add_argument("--notes", type=int, default=5, help="notes each person has")
    p.add_argument("--no-next-step", dest="next_step", action="store_false", help="leave out the page's request for a suggested next message")
    p.add_argument("--longest-reply", type=float, default=600, help="seconds after which a reply counts as lost")
    p.add_argument("--rest", type=float, default=2, help="seconds the model must be idle before the next step")
    p.add_argument("--first-token", type=float, default=0.4, help="the model's seconds to its first word")
    p.add_argument("--speed", type=float, default=40, help="the model's words a second")
    p.add_argument("--words", type=int, default=160, help="words in a reply")
    p.add_argument("--side-words", type=int, default=12, help="words in the short answers behind a reply (its title, tags, memories)")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--out", help="write everything measured to this JSON file")
    p.add_argument("--port", type=int, default=7180)
    p.add_argument("--database-url", help="a database for its own server, in place of a new SQLite file; it must be empty")
    p.add_argument("--keep", action="store_true", help="leave what it made in place")
    p.add_argument("--profile", metavar="FOLDER", help="sample the app with py-spy during each step")
    p.add_argument("--py-spy", default="py-spy")
    p.add_argument("--url", help="measure this running Pantheon instead of starting one")
    p.add_argument("--admin", default="admin")
    p.add_argument("--password-file")
    p.add_argument("--pid", type=int, help="with --url: the app's process on this machine, to read its memory and processor time")
    p.add_argument("--log", help="with --url: the app's log file, to count what it reported")
    p.add_argument("--as-model", action="store_true", help="only run the stand-in model")
    p.add_argument("--model-port", type=int, default=7181)
    p.add_argument("--model-bind", default="127.0.0.1", help="the address the stand-in model listens on")
    p.add_argument("--model-host", help="with --url: this machine as that Pantheon reaches it")
    p.add_argument("--no-tools", dest="tools", action="store_false", help=argparse.SUPPRESS)
    args = p.parse_args()
    try:
        return asyncio.run(serve_model(args) if args.as_model else run(args)) or 0
    except CannotStart as why:
        print(why, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
