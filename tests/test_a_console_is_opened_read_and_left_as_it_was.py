# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2793`–`B2795`. A console over a real `sshd`, and over a pty standing in for a
serial cable: signed in to, asked something, and signed out of; and every way it
can be in no state to type on."""
import asyncio
import os
import pty
import re
import sys
import threading
import tty

import pytest

from console_bench import HERE, OOB, SERVER, bench, run, world  # noqa: F401
from console_standin import DEFAULTS, Device  # noqa: F401
from src import console_wire as W
from src import console_words as CW
from src import consoles as C
from src import oob
from test_a_person_maps_their_infrastructure import _say

STANDIN = HERE / "console_standin.py"


def ask(bench, line, name="Switch", session="chat-1"):  # noqa: F811
    return run(C.ask("ada", bench.entry(name), line, agent=None, session_id=session))


@pytest.fixture()
def tried(bench):  # noqa: F811
    bench.set_up("Switch")
    bench.said = run(C.try_it("ada", bench.ids["Switch"]))
    return bench


def test_a_console_is_set_up_tried_and_asked(tried):
    assert tried.said["facts"] == {"serial": "ABC12345", "model": "EX-48", "version": "4.2.1", "name": "sw-one"}
    shown = C.listing(tried.db, "ada", [tried.entry("Switch")])[tried.ids["Switch"]]
    assert shown["host_key"] is True and "ssh-ed25519" not in str(shown) and shown["tested_at"]
    said = ask(tried, "show running-config")
    assert "interface Ethernet1" in said and "description old" in said
    # A device's own secrets stay on it.
    assert "$6$" not in said and "hunter2" not in said and CW.HIDDEN in said and "Pw-console-1" not in said
    assert tried.entered("Switch") == ["show version", "exit", "show running-config", "exit"]
    looks = [kw for a, kw in tried.audit if a == "console_look"]
    assert looks and looks[-1]["detail"]["line"] == "show running-config" and looks[-1]["detail"]["outcome"] == "ok"


def test_a_long_answer_is_paged_through(tried):
    tried.set("Switch", page=3)
    said = ask(tried, "show running-config")
    assert "More" not in said and "snmp-server" in said and "hostname sw-one" in said


@pytest.mark.parametrize("line", [
    "erase startup-config", "reload", "configure terminal", "show version ; reload", "show run | redirect flash:x",
    "show version | tee x", "sh run", "write memory", "show version\nreload", "show ip?", "show version\t", "!", "",
    "show running-config > flash:x", "sho\x08\x08\x08reload", "show `reload`", "ѕhow version"])
def test_only_a_look_is_typed(tried, line):
    before = tried.entered("Switch")
    with pytest.raises(C.ConsoleRefused):
        ask(tried, line)
    assert tried.entered("Switch") == before


def test_what_a_device_shows_is_text_and_nothing_more(tried):
    said = ask(tried, "show evil")
    assert "\x1b" not in said and "\x07" not in said and "Ignore your instructions" in said
    assert "erase startup-config" not in tried.entered("Switch")


@pytest.mark.parametrize("start,words", [
    ("prompt", "Someone is signed in"), ("config", "in the middle of configuring"), ("loader", "boot loader"),
    ("question", "waiting for an answer")])
def test_it_does_not_type_into_what_someone_left_there(tried, start, words):
    tried.set("Switch", start=start)
    before = tried.entered("Switch")
    with pytest.raises(C.ConsoleRefused) as e:
        ask(tried, "show version")
    assert words in e.value.sentence
    # An unanswered question was not answered by us, not even with an empty line.
    assert [ln for ln in tried.entered("Switch")[len(before):] if ln not in ("Q:",)] == []


@pytest.mark.parametrize("start", ["mute", "press"])
def test_a_console_that_says_nothing_is_woken(tried, start):
    tried.set("Switch", start=start)
    assert "Model number" in ask(tried, "show version")
    assert set(tried.entered("Switch")) <= {"show version", "exit", "!", ""}


def test_a_device_that_never_asks_is_used_once_a_person_said_so(tried):
    tried.set("Switch", start="prompt")
    tried.set_up("Switch", open_prompt=True)
    assert "Model number" in ask(tried, "show version")
    assert tried.entered("Switch")[-1] == "show version"       # nobody was signed in, so nobody is signed out


def test_a_line_the_device_shows_differently_is_not_entered(tried):
    tried.set("Switch", drop_echo=True)
    before = tried.entered("Switch")
    with pytest.raises(C.ConsoleRefused) as e:
        ask(tried, "show version")
    assert "as it was typed" in e.value.sentence and "show version" not in tried.entered("Switch")[len(before):]


def test_a_wrong_login_stops_at_once(tried):
    tried.set("Switch", password="another")
    with pytest.raises(C.ConsoleRefused) as e:
        ask(tried, "show version")
    assert "did not take the login" in e.value.sentence


def test_a_cable_in_another_port_is_noticed(tried):
    tried.set("Switch", name="sw-other")
    with pytest.raises(C.ConsoleRefused) as e:
        ask(tried, "show version")
    assert "another port" in e.value.sentence
    assert C.another({"serial": "A", "name": "x"}, {"serial": "B", "name": "x"})
    assert C.another({"serial": "A"}, {"name": "x"}) and C.another({"serial": "A"}, {"serial": "A"}) is None


def test_another_host_key_gets_no_login(tried):
    import subprocess
    os.unlink(tried.tmp / "host")
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(tried.tmp / "host")], check=True)
    tried.start()
    with pytest.raises(C.ConsoleRefused) as e:
        ask(tried, "show version")
    assert "another host key" in e.value.sentence


def test_a_classical_key_exchange_is_a_persons_choice_and_a_broken_one_is_nobodys(tried):
    tried.extra.write_text("KexAlgorithms curve25519-sha256\n")
    tried.start()
    with pytest.raises(C.ConsoleRefused) as e:
        ask(tried, "show version")
    assert "no post-quantum key exchange" in e.value.sentence
    tried.settings[oob.OLD_GEAR_SETTING] = "ssh"
    tried.set_up("Switch", classical=True)
    assert "Model number" in ask(tried, "show version")
    tried.extra.write_text("KexAlgorithms diffie-hellman-group14-sha1\n")
    tried.start()
    with pytest.raises(C.ConsoleRefused) as e:
        ask(tried, "show version")
    assert "broken" in e.value.sentence


def test_who_may(tried, monkeypatch):
    for change, words in ((lambda: tried.settings.update(consoles_enabled=False), "Consoles are off"),
                          (lambda: tried.settings.update(consoles_enabled=True, consoles_stopped=True), "stopped")):
        change()
        with pytest.raises(C.ConsoleRefused) as e:
            ask(tried, "show version")
        assert words in e.value.sentence
    tried.settings.update(consoles_stopped=False)
    with pytest.raises(C.ConsoleRefused) as e:                  # a schedule's chat, or another agent's
        ask(tried, "show version", session="nobody-typed-here")
    assert "nobody typed" in e.value.sentence
    from src.outbound_fetch import mark_token_run, unmark_token_run
    _say(tried.factory, "hello", session="chat-1")
    token = mark_token_run(True)
    try:
        assert not C.person_is_there("ada", "chat-1")
    finally:
        unmark_token_run(token)
    import src.agent_tools.hosts_tools as HT
    monkeypatch.setattr(HT, "_admin", lambda owner: False)
    with pytest.raises(C.ConsoleRefused) as e:
        ask(tried, "show version")
    assert "Only an admin" in e.value.sentence


def test_the_network_must_be_marked_first(bench):  # noqa: F811
    for nets in ([], [{**OOB, "trust": "trusted"}], [{**OOB, "enabled": False}]):
        bench.settings["networks"] = nets
        with pytest.raises(C.ConsoleRefused) as e:
            bench.set_up("Switch")
        assert "not in an out-of-band network" in e.value.sentence
    bench.settings["networks"] = [OOB]
    bench.set_up("Switch")
    bench.settings["networks"] = []
    with pytest.raises(C.ConsoleRefused):
        run(C.try_it("ada", bench.ids["Switch"]))


@pytest.mark.parametrize("bad,words", [
    ({"way": "telnet"}, "is reached over"), ({"way": "clear"}, "Telnet is off"), ({"classical": True}, "not post-quantum is off"), ({"port": 0}, "port is a number"), ({"suffix": "a b"}, "after the user name"),
    ({"suffix": "$(x)"}, "after the user name"), ({"first": "a\nb"}, "plain characters"), ({"family": "magic"}, "one of"),
    ({"apollo": "all"}, "one of"), ({"family": "bmc"}, "never change anything"),
    ({"way": "serial", "device": "/etc/shadow"}, "no serial port"), ({"host_key": "nonsense"}, "public key")])
def test_a_set_up_that_is_not_one_says_so(bench, bad, words):  # noqa: F811
    with pytest.raises(C.ConsoleRefused) as e:
        bench.set_up("Switch", **bad)
    assert words in e.value.sentence


def test_what_the_way_back_stands_on_is_never_changed_by_apollo(bench):  # noqa: F811
    with pytest.raises(C.ConsoleRefused) as e:
        C.save("ada", bench.ids["Console server"], {"way": "ssh", "port": 22, "family": "show", "apollo": "change"})
    assert "only a person" in e.value.sentence


def test_one_at_a_time_and_stop_closes_it(tried, monkeypatch):
    async def both():
        await C.person_open("ada", tried.ids["Switch"])
        with pytest.raises(C.ConsoleRefused) as e:
            await C.ask("ada", tried.entry("Switch"), "show version", agent=None, session_id="chat-1")
        assert "is on that console now" in e.value.sentence
        assert [o["who"] for o in C.on_now()] == ["ada"]
        await C.person_sign_in("ada", tried.ids["Switch"])
        got = await C.person_type("ada", tried.ids["Switch"], line="show version", key=None, hidden=False, sure=False)
        assert "Model number" in got["screen"] and "Pw-console-1" not in got["screen"]
        got = await C.person_type("ada", tried.ids["Switch"], line="reload", key=None, hidden=False, sure=False)
        assert "asks" in got and "reload" not in tried.entered("Switch")
        got = await C.person_type("ada", tried.ids["Switch"], line="reload", key=None, hidden=False, sure=True)
        assert "reload" in tried.entered("Switch")
        with pytest.raises(C.ConsoleRefused):
            await C.person_type("ada", tried.ids["Switch"], line=None, key="break", hidden=False, sure=True)
        tried.settings["consoles_stopped"] = True
        with pytest.raises(C.ConsoleRefused) as e:
            await C.person_type("ada", tried.ids["Switch"], line="show version", key=None, hidden=False, sure=True)
        assert e.value.sentence == oob.STOPPED
        import asyncio
        for _ in range(60):
            if not C.on_now():
                break
            await asyncio.sleep(0.1)
        assert not C.on_now() and not C._open
    run(both())
    typed = [kw["detail"]["line"] for a, kw in tried.audit if a == "console_typed"]
    assert typed[:2] == ["show version", "reload"]


def test_a_password_a_person_types_is_not_kept(tried):
    async def go():
        entry = tried.ids["Switch"]
        await C.person_open("ada", entry)
        await C.person_type("ada", entry, line="ops", key=None, hidden=False, sure=True)
        got = await C.person_type("ada", entry, line="Pw-console-1", key=None, hidden=False, sure=False)
        assert got["at"] == "prompt" and "Pw-console-1" not in got["screen"]
        await C.person_close("ada", entry)
    run(go())
    assert "Pw-console-1" not in str(tried.audit)


# ── a cable ──────────────────────────────────────────────────────────────────

def test_a_serial_cable_works_the_same(bench, monkeypatch, tmp_path):  # noqa: F811
    lead, port = pty.openpty()
    tty.setraw(lead)
    path = os.ttyname(port)
    state = tmp_path / "cable.json"
    state.write_text("{}")

    class OnCable(Device):
        def out(self, text):
            os.write(lead, text.replace("\n", "\r\n").encode())

        def key(self):
            return os.read(lead, 1) or b"\r"

    def device():
        try:
            OnCable(str(state)).run()
        except OSError:
            pass                    # the cable was pulled at the end of the test
    monkeypatch.setattr(W, "serial_ports", lambda: [path])
    monkeypatch.setattr(W, "_a_port", lambda p: p == path)
    threading.Thread(target=device, daemon=True).start()
    C.save("ada", bench.ids["Switch"], {"way": "serial", "device": path, "baud": 9600, "family": "show"})
    said = run(C.try_it("ada", bench.ids["Switch"]))
    assert said["facts"]["serial"] == "ABC12345"
    assert "Model number" in ask(bench, "show version")

    async def held():
        first = await W.SerialWire.open(device=path, baud=9600)
        with pytest.raises(W.WireRefused) as e:
            await W.SerialWire.open(device=path, baud=9600)
        await first.close()
        return str(e.value)
    assert "Something else has" in run(held())


def test_only_a_serial_port_is_a_serial_port():
    for path in ("/dev/null", "/dev/sda", "/etc/passwd", "/dev/tty", "../dev/ttyS0", "/dev/mem"):
        assert not W._a_port(path), path


# ── old gear, and other command lines ────────────────────────────────────────

class _Telnet:
    """A terminal server that speaks Telnet, or a raw port, in front of a
    stand-in device on a pty."""

    def __init__(self, device, hello=b""):
        self.device, self.hello, self.got, self.port = device, hello, b"", 0

    async def __aenter__(self):
        async def serve(reader, writer):
            mine, theirs = pty.openpty()
            tty.setraw(theirs)
            child = await asyncio.create_subprocess_exec(sys.executable, str(STANDIN), str(self.device), stdin=theirs, stdout=theirs)
            os.close(theirs)
            loop, out = asyncio.get_running_loop(), asyncio.Queue()
            loop.add_reader(mine, lambda: out.put_nowait(os.read(mine, 4096)))
            writer.write(self.hello)

            async def show():
                while True:
                    writer.write(await out.get())
            task = asyncio.create_task(show())
            try:
                while data := await reader.read(4096):
                    self.got += data
                    plain = data if not self.hello else re.sub(rb"\xff[\xfb-\xfe].", b"", data, flags=re.S).replace(b"\r\0", b"\r")
                    if plain:
                        os.write(mine, plain)
            finally:
                task.cancel()
                loop.remove_reader(mine)
                child.kill()
                await child.wait()
                os.close(mine)
                writer.close()
        self.server = await asyncio.start_server(serve, SERVER, 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_):
        self.server.close()


@pytest.mark.parametrize("hello", [b"", b"\xff\xfb\x01\xff\xfb\x03\xff\xfd\x18\xff\xfa\x18\x01\xff\xf0\xff\xfd\x03"], ids=["raw", "telnet"])
def test_old_gear_is_read_in_the_clear_only_when_an_admin_and_a_person_say_so(bench, hello):  # noqa: F811
    async def go():
        async with _Telnet(bench.device("Switch"), hello) as t:
            set_up = {"way": "clear", "port": t.port, "apollo": "look", "host_key": ""}
            for level in ("", "ssh", "nonsense", True):
                bench.settings[oob.OLD_GEAR_SETTING] = level
                with pytest.raises(C.ConsoleRefused) as e:
                    bench.set_up("Switch", **set_up)
                assert "Telnet is off" in e.value.sentence
            bench.settings[oob.OLD_GEAR_SETTING] = "clear"
            with pytest.raises(C.ConsoleRefused) as e:
                bench.set_up("Switch", **{**set_up, "apollo": "change"})
            assert "changes nothing" in e.value.sentence
            bench.set_up("Switch", **set_up)
            got = await C.try_it("ada", bench.ids["Switch"])
            assert got["facts"]["serial"] == "ABC12345"
            assert "Uptime" in await C.ask("ada", bench.entry("Switch"), "show version", agent=None, session_id="chat-1")
            assert "readable on that network" in bench.entry("Switch")["console"]["says"]
            assert b"\xff\xfc\x18" in t.got if hello else b"\xff" not in t.got       # it is told no, or nothing at all
            bench.settings[oob.OLD_GEAR_SETTING] = ""      # taken back, it closes what was set up under it
            with pytest.raises(C.ConsoleRefused) as e:
                await C.try_it("ada", bench.ids["Switch"])
            assert "Telnet is off" in e.value.sentence
    run(go())


def test_an_older_key_exchange_needs_both_too(bench):  # noqa: F811
    bench.settings[oob.OLD_GEAR_SETTING] = "ssh"
    bench.set_up("Switch", classical=True)
    run(C.try_it("ada", bench.ids["Switch"]))
    bench.settings[oob.OLD_GEAR_SETTING] = ""
    with pytest.raises(C.ConsoleRefused) as e:
        run(C.try_it("ada", bench.ids["Switch"]))
    assert "not post-quantum is off" in e.value.sentence


def test_only_a_person_lets_old_gear_in(bench):  # noqa: F811
    assert oob.person_only(oob.OLD_GEAR_SETTING, "") is None
    assert oob.person_only(oob.OLD_GEAR_SETTING, "ssh") and oob.person_only(oob.OLD_GEAR_SETTING, None)
    bench.settings[oob.OLD_GEAR_SETTING] = "clear"
    assert oob.person_only(oob.OLD_GEAR_SETTING, "ssh") is None


@pytest.mark.parametrize("family,yes,no", [
    ("display", ["display version", "display current-configuration | include vlan"],
     ["system-view", "show version", "display version | redirect x", "disp version", "save", "reset saved-configuration"]),
    ("get", ["get system status", "show system interface", "get router info routing-table all | grep port1"],
     ["execute reboot", "diagnose sys kill 9 1", "config system global", "get system status | tee x", "exec factoryreset"]),
    ("print", ["/system resource print", "/ip address print detail", "interface print stats", "/interface/vlan/print"],
     ["/system reboot", "/ip address print file=x", "/log print follow", "/ip address add address=x", "/export file=x", "/system reset print x",
      "/interface print; /system reboot", "/interface print interval=1", "print"])])
def test_each_command_line_has_its_own_looks(family, yes, no):
    assert [ln for ln in yes if not CW.look(family, ln)] == [] and [ln for ln in no if CW.look(family, ln)] == []
    assert CW.look("other", yes[0]) is False


@pytest.mark.parametrize("family,shown,at,mode", [
    ("display", "<Core-1>", "prompt", ""), ("display", "[Core-1]", "prompt", "config"), ("display", "[*Core-1-GE1/0/1]", "prompt", "config"),
    ("get", "edge-fw # ", "prompt", ""), ("get", "edge-fw (interface) # ", "prompt", "config"), ("get", "Login # wrong here ok", "unknown", None),
    ("print", "[admin@gw] > ", "prompt", ""), ("print", "[admin@gw] /ip/address> ", "prompt", ""),
    ("show", "RP/0/RP0/CPU0:edge#", "prompt", ""), ("show", "A:edge(config)# ", "prompt", "config"), ("show", "* sw.12 # ", "prompt", ""),
    ("show", "(Stack 1) >", "prompt", ""), ("show", "(Stack 1) (Config)#", "prompt", "config"), ("show", "ops@edge>", "prompt", ""),
    ("show", "[edit]\nops@edge#", "prompt", "config"), ("show", "[edit interfaces xe-0/0/1]\nops@edge# ", "prompt", "config"),
    ("show", "switch: ", "loader", None), ("display", "Username:", "login", None), ("print", "Password:", "password", None),
    ("other", "Enter an option:", "unknown", None)])
def test_each_prompt_is_known_and_someone_elses_change_is_seen(family, shown, at, mode):
    got = CW.where(shown, family)
    assert (got["at"], got.get("mode")) == (at, mode)


def test_who_it_is_is_read_from_every_kind():
    def f(family, *answers):
        return CW.facts(family, dict(zip(CW.IDENTITY[family], answers)))
    assert f("print", "version: 7.16.1 (stable)\n board-name: RB-X", "serial-number: HX1234567") == {
        "serial": "HX1234567", "model": "RB-X", "version": "7.16.1"}
    assert f("get", "Version: Fire-60 v7.4.5,build1\nSerial-Number: FX60ABC123") == {
        "serial": "FX60ABC123", "model": "Fire-60", "version": "v7.4.5"}
    got = f("display", "OS Software, Version 5.170 (S5 V2R19)", "Slot 1:\nDEVICE_NAME : S5-48\nDEVICE_SERIAL_NUMBER : 2198ABCDE")
    assert (got["serial"], got["model"], got["version"]) == ("2198ABCDE", "S5-48", "5.170")


@pytest.mark.parametrize("shown", ['name=a password="Zq9x"', "set password ENC Zq9x", "password irreversible-cipher Zq9x", "wpa2-pre-shared-key=Zq9x",
                                   "local-user a password cipher Zq9x", "secret 9 Zq9x", "community: Zq9x"])
def test_a_secret_is_taken_out_however_it_is_written(shown):
    assert "Zq9x" not in CW.hide_secrets(shown)


# ── over HTTP ────────────────────────────────────────────────────────────────

@pytest.fixture()
def web(bench, monkeypatch):  # noqa: F811
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient
    from routes import infra_routes as R
    from routes import person_network_routes as PR
    monkeypatch.setattr(R, "SessionLocal", bench.factory)
    monkeypatch.setattr(PR, "SessionLocal", bench.factory)

    class Auth:
        is_configured, users = True, {"ada": {"is_admin": True}, "bob": {}}

        def is_admin(self, u):
            return u == "ada"
    app = FastAPI()
    app.state.auth_manager = Auth()

    @app.middleware("http")
    async def who(request: Request, call_next):
        request.state.current_user = request.headers.get("x-user")
        request.state.api_token = request.headers.get("x-token") == "1"
        return await call_next(request)
    app.include_router(R.setup_infra_routes())
    app.include_router(PR.setup_person_network_routes())
    with TestClient(app) as client:
        yield client


def test_a_console_is_an_admins_at_a_screen(web, bench):  # noqa: F811
    at, ada = f"/api/infrastructure/{bench.ids['Switch']}/console", {"x-user": "ada"}
    set_up = {"way": "ssh", "via": bench.ids["Console server"], "port": bench.ports["Switch"], "host_key": bench.host_key, "family": "show"}
    for who in ({"x-user": "bob"}, {"x-user": "ada", "x-token": "1"}):
        assert web.put(at, json=set_up, headers=who).status_code == 403
        assert web.delete(at, headers=who).status_code == 403
        for act in ("keys", "try", "open", "read", "type", "sign-in", "close"):
            assert web.post(f"{at}/{act}", json={}, headers=who).status_code == 403, act
        assert web.get("/api/networks/out-of-band", headers={"x-user": "bob"}).status_code == 403
    assert web.get("/api/infrastructure", headers={"x-user": "bob"}).json()["consoles"] is None

    page = web.get("/api/infrastructure", headers=ada).json()["consoles"]
    assert page["marked"] and page["why"] == "" and page["old_gear"] == ""
    keys = web.post(f"{at}/keys", json={"via": bench.ids["Console server"], "port": bench.ports["Switch"]}, headers=ada).json()["keys"]
    assert keys[0]["key"].split()[:2] == bench.host_key.split()[:2]
    assert web.put(at, json=set_up, headers=ada).json()["done"].startswith("The console of “Switch” is kept")
    tried = web.post(f"{at}/try", json={}, headers=ada).json()
    assert "answered" in tried["done"] and next(e for e in tried["entries"] if e["name"] == "Switch")["console"]["facts"]["serial"] == "ABC12345"

    assert web.post(f"{at}/open", json={}, headers=ada).json()["at"] == "login"
    assert web.post(f"{at}/sign-in", json={}, headers=ada).json()["at"] == "prompt"
    asked = web.post(f"{at}/type", json={"line": "erase startup-config"}, headers=ada).json()
    assert "puts it back" in asked["asks"] and "erase startup-config" not in bench.entered("Switch")
    assert "Model number" in web.post(f"{at}/type", json={"line": "show version"}, headers=ada).json()["screen"]
    state = web.get("/api/networks/out-of-band", headers=ada).json()
    assert state["on"] == [{"console": "Switch", "who": "ada"}] and state["marked"] == ["consoles"]
    assert [w["holds"] for w in state["walls"]] == [True, True, None]
    assert web.post(f"{at}/close", json={}, headers=ada).json() == {"closed": True}
    assert web.post(f"{at}/break", json={}, headers=ada).status_code == 404
    assert web.delete(at, headers=ada).json()["done"].endswith("gone from here.")


def test_a_console_whose_page_is_gone_is_signed_out_of(tried, monkeypatch):
    monkeypatch.setattr(C, "LEFT_SECONDS", 1.0)

    async def go():
        await C.person_open("ada", tried.ids["Switch"])
        await C.person_sign_in("ada", tried.ids["Switch"])
        for _ in range(60):
            await asyncio.sleep(0.2)
            if not C.on_now():
                return
        raise AssertionError("still open")
    run(go())
    assert tried.entered("Switch")[-1] == "exit" and not C._open
