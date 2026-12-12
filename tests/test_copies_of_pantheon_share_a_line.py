# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2569` — copies of Pantheon on one database tell each other what happens now.

Team collaboration plan, phase 10, part 1: "Cross-process bus for presence and
live editing (Postgres LISTEN/NOTIFY, Redis optional)", closing gap G20.

  * the line is chosen once: ``PANTHEON_BUS_URL`` (Redis or Postgres, or off),
    else a Postgres database's own LISTEN/NOTIFY, else nothing on SQLite;
  * a copy never hears itself, a message to one copy reaches only it, an ask
    gets the first answer, and a message too big for Postgres is not sent;
  * the Redis line speaks Redis's own protocol, with a password, end to end;
  * a chat's hold on a file taken on one copy refuses another copy's chat,
    shows in its strip, and lapses when that copy stops saying it runs;
  * the live documents are kept by the copy holding the duties lease: their
    routes are passed to it, it tells the others who is in each project's
    files, and an agent's tool on another copy has it write out, hold and
    merge the documents;
  * the readiness report says which line this copy uses.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import socketserver
import subprocess
import tempfile
import threading
import time

import pytest


# ── a line between copies, inside one test ──────────────────────────────────

class _Hub:
    """Every bus on it hears what the others publish, on the test's loop."""

    def __init__(self):
        self.buses = []
        self.said = []


class _HubLine:
    kind = "hub"
    shared = True

    def __init__(self, hub):
        self.hub = hub
        self.me = None

    def start(self, arrive):
        pass

    def send(self, payload):
        self.hub.said.append(json.loads(payload))
        for b in self.hub.buses:
            if b is not self.me:
                b.deliver(payload)

    def stop(self):
        pass

    def connected(self):
        return True

    def where(self):
        return "a test hub"


def _bus_on(hub, origin):
    from src.bus import Bus
    line = _HubLine(hub)
    b = Bus(line, origin=origin)
    line.me = b
    hub.buses.append(b)
    return b


@pytest.fixture
def run():
    loop = asyncio.new_event_loop()
    yield loop.run_until_complete
    loop.close()


# ── choosing the line ───────────────────────────────────────────────────────

def test_the_line_is_chosen_from_the_setting_and_the_database():
    from src import bus as B
    sqlite = "sqlite:///x.db"
    pg = "postgresql+psycopg2://pan:se%40cret@db:5433/pantheon"
    assert B.choose({}, sqlite).kind == "local"
    got = B.choose({}, pg)
    assert got.kind == "postgres" and got.dsn == "postgresql://pan:se%40cret@db:5433/pantheon"
    assert got.where() == "Postgres at db:5433"
    assert B.choose({"PANTHEON_BUS_URL": "redis://cache:6380/0"}, sqlite).kind == "redis"
    assert B.choose({"PANTHEON_BUS_URL": "rediss://cache"}, pg).where() == "Redis at cache:6379"
    assert B.choose({"PANTHEON_BUS_URL": "off"}, pg).kind == "local"
    assert B.choose({"PANTHEON_BUS_URL": "postgres://u:p@other/x"}, sqlite).dsn == "postgresql://u:p@other/x"
    assert B.choose({"PANTHEON_BUS_URL": "amqp://nope"}, pg).kind == "local"


def test_one_copy_on_sqlite_tells_nobody():
    from src.bus import Bus
    b = Bus()
    assert b.shared is False and b.publish("x", {"a": 1}) is False
    st = b.status()
    assert st["ok"] is True and st["kind"] == "local" and st["shared"] is False


# ── what the line carries ───────────────────────────────────────────────────

