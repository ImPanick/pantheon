# SPDX-License-Identifier: AGPL-3.0-or-later
"""An admin's own image, as the VM host keeps it and speaks to it.

The owner, 2026-12-10: *"Direct image upload, and the link. For admin
controls, admin only. Admins provide the image to the backend."* What is
pinned here is the host's library (`workstation/own_images.py`) and the words
it uses with QEMU, each a defect if it breaks:

  * **an image is what its bytes say**: an ISO, a raw disk or a qcow2, read
    from the file and never from its name; anything else is refused, and so
    is a raw disk too small to be one;
  * **a qcow2 that names another file is refused** (a backing file or an
    external data file could be another person's disk on this volume), and
    one the host cannot check is refused rather than booted unchecked;
  * **an upload is whole or absent**: hashed as it streams, checked against
    the hash it came with, bounded by the host's ceiling and its free space,
    and nothing of a refused one is left behind;
  * **who runs which** names only workstation accounts and images the
    library holds;
  * **the screen's pixels land where the picture shows them**, and keys are
    QEMU's qcodes on a US layout — an unknown one is refused by name, before
    anything is sent.
"""
from __future__ import annotations

import hashlib
import io
import json
import subprocess
from collections import namedtuple
from pathlib import Path

import pytest

from workstation import own_images as OI
from workstation import protocol as P
from workstation.agentd import WorkstationError

ANN = P.account_name("ann")
BOB = P.account_name("bob")


def iso_bytes(at: int = 0x8001) -> bytes:
    data = bytearray(0x9100)
    data[at:at + 5] = b"CD001"
    data[510:512] = b"\x55\xaa"   # a hybrid live ISO carries a boot signature too
    return bytes(data)


def raw_bytes(size: int = 1 << 20, gpt: bool = False) -> bytes:
    data = bytearray(size)
    if gpt:
        data[512:520] = b"EFI PART"
    else:
        data[510:512] = b"\x55\xaa"
    return bytes(data)


def qcow2_bytes() -> bytes:
    return b"QFI\xfb" + bytes(4096)


def qemu_img(answer=None, *, missing=False, code=0):
    """A stand-in for `qemu-img info`, answering `answer` as its JSON."""
    seen = []

    def run(argv, timeout):
        seen.append(argv)
        if missing:
            raise FileNotFoundError("qemu-img")
        out = json.dumps(answer if answer is not None else
                         {"format": "qcow2", "virtual-size": 10 * 1024 ** 3})
        return subprocess.CompletedProcess(argv, code, stdout=out, stderr="it is broken")
    run.seen = seen
    return run


Usage = namedtuple("Usage", "total used free")


def library(tmp_path, *, free=10 * 1024 ** 4, runner=None) -> OI.Library:
    return OI.Library(tmp_path / "own-images", runner=runner or qemu_img(),
                      disk_usage=lambda _p: Usage(free * 2, free, free))


def add(lib, data: bytes, name="Live", sha256=None):
    return lib.add_stream(io.BytesIO(data), len(data), name, sha256)


def leftovers(lib) -> list:
    return [p.name for p in lib.root.iterdir() if p.name.startswith(".")]


# ── what an image is ──────────────────────────────────────────────────────────

def test_the_format_is_read_from_the_bytes():
    assert OI.detect_format(iso_bytes(), 0x9100) == "iso", "a hybrid ISO boots as a CD"
    assert OI.detect_format(iso_bytes(0x8801), 0x9100) == "iso"
    assert OI.detect_format(iso_bytes(0x9001), 0x9100) == "iso"
    assert OI.detect_format(raw_bytes()[:OI.HEAD_BYTES], 1 << 20) == "raw"
    assert OI.detect_format(raw_bytes(gpt=True)[:OI.HEAD_BYTES], 1 << 20) == "raw"
    assert OI.detect_format(qcow2_bytes(), 4100) == "qcow2"
    assert OI.detect_format(b"MZ" + bytes(5000), 5002) is None
    assert OI.detect_format(raw_bytes(4096), 4096) is None, "too small to be a disk"


