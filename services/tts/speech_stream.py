# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2638`. A sentence's sound, played while it is still being made.

A voice chat says a reply a sentence at a time while the reply is written
(`static/js/voiceCall.js`), fetching each sentence two ahead of the one
playing. With a voice on this server a sentence is ready in a moment; with
ElevenLabs it comes over the internet, and waiting for the whole of it before
the first word is heard is most of the wait. So for ElevenLabs a sentence is
asked for in two steps:

1. `POST /api/tts/stream` starts it (`open_stream`): ElevenLabs is asked
   straight away, in a thread of its own, and the answer is the address of
   the sound (`/api/tts/stream/<ticket>`) once its first piece is here, or
   the reason when there is none (ElevenLabs refused and the server's own
   voice could not say it either). Prefetching two ahead still works: the
   pieces are kept as they arrive.
2. The call's audio element plays that address (`GET`, `read`): every piece
   kept so far, then each as it comes, so a browser plays MP3 from the first
   piece on, on every browser, with no player of Pantheon's own.

A ticket is the person's who opened it, read once, and forgotten a minute
after it was made if nobody read it; at most `_MAX` are held. Nobody's turn
scope (`B2097`) is carried into the thread, so a Nobody sentence is not kept
in the speech cache.

Why not ElevenLabs' WebSocket, which takes the reply's text as the model
writes it: a voice chat already sends the reply as it is written, a sentence
at a time, and each sentence can be cached, stopped when the person talks
over it, and spoken by the server's own voice when ElevenLabs cannot. One
socket for the whole reply would give up all three for the part of a second
a sentence's first sound takes.
"""
from __future__ import annotations

import contextvars
import secrets
import threading
import time
from typing import Dict, Iterator, List, Optional

_MAX = 32
_TTL = 60.0
_FIRST_WAIT = 45.0


class _Ticket:
    def __init__(self, owner: Optional[str]):
        self.owner = owner
        self.made = time.monotonic()
        self.pieces: List[bytes] = []
        self.done = False
        self.error: Optional[str] = None
        self.read = False
        self.stopped = False
        self.expiry: Optional[threading.Timer] = None
        self.cond = threading.Condition()

    def add(self, piece: bytes) -> None:
        with self.cond:
            self.pieces.append(piece)
            self.cond.notify_all()

    def finish(self, error: Optional[str] = None) -> None:
        with self.cond:
            self.done = True
            self.error = error
            self.cond.notify_all()


_tickets: Dict[str, _Ticket] = {}
_lock = threading.Lock()


def _prune(now: float) -> None:
    for tid, t in list(_tickets.items()):
        if (not t.read and now - t.made >= _TTL) or (t.read and t.done):
            _drop_locked(tid)
    while len(_tickets) >= _MAX:
        oldest = min(_tickets, key=lambda k: _tickets[k].made)
        _drop_locked(oldest)


def _drop_locked(tid: str) -> None:
    ticket = _tickets.pop(tid, None)
    if ticket is not None:
        ticket.stopped = True
        if ticket.expiry is not None:
            ticket.expiry.cancel()


def _expire(tid: str) -> None:
    with _lock:
        ticket = _tickets.get(tid)
        if ticket is not None and not ticket.read and time.monotonic() - ticket.made >= _TTL:
            _drop_locked(tid)


def _media_type(first: bytes) -> str:
    if first[:4] == b"RIFF":
        return "audio/wav"
    return "audio/mpeg"


def open_stream(service, text: str, choice: Optional[dict], owner: Optional[str]) -> Dict[str, str]:
    """Start saying `text` and wait for its first piece. `{"ticket",
    "media_type"}`, or `RuntimeError` with the reason there is no sound.
    Blocking: call it off the event loop."""
    ticket = _Ticket(owner)
    with _lock:
        _prune(time.monotonic())
        tid = secrets.token_urlsafe(18)
        _tickets[tid] = ticket
        # At most _MAX pending timers; every eviction/read/failure cancels its
        # timer. Idle audio is discarded even if no later request arrives.
        ticket.expiry = threading.Timer(_TTL, _expire, args=(tid,))
        ticket.expiry.daemon = True
        ticket.expiry.start()

    def make():
        pieces: Iterator[bytes] = service.stream(text, choice=choice) if choice else service.stream(text)
        try:
            for piece in pieces:
                if ticket.stopped:
                    break
                if piece:
                    ticket.add(piece)
        except Exception as e:  # the service's sentence, or the error's
            ticket.finish(str(e) or type(e).__name__)
            return
        finally:
            close = getattr(pieces, "close", None)
            if callable(close):
                close()
        ticket.finish(None)

    ctx = contextvars.copy_context()
    threading.Thread(target=ctx.run, args=(make,), name="tts-stream", daemon=True).start()
    deadline = time.monotonic() + _FIRST_WAIT
    with ticket.cond:
        while not ticket.pieces and not ticket.done:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            ticket.cond.wait(left)
        first = ticket.pieces[0] if ticket.pieces else b""
        error = ticket.error
    if not first:
        _forget(tid)
        raise RuntimeError(error or "The voice took too long to start speaking.")
    return {"ticket": tid, "media_type": _media_type(first)}


def _forget(tid: str) -> None:
    with _lock:
        _drop_locked(tid)


def take(tid: str, owner: Optional[str]) -> Optional[_Ticket]:
    """The ticket for `owner` to read, once; `None` when there is none (or
    it is someone else's, or already read)."""
    with _lock:
        t = _tickets.get(tid)
        if t is None or t.read or t.owner != owner:
            return None
        if time.monotonic() - t.made >= _TTL:
            _drop_locked(tid)
            return None
        t.read = True
        if t.expiry is not None:
            t.expiry.cancel()
        return t


def media_type(ticket: _Ticket) -> str:
    return _media_type(ticket.pieces[0] if ticket.pieces else b"")


def read(ticket: _Ticket, tid: str) -> Iterator[bytes]:
    """Every piece of the ticket's sound, as it comes. Stopping early (the
    person talked over it) stops ElevenLabs too."""
    sent = 0
    try:
        while True:
            with ticket.cond:
                while sent >= len(ticket.pieces) and not ticket.done:
                    ticket.cond.wait(_FIRST_WAIT)
                    if sent >= len(ticket.pieces) and not ticket.done:
                        return  # nothing came for a long while: end the sound
                fresh = ticket.pieces[sent:]
                finished = ticket.done
            for piece in fresh:
                yield piece
            sent += len(fresh)
            if finished and sent >= len(ticket.pieces):
                return
    finally:
        ticket.stopped = True
        _forget(tid)
