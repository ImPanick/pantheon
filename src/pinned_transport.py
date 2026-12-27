# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one DNS-pinned HTTP transport every SSRF-guarded fetch sends through.

`B2170`. Four modules carried their own copy of this: the agent's `web_fetch`
(`src/outbound_fetch.py`, sync), webhook delivery (`src/webhook_manager.py`,
async), an integration's `api_call` (`src/integrations.py`, async) and the
skill importer (`services/memory/skill_importer.py`, sync). They had drifted:
two verified certificates against certifi's bundle (or `SSL_CERT_FILE` when
set), two against the system's store, so with no `SSL_CERT_FILE` a CA that only
one of the two stores held verified for half the product and failed for the
other half — a corporate CA installed in the system store let webhooks and
fetches through and refused integrations. The owner's pick (`D-2026-11-24-02`): one
trust store for all of them, certifi plus `SSL_CERT_FILE` / `SSL_CERT_DIR` —
the same trust the default `httpx` client builds — and one transport.

What the transport holds (`FORBIDDEN.md` Part 2, "the five SSRF validators +
pinned-IP transports"): the TCP connect goes only to addresses the caller's
SSRF check already approved, in order, within one shared connect budget. The
request URL passes through unchanged, so TLS SNI and the ``Host`` header stay
the original hostname; only the socket destination is pinned, which closes the
DNS-rebinding window between the check and the connect. HTTP/1.1 unless a
caller asks for HTTP/2.
"""

from __future__ import annotations

import ipaddress
import time
from typing import Iterable, List, Optional, Sequence, Union, cast

import httpcore
import httpx

Address = ipaddress._BaseAddress
Addresses = Union[Address, Sequence[Address]]


def pinned_trust(ca_pem: Optional[str] = None):
    """The trust every pinned transport verifies against: what `httpx`'s own
    default client builds with `trust_env` on — `SSL_CERT_FILE` when set, else
    `SSL_CERT_DIR`, else certifi's bundle — and never the system store alone,
    which is what `ssl.create_default_context()` would give. Never
    `verify=False`. `ca_pem` (`B2747`) is one more authority to believe, for
    one connection: the certificate of the private CA a log server is signed
    by, given with that server's address."""
    context = httpx.create_ssl_context()
    if ca_pem:
        context.load_verify_locations(cadata=ca_pem)
    return context


# httpcore raises its own exception hierarchy; map the ones a request can
# surface back to their httpx equivalents so callers' `except httpx.*` blocks
# (and `sanitize_error`) behave exactly as they would with the default
# transport. Looked up by exact type.
HTTPCORE_TO_HTTPX_EXC = {
    httpcore.ConnectError: httpx.ConnectError,
    httpcore.ConnectTimeout: httpx.ConnectTimeout,
    httpcore.LocalProtocolError: httpx.LocalProtocolError,
    httpcore.NetworkError: httpx.NetworkError,
    httpcore.PoolTimeout: httpx.PoolTimeout,
    httpcore.ProtocolError: httpx.ProtocolError,
    httpcore.ProxyError: httpx.ProxyError,
    httpcore.ReadError: httpx.ReadError,
    httpcore.ReadTimeout: httpx.ReadTimeout,
    httpcore.RemoteProtocolError: httpx.RemoteProtocolError,
    httpcore.TimeoutException: httpx.TimeoutException,
    httpcore.UnsupportedProtocol: httpx.UnsupportedProtocol,
    httpcore.WriteError: httpx.WriteError,
    httpcore.WriteTimeout: httpx.WriteTimeout,
}


def _addresses(ips: Addresses) -> List[Address]:
    """One approved address or several, in order."""
    if isinstance(ips, (ipaddress.IPv4Address, ipaddress.IPv6Address)):
        return [ips]
    return list(ips)


def _address_list(ips: Addresses) -> List[str]:
    """The approved addresses as connect targets, in order."""
    return [str(ip) for ip in _addresses(ips)]


def _no_address() -> httpcore.ConnectError:
    return httpcore.ConnectError("no validated address available")


def _core_request(request: httpx.Request) -> httpcore.Request:
    return httpcore.Request(
        method=request.method,
        url=httpcore.URL(
            scheme=request.url.raw_scheme,
            host=request.url.raw_host,
            port=request.url.port,
            target=request.url.raw_path,
        ),
        headers=request.headers.raw,
        content=request.stream,
        extensions=request.extensions,
    )


def _mapped(exc: Exception) -> Optional[Exception]:
    mapped = HTTPCORE_TO_HTTPX_EXC.get(type(exc))
    return mapped(str(exc)) if mapped is not None else None


class _TimedStream(httpcore.NetworkStream):
    """A connection that ends at a moment, whatever arrives on it. httpx's read
    timeout is per read, so an answer sent a byte at a time renews it for ever."""

    def __init__(self, stream: httpcore.NetworkStream, ends: float):
        self._stream = stream
        self._ends = ends

    def _left(self, timeout: Optional[float], late: type) -> float:
        left = self._ends - time.monotonic()
        if left <= 0:
            raise late("the answer did not finish in time")
        return left if timeout is None else min(timeout, left)

    def read(self, max_bytes: int, timeout: Optional[float] = None) -> bytes:
        return self._stream.read(max_bytes, self._left(timeout, httpcore.ReadTimeout))

    def write(self, buffer: bytes, timeout: Optional[float] = None) -> None:
        self._stream.write(buffer, self._left(timeout, httpcore.WriteTimeout))

    def close(self) -> None:
        self._stream.close()

    def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        return _TimedStream(self._stream.start_tls(
            ssl_context, server_hostname, self._left(timeout, httpcore.ConnectTimeout)), self._ends)

    def get_extra_info(self, info: str):
        return self._stream.get_extra_info(info)


class PinnedBackend(httpcore.NetworkBackend):
    """Sync network backend that connects only to the pre-validated IPs, in
    order. Every address came out of the caller's one SSRF resolution, so moving
    to the next after a connect failure is not re-resolution — it is ordinary
    multi-address fallback within the set the guard approved. One shared
    connect budget: N dead addresses cannot stretch the connect to N × timeout.
    `ends` (a `time.monotonic()` moment) is when the whole exchange stops."""

    def __init__(self, ips: Addresses, ends: Optional[float] = None):
        self._ips = _address_list(ips)
        self._real = httpcore.SyncBackend()
        self.ends = ends

    def connect_tcp(self, host: str, port: int, timeout: float | None = None,
                    local_address: str | None = None, socket_options=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        last_exc: Optional[Exception] = None
        for ip in self._ips:
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            try:
                stream = self._real.connect_tcp(ip, port, remaining, local_address, socket_options)
                return stream if self.ends is None else _TimedStream(stream, self.ends)
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last_exc = exc
                if deadline is not None and time.monotonic() >= deadline:
                    break
        raise last_exc if last_exc is not None else _no_address()

    def connect_unix_socket(self, path, timeout=None, socket_options=None):
        return self._real.connect_unix_socket(path, timeout, socket_options)

    def sleep(self, seconds: float) -> None:
        return self._real.sleep(seconds)


class PinnedAsyncBackend(httpcore.AsyncNetworkBackend):
    """`PinnedBackend`, for an async pool."""

    def __init__(self, ips: Addresses):
        self._ips = _address_list(ips)
        self._real = httpcore.AnyIOBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None,
                          socket_options=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        last_exc: Optional[Exception] = None
        for ip in self._ips:
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            try:
                return await self._real.connect_tcp(ip, port, remaining, local_address, socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last_exc = exc
                if deadline is not None and time.monotonic() >= deadline:
                    break
        raise last_exc if last_exc is not None else _no_address()

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        return await self._real.connect_unix_socket(path, timeout, socket_options)

    async def sleep(self, seconds: float) -> None:
        return await self._real.sleep(seconds)


class _BodyStream(httpx.SyncByteStream):
    """The body as it arrives, read only as far as the caller asks. Over
    `max_bytes` it raises what the transport says is too large."""

    def __init__(self, core_response: httpcore.Response, transport: "PinnedTransport"):
        self._core = core_response
        self._transport = transport

    def __iter__(self):
        limit, got = self._transport._max_bytes, 0
        try:
            for chunk in cast(Iterable[bytes], self._core.stream):
                got += len(chunk)
                if limit is not None and got > limit:
                    raise self._transport.too_large(limit)
                yield chunk
        except Exception as exc:
            mapped = _mapped(exc)
            if mapped is not None:
                raise mapped from exc
            raise

    def close(self) -> None:
        self._core.close()


class PinnedTransport(httpx.BaseTransport):
    """Sync httpx transport pinned to pre-resolved IP(s). Uses only public
    `httpcore` / `httpx` APIs. The body is handed on as it streams, so a caller
    that stops reading stops the download. With `max_bytes` it is read here, up
    to that; over it, `too_large(max_bytes)` is raised (a subclass names its own
    error)."""

    def __init__(self, ips: Addresses, *, http2: bool = False, max_bytes: Optional[int] = None):
        self._pinned_ips = _addresses(ips)
        self._max_bytes = max_bytes
        self._backend = PinnedBackend(ips)
        self._pool = httpcore.ConnectionPool(
            ssl_context=pinned_trust(),
            http1=True,
            http2=http2,
            network_backend=self._backend,
        )

    def too_large(self, limit: int) -> Exception:
        return httpx.DecodingError(f"download larger than {limit:,} bytes")

    def end_after(self, seconds: float) -> None:
        """Stop the whole exchange `seconds` from now, headers and body
        included, however slowly the other end sends (`httpx.ReadTimeout`)."""
        self._backend.ends = time.monotonic() + seconds

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        try:
            core_response = self._pool.handle_request(_core_request(request))
        except Exception as exc:
            mapped = _mapped(exc)
            if mapped is not None:
                raise mapped from exc
            raise
        response = httpx.Response(
            status_code=core_response.status,
            headers=core_response.headers,
            stream=_BodyStream(core_response, self),
            extensions=core_response.extensions,
        )
        if self._max_bytes is not None:
            # A caller that named a ceiling wants the whole body under it.
            try:
                response.read()
            except BaseException:
                response.close()
                raise
        return response

    def close(self) -> None:
        self._pool.close()


class PinnedAsyncTransport(httpx.AsyncBaseTransport):
    """Async httpx transport pinned to pre-resolved IP(s); HTTP/1.1. `ca_pem`
    as in `pinned_trust`. `ssl_context` is for a caller with a trust of its own
    to keep (a calendar server's, whose certificates the operator's bundle
    vouches for)."""

    def __init__(self, ips: Addresses, *, ca_pem: Optional[str] = None, ssl_context=None):
        self._pinned_ips = _addresses(ips)
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl_context or pinned_trust(ca_pem),
            http1=True,
            http2=False,
            network_backend=PinnedAsyncBackend(ips),
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            core_resp = await self._pool.handle_async_request(_core_request(request))
            content = b"".join([chunk async for chunk in core_resp.aiter_stream()])
            await core_resp.aclose()
        except Exception as exc:
            mapped = _mapped(exc)
            if mapped is not None:
                raise mapped from exc
            raise
        return httpx.Response(
            status_code=core_resp.status,
            headers=core_resp.headers,
            content=content,
            extensions=core_resp.extensions,
        )

    async def aclose(self) -> None:
        await self._pool.aclose()


def pinned_stream_pool(ips: Addresses) -> httpcore.ConnectionPool:
    """A sync `httpcore` pool on `PinnedBackend`, for a caller that streams a
    body too large to hold, straight from `httpcore`. The same pinning
    and the same trust (`pinned_trust`), HTTP/1.1; the caller resolves and
    approves `ips` (`outbound_fetch._resolve_public_ips`) for every hop and
    reads the response with `pool.stream(…)`. Images of your own (the owner,
    2026-12-10) are the first: an admin's link to a multi-gigabyte ISO."""
    return httpcore.ConnectionPool(
        ssl_context=pinned_trust(),
        http1=True,
        http2=False,
        network_backend=PinnedBackend(ips),
    )
