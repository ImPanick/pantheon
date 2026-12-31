# SPDX-License-Identifier: AGPL-3.0-or-later
"""Detached agent-run manager.

Keeps an agent/chat stream running server-side after the SSE client disconnects
(tab close, navigate away, refresh). The streaming generator is drained by a
background asyncio task into a per-session replay buffer; SSE clients SUBSCRIBE
to that buffer (replay everything so far, then live). Closing the SSE only drops
the subscriber — the drain task keeps going.

The wrapped generator already persists the assistant message to the session on
completion, so reopening the session shows the finished result even if nobody
was connected when it finished. Reconnecting mid-run replays the buffer + streams
live (pick up where it is).

Durability scope: in-memory, survives as long as the server process runs (tab
close / navigation / refresh). A run does NOT survive a server restart, but what
it had written does (`B2944`): told to stop, the server gives the replies in
progress a moment to finish and then ends them as the Stop button does, which
saves each as far as it got (`wind_down`).
"""
import asyncio
import contextvars
import json
import logging
import signal
import threading
import uuid
import weakref
from contextlib import contextmanager
from typing import AsyncGenerator, ContextManager, Dict, Iterable, Iterator, List, Optional

from src.route_locality import DisclosureRequired, RouteRefused

logger = logging.getLogger(__name__)


# A guard can end its stream cleanly while the work itself has paused.
# Never let a missed correction silently restart a stopped or limited turn.
STEER_HOLDS = {
    "ask_user": "waiting_for_user",
    "rounds_exhausted": "rounds_exhausted",
    "budget_exceeded": "budget_exceeded",
    "loop_breaker_triggered": "loop_breaker_triggered",
    "intent_nudge_exhausted": "intent_nudge_exhausted",
}


class _Run:
    __slots__ = ("buffer", "subscribers", "status", "task", "evict_timer", "run_id",
                 "steerable", "steer_receipts", "steer_fingerprints", "paused", "failed",
                 "timeline", "__weakref__")

    def __init__(self) -> None:
        self.buffer: list = []          # ordered SSE event strings (replay log)
        self.subscribers: set = set()   # one asyncio.Queue per connected client
        self.status: str = "running"    # running | done | error | stopped
        self.task: Optional[asyncio.Task] = None
        self.evict_timer: Optional[asyncio.TimerHandle] = None
        # Stable across every subscription/replay of this exact detached run.
        # The browser uses it to make local cost accounting replay-idempotent.
        self.run_id: str = uuid.uuid4().hex
        # Whether THIS run's generator reaches `stream_agent_loop`, the only
        # code that drains the steer inbox. Default off: a run that has not
        # said it can consume a steer cannot, and a caller that forgets to say
        # so loses steering rather than swallowing the user's words.
        self.steerable: bool = False
        self.steer_receipts: Dict[str, str] = {}
        self.steer_fingerprints: Dict[str, bytes] = {}
        self.paused = False
        self.failed = False
        self.timeline = None


_RUNS: Dict[str, _Run] = {}

# How long a FINISHED run (and its full replay buffer) is retained after the
# last subscriber disconnects, so a reconnect within the window can still
# replay the result. After this, the run is evicted to bound memory — without
# it, every session that ever streamed kept its entire event log forever.
_EVICT_GRACE_S = 180


def _publish(run: _Run, ev: str) -> None:
    """Append one SSE event and fan it out to every live subscriber."""
    run.buffer.append(ev)
    seq = len(run.buffer) - 1
    for q in list(run.subscribers):
        try:
            q.put_nowait((seq, ev))
        except Exception:
            # `P3-17`: the event is already in `run.buffer` above and every
            # subscriber replays from it by `seq`, so a failed live push costs
            # latency to one subscriber, never the event.
            pass


def _wake_run_subscribers(run: _Run) -> None:
    """Close subscribers even when the drain task never reached its body."""
    for q in list(run.subscribers):
        try:
            q.put_nowait((None, None))
        except Exception:
            # `P3-17`: this *is* the backstop — see the docstring. A subscriber
            # it cannot reach is one already gone or already closing, and there
            # is no further fallback to escalate to.
            pass