def test_a_copy_hears_the_others_and_never_itself(run):
    hub = _Hub()
    a, b, c = (_bus_on(hub, n) for n in "abc")
    heard = {"a": [], "b": [], "c": []}
    for name, bus in (("a", a), ("b", b), ("c", c)):
        bus.on("t", lambda body, origin, name=name: heard[name].append((body, origin)))
    assert a.publish("t", {"n": 1}) is True
    assert heard == {"a": [], "b": [({"n": 1}, "a")], "c": [({"n": 1}, "a")]}
    a.publish("t", {"n": 2}, to="c")
    assert heard["b"] == [({"n": 1}, "a")] and heard["c"][-1] == ({"n": 2}, "a")
    assert b.copies() == 1 and a.status()["copies_heard"] == 0


def test_an_ask_gets_the_first_answer_and_none_when_nobody_answers(run):
    hub = _Hub()
    a, b, c = (_bus_on(hub, n) for n in "abc")
    b.on("who", lambda body, origin: None)            # b stays quiet

    async def c_answers(body, origin):
        return {"me": "c", "you": origin, "q": body["q"]}
    c.on("who", c_answers)

    async def go():
        got = await a.ask("who", {"q": 7}, wait=1.0)
        none = await a.ask("nobody-listens", {}, wait=0.2)
        return got, none
    got, none = run(go())
    assert got == {"me": "c", "you": "a", "q": 7} and none is None
    assert not a.waiting


def test_a_message_too_big_for_postgres_is_not_sent():
    from src.bus import MAX_BYTES
    hub = _Hub()
    a = _bus_on(hub, "a")
    assert a.publish("t", {"x": "y" * (MAX_BYTES + 1)}) is False
    assert hub.said == [] and a.status()["dropped"] == 1


def test_a_line_from_nobody_here_is_ignored():
    hub = _Hub()
    a = _bus_on(hub, "a")
    seen = []
    a.on("t", lambda body, origin: seen.append(body))
    for junk in ("not json", "{}", json.dumps({"o": "a", "t": "t", "b": {}})):
        a.deliver(junk)
    assert seen == []


# ── Redis, spoken directly ──────────────────────────────────────────────────

class _FakeRedis(socketserver.ThreadingTCPServer):
    """AUTH, SUBSCRIBE and PUBLISH, as a Redis server answers them."""
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, password):
        self.password = password
        self.subs = []
        self.lock = threading.Lock()
        super().__init__(("127.0.0.1", 0), _FakeRedisHandler)


def _bulk(s):
    b = s.encode()
    return b"$%d\r\n%s\r\n" % (len(b), b)


class _FakeRedisHandler(socketserver.StreamRequestHandler):
    def _cmd(self):
        line = self.rfile.readline()
        if not line:
            return None
        n = int(line[1:])
        out = []
        for _ in range(n):
            size = int(self.rfile.readline()[1:])
            out.append(self.rfile.read(size + 2)[:-2].decode())
        return out

    def handle(self):
        authed = self.server.password is None
        while True:
            cmd = self._cmd()
            if cmd is None:
                return
            if cmd[0] == "AUTH":
                authed = cmd[-1] == self.server.password
                self.wfile.write(b"+OK\r\n" if authed else b"-WRONGPASS invalid password\r\n")
            elif not authed:
                self.wfile.write(b"-NOAUTH Authentication required.\r\n")
            elif cmd[0] == "SUBSCRIBE":
                with self.server.lock:
                    self.server.subs.append(self.wfile)
                self.wfile.write(b"*3\r\n" + _bulk("subscribe") + _bulk(cmd[1]) + b":1\r\n")
            elif cmd[0] == "PUBLISH":
                with self.server.lock:
                    subs = list(self.server.subs)
                for w in subs:
                    try:
                        w.write(b"*3\r\n" + _bulk("message") + _bulk(cmd[1]) + _bulk(cmd[2]))
                    except OSError:
                        pass
                self.wfile.write(b":%d\r\n" % len(subs))


