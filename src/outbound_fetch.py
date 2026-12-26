# SPDX-License-Identifier: AGPL-3.0-or-later
"""SSRF-guarded synchronous HTTP fetching primitives.

This module owns outbound URL classification, one-resolution-per-hop DNS
pinning, redirects, and response-body budgets.  It deliberately has no search
or content-extraction dependencies so callers outside search can reuse the
same transport boundary.
"""

from __future__ import annotations

import contextlib
import contextvars
import ipaddress
import socket
import time
from typing import Callable, Optional
from urllib.parse import urljoin, urlparse

import httpx

from src.constants import WEB_FETCH_HARD_MAX_BYTES, WEB_FETCH_SOFT_MAX_BYTES
from src.local_hosts import is_never_fetched_name


_PRIVATE_NETWORKS = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)

# `P16-20` (`D-2026-10-25-02`). The local network the agent may be allowed to
# reach: private ranges and Tailscale's CGNAT (`100.64/10`, which CPython calls
# "shared", not "private", so it is named here on purpose). Loopback is NOT in
# this set — reaching this machine's own ports is a different question
# (`FORBIDDEN.md` Part 2), and stays blocked whatever the LAN setting says.
_LAN_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("fc00::/7"),
)

#: `B1924`. Cloud metadata services that are not link-local, so the ranges
#: above let them in: Alibaba Cloud ECS answers at 100.100.100.200 (in
#: `100.64/10`) and AWS's IPv6 instance metadata at fd00:ec2::254 (in
#: `fc00::/7`). `D-2026-10-25-02` keeps cloud metadata refused and `FORBIDDEN.md`
#: Part 2 says the LAN opening is never metadata, yet with a grant the agent's
#: `web_fetch` reached both. Refused whatever the setting (`_always_blocked`),
#: as single-host networks rather than addresses, because a scoped literal
#: (`fd00:ec2::254%eth0`) is not equal to the bare address but is inside its
#: network. One list, public so the other validators (`url_safety`) can read
#: the same one; nothing beside the two hosts is taken out of the LAN.
CLOUD_METADATA_NETWORKS = (
    ipaddress.ip_network("100.100.100.200/32"),
    ipaddress.ip_network("fd00:ec2::254/128"),
)


# `B1459` — who the LAN loosening is FOR. `D-2026-10-25-02` §4: "Workstation
# users get it… a non-workstation account keeps today's limits." And it is the
# AGENT's reach: the owner authorized an agent reading a router page by URL,
# not every server-side fetch Pantheon makes. As first shipped the switch was
# install-wide and read on every call, so the image proxy (`/api/img`, which
# fetches whatever `<img src>` a stranger's email names) and a non-workstation
# account's fetches reached the LAN too.
#
# So the default is the old answer — no LAN — and a grant is explicit and
# scoped: the agent's `web_fetch` opens one with `lan_reach_for(owner)` around
# its fetch, and only when the install allows LAN reach AND that person may use
# the workstation. Everything else (the image proxy, search-result fetching,
# anything new) gets no LAN without having to remember to ask for none.
_LAN_GRANT: "contextvars.ContextVar[bool]" = contextvars.ContextVar(
    "pantheon_lan_grant", default=False)


def lan_allowed() -> bool:
    """Whether the fetch running now may reach the LAN: a grant is in force
    (`lan_reach_for`) and the install still allows it."""
    return _LAN_GRANT.get() and _lan_reach_on()


def may_reach_lan(owner: Optional[str]) -> bool:
    """The person's half of the grant: the workstation privilege, resolved the
    way every privilege is (`workstation_access.may_use`)."""
    try:
        from src.workstation_access import may_use
        return bool(may_use(owner))
    except Exception:
        return False   # an unanswerable question is a no


# `B2474`. A run driven by a bearer API token. `B70` caps such a run at the
# non-admin tool list, but the LAN grant above asks only whether the OWNER may
# use the workstation, and the owner of a token is the admin who minted it, so
# an admin's token reached the LAN through `web_fetch`. The dispatcher marks a
# token's tool calls (`tool_execution.execute_tool_block`) and no grant opens
# inside one: a token gets no more than a non-admin, the LAN included.
_TOKEN_RUN: "contextvars.ContextVar[bool]" = contextvars.ContextVar(
    "pantheon_token_run", default=False)


