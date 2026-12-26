# SPDX-License-Identifier: AGPL-3.0-or-later
"""A few people waiting on slow addresses do not hold up everybody else.

Blocking work runs in worker threads. There are as many as `WORKER_THREADS`
says, whatever the machine's processors, from before anything starts up, and
they are gone once the server's loop is closed.
"""

from __future__ import annotations

import asyncio
import threading
import time

from tests.helpers.fresh_import import import_app_in_this_test


def test_there_is_a_thread_for_other_work_while_many_wait(monkeypatch):
    app_module = import_app_in_this_test(monkeypatch)
    order, waits = [], threading.Event()

    async def note(what):
        order.append((what, await asyncio.to_thread(lambda: threading.current_thread().name)))
    monkeypatch.setattr(app_module, "_startup_event", lambda: note("start"))
    monkeypatch.setattr(app_module, "_shutdown_event", lambda: note("stop"))

    async def serve():
        async with app_module._lifespan(app_module.app):
            slow = [asyncio.create_task(asyncio.to_thread(waits.wait, 20))
                    for _ in range(app_module.WORKER_THREADS - 4)]
            await asyncio.sleep(0.1)
            started = time.monotonic()
            await asyncio.to_thread(lambda: None)
            took = time.monotonic() - started
            waits.set()
            await asyncio.gather(*slow)
        return took

    assert asyncio.run(serve()) < 2
    assert [what for what, _ in order] == ["start", "stop"]
    assert all(name.startswith("pantheon-work") for _, name in order)
    assert not [t for t in threading.enumerate() if t.name.startswith("pantheon-work")]
