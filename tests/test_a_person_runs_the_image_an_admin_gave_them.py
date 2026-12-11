# SPDX-License-Identifier: AGPL-3.0-or-later
"""A person runs, as their workstation machine, the image an admin gave them.

The owner, 2026-12-10: *"Direct image upload, and the link. For admin
controls, admin only. Admins provide the image to the backend. Running it
method = yes."* — each assigned person's machine boots the admin's image in
the VM service on a throwaway disk; agents get the screen, keyboard and mouse
only, because a raw image has none of Pantheon's software inside.

What is pinned here, each a defect if it breaks:

  * **the machine**: a display, an absolute pointer, the ISO read-only as a
    CD before the disk (or an overlay over a raw/qcow2 image, which is never
    written), the admin's network held the same way, no forwarded port, no
    app disk, no projects folder;
  * **a throwaway disk**, made fresh at every start and gone at every stop —
    and the person's own Pantheon disk beside it never touched;
  * **the admin's map moves people**: a running machine whose image changes,
    or that moves onto or off one, powers off and boots the other next time;
    the shared machine never runs one;
  * **only the screen answers**: screenshots (and their `304`) and input from
    QEMU, the holder kept on the host, the desktop says why it is pictures,
    and everything that needs software inside says the protocol's sentence;
  * **the routes**: the library listed, an image uploaded as the request body
    and removed (its people moved back first), all behind the token, served
    by the VM host alone; `config` refuses `own_images` everywhere else.
"""
from __future__ import annotations

import base64
import http.client
import io
import json
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import pytest

from tests.helpers import vm_fleet
from tests.helpers.workstation_daemon import _png, running_workstation
from workstation import own_images as OI
from workstation import protocol as P
from workstation import vm
from workstation.agentd import WorkstationError

ANN = P.account_name("ann")
BOB = P.account_name("bob")
SHARED = P.SHARED_MACHINE
TOKEN = vm_fleet.HOST_TOKEN


def iso_bytes() -> bytes:
    data = bytearray(0x9100)
    data[0x8001:0x8006] = b"CD001"
    return bytes(data)


def raw_bytes() -> bytes:
    data = bytearray(1 << 20)
    data[510:512] = b"\x55\xaa"
    return bytes(data)


class FakeProc:
    """QEMU's process, as `QemuMachine.stop` asks it."""

    def __init__(self) -> None:
        self.code = None

    def poll(self):
        return self.code

    def wait(self, timeout=None):
        self.code = 0
        return 0

    def kill(self) -> None:
        self.code = -9


class FakeOwnMachine(vm.OwnImageMachine):
    """The shipped machine with QEMU taken out: its command line is kept
    instead of run, and its control socket is a recording that draws a
    screen of `screen_size` when asked for a picture."""

    screen_size = (1024, 768)

    def __init__(self, fleet, account, image) -> None:
        super().__init__(fleet, account, image)
        self.argvs = []
        self.qmp_calls = []

    def _launch(self, argv):
        self.argvs.append(argv)
        return FakeProc()

    def answering(self) -> bool:
        return True

    @contextmanager
    def qmp_session(self):
        def call(command, arguments=None):
            self.qmp_calls.append((command, arguments))
            if command == "screendump":
                Path(arguments["filename"]).write_bytes(_png(*self.screen_size, (9, 9, 9)))
            return {}
        yield call

    def sent(self):
        return [e for c, a in self.qmp_calls if c == "input-send-event" for e in a["events"]]


@contextmanager
def host(tmp_path, **kw):
    kw.setdefault("cpus", 2)
    kw.setdefault("host_cpus", 8)
    with vm_fleet.vm_host(tmp_path / "state", own_image_factory=FakeOwnMachine, **kw) \
            as (fleet, url):
        made = []

        def run(argv):  # `qemu-img create`: the file it would make
            made.append(argv)
            Path(argv[-2]).write_bytes(b"QFI\xfb")
        fleet.run = run
        fleet.made = made
        yield fleet, url


def add(fleet, data: bytes, name: str) -> str:
    return fleet.own_images.add_stream(io.BytesIO(data), len(data), name)["id"]