def mark_token_run(delegated: bool) -> "contextvars.Token":
    """Mark the tool call running now as a token's (or not). Returns the token
    to hand to `unmark_token_run` when the call ends."""
    return _TOKEN_RUN.set(bool(delegated))


def unmark_token_run(token: "contextvars.Token") -> None:
    _TOKEN_RUN.reset(token)


def in_token_run() -> bool:
    """Whether the tool call running now was driven by a bearer API token."""
    return bool(_TOKEN_RUN.get())


@contextlib.contextmanager
def lan_reach_for(owner: Optional[str]):
    """Fetches inside this block may reach the LAN when the install allows it
    and `owner` may use the workstation, and the call is not a token's
    (`B2474`). Yields whether they may. Set it in the thread that fetches — a
    context variable does not cross `run_in_executor`."""
    allow = (not in_token_run()) and _lan_reach_on() and may_reach_lan(owner)
    token = _LAN_GRANT.set(bool(allow))
    try:
        yield bool(allow)
    finally:
        _LAN_GRANT.reset(token)


def _lan_reach_on() -> bool:
    """`agent_lan_reach` (default on): whether this install lets fetches reach
    the LAN. Off for a shared box that should stay on the public internet. On a
    read failure it defaults on — local-first is the shipped intent, and a
    transient settings hiccup should not break LAN fetches that are the norm."""
    try:
        from src.settings import get_setting
        from src.env_flags import tool_arg_truthy
        return tool_arg_truthy(get_setting("agent_lan_reach", True), default=True)
    except Exception:
        return True


def _in_lan(addr: ipaddress._BaseAddress) -> bool:
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return any(addr in net for net in _LAN_NETWORKS)


def _always_blocked(addr: ipaddress._BaseAddress) -> bool:
    """What no setting lets a fetch reach: loopback, link-local (cloud
    metadata), multicast, reserved and the unspecified address — and, `B1924`,
    the cloud metadata hosts inside the LAN ranges (`CLOUD_METADATA_NETWORKS`)."""
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return (
        addr.is_loopback
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_multicast
        or addr.is_unspecified
        or addr in ipaddress.ip_network("0.0.0.0/8")
        or any(addr in net for net in CLOUD_METADATA_NETWORKS)
    )


def _is_private_address(addr: ipaddress._BaseAddress, *, allow_lan: Optional[bool] = None) -> bool:
    """Whether a fetch must be refused this address. `allow_lan` defaults to
    whether a LAN grant is in force (`lan_allowed`, `B1459`); pass it
    explicitly to classify without one.

    Loopback and metadata are always refused. The LAN is refused only when LAN
    reach is off — the owner's authorization (`D-2026-10-25-02`) is exactly that
    an agent may read a router page or a LAN service by URL, so with it on a
    private LAN IP is reachable and a public IP always was."""
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    if _always_blocked(addr):
        return True
    if _in_lan(addr) or addr.is_private:
        if allow_lan is None:
            allow_lan = lan_allowed()
        return not allow_lan
    return False


def _resolve_hostname_ips(hostname: str) -> list[ipaddress._BaseAddress]:
    try:
        infos = socket.getaddrinfo(hostname, None)
    except Exception:
        return []
    out = []
    for info in infos:
        try:
            out.append(ipaddress.ip_address(info[4][0]))
        except Exception:
            continue
    return out


def _public_http_url(
    url: str,
    *,
    resolver: Callable[[str], list[ipaddress._BaseAddress]] | None = None,
) -> bool:
    resolver = resolver or _resolve_hostname_ips
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return False
        host = (parsed.hostname or "").strip()
        if not host:
            return False
        lower = host.lower()
        # Always off, whatever the LAN setting: this machine itself and the
        # cloud-metadata names. `.local`, `.lan`, `.internal`, `.intranet` are
        # NOT pre-blocked any more (`P16-20`) — a name on the person's own LAN
        # is exactly what they want reached; it is judged by the address it
        # resolves to, so a name that resolves to loopback or does not resolve
        # at all is still refused.
        if is_never_fetched_name(lower):
            return False
        allow_lan = lan_allowed()
        try:
            addrs = [ipaddress.ip_address(host)]
        except ValueError:
            addrs = resolver(host)
        if not addrs or any(_is_private_address(a, allow_lan=allow_lan) for a in addrs):
            return False
        return _untrusted_refusal(host, addrs) is None
    except Exception:
        return False


