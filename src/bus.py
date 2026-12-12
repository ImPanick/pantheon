# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2569`. Copies of Pantheon on one database tell each other what happens now.

Pantheon can run as more than one copy on one Postgres database
(`src/leader.py`). What lives in a database every copy already shares. A few
things live only in the memory of the copy where they happen, because they
change many times a second and matter only while they last: which chat is
changing which file (`src/code_claims.py`), who has a Code file open and the
live documents themselves (`src/code_live.py`). Before this, a person served
by one copy never saw the holds or the people of another (gap G20).

This is the line between the copies. A copy says something on a **topic**
(`publish`), and every other copy that listens to the topic hears it (`on`).
A copy can also ask and wait for one answer (`ask`), which is how a copy
running an agent's tool asks the copy holding the live documents to write
them out first.

**Where the line runs.** Chosen once, at startup:

  * ``PANTHEON_BUS_URL`` when it is set: ``redis://`` (or ``rediss://``) for a
    Redis server, spoken directly over its own protocol so nothing more is
    installed; ``postgresql://`` for a Postgres other than the database; or
    ``off``.
  * otherwise a Postgres database is also the line, through its own
    ``LISTEN``/``NOTIFY``, on a connection of its own;
  * otherwise (SQLite) there is one copy, and nothing is said to anyone.

A message is a small JSON object naming the copy that said it; a copy never
hears itself. Nothing on the line is kept: a copy that starts, or comes back
after the line dropped, hears what is said from then on, and every topic's
sender says again, every so often, what still holds. Messages carry ids,
paths and names only, never a file's contents or anything a person wrote.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import logging
import os
import queue
import socket
import ssl
import threading
import time
import uuid
from typing import Any, Awaitable, Callable, Dict, List, Optional, Union
from urllib.parse import unquote, urlparse

logger = logging.getLogger(__name__)

#: The channel every copy listens on, on Postgres and on Redis.
CHANNEL = "pantheon_bus"
#: A message's most bytes. Postgres refuses a NOTIFY of 8000 or more.
MAX_BYTES = 7500
#: How long `ask` waits for an answer by default.
ASK_WAIT_S = 3.0
#: First wait before the line is tried again after it dropped; doubles to `RETRY_MAX_S`.
RETRY_FIRST_S = 1.0
RETRY_MAX_S = 30.0

Handler = Callable[[Dict[str, Any], str], Union[None, Any, Awaitable[Any]]]


def _origin() -> str:
    try:
        from src.leader import REPLICA_ID
        return REPLICA_ID
    except Exception:  # noqa: BLE001 — a copy is still a copy without the lease module
        return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"


ORIGIN = _origin()


# ── the backends ────────────────────────────────────────────────────────────

class _Backend:
    """Carries a message to the other copies and hands back what they said."""
    kind = "local"
    shared = False

    def start(self, arrive: Callable[[str], None]) -> None:
        pass

    def send(self, payload: str) -> None:
        pass

    def stop(self) -> None:
        pass

    def connected(self) -> bool:
        return False

    def where(self) -> str:
        return "this copy only"


class _Threaded(_Backend):
    """A listening thread and a sending thread, each with a connection of its
    own, so a slow network never holds the event loop."""
    shared = True

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._out: "queue.SimpleQueue[Optional[str]]" = queue.SimpleQueue()
        self._up = threading.Event()
        self._threads: List[threading.Thread] = []
        self._arrive: Callable[[str], None] = lambda _p: None

    def start(self, arrive: Callable[[str], None]) -> None:
        self._arrive = arrive
        for name, fn in (("listen", self._listen_loop), ("send", self._send_loop)):
            t = threading.Thread(target=fn, name=f"pantheon-bus-{name}", daemon=True)
            t.start()
            self._threads.append(t)

    def send(self, payload: str) -> None:
        self._out.put(payload)

    def stop(self) -> None:
        self._stop.set()
        self._out.put(None)
        for t in self._threads:
            t.join(timeout=2.0)
        self._threads = []

    def connected(self) -> bool:
        return self._up.is_set()

    def _pause(self, wait: float) -> float:
        from src.jitter import jittered
        self._stop.wait(jittered(wait))
        return min(wait * 2, RETRY_MAX_S)

    def _listen_loop(self) -> None:
        wait = RETRY_FIRST_S
        while not self._stop.is_set():
            try:
                self._listen()
                wait = RETRY_FIRST_S
            except Exception as e:  # noqa: BLE001 — the line drops and comes back
                self._up.clear()
                if self._stop.is_set():
                    return
                logger.warning("The line to the other copies of Pantheon dropped (%s: %s); "
                               "trying again.", type(e).__name__, e)
                wait = self._pause(wait)

    def _send_loop(self) -> None:
        conn = None
        wait = RETRY_FIRST_S
        while not self._stop.is_set():
            payload = self._out.get()
            if payload is None:
                break
            while not self._stop.is_set():
                try:
                    if conn is None:
                        conn = self._connect_sender()
                    self._send_one(conn, payload)
                    wait = RETRY_FIRST_S
                    break
                except Exception as e:  # noqa: BLE001 — a message lost to a dropped line is said again later
                    logger.info("A message to the other copies was not sent (%s); trying again.",
                                type(e).__name__)
                    self._close(conn)
                    conn = None
                    wait = self._pause(wait)
        self._close(conn)

    # Each backend says how.
    def _listen(self) -> None:
        raise NotImplementedError

    def _connect_sender(self) -> Any:
        raise NotImplementedError

    def _send_one(self, conn: Any, payload: str) -> None:
        raise NotImplementedError

    def _close(self, conn: Any) -> None:
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001 — closing a dropped line
                pass