def test_an_iso_is_kept_with_its_hash_and_never_written(tmp_path):
    lib = library(tmp_path)
    data = iso_bytes()
    image = add(lib, data, "  Ubuntu live  ", sha256=hashlib.sha256(data).hexdigest().upper())
    assert set(image) == set(P.OWN_IMAGE_FIELDS)
    assert P.OWN_IMAGE_ID_RE.match(image["id"])
    assert image["name"] == "Ubuntu live" and image["format"] == "iso"
    assert image["bytes"] == len(data) and image["sha256"] == hashlib.sha256(data).hexdigest()
    path = lib.path(image["id"])
    assert path.name == "image.iso" and path.read_bytes() == data
    assert path.stat().st_mode & 0o777 == 0o400
    assert lib.list() == [image] and lib.get(image["id"]) == image
    assert leftovers(lib) == []
    report = lib.report()
    assert report["images"] == [image] and report["max_bytes"] == P.OWN_IMAGE_MAX_BYTES
    assert report["free_bytes"] == 10 * 1024 ** 4 - OI.FREE_MARGIN_BYTES


def test_a_raw_disk_is_kept(tmp_path):
    lib = library(tmp_path)
    image = add(lib, raw_bytes(), "Disk")
    assert image["format"] == "raw" and lib.path(image["id"]).name == "image.raw"
    assert lib.virtual_bytes(image["id"]) == 1 << 20


def test_junk_is_refused_and_nothing_is_left(tmp_path):
    lib = library(tmp_path)
    with pytest.raises(WorkstationError) as e:
        add(lib, b"hello" * 100_000)
    assert e.value.code == "bad_request" and e.value.message == OI.NOT_AN_IMAGE
    assert lib.list() == [] and leftovers(lib) == []


def test_bytes_that_do_not_match_their_hash_are_refused(tmp_path):
    lib = library(tmp_path)
    with pytest.raises(WorkstationError) as e:
        add(lib, iso_bytes(), sha256="0" * 64)
    assert e.value.code == "bad_request" and "sha256" in e.value.message
    with pytest.raises(WorkstationError):
        add(lib, iso_bytes(), sha256="not-a-hash")
    assert lib.list() == [] and leftovers(lib) == []


def test_an_upload_cut_short_leaves_nothing(tmp_path):
    lib = library(tmp_path)
    data = iso_bytes()
    with pytest.raises(WorkstationError) as e:
        lib.add_stream(io.BytesIO(data[:1000]), len(data), "Cut")
    assert e.value.code == "bad_request" and "ended after 1,000" in e.value.message
    assert leftovers(lib) == []


def test_too_large_is_refused_before_a_byte_is_read(tmp_path):
    lib = library(tmp_path, free=OI.FREE_MARGIN_BYTES + 1000)

    class Untouchable(io.RawIOBase):
        def read(self, n=-1):
            raise AssertionError("read a byte of an image too large to keep")

    with pytest.raises(WorkstationError) as e:
        lib.add_stream(Untouchable(), 2000, "Big")
    assert e.value.code == "too_large" and "room for" in e.value.message
    with pytest.raises(WorkstationError) as e:
        lib.add_stream(Untouchable(), P.OWN_IMAGE_MAX_BYTES + 1, "Bigger")
    assert e.value.code == "too_large"
    with pytest.raises(WorkstationError) as e:
        lib.add_stream(Untouchable(), 0, "Empty")
    assert e.value.code == "bad_request"


@pytest.mark.parametrize("name", ["", "   ", "x" * (P.OWN_IMAGE_NAME_MAX + 1), "two\nlines",
                                  "tab\there", None])
def test_a_name_is_short_and_printable(tmp_path, name):
    with pytest.raises(WorkstationError) as e:
        add(library(tmp_path), iso_bytes(), name)
    assert e.value.code == "bad_request"


# ── a qcow2 is checked before it is kept ──────────────────────────────────────