def _schedule_evict(session_id: str, expected_run: Optional[_Run] = None) -> None:
    """(Re)arm a grace-period eviction for a terminal run with no subscribers.
    Identity-checked so a run that gets replaced/reused is never evicted by a
    stale timer."""
    run = _RUNS.get(session_id)
    if run is None:
        return
    if expected_run is not None and run is not expected_run:
        return
    if run.evict_timer:
        run.evict_timer.cancel()

    def _evict(run_ref: _Run) -> None:
        run_ref.evict_timer = None
        cur = _RUNS.get(session_id)
        if cur is run_ref and cur.status != "running" and not cur.subscribers:
            _RUNS.pop(session_id, None)

    # A final receipt can finish during loop shutdown, after outstanding
    # tasks were cancelled. A timer needs no sleeping task to clean up and
    # can be cancelled safely even after its original loop has closed.
    run.evict_timer = asyncio.get_running_loop().call_later(_EVICT_GRACE_S, _evict, run)


# Whose turn a chat is preparing: the request's own asyncio task, from when it
# is let in to when its run starts (`start`). Held weakly and read by whether
# the task is done, so a turn that is refused or fails on the way holds nobody
# up and nothing has to let go of it.
_PREPARING: "weakref.WeakValueDictionary[str, asyncio.Task]" = weakref.WeakValueDictionary()


def claim_turn(session_id: str) -> bool:
    """Say that this request is preparing the chat's next turn. False while
    another one is."""
    me = asyncio.current_task()
    other = _PREPARING.get(session_id)
    if other is not None and other is not me and not other.done():
        return False
    _PREPARING[session_id] = me
    return True


def is_preparing(session_id: str) -> bool:
    """Whether a request is preparing the chat's next turn (`claim_turn`)."""
    other = _PREPARING.get(session_id)
    return other is not None and not other.done()


def is_active(session_id: str) -> bool:
    r = _RUNS.get(session_id)
    return bool(r and r.status == "running")


def is_steerable(session_id: str) -> bool:
    """Whether a run that can actually CONSUME a steer is in flight.

    Strictly narrower than `is_active`, and the two are not interchangeable.
    `is_active` answers "a detached run is registered" — true for every
    non-compare stream, including plain chat and image generation, neither of
    which ever calls `consume_steers_for_round`. Gating the steer route on
    `is_active` therefore accepted steers for runs that would never read them,
    told the user they would land at the next step, and left the words in an
    inbox `clear_steers` empties at the start of the next run.

    Liveness stays in this module (`Law 14`); this is the same question asked
    precisely rather than a second answer to it.
    """
    r = _RUNS.get(session_id)
    return bool((r and r.status == "running" and r.steerable) or _STEERED_ELSEWHERE.get(session_id))


# Runs that reach `stream_agent_loop` without a detached run here: an Apollo
# task's lead, which the task scheduler runs on its own session. The person
# talks to that lead in its task chat, and the chat steers it; with no run
# registered here the steer was refused and the chat started a second turn
# beside the lead, which never heard the words. Counted, so two holds on one
# session (a lead run again before its last one let go) don't free each other.
_STEERED_ELSEWHERE: Dict[str, int] = {}
#: The same for every other run with no detached run here: a scheduled job, a
#: hired agent's, the turn that takes up a finished background job.
_RUNNING_ELSEWHERE: Dict[str, int] = {}


@contextmanager
def _counted(held: Dict[str, int], session_id: Optional[str]) -> Iterator[None]:
    sid = str(session_id or "")
    if not sid:
        yield
        return
    held[sid] = held.get(sid, 0) + 1
    try:
        yield
    finally:
        left = held.get(sid, 1) - 1
        if left > 0:
            held[sid] = left
        else:
            held.pop(sid, None)


def steerable_while(session_id: Optional[str]) -> ContextManager[None]:
    """While the block runs, a steer for `session_id` is taken: the caller's
    stream reaches `stream_agent_loop` on that session, which drains it."""
    return _counted(_STEERED_ELSEWHERE, session_id)


def running_while(session_id: Optional[str]) -> ContextManager[None]:
    """While the block runs, `session_id` has a run at work (`is_running`)."""
    return _counted(_RUNNING_ELSEWHERE, session_id)


