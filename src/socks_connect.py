# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2669`. An SSH `ProxyCommand` that reaches a host through a SOCKS5 proxy.

Host-access phase H4. Pantheon in Docker joins a tailnet through the
`tailscale` sidecar, which runs in userspace and offers a SOCKS5 proxy on a
network only Pantheon shares with it. `ssh` then reaches a tailnet host with

    ProxyCommand=python3 -I src/socks_connect.py <proxy host> <proxy port> %h %p

This file is that command: it asks the proxy for one connection (SOCKS5, no
authentication, the host by name so the tailnet resolves it) and then copies
bytes between ssh and the connection until either side closes. Stdlib only,
run with `-I`, so nothing from the app is imported into a process ssh starts.
"""
from __future__ import annotations

import os
import selectors
import socket
import struct
import sys

TIMEOUT = 10


class SocksError(Exception):
    pass


_REPLIES = {1: "the proxy failed", 2: "the tailnet's policy does not allow it", 3: "the network is unreachable",
            4: "the host is unreachable", 5: "the host refused the connection", 6: "the proxy's time ran out",
            7: "the proxy refused the command", 8: "the proxy refused the address type"}


def _read(sock: socket.socket, n: int) -> bytes:
    data = b""
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            raise SocksError("the proxy closed the connection")
        data += chunk
    return data


def connect(proxy_host: str, proxy_port: int, host: str, port: int) -> socket.socket:
    """A socket connected to `host:port` through the SOCKS5 proxy."""
    sock = socket.create_connection((proxy_host, proxy_port), timeout=TIMEOUT)
    sock.sendall(b"\x05\x01\x00")
    if _read(sock, 2) != b"\x05\x00":
        sock.close()
        raise SocksError("the proxy wants authentication this connector does not offer")
    name = host.encode("idna")
    if not 0 < len(name) < 256:
        raise SocksError("the host name is too long")
    sock.sendall(b"\x05\x01\x00\x03" + bytes([len(name)]) + name + struct.pack(">H", port))
    head = _read(sock, 4)
    if head[1] != 0:
        sock.close()
        raise SocksError(_REPLIES.get(head[1], f"the proxy answered {head[1]}"))
    kind = head[3]
    _read(sock, {1: 4, 4: 16}.get(kind) or _read(sock, 1)[0])
    _read(sock, 2)
    sock.settimeout(None)
    return sock


def relay(sock: socket.socket, stdin_fd: int = 0, stdout_fd: int = 1) -> None:
    """Copy bytes both ways until one side closes."""
    sel = selectors.DefaultSelector()
    sel.register(sock, selectors.EVENT_READ, "net")
    sel.register(stdin_fd, selectors.EVENT_READ, "in")
    open_in = True
    while True:
        for key, _ in sel.select():
            if key.data == "net":
                data = sock.recv(65536)
                if not data:
                    return
                view = memoryview(data)
                while view:
                    view = view[os.write(stdout_fd, view):]
            else:
                data = os.read(stdin_fd, 65536)
                if not data:
                    sel.unregister(stdin_fd)
                    open_in = False
                    try:
                        sock.shutdown(socket.SHUT_WR)
                    except OSError:
                        return  # the connection is already gone; nothing left to copy
                    continue
                sock.sendall(data)
        if not open_in and not sel.get_map():
            return


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 4:
        print("usage: socks_connect.py PROXY_HOST PROXY_PORT HOST PORT", file=sys.stderr)
        return 2
    try:
        sock = connect(args[0], int(args[1]), args[2], int(args[3]))
    except (OSError, SocksError, ValueError) as e:
        print(f"Through the tailnet proxy at {args[0]}:{args[1]}, {args[2]} could not be reached: {e}",
              file=sys.stderr)
        return 255
    relay(sock)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
