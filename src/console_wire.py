# SPDX-License-Identifier: AGPL-3.0-or-later
"""The ways onto a console: SSH to what the serial port hangs off (a console
server, a server's management controller, or the thing itself), and a serial
cable on the machine Pantheon runs on. `B2794`.

Over SSH a key exchange is post-quantum hybrid or there is no connection, as
everywhere in Pantheon (`host_ssh`). Old gear is the exception, twice off by
default: an admin says how far Pantheon may go (`oob.old_gear`), and then a
person says so for each thing. One step is a classical key exchange
(`CLASSICAL`); the other is Telnet or a raw port (`ClearWire`), where the login
and everything after it cross that network readable. What only SHA-1 would open
is not offered at all: that is broken today, not one day.

Nothing here can send a serial break. On most gear a break while it starts is the
door to its boot loader, and on some it stops a running device.

A wire carries bytes. What they mean is `console_words`; when they may be sent is
`consoles`.
"""
from __future__ import annotations

import asyncio
import glob
import logging
import os
import re
import secrets
import shutil
import stat
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

#: Offered only for gear a person let use them, one by one, newest first.
CLASSICAL = ("curve25519-sha256", "curve25519-sha256@libssh.org", "ecdh-sha2-nistp521", "ecdh-sha2-nistp384",
             "ecdh-sha2-nistp256", "diffie-hellman-group18-sha512", "diffie-hellman-group16-sha512",
             "diffie-hellman-group-exchange-sha256", "diffie-hellman-group14-sha256")
OPEN_SECONDS = 25
BAUDS = (9600, 19200, 38400, 57600, 115200, 230400)
#: Where a serial port shows on Linux and macOS, and in Pantheon's container
#: when its overlay hands it one (`docker/serial.yml`).
_PORTS = ("/dev/serial/by-id/*", "/dev/ttyUSB*", "/dev/ttyACM*", "/dev/ttyS*", "/dev/ttyAMA*", "/dev/cu.usb*")


class WireRefused(Exception):
    """A sentence: why there is no console."""


#: How much of what came waits here to be read. A console nobody looks at, and
#: one that never stops, wait at the far end after that.
WAITING_MAX = 1024 * 1024


class Wire:
    """Bytes in and out. `read` waits up to `seconds` for something and answers
    `b""` for nothing, or raises `WireRefused` when the wire is gone."""

    def __init__(self) -> None:
        self._in: asyncio.Queue = asyncio.Queue()
        self._waiting = 0
        self._room = asyncio.Event()
        self.gone: Optional[str] = None

    def _keep(self, data: bytes) -> None:
        self._waiting += len(data)
        self._in.put_nowait(data)

    async def _came(self, data: bytes) -> None:
        """`data` to be read, once there is room for it."""
        while self._waiting >= WAITING_MAX:
            self._room.clear()
            await self._room.wait()
        self._keep(data)

    async def read(self, seconds: float) -> bytes:
        if self.gone and self._in.empty():
            raise WireRefused(self.gone)
        try:
            got = await asyncio.wait_for(self._in.get(), timeout=seconds)
        except asyncio.TimeoutError:
            return b""
        while not self._in.empty():
            got += self._in.get_nowait()
        self._waiting -= len(got)
        self._room.set()
        if not got and self.gone:
            raise WireRefused(self.gone)
        return got

    async def write(self, data: bytes) -> None:
        raise NotImplementedError

    async def close(self) -> None:
        raise NotImplementedError


# ── SSH ──────────────────────────────────────────────────────────────────────