def is_running(session_id: str) -> bool:
    """Whether any run is at work on this session, wherever it was started."""
    return is_active(session_id) or is_steerable(session_id) or bool(_RUNNING_ELSEWHERE.get(session_id))


def get_status(session_id: str) -> Optional[str]:
    r = _RUNS.get(session_id)
    return r.status if r else None


def get_run_id(session_id: str) -> Optional[str]:
    """Return the opaque identity of the current detached run, if present."""
    r = _RUNS.get(session_id)
    return r.run_id if r else None


def get_active_run(session_id: str) -> Optional[_Run]:
    """Return the exact active run currently registered for a session."""
    r = _RUNS.get(session_id)
    return r if r and r.status == "running" else None


# A replacement registers before the previous drain has finished closing.
# The worker must use its own generation, even while waiting for a provider.
_draining = contextvars.ContextVar("draining_chat", default=None)


def draining_run(session_id: str) -> Optional[_Run]:
    here = _draining.get()
    return here[1]() if here and here[0] == session_id else None


def steer_receipt(session_id: str, run_id: str, ticket: str) -> str:
    run = _RUNS.get(session_id)
    if not run or run.run_id != run_id:
        return "unknown"
    state = run.steer_receipts.get(ticket, "unknown")
    if state == "preparing":
        return "pending" if run.status == "running" else "held"
    if state == "pending" and run.status != "running":
        # Only a clean end can re-arm a missed message. Never auto-submit
        # after Stop, approval, provider failure, or ambiguous delivery.
        return "missed" if run.status == "done" and not run.paused else "held"
    return state


async def _drain(session_id: str, run: _Run, agen: AsyncGenerator[str, None],
                 prev_task: Optional[asyncio.Task] = None) -> None:
    """Pull every event from the wrapped generator into the run buffer, fanning
    each out to live subscribers. Runs to completion regardless of subscribers."""
    subscribers_woken = False
    scope = _draining.set((session_id, weakref.ref(run)))

    def _wake_subscribers() -> None:
        nonlocal subscribers_woken
        if subscribers_woken:
            return
        subscribers_woken = True
        _wake_run_subscribers(run)

    # If this run replaced an in-flight one (rapid double-send), wait for that
    # one to fully finish first. Its CancelledError handler calls aclose(), which
    # persists its partial response — letting it complete before we start writing
    # keeps the two runs' session saves sequential instead of interleaved.
    try:
        if prev_task is not None and not prev_task.done():
            await asyncio.wait({prev_task})
        async for ev in agen:
            # A provider can fail before its first delta, with no partial
            # answer and therefore no agent_terminal metadata to save.
            if ev.startswith("event: error"):
                run.failed = True
                run.steerable = False
            _publish(run, ev)
        if run.status == "running":
            run.status = "error" if run.failed else "done"
    except asyncio.CancelledError:
        run.status = "stopped"
        # Let the wrapped generator's own CancelledError handler run (it saves
        # the partial response to the session).
        try:
            await agen.aclose()
        except Exception:
            pass
        # A rapid third replacement can cancel this task while it is still
        # waiting for its predecessor. Close this run's subscribers promptly,
        # but keep the task alive until the predecessor finishes so the next
        # run still observes the transitive session-save ordering barrier.
        _wake_subscribers()
        if prev_task is not None and not prev_task.done():
            try:
                await asyncio.shield(prev_task)
            except (asyncio.CancelledError, Exception):
                pass
    except RouteRefused as e:
        # `B2418`. A model call the turn's labels (or its space) refused
        # before anything was sent: the person reads why, not "failed".
        run.status = "error"
        payload = {"error": e.sentence, "text": e.sentence, "status": e.status,
                   "refused": True, "fallback_eligible": False}
        if isinstance(e, DisclosureRequired):
            payload["notice"] = e.notice
        _publish(run, f"event: error\ndata: {json.dumps(payload)}\n\n")
        _publish(run, "data: [DONE]\n\n")
    except Exception as e:
        logger.error("[agent-run] %s failed: %s", session_id, e, exc_info=True)
        run.status = "error"
        _publish(
            run,
            "event: error\n"
            f"data: {json.dumps({'error': 'Agent run failed before completion.', 'status': 500})}\n\n",
        )
        _publish(run, "data: [DONE]\n\n")
    finally:
        _draining.reset(scope)
        if run.timeline:
            try:
                await run.timeline.finish(run.status)
            except (asyncio.CancelledError, Exception):
                # A cancelled diagnostic must never strand the stream.
                pass
        # Wake every subscriber with the end sentinel so their SSE closes.
        _wake_subscribers()
        # Run is terminal — arm the grace timer so it (and its buffer) is
        # eventually freed even if nobody ever reconnects. subscribe() cancels
        # this on connect and re-arms on disconnect.
        _schedule_evict(session_id, run)