def station(fleet) -> vm.VmStation:
    return vm.VmStation(fleet, TOKEN)


def request(url, method, path, *, body=None, headers=None, token=TOKEN, query=None):
    """One request, the raw way: an upload's body is bytes, not JSON."""
    parts = urlsplit(url)
    conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=30)
    if query:
        path += "?" + urlencode(query)
    h = dict(headers or {})
    if token:
        h["Authorization"] = f"Bearer {token}"
    if isinstance(body, dict):
        body = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    try:
        conn.request(method, path, body=body, headers=h)
        resp = conn.getresponse()
        data = resp.read()
    finally:
        conn.close()
    return resp.status, (json.loads(data) if data else None)


def _wait(predicate, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


# ── the machine ───────────────────────────────────────────────────────────────

def test_an_iso_boots_as_a_cd_beside_an_empty_throwaway_disk(tmp_path):
    with host(tmp_path, memory_mib=3072) as (fleet, _url):
        image = add(fleet, iso_bytes(), "Live")
        fleet.set_own_images({ANN: image})
        fleet.set_network("none")
        m = fleet.ready(ANN)
        assert isinstance(m, FakeOwnMachine) and m.own_image["id"] == image
        argv = " ".join(m.argvs[-1])
        assert "-device VGA" in argv and "-device usb-tablet" in argv and "qemu-xhci" in argv
        iso = fleet.own_images.path(image)
        assert f"if=ide,media=cdrom,readonly=on,format=raw,file={iso}" in argv
        assert "-boot order=dc" in argv, "the CD boots first"
        assert f"file={m.scratch}" in argv and "if=ide" in argv and "e1000,netdev=net0" in argv
        assert "restrict=on" in argv, "the admin's none, held by QEMU"
        assert "hostfwd" not in argv, "nothing inside answers a port"
        assert "app.iso" not in argv and "-virtfs" not in argv
        assert "-m 3072" in argv and "-smp 2" in argv
        create = fleet.made[-1]
        assert create[:5] == ["qemu-img", "create", "-q", "-f", "qcow2"] and "-b" not in create
        assert create[-1] == str(P.OWN_IMAGE_SCRATCH_GIB * 1024 ** 3)
        assert m.port is None and fleet.running_accounts() == [ANN]


def test_a_raw_disk_boots_from_an_overlay_that_never_writes_it(tmp_path):
    with host(tmp_path) as (fleet, _url):
        image = add(fleet, raw_bytes(), "Disk")
        fleet.set_own_images({ANN: image})
        m = fleet.ready(ANN)
        create = fleet.made[-1]
        assert create[create.index("-F") + 1] == "raw"
        assert create[create.index("-b") + 1] == str(fleet.own_images.path(image).resolve())
        argv = " ".join(m.argvs[-1])
        assert "media=cdrom" not in argv and "-boot" not in argv
        assert "restrict=on" not in argv, "the admin's full network"


def test_under_internet_only_an_own_image_gets_no_network_at_all(tmp_path):
    with host(tmp_path) as (fleet, _url):
        fleet.set_own_images({ANN: add(fleet, iso_bytes(), "Live")})
        fleet.set_network("internet")
        m = fleet.ready(ANN)
        assert "restrict=on" in " ".join(m.argvs[-1])
        assert not fleet._out_of_date(ANN), "held, so it is not started again and again"
        assert fleet.network_report()["network_in_force"] == "none"
        fleet.set_network("full")
        assert _wait(lambda: not m.running()), "a wider network needs a new start"


def test_the_throwaway_disk_is_new_at_every_start_and_gone_at_every_stop(tmp_path):
    with host(tmp_path) as (fleet, _url):
        fleet.set_own_images({ANN: add(fleet, iso_bytes(), "Live")})
        own_disk = fleet.state / "machines" / ANN / "disk.qcow2"
        own_disk.parent.mkdir(parents=True)
        own_disk.write_bytes(b"ann's own machine")
        m = fleet.ready(ANN)
        assert m.scratch.exists()
        m.scratch.write_bytes(b"what the machine wrote")
        fleet.restart(ANN)
        assert m.scratch.read_bytes() == b"QFI\xfb", "made again, not kept"
        fleet.reset(ANN)
        assert not m.running() and not m.scratch.exists()
        fleet.ready(ANN)
        assert len(fleet.made) == 3
        fleet.stop_all()
        assert not m.scratch.exists()
        assert own_disk.read_bytes() == b"ann's own machine", "their own disk is never touched"


def test_an_idle_own_image_is_powered_off_and_its_disk_thrown_away(tmp_path):
    now = [1000.0]
    with host(tmp_path, idle_stop_s=60.0, clock=lambda: now[0]) as (fleet, _url):
        fleet.set_own_images({ANN: add(fleet, iso_bytes(), "Live")})
        m = fleet.ready(ANN)
        now[0] += 61
        assert fleet.reap_idle() == [ANN]
        assert not m.running() and not m.scratch.exists()


def test_the_running_cap_counts_own_images(tmp_path):
    with host(tmp_path, max_running=1) as (fleet, _url):
        fleet.set_own_images({ANN: add(fleet, iso_bytes(), "Live")})
        fleet.ready(ANN)
        with pytest.raises(WorkstationError) as e:
            fleet.ready(BOB)
        assert e.value.code == "unavailable" and "already runs 1 machine" in e.value.message


# ── the admin's map ───────────────────────────────────────────────────────────

def test_moving_a_person_onto_and_off_an_image(tmp_path):
    with host(tmp_path) as (fleet, _url):
        image = add(fleet, iso_bytes(), "Live")
        pantheon = fleet.ready(ANN)
        assert isinstance(pantheon, vm_fleet.InProcessMachine)
        fleet.set_own_images({ANN: image})
        assert _wait(lambda: not pantheon.running()), "powered off to boot the image"
        own = fleet.ready(ANN)
        assert isinstance(own, FakeOwnMachine) and own.running()
        fleet.set_own_images({})
        fleet.wait_retired()
        assert not own.running() and not own.scratch.exists()
        back = fleet.ready(ANN)
        assert isinstance(back, vm_fleet.InProcessMachine) and back.running()


def test_another_image_powers_the_machine_off_and_boots_the_other(tmp_path):
    with host(tmp_path) as (fleet, _url):
        one, two = add(fleet, iso_bytes(), "One"), add(fleet, raw_bytes(), "Two")
        fleet.set_own_images({ANN: one})
        first = fleet.ready(ANN)
        fleet.set_own_images({ANN: two})
        fleet.wait_retired()
        assert not first.running()
        second = fleet.ready(ANN)
        assert second.own_image["id"] == two and second is not first


def test_the_shared_machine_never_runs_an_own_image(tmp_path):
    with host(tmp_path) as (fleet, _url):
        image = add(fleet, iso_bytes(), "Live")
        fleet.set_placement("own", {ANN: "shared"})
        fleet.set_own_images({ANN: image})
        assert fleet.own_image_of(ANN) is None, "kept in the map, unused while shared"
        assert fleet.own_images_report()["own_images"]["people"] == {ANN: image}
        assert isinstance(fleet.ready(ANN), vm_fleet.InProcessMachine)
        assert fleet.machine_name(ANN) == SHARED
        fleet.set_placement("own", {ANN: "own"})
        assert fleet.own_image_of(ANN)["id"] == image


def test_an_image_given_to_a_new_person_under_a_shared_default_waits(tmp_path):
    with host(tmp_path) as (fleet, _url):
        fleet.set_placement("shared", {})
        fleet.set_own_images({BOB: add(fleet, iso_bytes(), "Live")})
        assert fleet.own_image_of(BOB) is None
        fleet.ready(BOB)
        assert fleet.placement_of(BOB) == "shared"


# ── only the screen answers ───────────────────────────────────────────────────

def test_the_screen_is_qemus_in_the_protocols_shape(tmp_path):
    with host(tmp_path) as (fleet, _url):
        image = add(fleet, iso_bytes(), "Live")
        fleet.set_own_images({ANN: image})
        ws = station(fleet)
        shot = ws.screenshot(ANN, "jpeg")
        assert set(shot) == {"mime", "data_b64", "width", "height", "digest"}
        assert shot["mime"] == "image/png", "a JPEG asked for, a PNG said"
        assert (shot["width"], shot["height"]) == (1024, 768)
        assert base64.b64decode(shot["data_b64"]).startswith(OI.PNG_SIGNATURE)
        assert ws.screenshot_unless(ANN, "png", shot["digest"]) is None, "unchanged: a 304"
        m = fleet.machine_of(ANN)
        m.screen_size = (800, 600)
        moved = ws.screenshot_unless(ANN, "png", shot["digest"])
        assert moved is not None and moved["width"] == 800
        ensured = ws.ensure(ANN)
        assert ensured["screen"] == [800, 600] and ensured["sudo"] is False
        assert ensured["own_image"] == {"id": image, "name": "Live", "format": "iso"}
        assert ensured["projects"] is None and ensured["holder"] == "agent"
        assert ws.account(ANN)["own_image"]["id"] == image


def test_input_is_qemus_and_lands_on_the_picture(tmp_path):
    with host(tmp_path) as (fleet, _url):
        fleet.set_own_images({ANN: add(fleet, iso_bytes(), "Live")})
        ws = station(fleet)
        out = ws.input(ANN, {"action": "click", "x": 512, "y": 384, "screenshot_after": True})
        assert out["ok"] and out["screenshot"]["width"] == 1024
        m = fleet.machine_of(ANN)
        absolute = [e["data"]["value"] for e in m.sent() if e["type"] == "abs"]
        assert absolute == [16384, 16384], "the screen's size was read before the click"
        with pytest.raises(WorkstationError) as e:
            ws.input(ANN, {"action": "click", "x": 1100, "y": 10})
        assert e.value.code == "bad_request", "a pixel off this machine's screen"
        ws.input(ANN, {"action": "key", "keys": "ctrl+alt+Delete"})
        assert [e["data"]["key"]["data"] for e in m.sent()[-6:-3]] == ["ctrl", "alt", "delete"]
        with pytest.raises(WorkstationError) as e:
            ws.input(ANN, {"action": "key", "keys": "Hyper_Q"})
        assert e.value.code == "bad_request"


def test_a_person_holding_the_screen_keeps_the_agent_out(tmp_path):
    with host(tmp_path) as (fleet, _url):
        fleet.set_own_images({ANN: add(fleet, iso_bytes(), "Live")})
        ws = station(fleet)
        assert ws.control(ANN, {"holder": "person"})["holder"] == "person"
        with pytest.raises(WorkstationError) as e:
            ws.input(ANN, {"action": "type", "text": "hello"})
        assert e.value.code == "busy"
        assert ws.input(ANN, {"action": "type", "text": "hi", "holder": "person"})["ok"]
        assert ws.ensure(ANN)["holder"] == "person"
        ws.reset(ANN)
        assert ws.holder(ANN)["holder"] == "agent", "a reset hands the screen back"


def test_the_desktop_is_pictures_and_says_why(tmp_path):
    with host(tmp_path) as (fleet, _url):
        fleet.set_own_images({ANN: add(fleet, iso_bytes(), "Live")})
        ws = station(fleet)
        answer = ws.desktop(ANN)
        assert answer == {"kind": None, "holder": "agent", "available": False,
                          "why": P.OWN_IMAGE_SCREEN_WHY}
        with pytest.raises(WorkstationError) as e:
            ws.desktop_upstream(ANN, "person")
        assert e.value.message == P.OWN_IMAGE_SCREEN_WHY


@pytest.mark.parametrize("call", [
    lambda ws, a: ws.exec(a, {"command": "ls"}),
    lambda ws, a: ws._exec_prepare(a, {"command": "ls", "stream": True}),
    lambda ws, a: ws.read(a, {"path": "x"}),
    lambda ws, a: ws.write(a, {"path": "x", "data_b64": ""}),
    lambda ws, a: ws.list(a, {"path": "."}),
    lambda ws, a: ws.proc_open(a, {}),
    lambda ws, a: ws.search(a, {}),
    lambda ws, a: ws.watch(a, {}),
    lambda ws, a: ws.marks(a),
    lambda ws, a: ws.browser(a, {"action": "read"}),
    lambda ws, a: ws.browser_screen(a),
    lambda ws, a: ws.names(a, {}),
    lambda ws, a: ws.network(a, {}),
    lambda ws, a: ws.phone(a, {"action": "status"}),
    lambda ws, a: ws.phone_screen(a),
    lambda ws, a: ws.starting_point(a, {"action": "status"}),
])
def test_everything_that_needs_software_inside_says_so(tmp_path, call):
    with host(tmp_path) as (fleet, _url):
        fleet.set_own_images({ANN: add(fleet, iso_bytes(), "Live")})
        with pytest.raises(WorkstationError) as e:
            call(station(fleet), ANN)
        assert e.value.code == "unavailable"
        assert e.value.message == P.OWN_IMAGE_ONLY_SCREEN.format(name="Live")


def test_processors_are_still_the_persons_to_choose(tmp_path):
    with host(tmp_path) as (fleet, _url):
        fleet.set_own_images({ANN: add(fleet, iso_bytes(), "Live")})
        ws = station(fleet)
        m = fleet.ready(ANN)
        assert ws.cpus(ANN, {"cpus": 4})["cpus"] == 4
        fleet.wait_retired()
        assert not m.running(), "a new count is a new start"
        assert "-smp 4" in " ".join(fleet.ready(ANN).argvs[-1])


def test_someone_without_an_image_is_answered_as_before(tmp_path):
    with host(tmp_path) as (fleet, _url):
        ws = station(fleet)
        assert ws.ensure(BOB).get("own_image") is None
        assert ws.account(BOB).get("own_image") is None
        assert isinstance(fleet.machine_of(BOB), vm_fleet.InProcessMachine)
        assert ws.exec(BOB, {"command": "echo hi"})["exit_code"] == 0


# ── the routes ────────────────────────────────────────────────────────────────

def test_an_image_is_uploaded_listed_given_and_removed_over_http(tmp_path):
    with host(tmp_path) as (fleet, url):
        data = iso_bytes()
        status, answer = request(url, "PUT", "/v1/own-images", body=data,
                              query={"name": "Live ISO"})
        assert status == 200, answer
        image = answer["image"]
        assert image["format"] == "iso" and image["bytes"] == len(data)
        status, listing = request(url, "GET", "/v1/own-images")
        assert status == 200 and listing["images"] == [image]
        assert listing["max_bytes"] == P.OWN_IMAGE_MAX_BYTES and "free_bytes" in listing

        status, settings = request(url, "POST", "/v1/config",
                                body={"own_images": {"people": {ANN: image["id"]}}})
        assert status == 200
        assert settings["own_images"] == {"people": {ANN: image["id"]}, "count": 1}
        status, health = request(url, "GET", "/v1/health")
        assert health["own_images"] == {"people": {ANN: image["id"]}, "count": 1}
        status, bare = request(url, "GET", "/v1/health", token=None)
        assert "own_images" not in bare

        m = fleet.ready(ANN)
        assert m.running()
        status, gone = request(url, "DELETE", f"/v1/own-images/{image['id']}")
        assert status == 200 and gone == {"removed": True, "people": [ANN]}
        assert not m.running(), "powered off before the image went"
        assert request(url, "GET", "/v1/own-images")[1]["images"] == []
        assert request(url, "GET", "/v1/health")[1]["own_images"] == {"people": {}, "count": 0}
        assert request(url, "DELETE", f"/v1/own-images/{image['id']}")[1]["removed"] is False
        assert request(url, "DELETE", "/v1/own-images/ubuntu.iso")[0] == 400


def test_an_upload_is_checked_at_the_door(tmp_path):
    with host(tmp_path) as (fleet, url):
        assert request(url, "PUT", "/v1/own-images", body=iso_bytes(), token=None,
                    query={"name": "x"})[0] == 401
        assert request(url, "GET", "/v1/own-images", token="pws_wrong")[0] == 401
        assert request(url, "DELETE", "/v1/own-images/img-000000000000", token=None)[0] == 401
        status, answer = request(url, "PUT", "/v1/own-images", body=b"not an image" * 1000,
                              query={"name": "junk"})
        assert status == 400 and answer["message"] == OI.NOT_AN_IMAGE
        status, answer = request(url, "PUT", "/v1/own-images", body=iso_bytes(),
                              query={"name": "x", "sha256": "0" * 64})
        assert status == 400 and "sha256" in answer["message"]
        assert request(url, "PUT", "/v1/own-images", body=iso_bytes())[0] == 400, "no name"
        # Too large is said from the declared length, before the body is read.
        parts = urlsplit(url)
        conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=30)
        conn.putrequest("PUT", "/v1/own-images?name=big")
        conn.putheader("Authorization", f"Bearer {TOKEN}")
        conn.putheader("Content-Length", str(P.OWN_IMAGE_MAX_BYTES + 1))
        conn.endheaders()
        resp = conn.getresponse()
        assert resp.status == 413 and json.loads(resp.read())["error"] == "too_large"
        conn.close()
        assert fleet.own_images.list() == []