def _wait_for(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def _two_copies_over(url):
    from src import bus as B
    got = []
    lines = [B.choose({"PANTHEON_BUS_URL": url}, "sqlite:///x") for _ in range(2)]
    for n, line in enumerate(lines):
        line.start(lambda p, n=n: got.append((n, json.loads(p))))
    assert _wait_for(lambda: all(line.connected() for line in lines))
    return lines, got


def test_the_redis_line_carries_a_message_from_one_copy_to_another():
    server = _FakeRedis("s3cret")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    lines, got = _two_copies_over(f"redis://:s3cret@127.0.0.1:{port}/0")
    try:
        lines[0].send(json.dumps({"o": "a", "t": "t", "b": {"x": "é"}}))
        assert _wait_for(lambda: len(got) == 2)
        assert sorted(n for n, _ in got) == [0, 1]   # the copy's own filter is the Bus's job
        assert all(m["b"] == {"x": "é"} for _, m in got)
    finally:
        for line in lines:
            line.stop()
        server.shutdown()
        server.server_close()


def test_a_wrong_redis_password_is_said_and_the_line_stays_down():
    from src.bus import RespError, _Resp
    server = _FakeRedis("right")
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(RespError, match="WRONGPASS"):
            _Resp(f"redis://:wrong@127.0.0.1:{server.server_address[1]}")
    finally:
        server.shutdown()
        server.server_close()


def test_a_redis_line_over_tls_refuses_anything_older_than_tls_1_2(monkeypatch):
    """`rediss://` must not settle for TLS 1.0 or 1.1 on the way to the server."""
    import ssl
    from src import bus as B
    seen: dict = {}
    made = ssl.create_default_context

    def _context(*a, **kw):
        ctx = made(*a, **kw)
        # Stand in for an older OpenSSL whose default still allows TLS 1.0.
        ctx.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED
        return ctx

    class _Stop(Exception):
        pass

    def _wrap(self, sock, server_hostname=None, **kw):
        seen["version"] = self.minimum_version
        raise _Stop()

    monkeypatch.setattr(B.ssl, "create_default_context", _context)
    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", _wrap)
    monkeypatch.setattr(B.socket, "create_connection", lambda *a, **kw: socket.socket())
    with pytest.raises(_Stop):
        B._Resp("rediss://cache:6380")
    assert seen["version"] >= ssl.TLSVersion.TLSv1_2


@pytest.mark.skipif(not shutil.which("redis-server"), reason="no redis-server here")
def test_a_real_redis_server_carries_the_line(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen(["redis-server", "--port", str(port), "--save", "", "--appendonly", "no",
                             "--dir", str(tmp_path)], stdout=subprocess.DEVNULL)
    try:
        assert _wait_for(lambda: _can_connect(port))
        lines, got = _two_copies_over(f"redis://127.0.0.1:{port}")
        try:
            lines[1].send(json.dumps({"o": "b", "t": "t", "b": {"n": 1}}))
            assert _wait_for(lambda: len(got) == 2)
        finally:
            for line in lines:
                line.stop()
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def _can_connect(port):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
        return True
    except OSError:
        return False


def _pg_bin():
    for d in ("/usr/lib/postgresql/17/bin", "/usr/lib/postgresql/16/bin", "/usr/lib/postgresql/15/bin"):
        if os.path.exists(os.path.join(d, "initdb")):
            return d
    return None


@pytest.mark.skipif(_pg_bin() is None or (os.geteuid() == 0 and not shutil.which("runuser")),
                    reason="no Postgres server here")
def test_a_real_postgres_carries_the_line_through_listen_and_notify():
    as_user = ["runuser", "-u", "postgres", "--"] if os.geteuid() == 0 else []
    base = tempfile.mkdtemp(prefix="pg-bus-")
    os.chmod(base, 0o777)
    data, sock = os.path.join(base, "data"), base
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    bin_ = _pg_bin()
    subprocess.run(as_user + [f"{bin_}/initdb", "-D", data, "-A", "trust", "-U", "pan"],
                   check=True, stdout=subprocess.DEVNULL)
    subprocess.run(as_user + [f"{bin_}/pg_ctl", "-D", data, "-w", "-o",
                              f"-p {port} -k {sock} -c listen_addresses=127.0.0.1", "start"],
                   check=True, stdout=subprocess.DEVNULL)
    try:
        url = f"postgresql+psycopg2://pan@127.0.0.1:{port}/postgres"
        from src import bus as B
        got = []
        lines = [B.choose({}, url) for _ in range(2)]
        for n, line in enumerate(lines):
            line.start(lambda p, n=n: got.append((n, json.loads(p))))
        try:
            assert _wait_for(lambda: all(line.connected() for line in lines), 15)
            lines[0].send(json.dumps({"o": "a", "t": "t", "b": {"x": 1}}))
            assert _wait_for(lambda: len(got) == 2, 10)
        finally:
            for line in lines:
                line.stop()
    finally:
        subprocess.run(as_user + [f"{bin_}/pg_ctl", "-D", data, "-m", "fast", "stop"],
                       stdout=subprocess.DEVNULL)
        shutil.rmtree(base, ignore_errors=True)


# ── holds on files, across copies ───────────────────────────────────────────

@pytest.fixture
def two_copies(monkeypatch):
    """This copy ("here") on a hub with one other ("there"), whose messages
    the test says for it."""
    from src import bus as B
    from src import code_claims as C
    from src import code_live as LV
    hub = _Hub()
    here = B._use_for_tests(_bus_on(hub, "here"))
    there = _bus_on(hub, "there")
    C._reset()
    LV._reset_for_tests()
    running = {"s-here", "s-here-2"}
    monkeypatch.setattr(C, "_running", lambda s: s in running)
    monkeypatch.setattr(C, "_room", lambda account, path: account)
    yield hub, here, there, running
    C._reset()
    LV._reset_for_tests()
    B._use_for_tests(B.Bus())


def test_a_hold_taken_here_is_told_and_one_taken_there_refuses_here(two_copies):
    from src import code_claims as C
    hub, _here, there, _running = two_copies
    assert C.take("acct", ["/p/a.py"], "s-here") is None
    told = [m for m in hub.said if m["t"] == "claims"]
    assert told and told[-1]["b"]["take"] == [["acct", "/p/a.py"]] and told[-1]["o"] == "here"
    there.publish("claims", {"take": [["acct", "/p/b.py"]], "session": "s-there",
                             "account": "acct", "since": 100})
    refused = C.take("acct", ["/p/b.py"], "s-here")
    assert refused == {"path": "/p/b.py", "session": "s-there"}
    there.publish("claims", {"take": [["proj", "/p/c.py"]], "session": "s-bob", "account": "bob",
                             "since": 100})
    assert C.take("proj", ["/p/c.py"], "s-here")["theirs"] is True
    rows = C.held("acct")
    assert [(r["path"], r["mine"]) for r in rows] == [("/p/a.py", True), ("/p/b.py", True)]
    assert rows[1]["since"] == 100


def test_a_hold_lapses_when_its_copy_stops_saying_its_chat_runs(two_copies, monkeypatch):
    from src import code_claims as C
    _hub, _here, there, _running = two_copies
    there.publish("claims", {"take": [["acct", "/p/b.py"]], "session": "s-there", "account": "acct"})
    # Said again as running: still held, past the first lapse.
    later = time.monotonic() + C.ALIVE_LAPSE + 5
    there.publish("claims", {"alive": ["s-there"]})
    assert C._alive_elsewhere(C._REMOTE[("acct", "/p/b.py")], now=time.monotonic() + 30)
    # The chat ended there: its hold goes at once.
    monkeypatch.setattr(C, "_REMOTE", {("acct", "/p/b.py"): ("s-there", time.monotonic() - 5,
                                                             "acct", "there", 1)})
    there.publish("claims", {"alive": []})
    assert C.take("acct", ["/p/b.py"], "s-here") is None
    # A copy that went quiet: its holds don't count after the lapse.
    C._REMOTE[("acct", "/p/d.py")] = ("s-gone", time.monotonic() - C.ALIVE_LAPSE - 1, "acct", "gone", 1)
    assert not C._alive_elsewhere(C._REMOTE[("acct", "/p/d.py")], now=later)
    C.tell_alive()
    assert ("acct", "/p/d.py") not in C._REMOTE


def test_this_copy_says_which_of_its_chats_still_hold_something(two_copies):
    from src import code_claims as C
    hub, _here, _there, running = two_copies
    C.take("acct", ["/p/a.py"], "s-here")
    C.take("acct", ["/p/x.py"], "s-here-2")
    running.discard("s-here-2")
    C.tell_alive()
    assert hub.said[-1]["b"] == {"alive": ["s-here"]}


def test_a_running_chat_here_keeps_its_hold_against_a_late_word_from_there(two_copies):
    from src import code_claims as C
    _hub, _here, there, _running = two_copies
    C.take("acct", ["/p/a.py"], "s-here")
    there.publish("claims", {"take": [["acct", "/p/a.py"]], "session": "s-there", "account": "acct"})
    assert ("acct", "/p/a.py") not in C._REMOTE
    assert C.take("acct", ["/p/a.py"], "s-here") is None


# ── live documents, across copies ───────────────────────────────────────────

class _Disk:
    """A workstation's files, as `code_live` reads and writes them."""

    def __init__(self, files):
        self.files = {k: v.encode() for k, v in files.items()}

    async def read(self, account, path, max_bytes=None):
        return {"data": self.files[path]}

    async def write(self, account, path, data, make_dirs=False):
        self.files[path] = data


def test_live_routes_go_to_the_copy_keeping_the_documents():
    from src.leader_forward import needs_the_leader
    for verb in ("join", "push", "pull", "save", "leave"):
        assert needs_the_leader(f"/api/code/live/{verb}")
    assert not needs_the_leader("/api/code/presence")
    assert not needs_the_leader("/api/code/files")


def test_the_copy_keeping_the_documents_says_who_is_in_each_projects_files(two_copies, run, monkeypatch):
    from src import code_live as LV
    from src import leader
    hub, _here, _there, _r = two_copies
    monkeypatch.setattr(leader, "is_leader", lambda: True)
    disk = _Disk({"/w/p/app.py": "x = 1\n"})

    async def go():
        await LV.join(disk, "acct", "/w/p/app.py", user="ada", name="Ada", client_id="ada1",
                      room="project:7")
        return LV.tell_rosters()
    assert run(go()) == 1
    said = [m["b"] for m in hub.said if m["t"] == "live"]
    assert said[-1] == {"roster": "project:7", "more": False,
                        "people": [{"path": "/w/p/app.py", "who": "ada", "name": "Ada", "color": 0}]}

    async def bye():
        await LV.leave("project:7", "/w/p/app.py", user="ada", client_id="ada1", save=False)
        return LV.tell_rosters()
    run(bye())
    assert [m["b"] for m in hub.said if m["t"] == "live"][-1] == {"roster": "project:7",
                                                                  "people": [], "more": False}


def test_another_copy_shows_the_people_it_was_told_of(two_copies, run, monkeypatch):
    from src import code_live as LV
    from src import leader
    _hub, _here, there, _r = two_copies
    monkeypatch.setattr(leader, "is_leader", lambda: False)
    assert LV.elsewhere() is True

    async def go():
        there.publish("live", {"roster": "project:7", "more": False, "people": [
            {"path": "/w/p/app.py", "who": "ada", "name": "Ada", "color": 2},
            {"path": "/w/p/lib/x.py", "who": "ada", "name": "Ada", "color": 2},
            {"path": "/w/other/y.py", "who": "bob", "name": "Bob", "color": 1}]})
        await asyncio.sleep(0)
    run(go())
    assert LV.people_in("project:7", "/w/p") == [{"name": "Ada", "files": ["app.py", "lib/x.py"],
                                                  "color": 2}]
    LV._rooms_elsewhere["project:7"] = (time.monotonic() - LV.PEER_GONE_S - 1,
                                        LV._rooms_elsewhere["project:7"][1])
    assert LV.people_in("project:7", "/w/p") == []


def test_an_agents_tool_on_another_copy_has_the_documents_held_and_merged(two_copies, run, monkeypatch):
    from src import code_live as LV
    from src import leader
    hub, here, there, _r = two_copies
    monkeypatch.setattr(leader, "is_leader", lambda: True)
    disk = _Disk({"/w/p/app.py": "a\nb\n"})
    monkeypatch.setattr(LV, "_shared_rooms", lambda account: [])

    async def go():
        await LV.join(disk, "acct", "/w/p/app.py", user="ada", name="Ada", client_id="ada1")
        doc = LV.doc_for("acct", "/w/p/app.py")
        doc.push(0, [{"clientID": "ada1", "changes": [[0, "typed\n"], 4]}], doc.peers["ada1"])
        # The other copy runs an agent's tool: it asks; this copy writes and holds.
        held = await there.ask("live", {"turn": "hold", "id": "t1", "account": "acct",
                                        "agent": "coder", "name": "Coder"}, wait=2)
        assert held == {"held": 1} and doc.hold == 1
        assert disk.files["/w/p/app.py"] == b"typed\na\nb\n"
        disk.files["/w/p/app.py"] = b"typed\na\nb\nagent\n"
        merged = await there.ask("live", {"turn": "finish", "id": "t1", "written": ["/w/p/app.py"]},
                                 wait=2)
        return doc, merged
    doc, merged = run(go())
    assert merged == {"merged": True} and doc.hold == 0
    assert doc.text == "typed\na\nb\nagent\n" and doc.log[-1]["who"] == "agent:coder"
    assert not LV._far_turns


def test_a_copy_without_the_documents_asks_the_one_that_has_them(two_copies, run, monkeypatch):
    from src import code_live as LV
    from src import leader
    _hub, here, _there, _r = two_copies
    monkeypatch.setattr(leader, "is_leader", lambda: False)
    asked = []

    async def fake_ask(topic, body, wait=3.0):
        asked.append((topic, body))
        return {"held": 2} if body["turn"] == "hold" else {"merged": True}
    monkeypatch.setattr(here, "ask", fake_ask)
    turn = LV.agent_turn("acct", "coder", "Coder")
    assert isinstance(turn, LV.FarAgentTurn)

    async def go():
        await turn.__aenter__()
        await turn.finish(["/w/p/a.py", "/w/p/b.py"])
        await turn.finish(["again"])   # a second finish says nothing more
    run(go())
    assert [b["turn"] for _t, b in asked] == ["hold", "finish"]
    assert asked[0][1]["account"] == "acct" and asked[0][1]["name"] == "Coder"
    assert asked[1][1]["written"] == ["/w/p/a.py", "/w/p/b.py"] and asked[1][1]["id"] == turn.id
    assert len(LV._written_to_send(["/x/" + "y" * 300] * 100)) < 20


def test_a_hold_a_stopped_copy_never_ended_is_let_go(two_copies, run, monkeypatch):
    from src import code_live as LV
    finished = []

    class Turn:
        async def finish(self, written):
            finished.append(tuple(written))
    LV._far_turns["old"] = (Turn(), time.monotonic() - LV.FAR_TURN_MAX_S - 1)
    LV._far_turns["new"] = (Turn(), time.monotonic())
    assert run(LV.let_go_of_stale_turns()) == 1
    assert finished == [()] and list(LV._far_turns) == ["new"]


def test_the_readiness_report_names_the_line():
    from src.readiness import check_readiness
    got = check_readiness()["checks"]["bus"]
    assert got["ok"] is True and got["kind"] == "local"