def test_a_standalone_qcow2_is_kept_with_its_disk_size(tmp_path):
    run = qemu_img({"format": "qcow2", "virtual-size": 40 * 1024 ** 3,
                    "format-specific": {"type": "qcow2", "data": {"compat": "1.1"}}})
    lib = library(tmp_path, runner=run)
    image = add(lib, qcow2_bytes(), "Cloud")
    assert image["format"] == "qcow2" and lib.virtual_bytes(image["id"]) == 40 * 1024 ** 3
    argv = run.seen[0]
    assert argv[:5] == ["qemu-img", "info", "--output=json", "-f", "qcow2"], \
        "the format is said, never probed"


@pytest.mark.parametrize("answer, what", [
    ({"virtual-size": 1 << 30, "backing-filename": "/var/lib/x/machines/pw-b/disk.qcow2"},
     "backing file"),
    ({"virtual-size": 1 << 30, "full-backing-filename": "/etc/shadow"}, "backing file"),
    ({"virtual-size": 1 << 30,
      "format-specific": {"type": "qcow2", "data": {"data-file": "/dev/sda"}}}, "data file"),
])
def test_a_qcow2_that_names_another_file_is_refused(tmp_path, answer, what):
    lib = library(tmp_path, runner=qemu_img(answer))
    with pytest.raises(WorkstationError) as e:
        add(lib, qcow2_bytes())
    assert e.value.code == "bad_request"
    assert what in e.value.message and "another person's disk" in e.value.message
    assert lib.list() == [] and leftovers(lib) == []


def test_a_qcow2_is_refused_when_it_cannot_be_checked(tmp_path):
    with pytest.raises(WorkstationError) as e:
        add(library(tmp_path, runner=qemu_img(missing=True)), qcow2_bytes())
    assert e.value.code == "bad_request" and "qemu-img is not installed" in e.value.message
    with pytest.raises(WorkstationError) as e:
        add(library(tmp_path / "b", runner=qemu_img(code=1)), qcow2_bytes())
    assert e.value.code == "bad_request" and "it is broken" in e.value.message


def test_a_qcow2_that_unpacks_past_the_ceiling_is_refused(tmp_path):
    lib = library(tmp_path, runner=qemu_img({"virtual-size": P.OWN_IMAGE_MAX_BYTES + 1}))
    with pytest.raises(WorkstationError) as e:
        add(lib, qcow2_bytes())
    assert e.value.code == "bad_request" and "unpacks" in e.value.message


# ── who runs which ────────────────────────────────────────────────────────────

def test_the_people_map_names_accounts_and_images_the_library_holds(tmp_path):
    lib = library(tmp_path)
    one = add(lib, iso_bytes(), "One")["id"]
    two = add(lib, raw_bytes(), "Two")["id"]
    assert lib.set_people({ANN: one, BOB: two}) == {ANN: one, BOB: two}
    assert lib.image_of(ANN)["name"] == "One" and lib.image_of(P.account_name("cy")) is None
    # Kept on disk: a library opened again reads it.
    assert library(tmp_path).people() == {ANN: one, BOB: two}
    with pytest.raises(WorkstationError) as e:
        lib.set_people({ANN: "img-000000000000"})
    assert e.value.code == "bad_request" and "img-000000000000" in e.value.message
    for bad in ({"root": one}, {ANN: "ubuntu.iso"}, {ANN: 7}):
        with pytest.raises(WorkstationError):
            lib.set_people(bad)
    assert lib.people() == {ANN: one, BOB: two}, "a refused map changes nothing"
    with pytest.raises(WorkstationError):
        OI.check_people({"people": {ANN: one}, "extra": 1})
    with pytest.raises(WorkstationError):
        OI.check_people([ANN])


def test_removing_an_image_moves_its_people_back(tmp_path):
    lib = library(tmp_path)
    one = add(lib, iso_bytes(), "One")["id"]
    two = add(lib, raw_bytes(), "Two")["id"]
    lib.set_people({ANN: one, BOB: two})
    assert lib.unassign(one) == [ANN]
    assert lib.remove(one) is True and lib.remove(one) is False
    assert not (lib.root / one).exists() and lib.people() == {BOB: two}
    assert lib.image_of(ANN) is None and [i["id"] for i in lib.list()] == [two]