class _Postgres(_Threaded):
    """Postgres's own `LISTEN`/`NOTIFY`."""
    kind = "postgres"

    def __init__(self, dsn: str) -> None:
        super().__init__()
        self.dsn = dsn

    def where(self) -> str:
        u = urlparse(self.dsn)
        return f"Postgres at {u.hostname or 'localhost'}:{u.port or 5432}"

    def _connect(self):
        import psycopg2
        import psycopg2.extensions
        conn = psycopg2.connect(self.dsn, connect_timeout=10)
        conn.set_isolation_level(psycopg2.extensions.ISOLATION_LEVEL_AUTOCOMMIT)
        return conn

    def _listen(self) -> None:
        import select
        conn = self._connect()
        try:
            with conn.cursor() as cur:
                cur.execute(f"LISTEN {CHANNEL}")
            self._up.set()
            while not self._stop.is_set():
                if select.select([conn], [], [], 1.0) == ([], [], []):
                    continue
                conn.poll()
                while conn.notifies:
                    self._arrive(conn.notifies.pop(0).payload)
        finally:
            self._up.clear()
            self._close(conn)

    def _connect_sender(self):
        return self._connect()

    def _send_one(self, conn, payload: str) -> None:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_notify(%s, %s)", (CHANNEL, payload))


class RespError(Exception):
    """An error a Redis server answered with."""


class _Resp:
    """Just enough of Redis's protocol (RESP) to publish and subscribe."""

    def __init__(self, url: str, timeout: Optional[float] = 10.0) -> None:
        u = urlparse(url)
        self.sock = socket.create_connection((u.hostname or "localhost", u.port or 6379),
                                             timeout=10.0)
        if u.scheme == "rediss":
            ctx = ssl.create_default_context()
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            self.sock = ctx.wrap_socket(self.sock, server_hostname=u.hostname or "localhost")
        self.sock.settimeout(timeout)
        self.buf = b""
        if u.password:
            user = unquote(u.username) if u.username else None
            self.call(*(["AUTH", user, unquote(u.password)] if user else ["AUTH", unquote(u.password)]))

    def close(self) -> None:
        self.sock.close()

    def write(self, *args: str) -> None:
        out = [f"*{len(args)}\r\n".encode()]
        for a in args:
            b = a.encode("utf-8")
            out.append(b"$%d\r\n%s\r\n" % (len(b), b))
        self.sock.sendall(b"".join(out))

    def call(self, *args: str) -> Any:
        self.write(*args)
        return self.read()

    def _line(self) -> bytes:
        while b"\r\n" not in self.buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("the Redis server closed the line")
            self.buf += chunk
        line, self.buf = self.buf.split(b"\r\n", 1)
        return line

    def _exact(self, n: int) -> bytes:
        while len(self.buf) < n + 2:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("the Redis server closed the line")
            self.buf += chunk
        data, self.buf = self.buf[:n], self.buf[n + 2:]
        return data

    def read(self) -> Any:
        line = self._line()
        kind, rest = line[:1], line[1:]
        if kind == b"+":
            return rest.decode()
        if kind == b"-":
            raise RespError(rest.decode())
        if kind == b":":
            return int(rest)
        if kind == b"$":
            n = int(rest)
            return None if n < 0 else self._exact(n).decode("utf-8")
        if kind == b"*":
            n = int(rest)
            return None if n < 0 else [self.read() for _ in range(n)]
        raise ConnectionError("the Redis server sent something this copy can't read")