def start(session_id: str, agen: AsyncGenerator[str, None],
          steerable: bool = False) -> _Run:
    """Start a detached run draining `agen` for a session. If a run is already in
    flight for this session (e.g. a rapid double-send), it's cancelled first.

    ``steerable`` says whether `agen` reaches `stream_agent_loop`, the only
    stream that drains the steer inbox — see `is_steerable`. It defaults to
    False so a caller that does not know answers "no": refusing a steer sends
    the text back to the composer's queue, while a wrong "yes" accepts words
    nothing will ever deliver.
    """
    prev = _RUNS.get(session_id)
    prev_task: Optional[asyncio.Task] = None
    if prev:
        if prev.task and not prev.task.done():
            # A task cancelled before its first instruction never enters
            # _drain(), so its except/finally blocks cannot update status or
            # wake a response already bound to this exact run. Terminalize it
            # synchronously before cancelling; _drain's cleanup is idempotent
            # when the task had already started.
            if prev.status == "running":
                prev.status = "stopped"
                _wake_run_subscribers(prev)
            prev.task.cancel()
            prev_task = prev.task   # new run awaits this before it starts writing
        if prev.evict_timer:
            prev.evict_timer.cancel()
            prev.evict_timer = None
    _PREPARING.pop(session_id, None)      # the run says it is busy from here on
    run = _Run()
    run.steerable = bool(steerable)
    _RUNS[session_id] = run
    run.task = asyncio.create_task(_drain(session_id, run, agen, prev_task))
    return run


async def subscribe(
    session_id: str,
    expected_run: Optional[_Run] = None,
) -> AsyncGenerator[str, None]:
    """Replay the run's buffer from the start, then stream live until it ends.
    Safe to call repeatedly (reconnect) and from multiple clients at once.

    ``expected_run`` binds a lazy StreamingResponse body to the same run whose
    identity was put in its response headers. Without that binding, a rapid
    replacement between response construction and body iteration could replay
    the replacement run under the prior run's identity.
    """
    run = expected_run or _RUNS.get(session_id)
    if run is None:
        return
    q: asyncio.Queue = asyncio.Queue()
    run.subscribers.add(q)            # register BEFORE replaying so nothing is missed
    # A live subscriber is connected — don't let a pending grace timer evict
    # the run out from under it mid-replay.
    if run.evict_timer:
        run.evict_timer.cancel()
        run.evict_timer = None
    try:
        next_seq = 0
        while next_seq < len(run.buffer):
            yield run.buffer[next_seq]
            next_seq += 1
        if run.status != "running":
            return
        heartbeat_idx = 0
        while True:
            try:
                seq, ev = await asyncio.wait_for(q.get(), timeout=10.0)
            except asyncio.TimeoutError:
                # Keep slow local models/proxies alive while they prefill before
                # the first token. SSE comments are ignored by the UI but reset
                # browser/proxy idle timers, which prevents "empty response"
                # disconnects on llama.cpp first-token latencies of 30s+.
                if run.status == "running":
                    heartbeat_idx += 1
                    yield f": heartbeat {heartbeat_idx}\n\n"
                    continue
                seq, ev = (None, None)
            if seq is None:            # end sentinel
                while next_seq < len(run.buffer):   # flush any tail the sentinel raced
                    yield run.buffer[next_seq]
                    next_seq += 1
                break
            if seq >= next_seq:        # skip events already replayed from the buffer
                yield ev
                next_seq = seq + 1
    finally:
        run.subscribers.discard(q)
        # Last subscriber gone on a finished run — (re)arm eviction so the
        # buffer doesn't linger indefinitely.
        if not run.subscribers and run.status != "running":
            _schedule_evict(session_id, run)