def _say(name: str, who: str, said: str, classical: bool) -> str:
    low = said.lower()
    if "no matching key exchange" in low:
        offer = re.search(r"their offer: (\S+)", said, re.I)
        theirs = (offer[1] if offer else "").split(",")
        if classical or not any(k in CLASSICAL for k in theirs):
            return (f"“{name}” offers only key exchanges that are broken or unknown ({', '.join(theirs)[:200]}), so Pantheon "
                    "does not sign in to it over SSH. Newer firmware may bring a better one; a serial cable works meanwhile.")
        return (f"“{name}” has no post-quantum key exchange, so Pantheon did not sign in. A person can let this one use a "
                "classical one, in Settings → Networks under “Old gear”, and then in its settings on the Network page.")
    if "no matching host key" in low:
        return f"“{name}” has only a host key type that is broken today (SHA-1). Give it a new key or newer firmware."
    if "no matching cipher" in low or "no matching mac" in low:
        return f"“{name}” offers only ciphers that are broken today. Newer firmware may bring better ones."
    if "host key verification failed" in low or "identification has changed" in low:
        return (f"“{name}” answered with another host key than the one kept for it, so nothing was sent. If it was replaced "
                "or reset, set its console up again and compare the key.")
    if "permission denied" in low or "too many authentication" in low:
        return f"“{name}” did not take the login for “{who}”."
    if any(w in low for w in ("timed out", "no route", "unreachable", "refused", "could not resolve")):
        return f"“{name}” does not answer. {said.strip().splitlines()[-1][:200]}"
    last = next((ln for ln in reversed(said.splitlines()) if ln.strip()), "it gave no reason")
    return f"“{name}” closed the connection: {last.strip()[:200]}"