def _untrusted_refusal(host: str, addrs) -> Optional[str]:
    """`D-2026-10-25-03`. A network the person marked untrusted is listed for
    the agent but never connected to on its behalf — checked against the name
    and every address it resolved to. None when nothing is declared untrusted."""
    try:
        from src.networks import untrusted_refusal
    except ImportError:
        return None
    return untrusted_refusal(host, *[str(a) for a in addrs])


def _refuse_untrusted(host: str, addrs) -> None:
    refusal = _untrusted_refusal(host, addrs)
    if refusal:
        raise httpx.RequestError(f"Blocked: {refusal}")


def _resolve_public_ips(
    url: str,
    *,
    resolver: Callable[[str], list[ipaddress._BaseAddress]] | None = None,
) -> list[ipaddress._BaseAddress]:
    resolver = resolver or _resolve_hostname_ips
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise httpx.RequestError(f"Blocked non-public URL: {url}")
    host = (parsed.hostname or "").strip().lower()
    # `P16-16` — network scope, before anything else looks at this host.
    # No-op with nothing declared or no scope in force.
    try:
        from src.networks import host_allowed, network_for, current_scope
        if not host_allowed(host):
            where = network_for(host)
            raise httpx.RequestError(
                f"Blocked by network scope: {host} is in "
                f"{'network ' + repr(where) if where else 'no declared network'}, "
                f"and this run is scoped to {sorted(current_scope() or [])}"
            )
    except ImportError:
        pass
    if is_never_fetched_name(host):
        raise httpx.RequestError(f"Blocked non-public hostname: {host}")
    try:
        ip = ipaddress.ip_address(host)
        if _is_private_address(ip):
            raise httpx.RequestError(f"Blocked non-public IP literal: {host}")
        _refuse_untrusted(host, [ip])
        return [ip]
    except httpx.RequestError:
        raise
    except ValueError:
        pass
    addrs = resolver(host)
    if not addrs or any(_is_private_address(a) for a in addrs):
        raise httpx.RequestError(f"Blocked non-public URL: {url}")
    _refuse_untrusted(host, addrs)
    return addrs


# `B2170`. The DNS-pinned transport is `src/pinned_transport.py`'s: one copy for
# this, webhook delivery, an integration's `api_call` and the skill importer, and
# one trust store (certifi plus `SSL_CERT_FILE`), where this copy used the
# system's. `services/search/content.py` re-exports these names.
from src.pinned_transport import (  # noqa: E402
    PinnedBackend as _PinnedBackend,  # noqa: F401 — re-exported by services/search/content.py
    PinnedTransport as _PinnedTransport,
)



class BodyTooLargeError(Exception):
    """The server declared a body larger than the hard fetch ceiling."""

    def __init__(self, url: str, declared_bytes: int):
        self.url = url
        self.declared_bytes = declared_bytes
        super().__init__(
            f"response body is {declared_bytes:,} bytes, over the "
            f"{WEB_FETCH_HARD_MAX_BYTES:,}-byte hard cap"
        )


class _CappedFetch:
    """Result of a size-capped streaming GET."""

    __slots__ = (
        "status_code",
        "headers",
        "content",
        "truncated",
        "declared_bytes",
        "encoding",
        "url",
    )

    def __init__(
        self,
        status_code,
        headers,
        content,
        truncated,
        declared_bytes,
        encoding,
        url,
    ):
        self.status_code = status_code
        self.headers = headers
        self.content = content
        self.truncated = truncated
        self.declared_bytes = declared_bytes
        self.encoding = encoding
        self.url = url

    @property
    def text(self) -> str:
        return self.content.decode(self.encoding or "utf-8", errors="replace")

    def raise_for_status(self):
        if self.status_code >= 400:
            request = httpx.Request("GET", self.url)
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code} for {self.url}",
                request=request,
                response=httpx.Response(self.status_code, request=request),
            )