def stop_all(session_ids: Iterable[str]) -> List["asyncio.Task"]:
    """Cancel whatever runs in these chats: their account is ending, so there
    is no newer run to spare. Answers the tasks, for the caller to wait on."""
    ending = []
    for session_id in session_ids:
        run = _RUNS.get(session_id)
        if run is not None and run.task and not run.task.done():
            run.task.cancel()
            ending.append(run.task)
    return ending


def stop(session_id: str, expected_run_id: Optional[str] = None) -> bool:
    """Cancel the matching in-flight run (which saves its partial output).

    A stale browser may issue Stop after another tab has replaced the session's
    run. Once the caller knows its opaque run identity, fail closed rather than
    cancelling that newer run.
    """
    run = _RUNS.get(session_id)
    if not expected_run_id or run is None or run.run_id != expected_run_id:
        return False
    if run and run.task and not run.task.done():
        run.task.cancel()
        return True
    return False


# ── the server is told to stop (`B2944`) ────────────────────────────────────

#: How long the replies in progress may run on once the server is told to stop.
#: Docker's own stop, where nothing says otherwise, kills after ten seconds: what
#: has not finished by then has to be on disk already.
REPLY_GRACE_S = 6.0
#: How long the saves may take after that.
SAVE_WAIT_S = 3.0

_winding_down: Optional[asyncio.Task] = None


def _going() -> list:
    return [r.task for r in _RUNS.values() if r.task is not None and not r.task.done()]


async def _wind_down(grace_s: float) -> int:
    going = _going()
    if going and grace_s > 0:
        logger.info("[agent-run] stopping: %d repl%s in progress", len(going), "y" if len(going) == 1 else "ies")
        await asyncio.wait(going, timeout=grace_s)
    cut = _going()   # a run that was queued behind another counts too
    if cut:
        # A plan that waits in one of them for a job on a host is cut off by
        # this and by nobody's Stop: said first, or it would end the job (`B3062`).
        from src import host_jobs
        host_jobs.leave()
    for task in cut:
        task.cancel()
    if cut:
        _done, late = await asyncio.wait(cut, timeout=SAVE_WAIT_S)
        logger.info("[agent-run] %d repl%s saved as far as written", len(cut) - len(late),
                    "y" if len(cut) - len(late) == 1 else "ies")
    return len(cut)


async def wind_down(grace_s: float = 0.0) -> int:
    """End every reply in progress, saving each as far as it got; how many were
    cut short. A wind-down already going is waited for, not doubled."""
    global _winding_down
    if _winding_down is not None and not _winding_down.done() \
            and _winding_down.get_loop() is asyncio.get_running_loop():
        return await asyncio.shield(_winding_down)
    return await _wind_down(grace_s)


def wind_down_when_stopped() -> bool:
    """Begin the wind-down the moment the server is told to stop.

    A server with a page connected waits for that page's stream to end before
    it runs its own shutdown, and the stream ends when the reply does: a reply
    longer than Docker's ten seconds was killed with nothing of it saved. So the
    signal is heard here first, and the server's own handler, which stands
    before this is called, still gets it. False off the main thread (a test's
    server), where no signal is heard; the shutdown itself winds down then."""
    if threading.current_thread() is not threading.main_thread():
        return False
    loop = asyncio.get_running_loop()

    def begin() -> None:
        global _winding_down
        if _winding_down is None or _winding_down.done():
            _winding_down = loop.create_task(_wind_down(REPLY_GRACE_S))

    def hear(signum: int):
        before = signal.getsignal(signum)

        def heard(num, frame):
            if not loop.is_closed():
                loop.call_soon_threadsafe(begin)
            if callable(before):
                before(num, frame)
        if callable(before):
            signal.signal(signum, heard)

    for name in ("SIGTERM", "SIGINT", "SIGBREAK"):
        signum = getattr(signal, name, None)
        if signum is not None:
            hear(signum)
    return True
