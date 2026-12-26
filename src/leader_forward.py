# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2463`. A request about tasks goes to the copy of Pantheon that runs them.

With more than one copy on one database, one of them holds the duties lease
and runs the scheduled tasks and workflows (`src/leader.py`). What a running
task is doing lives in that copy's memory: which tasks are running, the stop
switch for each, the question a workflow step is waiting on, the card a run
is parked behind, and the live documents of the Code window (`B2569`). A
person's browser is sent to whichever copy serves them,
so *Run now*, *Stop*, the answer to a workflow's question, or the list of
what is waiting would reach a copy that knows none of it.

So on a copy that does not hold the lease, a request under one of the paths in
`FORWARDED` is passed, as it came, to the copy that does, and its answer is
passed back as it comes, streamed. The person's own sign-in travels with it
(`B2462` shares sign-ins between copies), so the copy that runs the tasks
checks who is asking exactly as it would for a request sent to it directly.

Not forwarded:
  * anything on SQLite, where there is one copy;
  * a request made by Pantheon's own agent over its loopback door (the
    internal tool header), which is vouched for only on the copy that made
    it; it is answered where the agent runs;
  * a request another copy already forwarded: if the lease moved on the way,
    the answer is a 503 that says to try again, not a second hop.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Optional

logger = logging.getLogger(__name__)

#: The paths only the copy running the tasks can answer.
FORWARDED = (
    re.compile(r"^/api/tasks(?:/|$)"),
    re.compile(r"^/api/workflows(?:/|$)"),
    re.compile(r"^/api/apollo/tasks(?:/|$)"),
    re.compile(r"^/api/assistant/run(?:/|$)"),
    re.compile(r"^/api/agents/[^/]+/try/?$"),
    # `B2569`: the live documents of the Code window are kept by the same copy,
    # so every editor of a file meets in one document (`src/code_live.py`).
    re.compile(r"^/api/code/live/"),
)

#: Set on a request one copy passes to another, naming the copy that passed it.
FORWARDED_BY = "x-pantheon-forwarded-by"

# Hop-by-hop headers (RFC 9110 §7.6.1), never passed on in either direction;
# `content-length` is set again by whoever writes the body.
_HOP = frozenset({
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "transfer-encoding", "upgrade", "content-length",
})

CONNECT_TIMEOUT = 5.0


def needs_the_leader(path: str) -> bool:
    return any(p.match(path) for p in FORWARDED)


async def _say(send, status: int, detail: str, retry_after: Optional[int] = None) -> None:
    body = json.dumps({"detail": detail}).encode()
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
    if retry_after is not None:
        headers.append((b"retry-after", str(retry_after).encode()))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


class ForwardToTheLeader:
    """Pure ASGI, so a streamed answer streams through."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http" or not self._should_forward(scope):
            return await self.app(scope, receive, send)
        from src import leader
        headers = {k.decode("latin-1").lower(): v.decode("latin-1")
                   for k, v in scope.get("headers") or []}
        if FORWARDED_BY in headers:
            return await _say(send, 503, "The copy of Pantheon running tasks changed just now. "
                                         "Try again in a few seconds.", retry_after=2)
        address = leader.leader_address()
        if not address:
            return await _say(send, 503, "No copy of Pantheon is running tasks right now. "
                                         "Try again in a few seconds.", retry_after=5)
        await self._forward(scope, receive, send, address)

    @staticmethod
    def _should_forward(scope) -> bool:
        from src import leader
        if leader.alone() or not needs_the_leader(_route_path(scope)) or leader.is_leader():
            return False
        from core.middleware import INTERNAL_TOOL_HEADER
        wanted = INTERNAL_TOOL_HEADER.lower().encode()
        return not any(k.lower() == wanted for k, _ in scope.get("headers") or [])

    async def _forward(self, scope, receive, send, address: str) -> None:
        """Pass the request on and its answer back, both as they come.

        The body is never collected here: the copy running tasks is the one
        that says who may ask, and until it has, a body of any length would be
        a stranger's in this copy's memory. And when the person leaves, the
        connection to that copy is closed, so it hears it as it would from
        them and stops what it was doing for them."""
        from src import leader

        names = {k.lower() for k, _ in scope.get("headers") or []}
        length = next((v for k, v in scope.get("headers") or [] if k.lower() == b"content-length"), None)
        chunked = b"transfer-encoding" in names
        out = [(k.decode("latin-1"), v.decode("latin-1")) for k, v in scope.get("headers") or []
               if k.decode("latin-1").lower() not in _HOP]
        if length is not None and not chunked:
            out.append(("content-length", length.decode("latin-1")))
        client = scope.get("client")
        if client:
            prior = next((v for k, v in out if k.lower() == "x-forwarded-for"), None)
            out = [(k, v) for k, v in out if k.lower() != "x-forwarded-for"]
            out.append(("x-forwarded-for", f"{prior}, {client[0]}" if prior else client[0]))
        out.append((FORWARDED_BY, leader.REPLICA_ID))
        url = address + scope.get("raw_path", scope["path"].encode()).decode("latin-1")
        if scope.get("query_string"):
            url += "?" + scope["query_string"].decode("latin-1")

        has_body = chunked or (length or b"0").strip() != b"0"
        read = asyncio.Event()        # one `receive` at a time: the body, then the hang-up
        if not has_body:
            read.set()

        async def body():
            more = True
            while more:
                message = await receive()
                if message["type"] == "http.disconnect":
                    raise _CallerLeft
                if message.get("body"):
                    yield message["body"]
                more = message.get("more_body")
            read.set()

        async def left() -> None:
            await read.wait()
            while (await receive())["type"] != "http.disconnect":
                pass

        passing = asyncio.create_task(self._pass(scope, send, address, url, out,
                                                 body() if has_body else None))
        gone = asyncio.create_task(left())
        try:
            await asyncio.wait({passing, gone}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in (passing, gone):
                task.cancel()
            await asyncio.gather(passing, gone, return_exceptions=True)
        if not passing.cancelled() and passing.exception():
            raise passing.exception()

    async def _pass(self, scope, send, address: str, url: str, out, body) -> None:
        import httpx

        timeout = httpx.Timeout(None, connect=CONNECT_TIMEOUT)
        started = False
        try:
            # Copy to copy on the deployment's own network: never through an
            # outbound proxy the environment names (`check-outbound.py`).
            async with httpx.AsyncClient(timeout=timeout, follow_redirects=False,
                                         trust_env=False) as http:
                async with http.stream(scope["method"], url, headers=out, content=body) as answer:
                    await send({
                        "type": "http.response.start", "status": answer.status_code,
                        "headers": [(k.encode("latin-1"), v.encode("latin-1"))
                                    for k, v in answer.headers.multi_items()
                                    if k.lower() not in _HOP],
                    })
                    started = True
                    async for chunk in answer.aiter_raw():
                        await send({"type": "http.response.body", "body": chunk, "more_body": True})
                    await send({"type": "http.response.body", "body": b""})
        except _CallerLeft:
            return
        except httpx.TransportError as exc:
            logger.warning("Could not pass %s %s to the copy running tasks at %s: %s",
                           scope["method"], scope["path"], address, exc)
            if started:   # the answer was on its way: end it where it broke
                await send({"type": "http.response.body", "body": b""})
                return
            await _say(send, 503, "The copy of Pantheon running tasks did not answer. "
                                  "Try again in a few seconds.", retry_after=5)


class _CallerLeft(Exception):
    """The person's connection ended before their request did."""


def _route_path(scope) -> str:
    from core.middleware import get_application_route_path
    return get_application_route_path(scope)