class SSHWire(Wire):
    """One interactive session through this machine's OpenSSH, its pipes ours."""

    def __init__(self) -> None:
        super().__init__()
        self._tmp: Optional[Path] = None
        self._proc: Any = None
        self._said = b""
        self._tasks: List[asyncio.Task] = []

    @classmethod
    async def open(cls, *, name: str, address: str, port: int, user: str, secret: str, host_key: str,
                   classical: bool = False) -> "SSHWire":
        from src import host_ssh as S
        if not host_key:
            raise WireRefused(f"The SSH key of “{name}” was never compared. Set up its console on the Network page.")
        if not re.fullmatch(r"[\w.@:+=/%-]{1,128}", user or "") or user.startswith("-"):
            raise WireRefused(f"The user name for “{name}” is not one SSH takes.")
        try:
            kex = await asyncio.to_thread(S.offered_kex)
        except S.SSHError as e:
            if not classical:
                raise WireRefused(str(e)) from None
            kex = []
        if classical:
            kex = kex + [k for k in CLASSICAL if k not in kex]
        self = cls()
        self._tmp = tmp = Path(await asyncio.to_thread(tempfile.mkdtemp, "", "pantheon-console-"))
        try:
            alias = "pantheon-console"
            (tmp / "known_hosts").write_text(f"{alias} {S.clean_host_key(host_key)}\n")
            env = S._clean_env()
            if "PRIVATE KEY-----" in secret:
                S._write_private(tmp / "id", secret.strip() + "\n")
                how = ["-o", "BatchMode=yes", "-o", "PubkeyAuthentication=yes", "-o", f"IdentityFile={tmp / 'id'}",
                       "-o", "PasswordAuthentication=no", "-o", "KbdInteractiveAuthentication=no"]
            else:
                ask = tmp / "ask"
                ask.write_text("#!/bin/sh\nprintf '%s\\n' \"$PANTHEON_ASK\"\n")
                ask.chmod(0o700)
                env.update(SSH_ASKPASS=str(ask), SSH_ASKPASS_REQUIRE="force", DISPLAY=":0", PANTHEON_ASK=secret)
                how = ["-o", "PubkeyAuthentication=no", "-o", "NumberOfPasswordPrompts=1",
                       "-o", "PreferredAuthentications=password,keyboard-interactive"]
            # Said by our own ssh, on this side, the moment it is signed in.
            token = f"pantheon-{secrets.token_hex(12)}"
            argv = [S._bin("ssh") or "ssh", "-F", os.devnull, "-tt", "-e", "none", "-o", "IdentitiesOnly=yes",
                    "-o", "IdentityAgent=none", *how, "-o", f"UserKnownHostsFile={tmp / 'known_hosts'}",
                    "-o", f"GlobalKnownHostsFile={os.devnull}", "-o", f"HostKeyAlias={alias}",
                    "-o", "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no", "-o", "CheckHostIP=no",
                    "-o", f"KexAlgorithms={','.join(kex)}", "-o", "ForwardAgent=no", "-o", "ForwardX11=no",
                    "-o", "ClearAllForwardings=yes", "-o", "PermitLocalCommand=yes", "-o", f"LocalCommand=echo {token}",
                    "-o", "ServerAliveInterval=20", "-o", "ServerAliveCountMax=3", "-o", "ConnectTimeout=10",
                    "-o", "LogLevel=INFO", "-p", str(int(port)), "-l", user, "--", address]
            env["SHELL"] = "/bin/sh"
            self._proc = await asyncio.create_subprocess_exec(
                *argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                env=env, start_new_session=True)
            self._tasks = [asyncio.create_task(self._pump()), asyncio.create_task(self._errors())]
            await self._signed_in(token.encode(), name, user, secret, classical)
            return self
        except S.SSHError as e:
            await self.close()
            raise WireRefused(str(e)) from None
        except FileNotFoundError:
            await self.close()
            raise WireRefused("OpenSSH is not installed on the machine Pantheon runs on.") from None
        except BaseException:
            await self.close()
            raise

    async def _pump(self) -> None:
        while True:
            chunk = await self._proc.stdout.read(65536)
            if not chunk:
                await self._proc.wait()
                self.gone = "The console closed the connection."
                self._keep(b"")
                return
            await self._came(chunk)

    async def _errors(self) -> None:
        while chunk := await self._proc.stderr.read(4096):
            self._said = (self._said + chunk)[-8000:]

    async def _signed_in(self, token: bytes, name: str, user: str, secret: str, classical: bool) -> None:
        got = b""
        ends = asyncio.get_running_loop().time() + OPEN_SECONDS
        while token not in got:
            left = ends - asyncio.get_running_loop().time()
            try:
                if left <= 0:
                    raise WireRefused("")
                got += await self.read(left)
            except WireRefused:
                await asyncio.sleep(0.05)       # its last words
                from src.vault import scrub
                said = scrub(self._said.decode(errors="replace"), [secret])
                raise WireRefused(f"“{name}” did not answer within {OPEN_SECONDS} seconds." if left <= 0 and not said.strip()
                                  else _say(name, user, said, classical)) from None
        rest = got.replace(token + b"\r\n", b"").replace(token + b"\n", b"")
        if rest:
            self._keep(rest)

    async def write(self, data: bytes) -> None:
        if self.gone or self._proc is None or self._proc.stdin.is_closing():
            raise WireRefused(self.gone or "The console closed the connection.")
        try:
            self._proc.stdin.write(data)
            await self._proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            raise WireRefused("The console closed the connection.") from None

    async def close(self) -> None:
        self.gone = self.gone or "This console is closed."
        if self._proc is not None and self._proc.returncode is None:
            self._proc.terminate()
            try:
                await asyncio.wait_for(self._proc.wait(), timeout=3)
            except asyncio.TimeoutError:
                self._proc.kill()
                await self._proc.wait()
        for t in self._tasks:
            t.cancel()
        if self._tmp is not None:
            await asyncio.to_thread(shutil.rmtree, self._tmp, ignore_errors=True)


# ── in the clear ─────────────────────────────────────────────────────────────

_IAC, _SB, _SE = 0xFF, 0xFA, 0xF0
_WILL, _WONT, _DO, _DONT = 0xFB, 0xFC, 0xFD, 0xFE
#: What the far end may do: echo what is typed, and not take turns.
_TELNET_YES = (1, 3)