def test_an_upload_a_stop_cut_short_is_thrown_away_on_the_next_start(tmp_path):
    lib = library(tmp_path)
    stale = lib.root / ".upload-deadbeefdeadbeef"
    stale.mkdir()
    (stale / "image.part").write_bytes(b"x" * 100)
    library(tmp_path)
    assert not stale.exists()


# ── the screen's words in QMP ─────────────────────────────────────────────────

def events(steps):
    return [e for s in steps if isinstance(s, list) for e in s]


def abs_of(steps):
    return [(e["data"]["axis"], e["data"]["value"]) for e in events(steps) if e["type"] == "abs"]


def keys_of(steps):
    return [(e["data"]["key"]["data"], e["data"]["down"]) for e in events(steps)
            if e["type"] == "key"]


def buttons_of(steps):
    return [(e["data"]["button"], e["data"]["down"]) for e in events(steps)
            if e["type"] == "btn"]


def test_a_click_lands_on_the_pixel_the_picture_shows():
    steps = OI.action_steps({"action": "click", "x": 640, "y": 400}, 1280, 800)
    assert abs_of(steps) == [("x", 16384), ("y", 16384)]
    assert buttons_of(steps) == [("left", True), ("left", False)]
    corner = OI.action_steps({"action": "move", "x": 1279, "y": 799}, 1280, 800)
    assert all(v <= OI.ABS_MAX for _, v in abs_of(corner))
    # The same pixel on a smaller screen is the same place on it.
    assert abs_of(OI.action_steps({"action": "move", "x": 512, "y": 384}, 1024, 768)) == \
        [("x", 16384), ("y", 16384)]


def test_the_other_clicks_and_a_drag():
    assert buttons_of(OI.action_steps({"action": "double_click", "x": 1, "y": 1}, 800, 600)) \
        == [("left", True), ("left", False)] * 2
    assert buttons_of(OI.action_steps({"action": "triple_click", "x": 1, "y": 1}, 800, 600)) \
        == [("left", True), ("left", False)] * 3
    assert buttons_of(OI.action_steps({"action": "right_click", "x": 1, "y": 1}, 800, 600)) \
        == [("right", True), ("right", False)]
    assert buttons_of(OI.action_steps({"action": "middle_click", "x": 1, "y": 1}, 800, 600)) \
        == [("middle", True), ("middle", False)]
    drag = OI.action_steps({"action": "drag", "x": 0, "y": 0, "to_x": 400, "to_y": 300},
                           800, 600)
    assert buttons_of(drag) == [("left", True), ("left", False)]
    assert abs_of(drag)[-2:] == [("x", 16384), ("y", 16384)]
    assert buttons_of(OI.action_steps({"action": "mouse_down"}, 800, 600)) == [("left", True)]
    assert abs_of(OI.action_steps({"action": "mouse_up"}, 800, 600)) == []


def test_a_scroll_is_wheel_clicks():
    down = OI.action_steps({"action": "scroll", "x": 10, "y": 10, "dx": 0, "dy": 2}, 800, 600)
    assert buttons_of(down) == [("wheel-down", True), ("wheel-down", False)] * 2
    sideways = OI.action_steps({"action": "scroll", "x": 10, "y": 10, "dx": -1, "dy": -1},
                               800, 600)
    assert buttons_of(sideways) == [("wheel-up", True), ("wheel-up", False),
                                    ("wheel-left", True), ("wheel-left", False)]


