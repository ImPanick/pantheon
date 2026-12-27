# SPDX-License-Identifier: AGPL-3.0-or-later
"""Machines and a web API to change, on a computer without an SSH server.

A machine here is a folder of its own and the real change gate (`netagent/change.py`)
started as SSH starts it: a new process and a new session for every line, the line in
`SSH_ORIGINAL_COMMAND`. Its commands, its timer and what the timer left on disk are
real. Only the way there is a stand-in for `ssh`, and it is open while the file `way-in`
is in the machine's folder, so a command that moves that file away shuts Pantheon out.
"""
from __future__ import annotations

import asyncio
import http.server
import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

from src import host_ssh as S
from src import hosts as H
from src import infra as I
from src import infra_check as IC
from src.agent_tools import hosts_tools as HT
from src.agent_tools import infra_tools as T

ROOT = Path(__file__).resolve().parents[1]
#: Loopback addresses, one for each thing.
AT = {"Rack": "127.10.0.10", "Shelf": "127.10.0.11", "Edge": "127.10.0.20"}


class Machine:
    def __init__(self, folder: Path):
        self.dir, self.way_in = folder, folder / "way-in"
        folder.mkdir()
        self.way_in.write_text("open")
        self.heard: list = []
        self.gate = folder / "gate.py"
        self.gate.write_text(
            f"import sys; sys.path.insert(0, {str(ROOT)!r}); from pathlib import Path; from netagent import change\n"
            f"change.GUARD_SECONDS = (1, 600); change.HOLD_PATHS = (Path({str(folder / 'hold')!r}),)\n"
            "sys.exit(change.main([]))\n")

    async def line(self, line: str, timeout: float) -> dict:
        self.heard.append(line)
        if not self.way_in.exists():
            return {"error": "The connection was refused.", "exit_code": 1}
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-I", str(self.gate), stdout=-1, stderr=-1, stdin=-3, start_new_session=True,
            env={"PATH": os.environ["PATH"], "HOME": str(self.dir), "SSH_ORIGINAL_COMMAND": line})
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
        if not self.way_in.exists():        # the answer has no way back either
            return {"error": "The connection was lost.", "exit_code": 1}
        got = json.loads(out.decode().strip().splitlines()[-1])
        return {"error": got.get("error"), "refused": True, "exit_code": 1} if got.get("allowed") is False else got

    def timers(self) -> list:
        """What each timer left here came to."""
        return sorted(p.suffix[1:] for p in (self.dir / ".pantheon-guard").glob("*.*"))


class _Api(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _go(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        self.server.asked.append((self.command, self.path, body))
        code, said, *more = self.server.answer(self.command, self.path, body)
        if code is None:                    # it did it, and the connection went before it said so
            self.close_connection = True
            return
        data = (said if isinstance(said, str) else json.dumps(said)).encode()
        self.send_response(code)
        for k, v in (("Content-Length", str(len(data))), *more):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_PUT = do_DELETE = _go

    def log_message(self, *a):
        pass


class Yard:
    """Two machines, “Rack” and “Shelf”, and “Edge”, which has only a web API."""
    def __init__(self, db, machines, api):
        self.db, self.machines, self.api = db, machines, api
        self.rack, self.shelf = machines["rack-box"], machines["shelf-box"]

    def card(self, plan: dict, owner: str = "ada") -> dict:
        return T.card_summary(json.dumps({"action": "change", **plan}), owner)

    async def change(self, plan: dict, *, owner: str = "ada", card: object = None) -> dict:
        text = json.dumps({"action": "change", **plan})
        return await T.run_infra(text, owner=owner, session_id="chat-1", shown=card or self.card(plan, owner))

    def go(self, plan: dict, **kw) -> dict:
        return asyncio.run(self.change(plan, **kw))

    def plans(self, owner: str = "ada") -> list:
        from src import infra_plan as P
        self.db.expire_all()
        return P.listing(self.db, owner)


def free_port(address: str) -> int:
    import socket
    with socket.socket() as s:
        s.bind((address, 0))
        return s.getsockname()[1]


@pytest.fixture()
def yard(world, monkeypatch, tmp_path):  # noqa: F811 — `world` is the test file's own import
    never = tuple(c for c in I.NEVER_CIDRS if c != "127.0.0.0/8") + ("127.0.0.0/16",)
    monkeypatch.setattr(I, "NEVER_CIDRS", never)
    monkeypatch.setattr(IC, "NEVER", {"name": "loopback", "cidrs": list(never)})
    import src.tool_security as TS
    monkeypatch.setattr(TS, "blocked_tools_for_owner", lambda owner, **kw: set())
    monkeypatch.setattr(H, "_groups_of", lambda user: [])
    monkeypatch.setattr(H, "may_use", lambda user, privilege=H.PRIVILEGE: user == "ada")
    monkeypatch.setattr(HT, "_admin", lambda owner: False)
    for name, value in (("GUARD_SECONDS", 3), ("GUARD_RETRY_SECONDS", 0.5), ("GUARD_GRACE_SECONDS", 6.0)):
        monkeypatch.setattr(H, name, value)
    machines = {n: Machine(tmp_path / n) for n in ("rack-box", "shelf-box")}

    async def run(host, tier, line, *, timeout=30.0):
        return await machines[host["name"]].line(line, timeout)
    monkeypatch.setattr(S, "run", run)
    monkeypatch.setattr(S, "_setting", lambda key, default=None: default)
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from src import netagent_client as NC
    monkeypatch.setattr(NC, "_setting", lambda key: "")
    api = http.server.ThreadingHTTPServer((AT["Edge"], 0), _Api)
    api.asked, api.answer = [], lambda method, path, body: (200, {"ok": True})
    threading.Thread(target=api.serve_forever, daemon=True).start()
    db = world()
    for thing, name in (("Rack", "rack-box"), ("Shelf", "shelf-box")):
        key = Ed25519PrivateKey.generate().public_key().public_bytes(ser.Encoding.OpenSSH, ser.PublicFormat.OpenSSH).decode()
        H.save_host({"name": name, "backend": "ssh", "address": AT[thing], "port": 22, "owner": "ada", "host_key": key})
        I.add(db, "ada", {"name": thing, "address": AT[thing], "kind": "server"})
    I.add(db, "ada", {"name": "Edge", "address": f"http://{AT['Edge']}:{api.server_address[1]}"})
    yield Yard(db, machines, api)
    api.shutdown()
    api.server_close()
    db.close()


def wait_for(what, seconds: float = 10.0):
    ends = time.monotonic() + seconds
    while time.monotonic() < ends:
        got = what()
        if got:
            return got
        time.sleep(0.05)
    raise AssertionError("it did not happen in time")