class ClearWire(Wire):
    """Telnet, or a raw port, which is Telnet that never negotiates. Nothing on
    it is hidden from that network, and nothing proves who answers: only for a
    thing a person let use it, and Apollo changes nothing over it."""

    def __init__(self, reader: Any, writer: Any):
        super().__init__()
        self._reader, self._writer = reader, writer
        self._held, self._talks = b"", False
        self._task = asyncio.create_task(self._pump())

    @classmethod
    async def open(cls, *, name: str, address: str, port: int) -> "ClearWire":
        try:
            return cls(*await asyncio.wait_for(asyncio.open_connection(address, port), timeout=10))
        except (OSError, asyncio.TimeoutError) as e:
            raise WireRefused(f"“{name}” does not answer on port {port}. {e or 'It timed out.'}") from None

    async def _pump(self) -> None:
        try:
            while chunk := await self._reader.read(65536):
                text, answer = self._telnet(self._held + chunk)
                if answer:
                    self._writer.write(answer)
                    await self._writer.drain()
                if text:
                    await self._came(text)
        except OSError:
            pass        # it hung up, which is what `gone` says
        self.gone = self.gone or "The console closed the connection."
        self._keep(b"")

    def _telnet(self, data: bytes) -> tuple:
        """`(what it showed, what to answer)`. Every option is refused but the
        two that make it a terminal; half a sequence waits for its rest."""
        out, answer, i, self._held = bytearray(), bytearray(), 0, b""
        while i < len(data):
            if data[i] != _IAC:
                out.append(data[i])
                i += 1
                continue
            verb = data[i + 1] if i + 1 < len(data) else None
            if verb == _IAC:
                out.append(_IAC)
                i += 2
            elif verb is None or (_WILL <= verb <= _DONT and i + 2 >= len(data)):
                break
            elif _WILL <= verb <= _DONT:
                self._talks, option = True, data[i + 2]
                if verb == _WILL:
                    answer += bytes((_IAC, _DO if option in _TELNET_YES else _DONT, option))
                elif verb == _DO:
                    answer += bytes((_IAC, _WILL if option == 3 else _WONT, option))
                i += 3
            elif verb == _SB:
                end = data.find(bytes((_IAC, _SE)), i)
                if end < 0:
                    break
                i = end + 2
            else:
                i += 2
        self._held = data[i:][:4096]
        return bytes(out).replace(b"\r\0", b"\r"), bytes(answer)

    async def write(self, data: bytes) -> None:
        if self.gone:
            raise WireRefused(self.gone)
        try:
            self._writer.write(data.replace(b"\r", b"\r\0") if self._talks else data)
            await self._writer.drain()
        except OSError:
            raise WireRefused("The console closed the connection.") from None

    async def close(self) -> None:
        self.gone = self.gone or "This console is closed."
        self._task.cancel()
        self._writer.close()


# ── a cable ──────────────────────────────────────────────────────────────────

def serial_ports() -> List[str]:
    """The serial ports this machine has, the ones that keep their name first."""
    out: List[str] = []
    same: set = set()
    for pattern in _PORTS:
        for path in sorted(glob.glob(pattern)):
            real = os.path.realpath(path)
            if real not in same and _a_port(path):
                same.add(real)
                out.append(path)
    return out


def _a_port(path: str) -> bool:
    """A character device where serial ports are, and nothing else a path could
    lead to."""
    try:
        real = os.path.realpath(path)
        return bool(re.fullmatch(r"/dev/(?:tty(?:USB|ACM|S|AMA)\d+|cu\.usb[\w.-]+)", real)) \
            and stat.S_ISCHR(os.stat(real).st_mode)
    except OSError:
        return False