def test_config_refuses_an_image_the_library_does_not_hold(tmp_path):
    with host(tmp_path) as (fleet, url):
        status, answer = request(url, "POST", "/v1/config",
                              body={"own_images": {"people": {ANN: "img-000000000000"}}})
        assert status == 400 and "img-000000000000" in answer["message"]
        assert request(url, "POST", "/v1/config",
                    body={"own_images": {"people": {"root": "img-000000000000"}}})[0] == 400


def test_every_other_backend_keeps_no_images(tmp_path):
    with running_workstation(tmp_path) as ws:
        status, answer = request(ws.url, "POST", "/v1/config", token=ws.token,
                              body={"own_images": {"people": {}}})
        assert status == 400 and "only the VM workstation" in answer["message"]
        status, health = request(ws.url, "GET", "/v1/health", token=ws.token)
        assert "own_images" not in health
        for method, path, body in (("GET", "/v1/own-images", None),
                                   ("PUT", "/v1/own-images?name=x", iso_bytes()),
                                   ("DELETE", "/v1/own-images/img-000000000000", None)):
            assert request(ws.url, method, path, body=body, token=ws.token)[0] == 404, path


def test_route_paths_match_the_contract():
    assert P.route_path("own_images") == ("GET", "/v1/own-images")
    assert P.route_path("own_image_add") == ("PUT", "/v1/own-images")
    assert P.route_path("own_image_remove", image="img-0123456789ab") == \
        ("DELETE", "/v1/own-images/img-0123456789ab")
    with pytest.raises(ValueError):
        P.route_path("own_image_remove", image="../x")


