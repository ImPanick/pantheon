# SPDX-License-Identifier: AGPL-3.0-or-later
"""A debug adapter that speaks over a socket, put on a pipe (`code-ide` P7, `B2327`).

Pantheon talks to every debug adapter over one of the workstation's pipe
processes (`workstation/code_procs.py`): what it writes is the adapter's stdin,
what it reads is the adapter's stdout. Most adapters speak DAP there already
(debugpy, gdb, lldb-dap, netcoredbg). Two do not: Delve dials a client back
(`dlv dap --client-addr`) and vscode-js-debug listens on a port. This script,
run in the workstation as the account (`python3 -I -c <this file> MODE ...`),
stands in between and pumps bytes both ways. It uses the standard library
only, binds 127.0.0.1 only, and ends when either side does.

Modes:

  listen ARGV...   open a port, start ARGV with `{port}` replaced by it, and
                   take the one connection the adapter makes (Delve).
  serve ARGV...    pick a port, start ARGV with `{port}` replaced by it, and
                   connect to it once it listens (js-debug's server).
  connect PORT     connect to an adapter already listening on PORT (a child
                   session js-debug asks for with `startDebugging`).

Whichever port is used is said on stderr as `PANTHEON-DAP-PORT <n>`, so a
child session can be connected to the same server.
"""
import os
import socket
import subprocess
import sys
import threading
import time

WAIT_S = 30.0


def _say_port(port):
    sys.stderr.write(f"PANTHEON-DAP-PORT {port}\n")
    sys.stderr.flush()


def _start(argv, port):
    return subprocess.Popen([a.replace("{port}", str(port)) for a in argv],
                            stdin=subprocess.DEVNULL, stdout=sys.stderr, stderr=sys.stderr)


def _pump(sock, child=None):
    done = threading.Event()

    def up():
        try:
            while True:
                data = os.read(0, 65536)
                if not data:
                    break
                sock.sendall(data)
        except OSError:  # the adapter closed its socket: the session is over, and `done` says so
            pass
        done.set()

    def down():
        try:
            while True:
                data = sock.recv(65536)
                if not data:
                    break
                os.write(1, data)
        except OSError:  # the workstation closed the pipe: the session is over, and `done` says so
            pass
        done.set()

    for fn in (up, down):
        threading.Thread(target=fn, daemon=True).start()
    while not done.wait(0.5):
        if child is not None and child.poll() is not None:
            # The adapter is gone; give its last bytes a moment to arrive.
            time.sleep(0.3)
            break
    try:
        sock.close()
    except OSError:  # closing a socket that already failed: nothing left to lose
        pass
    if child is not None and child.poll() is None:
        child.terminate()
        try:
            child.wait(5)
        except subprocess.TimeoutExpired:
            child.kill()
    return 0 if child is None else (child.returncode or 0)


def _connect(port, child=None):
    deadline = time.monotonic() + WAIT_S
    while True:
        try:
            return socket.create_connection(("127.0.0.1", port), timeout=5)
        except OSError:
            if time.monotonic() > deadline or (child is not None and child.poll() is not None):
                raise
            time.sleep(0.1)


def main(args):
    if not args:
        sys.stderr.write("usage: listen ARGV... | serve ARGV... | connect PORT\n")
        return 2
    mode, rest = args[0], args[1:]
    if mode == "connect" and len(rest) == 1 and rest[0].isdigit():
        port = int(rest[0])
        sock = _connect(port)
        sock.settimeout(None)
        _say_port(port)
        return _pump(sock)
    if mode == "listen" and rest:
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        port = server.getsockname()[1]
        _say_port(port)
        child = _start(rest, port)
        server.settimeout(WAIT_S)
        try:
            sock, _ = server.accept()
        except OSError:
            child.kill()
            sys.stderr.write("The debug adapter never connected.\n")
            return 1
        finally:
            server.close()
        sock.settimeout(None)
        return _pump(sock, child)
    if mode == "serve" and rest:
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        child = _start(rest, port)
        try:
            sock = _connect(port, child)
        except OSError:
            child.kill()
            sys.stderr.write("The debug adapter never listened.\n")
            return 1
        sock.settimeout(None)
        _say_port(port)
        return _pump(sock, child)
    sys.stderr.write("usage: listen ARGV... | serve ARGV... | connect PORT\n")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