class _Redis(_Threaded):
    """A Redis server's `PUBLISH` and `SUBSCRIBE`."""
    kind = "redis"

    def __init__(self, url: str) -> None:
        super().__init__()
        self.url = url

    def where(self) -> str:
        u = urlparse(self.url)
        return f"Redis at {u.hostname or 'localhost'}:{u.port or 6379}"

    def _listen(self) -> None:
        conn = _Resp(self.url, timeout=1.0)
        try:
            conn.write("SUBSCRIBE", CHANNEL)
            self._up.set()
            while not self._stop.is_set():
                try:
                    msg = conn.read()
                except socket.timeout:
                    continue
                if isinstance(msg, list) and len(msg) == 3 and msg[0] == "message":
                    self._arrive(msg[2])
        finally:
            self._up.clear()
            self._close(conn)

    def _connect_sender(self):
        return _Resp(self.url)

    def _send_one(self, conn, payload: str) -> None:
        conn.call("PUBLISH", CHANNEL, payload)


def _postgres_dsn(url: str) -> str:
    """A SQLAlchemy URL (`postgresql+psycopg2://…`) as libpq reads it."""
    from sqlalchemy.engine import make_url
    return make_url(url).set(drivername="postgresql").render_as_string(hide_password=False)


def choose(env: Optional[Dict[str, str]] = None, database_url: Optional[str] = None) -> _Backend:
    """The line this copy uses, from `PANTHEON_BUS_URL` and the database."""
    env = os.environ if env is None else env
    given = (env.get("PANTHEON_BUS_URL") or "").strip()
    if given:
        low = given.lower()
        if low in ("off", "none", "local"):
            return _Backend()
        if low.startswith(("redis://", "rediss://")):
            return _Redis(given)
        if low.startswith(("postgres://", "postgresql://", "postgresql+")):
            return _Postgres(_postgres_dsn("postgresql://" + given.split("://", 1)[1]
                                           if low.startswith("postgres://") else given))
        logger.warning("PANTHEON_BUS_URL names neither redis:// nor postgresql://; "
                       "this copy tells no other copy anything.")
        return _Backend()
    if database_url is None:
        from core.database import DATABASE_URL as database_url
    if database_url.lower().startswith("postgres"):
        return _Postgres(_postgres_dsn(database_url))
    return _Backend()


# ── the line itself ─────────────────────────────────────────────────────────