#: How long one fetch may take in all. Room for the largest page read
#: (`WEB_FETCH_HARD_MAX_BYTES`) over a slow line, and an end for one that
#: never finishes.
TOTAL_SECONDS = 120.0


def _get_public_url(
    url: str,
    headers: dict,
    timeout: int,
    max_redirects: int = 5,
    max_bytes: int | None = None,
    *,
    total_timeout: float | None = None,
    resolve_public_ips: Callable[[str], list[ipaddress._BaseAddress]] | None = None,
    transport_factory: Callable[[ipaddress._BaseAddress], httpx.BaseTransport] | None = None,
) -> _CappedFetch:
    """Capped streaming GET with SSRF-guarded, DNS-pinned redirects.

    `timeout` is httpx's, for one connect or one read; `total_timeout` is for
    the whole fetch, every redirect included (`TOTAL_SECONDS` unless given), so
    an answer sent a byte at a time ends too."""
    resolve_public_ips = resolve_public_ips or _resolve_public_ips
    transport_factory = transport_factory or _PinnedTransport
    try:
        from src.runtime_limits import unlimited as _unlimited
        _no_cap = _unlimited()
    except Exception:
        _no_cap = False
    _ceiling = (1 << 62) if _no_cap else WEB_FETCH_HARD_MAX_BYTES
    _default = (1 << 62) if _no_cap else WEB_FETCH_SOFT_MAX_BYTES
    cap = min(max_bytes or _default, _ceiling)
    ends = time.monotonic() + (total_timeout or TOTAL_SECONDS)
    current = url
    for _ in range(max_redirects + 1):
        ips = resolve_public_ips(current)
        req_headers = dict(headers or {})
        req_headers["Accept-Encoding"] = "identity"
        transport = transport_factory(ips[0])
        if isinstance(transport, _PinnedTransport):
            transport.end_after(ends - time.monotonic())

        with httpx.Client(
            headers=req_headers,
            timeout=timeout,
            follow_redirects=False,
            transport=transport,
        ) as client:
            with client.stream("GET", current) as response:
                if response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get("location")
                    if not location:
                        return _CappedFetch(
                            response.status_code,
                            response.headers,
                            b"",
                            False,
                            None,
                            response.encoding,
                            str(response.url),
                        )
                    current = urljoin(str(response.url), location)
                    continue

                enc = (response.headers.get("content-encoding") or "").strip().lower()
                if enc and enc != "identity":
                    raise httpx.RequestError(
                        f"Refusing compressed response (Content-Encoding: {enc}) after "
                        "requesting identity: cannot bound decoded body size",
                        request=httpx.Request("GET", current),
                    )

                declared = None
                raw_len = response.headers.get("content-length")
                if raw_len and raw_len.isdigit():
                    declared = int(raw_len)

                if declared is not None and declared > _ceiling:
                    raise BodyTooLargeError(current, declared)

                chunks = []
                read = 0
                truncated = False
                for chunk in response.iter_bytes():
                    read += len(chunk)
                    if read > cap:
                        keep = cap - (read - len(chunk))
                        if keep > 0:
                            chunks.append(chunk[:keep])
                        truncated = True
                        break
                    chunks.append(chunk)

                return _CappedFetch(
                    response.status_code,
                    response.headers,
                    b"".join(chunks),
                    truncated,
                    declared,
                    response.encoding,
                    str(response.url),
                )

    raise httpx.RequestError(
        "Too many redirects", request=httpx.Request("GET", current)
    )


# ── a download to a file, for a body too large to hold ────────────────────────
#
# Images of your own (the owner, 2026-12-10): an admin gives the workstation's
# VM host an operating-system image by a link Pantheon fetches. The link is
# typed by an admin, but where it leads is a stranger's server and every
# redirect is that server's choice, so it goes through the same guard as the
# agent's `web_fetch` — `_resolve_public_ips` on every hop (public addresses
# only: no loopback, private, link-local or metadata target, and no LAN grant,
# whatever the LAN setting says), and the connect pinned to the addresses that
# check approved (`pinned_stream_pool`), which closes the DNS-rebinding window.
# What differs is the body: gigabytes, written to a file as it arrives, never
# held, and stopped the moment it passes `max_bytes`.

