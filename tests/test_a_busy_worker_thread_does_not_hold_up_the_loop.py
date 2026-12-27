# SPDX-License-Identifier: AGPL-3.0-or-later
"""A worker thread that computes does not hold up everybody's requests.

Handlers hand their work to threads so that the event loop stays free, but a
thread running Python keeps the interpreter for up to its switch interval, five
milliseconds, and the loop has to ask for it back after each touch of a socket.
A page being opened by one person then made every word of everyone's replies
late. The running app asks for a shorter turn.

Out of process: the interval belongs to the whole interpreter.
"""
from tests.helpers.gated_app import gated_app_probe

_PROBE = r'''
import asyncio, threading, time

async def late():
    """How long the loop waits to go on, each time it lets go of the interpreter."""
    took = []
    for _ in range(60):
        began = time.perf_counter()
        time.sleep(0.0001)         # lets go, as reading or writing a socket does
        await asyncio.sleep(0)
        took.append(time.perf_counter() - began)
    return sorted(took)[len(took) // 2]

async def beside(threads):
    stop = threading.Event()
    def compute():
        while not stop.is_set():
            sum(n * n for n in range(2000))
    busy = [asyncio.to_thread(compute) for _ in range(threads)]
    busy = [asyncio.ensure_future(b) for b in busy]
    await asyncio.sleep(0.05)
    try:
        return min([await late() for _ in range(3)])
    finally:
        stop.set()
        await asyncio.gather(*busy)

with TestClient(app_module.app) as c:
    RESULT["late"] = c.portal.call(beside, 1)
'''


def test_the_loop_goes_on_while_threads_compute(tmp_path):
    assert gated_app_probe(tmp_path, _PROBE)["late"] < 0.004