class Bus:
    """One copy's end of the line."""

    def __init__(self, backend: Optional[_Backend] = None, origin: str = ORIGIN) -> None:
        self.backend = backend or _Backend()
        self.origin = origin
        self.handlers: Dict[str, List[Handler]] = {}
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.waiting: Dict[str, "asyncio.Future[Any]"] = {}
        self.heard: Dict[str, float] = {}       # other copies, and when last heard
        self.sent = 0
        self.received = 0
        self.dropped = 0
        self._tasks: "set[asyncio.Task]" = set()

    @property
    def shared(self) -> bool:
        return self.backend.shared

    def on(self, topic: str, handler: Handler) -> None:
        """Call `handler(body, origin)` for each message another copy says on
        `topic`. What it returns (awaited when it is a coroutine) answers an
        `ask`; None answers nothing, so another copy can answer instead."""
        lst = self.handlers.setdefault(topic, [])
        if handler not in lst:
            lst.append(handler)

    def start(self, loop: Optional[asyncio.AbstractEventLoop] = None) -> None:
        self.loop = loop or asyncio.get_running_loop()
        self.backend.start(self._arrive_threadsafe)

    def stop(self) -> None:
        self.backend.stop()
        self.loop = None
        for f in self.waiting.values():
            if not f.done():
                f.cancel()
        self.waiting.clear()

    def publish(self, topic: str, body: Dict[str, Any], *, to: Optional[str] = None,
                rid: Optional[str] = None) -> bool:
        """Say `body` on `topic` to every other copy (or only `to`). False when
        there is nobody to tell or the message is too big to send."""
        if not self.backend.shared:
            return False
        msg: Dict[str, Any] = {"o": self.origin, "t": topic, "b": body}
        if to:
            msg["to"] = to
        if rid:
            msg["r"] = rid
        payload = json.dumps(msg, separators=(",", ":"), ensure_ascii=False)
        if len(payload.encode("utf-8")) > MAX_BYTES:
            self.dropped += 1
            logger.warning("A message on %s was not sent: %d bytes, more than %d.",
                           topic, len(payload.encode("utf-8")), MAX_BYTES)
            return False
        self.backend.send(payload)
        self.sent += 1
        return True

    async def ask(self, topic: str, body: Dict[str, Any], wait: float = ASK_WAIT_S) -> Optional[Any]:
        """Say `body` on `topic` and wait up to `wait` seconds for the first
        answer from another copy. None when none came."""
        if not self.backend.shared:
            return None
        rid = uuid.uuid4().hex
        fut: "asyncio.Future[Any]" = asyncio.get_running_loop().create_future()
        self.waiting[rid] = fut
        try:
            if not self.publish(topic, body, rid=rid):
                return None
            return await asyncio.wait_for(fut, timeout=wait)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            return None
        finally:
            self.waiting.pop(rid, None)

    # Arrival: the listening thread hands each message to the event loop.
    def _arrive_threadsafe(self, payload: str) -> None:
        loop = self.loop
        if loop is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(self.deliver, payload)
        except RuntimeError:
            pass   # the loop closed between the look and the call

    def deliver(self, payload: str) -> None:
        """One message, on the event loop."""
        try:
            msg = json.loads(payload)
            origin, topic, body = str(msg["o"]), str(msg["t"]), msg.get("b") or {}
        except Exception:  # noqa: BLE001 — a line nobody here wrote
            return
        if origin == self.origin or (msg.get("to") and msg["to"] != self.origin):
            return
        self.received += 1
        self.heard[origin] = time.time()
        rid = msg.get("r")
        if topic == "_answer":
            fut = self.waiting.get(str(rid or ""))
            if fut is not None and not fut.done():
                fut.set_result(body.get("v"))
            return
        for h in list(self.handlers.get(topic, ())):
            self._run(h, body, origin, rid)

    def _run(self, h: Handler, body: Dict[str, Any], origin: str, rid: Optional[str]) -> None:
        try:
            out = h(body, origin)
        except Exception as e:  # noqa: BLE001 — one handler never stops the line
            logger.info("A message from another copy was not handled: %s", type(e).__name__)
            return
        if inspect.isawaitable(out):
            async def later():
                try:
                    v = await out
                except Exception as e:  # noqa: BLE001
                    logger.info("A message from another copy was not handled: %s", type(e).__name__)
                    return
                if rid and v is not None:
                    self.publish("_answer", {"v": v}, to=origin, rid=rid)
            task = asyncio.ensure_future(later())
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        elif rid and out is not None:
            self.publish("_answer", {"v": out}, to=origin, rid=rid)

    def copies(self, within: float = 120.0) -> int:
        """The other copies heard from in the last `within` seconds."""
        now = time.time()
        return sum(1 for t in self.heard.values() if now - t <= within)

    def status(self) -> Dict[str, Any]:
        b = self.backend
        if not b.shared:
            return {"ok": True, "kind": "local", "shared": False,
                    "note": "One copy of Pantheon: nothing to tell another."}
        up = b.connected()
        return {"ok": True, "kind": b.kind, "shared": True, "connected": up,
                "where": b.where(), "copies_heard": self.copies(),
                "sent": self.sent, "received": self.received, "dropped": self.dropped,
                "note": ("Copies tell each other who is editing and which chat holds which file."
                         if up else "The line to the other copies is down; this copy keeps "
                                    "trying. Until it is back, people on other copies don't see "
                                    "this copy's holds or editors.")}


_bus = Bus()


def get() -> Bus:
    return _bus


def on(topic: str, handler: Handler) -> None:
    _bus.on(topic, handler)


def publish(topic: str, body: Dict[str, Any], **kw: Any) -> bool:
    return _bus.publish(topic, body, **kw)


async def ask(topic: str, body: Dict[str, Any], wait: float = ASK_WAIT_S) -> Optional[Any]:
    return await _bus.ask(topic, body, wait)


def shared() -> bool:
    return _bus.shared


def status() -> Dict[str, Any]:
    return _bus.status()


def start() -> None:
    """At startup: choose the line and start listening."""
    global _bus
    loop = asyncio.get_running_loop()
    if _bus.loop is loop:
        return
    if _bus.loop is not None:
        _bus.stop()   # a new event loop (a restart in one process): a new line
    backend = choose()
    handlers = _bus.handlers
    _bus = Bus(backend)
    _bus.handlers = handlers   # topics registered at import keep listening
    _bus.start(loop)
    if backend.shared:
        logger.info("Copies of Pantheon talk over %s.", backend.where())


def stop() -> None:
    _bus.stop()


def _use_for_tests(bus: Bus) -> Bus:
    """Tests only: put `bus` in this copy's place, keeping the topics."""
    global _bus
    bus.handlers = _bus.handlers
    _bus = bus
    return bus


__all__ = ["CHANNEL", "MAX_BYTES", "ORIGIN", "Bus", "RespError", "choose", "get", "on",
           "publish", "ask", "shared", "status", "start", "stop"]