class DownloadRefused(Exception):
    """The download stopped, with a sentence for a person."""


def download_public_url(
    url: str,
    dest_path: str,
    *,
    max_bytes: int,
    timeout: float = 60.0,
    max_redirects: int = 5,
    on_progress: Callable[[int, Optional[int]], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
    resolve_public_ips: Callable[[str], list[ipaddress._BaseAddress]] | None = None,
    pool_factory: Callable | None = None,
) -> dict:
    """GET `url` into `dest_path`, following at most `max_redirects`
    redirects, each one checked again. `{"bytes", "sha256", "url", "total"}`
    on success; `DownloadRefused` with a sentence otherwise. `on_progress(n,
    total)` hears every piece (`total` is the declared length, or None).
    Paced through the outbound limiter like every call that leaves.

    The file is the caller's to remove on failure: a partial one may be left."""
    import hashlib

    from src.pinned_transport import _mapped, pinned_stream_pool
    from src.rate_limiter import host_of, outbound

    resolve_public_ips = resolve_public_ips or _resolve_public_ips
    pool_factory = pool_factory or pinned_stream_pool
    limits = {"connect": min(timeout, 15.0), "read": timeout, "write": timeout,
              "pool": min(timeout, 15.0)}
    current = url
    for _ in range(max_redirects + 1):
        try:
            ips = resolve_public_ips(current)
        except httpx.RequestError as e:
            raise DownloadRefused(
                f"Pantheon fetches images only from public addresses, and {current} is not "
                f"one ({e}).") from e
        host = urlparse(current).hostname or ""
        outbound.acquire(host_of(current))
        headers = [(b"Accept-Encoding", b"identity"), (b"Accept", b"*/*"),
                   (b"User-Agent", b"Pantheon")]
        try:
            with pool_factory(ips) as pool, pool.stream(
                    "GET", current, headers=headers, extensions={"timeout": limits}) as response:
                status = response.status
                found = {k.decode("latin-1").lower(): v.decode("latin-1")
                         for k, v in response.headers}
                outbound.observe(host_of(current), status, found)
                if status in (301, 302, 303, 307, 308):
                    location = found.get("location")
                    if not location:
                        raise DownloadRefused(f"{host} sent a redirect that goes nowhere.")
                    current = urljoin(current, location)
                    continue
                if status != 200:
                    raise DownloadRefused(f"{host} answered {status}, not the image.")
                encoding = (found.get("content-encoding") or "").strip().lower()
                if encoding and encoding != "identity":
                    raise DownloadRefused(
                        f"{host} sent the image compressed ({encoding}), so its size cannot "
                        "be held to the limit while it arrives.")
                raw = found.get("content-length") or ""
                total = int(raw) if raw.isdigit() else None
                if total is not None and total > max_bytes:
                    raise DownloadRefused(
                        f"The image is {_gib(total)}, over the {_gib(max_bytes)} limit.")
                digest = hashlib.sha256()
                got = 0
                with open(dest_path, "wb") as out:
                    for chunk in response.iter_stream():
                        got += len(chunk)
                        if got > max_bytes:
                            raise DownloadRefused(
                                f"The image passed the {_gib(max_bytes)} limit, so the "
                                "download was stopped.")
                        digest.update(chunk)
                        out.write(chunk)
                        if on_progress is not None:
                            on_progress(got, total)
                        if cancelled is not None and cancelled():
                            raise DownloadRefused("The download was stopped.")
                if total is not None and got != total:
                    raise DownloadRefused(
                        f"{host} ended the download at {got:,} of {total:,} bytes.")
                return {"bytes": got, "sha256": digest.hexdigest(), "url": current,
                        "total": total}
        except DownloadRefused:
            raise
        except Exception as e:  # noqa: BLE001 — a transport failure, said once
            outbound.note_failure(host_of(current))
            kind = type(_mapped(e) or e).__name__
            raise DownloadRefused(f"The download from {host} failed ({kind}).") from e
    raise DownloadRefused(f"{url} redirected more than {max_redirects} times.")


def _gib(n: int) -> str:
    return f"{n / 1024 ** 3:.1f} GiB"
