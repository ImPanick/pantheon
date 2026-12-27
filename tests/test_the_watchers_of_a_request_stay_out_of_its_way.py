# SPDX-License-Identifier: AGPL-3.0-or-later
"""The three middlewares that watch a request do not carry its answer.

The request ceiling, the foreground gate and the slow-request log each ran what
was inside them in a task of its own and handed every piece of the answer
across, a streamed reply word by word. The two that only watch now see the
answer go by, and the ceiling stands aside for the routes it leaves alone. What
each of them does is held here: driven through the real app's own classes.
"""
from __future__ import annotations

import pytest

from tests.helpers.gated_app import gated_app_probe

_PROBE = r'''
import asyncio, logging
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse, StreamingResponse
from starlette.routing import Route
from src import interactive_gate as gate

app_module.REQUEST_HARD_TIMEOUT = 0.2
stopped, finished, logged = [], [], []

async def stop(reason=""):
    stopped.append(reason)
app_module.task_scheduler.stop_background_tasks_for_foreground = stop

class Keep(logging.Handler):
    def emit(self, record):
        logged.append(record.getMessage().rsplit(" elapsed", 1)[0])
logging.getLogger("app.slow_request").addHandler(Keep())
os.environ["PANTHEON_SLOW_REQUEST_LOG_SECONDS"] = "0.1"

tasks = {}
async def which(request):
    tasks["inside"] = asyncio.current_task()
    return PlainTextResponse("ok")

counted = {}
async def words(request):
    async def say():
        await asyncio.sleep(0.05)
        counted["while it streams"] = gate._ACTIVE_REQUESTS
        yield "one "
        await asyncio.sleep(0.4)       # longer than the ceiling and the log's line
        yield "two"
    counted["before it answers"] = gate._ACTIVE_REQUESTS
    return StreamingResponse(say(), media_type="text/event-stream")

async def slow(request):
    await asyncio.sleep(0.4)
    finished.append("slow")
    return PlainTextResponse("late")

async def broken(request):
    await asyncio.sleep(0.15)
    raise RuntimeError("no")

inner = Starlette(routes=[Route("/api/chat_stream", words, methods=["POST"]), Route("/api/chat/which", which),
                          Route("/api/slow", slow), Route("/api/words", words), Route("/api/broken", broken)])
stack = inner
for watcher in (app_module._RequestTimeoutMiddleware, app_module._InteractiveActivityMiddleware,
                app_module._SlowRequestLogMiddleware):
    stack = watcher(stack)

async def outer(scope, receive, send):
    if scope["type"] == "http":
        tasks["outside"] = asyncio.current_task()
    await stack(scope, receive, send)

with TestClient(outer, raise_server_exceptions=False) as c:
    def ask(method, path):
        r = c.request(method, path)
        return [r.status_code, r.text]
    RESULT["same_task"] = (ask("GET", "/api/chat/which"), tasks["inside"] is tasks["outside"])[1]
    del logged[:], stopped[:]
    RESULT["reply"] = ask("POST", "/api/chat_stream")
    RESULT["counted"], RESULT["stopped"], RESULT["logged"] = dict(counted), list(stopped), list(logged)
    RESULT["streamed"] = ask("GET", "/api/words")
    RESULT["late"] = ask("GET", "/api/slow")
    c.portal.call(asyncio.sleep, 0.5)
    RESULT["finished"] = list(finished)
    del logged[:]
    RESULT["broken"] = ask("GET", "/api/broken")[0]
    RESULT["logged_broken"] = list(logged)
    RESULT["left"] = gate._ACTIVE_REQUESTS
'''


@pytest.fixture(scope="module")
def seen(tmp_path_factory):
    return gated_app_probe(tmp_path_factory.mktemp("watchers"), _PROBE)


def test_a_reply_is_not_handed_from_task_to_task(seen):
    assert seen["same_task"] is True


def test_a_reply_longer_than_the_ceiling_is_whole(seen):
    assert seen["reply"] == [200, "one two"]
    assert seen["streamed"] == [200, "one two"], "the ceiling is on the start of an answer, not its length"


def test_a_request_counts_as_somebody_waiting_until_its_answer_starts(seen):
    assert seen["counted"] == {"before it answers": 1, "while it streams": 0}
    assert seen["stopped"] == ["foreground request POST /api/chat_stream"]
    assert seen["left"] == 0


def test_a_handler_past_the_ceiling_is_answered_for_and_let_finish(seen):
    assert seen["late"][0] == 504 and "0s timeout" in seen["late"][1]
    assert seen["finished"] == ["slow"]


def test_the_log_times_the_wait_for_an_answer(seen):
    assert seen["logged"] == [], "a reply that streams for a while was not slow to answer"
    assert seen["broken"] == 500
    assert seen["logged_broken"] == ["slow_request method=GET path=/api/broken status=500"]