class SerialWire(Wire):
    """A serial port of this machine, held by nobody else while it is open."""

    def __init__(self, fd: int):
        super().__init__()
        self._fd: Optional[int] = fd
        self._before: Any = None
        self._loop = asyncio.get_running_loop()

    @classmethod
    async def open(cls, *, device: str, baud: int) -> "SerialWire":
        try:
            import errno
            import fcntl
            import termios
            import tty
        except ImportError:
            raise WireRefused("A serial cable needs Pantheon on Linux or macOS. On this machine, use a console server over "
                              "SSH.") from None
        speed = getattr(termios, f"B{int(baud)}", None) if int(baud) in BAUDS else None
        if speed is None:
            raise WireRefused(f"{baud} is not a speed a console runs at. It is one of {', '.join(map(str, BAUDS))}.")
        if not await asyncio.to_thread(_a_port, device):
            raise WireRefused(f"There is no serial port {device} on the machine Pantheon runs on. Is the cable in?")
        try:
            fd = os.open(device, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except PermissionError:
            raise WireRefused(f"Pantheon may not open {device}. Give its container the port and its group "
                              "(docker/serial.yml).") from None
        except OSError as e:
            raise WireRefused(f"Something else has {device} open." if e.errno == errno.EBUSY
                              else f"{device} did not open: {e.strerror}.") from None
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.ioctl(fd, termios.TIOCEXCL)
        except OSError:
            os.close(fd)
            raise WireRefused(f"Something else has {device} open.") from None
        self = cls(fd)
        self._before = termios.tcgetattr(fd)
        tty.setraw(fd, termios.TCSANOW)
        attrs = termios.tcgetattr(fd)
        # 8N1, nobody hanging up when it closes, no flow control and no waiting
        # for a modem; an incoming break is ignored and never sent.
        attrs[0] = (attrs[0] | termios.IGNBRK) & ~(termios.BRKINT | termios.IXON | termios.IXOFF)
        attrs[2] = (attrs[2] | termios.CLOCAL | termios.CREAD | termios.CS8) \
            & ~(termios.HUPCL | termios.PARENB | termios.CSTOPB | getattr(termios, "CRTSCTS", 0))
        attrs[4] = attrs[5] = speed
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
        self._loop.add_reader(fd, self._ready)
        return self

    def _ready(self) -> None:
        try:
            got = os.read(self._fd, 65536) if self._fd is not None else b""
        except BlockingIOError:
            return
        except OSError:
            got = b""
        if not got:
            self.gone = "The serial cable is gone."
            if self._fd is not None:
                self._loop.remove_reader(self._fd)
        # A cable has nobody at the other end to wait: what nobody read is let go.
        if not got or self._waiting < WAITING_MAX:
            self._keep(got)

    async def write(self, data: bytes) -> None:
        for at in range(0, len(data), 16):          # many devices take a console only slowly
            rest = data[at:at + 16]
            while rest:
                if self._fd is None or self.gone:
                    raise WireRefused(self.gone or "This console is closed.")
                try:
                    rest = rest[os.write(self._fd, rest):]
                except BlockingIOError:
                    pass            # its buffer is full: a moment later it is not
                except OSError:
                    raise WireRefused("The serial cable is gone.") from None
                await asyncio.sleep(0.01)

    async def close(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        self._loop.remove_reader(fd)
        import fcntl
        import termios
        try:
            # Exclusive is the port's, not this handle's: left on, it outlives
            # the close for as long as anything else holds the port.
            fcntl.ioctl(fd, termios.TIOCNXCL)
            if self._before is not None:
                termios.tcsetattr(fd, termios.TCSANOW, self._before)
        except (OSError, termios.error):
            pass        # the cable is out: there is nothing to give back
        os.close(fd)
        self.gone = self.gone or "This console is closed."


def describe(way: Dict[str, Any]) -> str:
    """How a console is reached, in a few words."""
    if way.get("way") == "serial":
        return f"a serial cable, {way.get('device')} at {way.get('baud')}"
    if way.get("way") == "clear":
        return f"Telnet to “{way.get('via_name')}”, port {way.get('port')}, readable on that network"
    return f"SSH to “{way.get('via_name')}”" + (f", port {way['port']}" if way.get("port") not in (None, 22) else "")


__all__ = ["BAUDS", "CLASSICAL", "ClearWire", "SSHWire", "SerialWire", "Wire", "WireRefused", "describe", "serial_ports"]