def test_one_qmp_connection_carries_many_commands(tmp_path):
    """`vm.qmp_session`: a typed sentence is many commands over one
    connection; `qmp_execute` is one command over its own, as before."""
    import socket
    import threading

    path = tmp_path / "qmp.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(path))
    server.listen(4)
    seen, connections = [], []

    def serve():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            connections.append(conn)
            f = conn.makefile("rwb")
            f.write(b'{"QMP": {"version": {}}}\n')
            f.flush()
            for line in f:
                msg = json.loads(line)
                seen.append(msg)
                if msg["execute"] == "nope":
                    f.write(b'{"error": {"class": "GenericError", "desc": "no such thing"}}\n')
                else:
                    f.write(b'{"event": "RESUME"}\n{"return": {"n": %d}}\n' % len(seen))
                f.flush()
            conn.close()

    threading.Thread(target=serve, daemon=True).start()
    try:
        with vm.qmp_session(path) as call:
            assert call("input-send-event", {"events": []}) == {"n": 2}
            assert call("input-send-event", {"events": []}) == {"n": 3}
            with pytest.raises(vm.QmpError) as e:
                call("nope")
            assert "no such thing" in str(e.value)
        assert vm.qmp_execute(path, "query-status") == {"n": 6}
        assert [m["execute"] for m in seen] == ["qmp_capabilities", "input-send-event",
                                                "input-send-event", "nope",
                                                "qmp_capabilities", "query-status"]
        assert len(connections) == 2
        with pytest.raises(vm.QmpError):
            vm.qmp_execute(tmp_path / "nothing.sock", "quit")
    finally:
        server.close()