def test_keys_in_xdotool_words_are_qcodes():
    assert keys_of(OI.action_steps({"action": "key", "keys": "ctrl+l"}, 800, 600)) == \
        [("ctrl", True), ("l", True), ("l", False), ("ctrl", False)]
    assert keys_of(OI.action_steps({"action": "key", "keys": "Return"}, 800, 600)) == \
        [("ret", True), ("ret", False)]
    assert keys_of(OI.action_steps({"action": "key", "keys": "alt+Tab super"}, 800, 600)) == \
        [("alt", True), ("tab", True), ("tab", False), ("alt", False),
         ("meta_l", True), ("meta_l", False)]
    assert keys_of(OI.action_steps({"action": "key", "keys": "ctrl+shift+T"}, 800, 600)) == \
        [("ctrl", True), ("shift", True), ("t", True), ("t", False), ("shift", False),
         ("ctrl", False)]
    assert keys_of(OI.action_steps({"action": "key", "keys": "ctrl+plus"}, 800, 600)) == \
        [("shift", True), ("ctrl", True), ("equal", True), ("equal", False), ("ctrl", False),
         ("shift", False)]
    for name, qcode in (("Page_Down", "pgdn"), ("F12", "f12"), ("BackSpace", "backspace"),
                        ("Escape", "esc"), ("Delete", "delete"), ("Left", "left"),
                        ("minus", "minus"), ("7", "7")):
        assert keys_of(OI.action_steps({"action": "key", "keys": name}, 800, 600))[0] == \
            (qcode, True), name


def test_an_unknown_key_is_refused_by_name_before_anything_is_sent():
    with pytest.raises(WorkstationError) as e:
        OI.action_steps({"action": "key", "keys": "ctrl+l Hyper_Q"}, 800, 600)
    assert e.value.code == "bad_request" and "Hyper_Q" in e.value.message


def test_typing_is_a_us_keyboard():
    steps = OI.action_steps({"action": "type", "text": "Hi!"}, 800, 600)
    assert keys_of(steps) == [("shift", True), ("h", True), ("h", False), ("shift", False),
                              ("i", True), ("i", False),
                              ("shift", True), ("1", True), ("1", False), ("shift", False)]
    with pytest.raises(WorkstationError) as e:
        OI.action_steps({"action": "type", "text": "café"}, 800, 600)
    assert e.value.code == "bad_request" and "é" in e.value.message
    assert all(c in OI.CHARS for c in "The quick brown fox, 1-2 {x}; \"y\" <z>?\n\t~|`")


def test_steps_go_out_as_input_send_event_with_their_pauses():
    sent, slept = [], []
    OI.send_steps(lambda cmd, args=None: sent.append((cmd, args)),
                  OI.action_steps({"action": "key", "keys": "a"}, 800, 600), slept.append)
    assert [c for c, _ in sent] == ["input-send-event", "input-send-event"]
    assert slept == [OI.KEY_HOLD_S]


def test_a_screendump_is_a_png_with_its_size(tmp_path):
    from tests.helpers.workstation_daemon import _png

    def call(cmd, args=None):
        assert cmd == "screendump" and args["format"] == "png"
        Path(args["filename"]).write_bytes(_png(1024, 768, (0, 0, 0)))

    out = tmp_path / "screen.png"
    data, w, h = OI.screendump(call, out)
    assert (w, h) == (1024, 768) and data.startswith(OI.PNG_SIGNATURE)
    assert not out.exists(), "the file QEMU wrote is not left behind"
    with pytest.raises(WorkstationError):
        OI.png_size(b"GIF89a" + bytes(40))


def test_a_qemu_without_libpng_still_gives_a_png(tmp_path):
    import struct
    import zlib

    def call(cmd, args=None):
        if args.get("format") == "png":
            raise RuntimeError("Enable PNG support with libpng for screendump")
        Path(args["filename"]).write_bytes(b"P6\n4 2\n255\n" + bytes(range(24)))

    data, w, h = OI.screendump(call, tmp_path / "screen.png")
    assert (w, h) == (4, 2) and data.startswith(OI.PNG_SIGNATURE)
    idat = data.index(b"IDAT")
    length = struct.unpack(">I", data[idat - 4:idat])[0]
    rows = zlib.decompress(data[idat + 4:idat + 4 + length])
    assert rows == b"\x00" + bytes(range(12)) + b"\x00" + bytes(range(12, 24))

    def refuses(cmd, args=None):
        raise RuntimeError("No such console")

    with pytest.raises(RuntimeError):
        OI.screendump(refuses, tmp_path / "screen.png")
