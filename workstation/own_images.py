# SPDX-License-Identifier: AGPL-3.0-or-later
"""Images of their own: an admin's operating-system image as a person's machine.

The owner, 2026-12-10: *"Direct image upload, and the link. For admin
controls, admin only. Admins provide the image to the backend. Running it
method = yes."* The method approved: each person an admin assigns an image to
gets, as their workstation machine, that image booted by the VM host on a
throwaway disk made fresh at every start. A raw image has none of Pantheon's
software inside, so nothing in it answers the workstation protocol: the host
itself is the only way in, through what QEMU gives any machine — a picture of
its screen (`screendump`) and a keyboard and a mouse (`input-send-event`).

This module is what that needs and the rest of the VM host does not
(`workstation/vm.py` keeps the machine and the routes):

  * `Library` — the images, one folder each under the host's state
    (`<state>/own-images/<id>/`), each written once from an upload streamed
    to disk, hashed as it comes, its format read from its own bytes, and never
    written again: a machine boots on an overlay or beside it, read-only.
    And who runs which (`people.json`).
  * `detect_format` and `check_qcow2` — what an image is, from its bytes; and
    a qcow2 that names another file (a backing file, an external data file) is
    refused, because the host would open that file for the machine, and the
    name could be another person's disk on this volume.
  * `action_steps`, `send_steps`, `screendump` — the protocol's screen and
    input (`protocol.INPUT_ACTIONS`, xdotool key syntax) in QMP's words: an
    absolute pointer (a USB tablet, so a click lands where the picture shows
    it) and keys as QEMU's qcodes, typed on a US layout.
  * `OwnImageScreen` — the `agentd.Screen` those make, so `Workstation`'s own
    screenshot, `304` and input code serve these machines unchanged.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import struct
import subprocess
import threading
import time
import zlib
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple, Union

from workstation import protocol as P
from workstation.agentd import Screen, WorkstationError

logger = logging.getLogger("pantheon.workstation.own_images")

PEOPLE_FILE = "people.json"
META_FILE = "meta.json"
#: What each format's file is called in its folder.
IMAGE_FILE = {"iso": "image.iso", "raw": "image.raw", "qcow2": "image.qcow2"}
#: Space an upload must leave free: the machines' own disks live on the same
#: volume, and a host filled to the last byte by one image stops them all.
FREE_MARGIN_BYTES = 2 * 1024 ** 3
#: Bytes read and written at a time: an image of 128 GiB is never in memory.
CHUNK_BYTES = 1 << 20
#: Enough of the start of a file to read its format (ISO 9660's descriptor
#: sits at 0x8001, or 0x8801 / 0x9001 on media with larger sectors).
HEAD_BYTES = 0x9800
RAW_MIN_BYTES = 1 << 20
QEMU_IMG_TIMEOUT_S = 120.0

NOT_AN_IMAGE = "This is not an ISO, a raw disk image or a qcow2 image."
QCOW2_NAMES_A_FILE = ("This qcow2 image names a {what} outside itself, which could point at "
                      "another person's disk on this host, so it was refused. Make it one "
                      "standalone file first (qemu-img convert -O qcow2) and upload that.")
QCOW2_UNCHECKED = ("This host cannot check a qcow2 image ({why}), so it was refused rather than "
                   "booted unchecked. Upload it as a raw disk image or an ISO instead.")
QCOW2_TOO_BIG = ("This qcow2 image unpacks to a disk of {size}, more than the {most} this host "
                 "keeps for an image, so it was refused.")

#: One QMP command, as `vm.qmp_session` gives it: `(command, arguments) -> return`.
QmpCall = Callable[[str, Optional[Dict]], object]
#: One step of an action: events sent as one `input-send-event`, or a pause.
Step = Union[List[Dict], float]


def _gib(n: int) -> str:
    return f"{n / 1024 ** 3:.1f} GiB"


def _write_json(path: Path, data) -> None:
    tmp = path.with_name(path.name + f".{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, path)


# ── what an image is ──────────────────────────────────────────────────────────

def detect_format(head: bytes, size: int) -> Optional[str]:
    """One of `protocol.OWN_IMAGE_FORMATS` from the start of a file, or None.
    qcow2 first (its magic is unambiguous), then ISO 9660 — before raw,
    because a hybrid live ISO also carries a boot signature at 510 and is
    meant to boot as a CD."""
    if head[:4] == b"QFI\xfb":
        return "qcow2"
    for offset in (0x8001, 0x8801, 0x9001):
        if head[offset:offset + 5] == b"CD001":
            return "iso"
    if size >= RAW_MIN_BYTES and (head[510:512] == b"\x55\xaa"
                                  or head[512:520] == b"EFI PART"):
        return "raw"
    return None


def _run(argv: List[str], timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout)


def check_qcow2(path: Path, runner: Callable = _run) -> int:
    """The qcow2's virtual size in bytes, once `qemu-img` has read its header
    and found it names no other file; else `bad_request` with the reason.
    `-f qcow2` is said, never probed. `runner(argv, timeout)` answers like
    `subprocess.run(..., capture_output=True, text=True)`."""
    try:
        done = runner(["qemu-img", "info", "--output=json", "-f", "qcow2", str(path)],
                      QEMU_IMG_TIMEOUT_S)
    except FileNotFoundError:
        raise WorkstationError("bad_request", QCOW2_UNCHECKED.format(
            why="qemu-img is not installed"))
    except (OSError, subprocess.SubprocessError) as e:
        raise WorkstationError("bad_request", QCOW2_UNCHECKED.format(
            why=f"qemu-img did not run: {type(e).__name__}"))
    if done.returncode != 0:
        said = (done.stderr or "").strip().splitlines()[-1:] or ["no reason given"]
        raise WorkstationError("bad_request", f"{NOT_AN_IMAGE} qemu-img could not read it "
                                              f"as qcow2: {said[0][:200]}")
    try:
        info = json.loads(done.stdout or "")
    except ValueError:
        info = None
    if not isinstance(info, dict):
        raise WorkstationError("bad_request", QCOW2_UNCHECKED.format(
            why="qemu-img's answer was not JSON"))
    if info.get("backing-filename") or info.get("full-backing-filename"):
        raise WorkstationError("bad_request", QCOW2_NAMES_A_FILE.format(what="backing file"))
    specific = info.get("format-specific") or {}
    data = specific.get("data") if isinstance(specific, dict) else None
    if isinstance(data, dict) and data.get("data-file"):
        raise WorkstationError("bad_request", QCOW2_NAMES_A_FILE.format(what="data file"))
    size = info.get("virtual-size")
    if isinstance(size, bool) or not isinstance(size, int) or size <= 0:
        raise WorkstationError("bad_request", QCOW2_UNCHECKED.format(
            why="qemu-img did not say its size"))
    if size > P.OWN_IMAGE_MAX_BYTES:
        # Its overlay could grow that large on this volume while it runs.
        raise WorkstationError("bad_request", QCOW2_TOO_BIG.format(
            size=_gib(size), most=_gib(P.OWN_IMAGE_MAX_BYTES)))
    return size


def check_name(raw) -> str:
    name = raw.strip() if isinstance(raw, str) else ""
    if not 1 <= len(name) <= P.OWN_IMAGE_NAME_MAX or not name.isprintable():
        raise WorkstationError("bad_request", f"An image's “name” is 1 to "
                                              f"{P.OWN_IMAGE_NAME_MAX} printable characters.")
    return name


_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def check_people(value: object) -> Dict[str, str]:
    """`config`'s `own_images`, its shape checked: `{account: image id}`, or
    `400` with a sentence. Whether each id is in the library is the
    library's to say (`Library.set_people`)."""
    words = "“own_images” is {\"people\": {account: an image id from the library}}."
    if not isinstance(value, dict) or set(value) - {"people"}:
        raise WorkstationError("bad_request", words)
    people = value.get("people", {})
    if not isinstance(people, dict) or len(people) > P.MAX_PLACEMENT_PEOPLE:
        raise WorkstationError("bad_request", words)
    for account, image in people.items():
        if (not isinstance(account, str) or not P.ACCOUNT_RE.match(account)
                or not isinstance(image, str) or not P.OWN_IMAGE_ID_RE.match(image)):
            raise WorkstationError("bad_request", words)
    return dict(people)


# ── the library ───────────────────────────────────────────────────────────────

class Library:
    """The admin's images on this host, and who runs which. Every image is a
    folder `<id>/` holding `image.<format>` and `meta.json`; a folder is made
    under a dotted name and renamed into place whole, so a listing never sees
    half of one, and a host that stopped mid-upload throws the rest away when
    it starts again."""

    def __init__(self, root: Path, *, runner: Callable = _run,
                 disk_usage: Callable = shutil.disk_usage) -> None:
        self.root = Path(root)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        self.runner = runner
        self.disk_usage = disk_usage
        self._lock = threading.Lock()
        # Who runs which, as last read or written: asked on every request a
        # person's machine serves, and only this process writes it.
        self._people: Optional[Dict[str, str]] = None
        for stale in self.root.glob(".upload-*"):
            shutil.rmtree(stale, ignore_errors=True)  # an upload a stop cut short

    # -- what is here ------------------------------------------------------

    def _folder(self, image: str) -> Optional[Path]:
        if not isinstance(image, str) or not P.OWN_IMAGE_ID_RE.match(image):
            return None
        folder = self.root / image
        return folder if folder.is_dir() and not folder.is_symlink() else None

    def _meta(self, image: str) -> Optional[Dict]:
        folder = self._folder(image)
        if folder is None:
            return None
        try:
            meta = json.loads((folder / META_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(meta, dict) or meta.get("id") != image \
                or meta.get("format") not in P.OWN_IMAGE_FORMATS:
            return None
        return meta

    def get(self, image: str) -> Optional[Dict]:
        """What the library says of one image (`protocol.OWN_IMAGE_FIELDS`)."""
        meta = self._meta(image)
        return None if meta is None else {k: meta.get(k) for k in P.OWN_IMAGE_FIELDS}

    def path(self, image: str) -> Optional[Path]:
        meta = self._meta(image)
        if meta is None:
            return None
        file = self.root / image / IMAGE_FILE[meta["format"]]
        return file if file.is_file() and not file.is_symlink() else None

    def virtual_bytes(self, image: str) -> int:
        """The size of the disk the image is: what its overlay starts at."""
        meta = self._meta(image) or {}
        size = meta.get("virtual_bytes") or meta.get("bytes") or 0
        return int(size) if isinstance(size, int) and not isinstance(size, bool) else 0

    def list(self) -> List[Dict]:
        out = [self.get(p.name) for p in sorted(self.root.iterdir())
               if not p.name.startswith(".") and P.OWN_IMAGE_ID_RE.match(p.name)]
        return sorted((m for m in out if m is not None and self.path(m["id"]) is not None),
                      key=lambda m: (m.get("added") or 0, m["id"]))

    def free_bytes(self) -> Optional[int]:
        """What an upload may still take here, the margin kept; None when the
        volume cannot be asked."""
        try:
            free = int(self.disk_usage(self.root).free)
        except OSError:
            return None
        return max(0, free - FREE_MARGIN_BYTES)

    def report(self) -> Dict:
        """`ROUTES["own_images"]`'s answer."""
        return {"images": self.list(), "max_bytes": P.OWN_IMAGE_MAX_BYTES,
                "free_bytes": self.free_bytes()}

    # -- adding and removing -------------------------------------------------

    def add_stream(self, reader, length: int, name: str,
                   sha256: Optional[str] = None) -> Dict:
        """One image from `reader` (a file-like `read(n)`), exactly `length`
        bytes: streamed to a file beside the library, hashed as it comes,
        checked, and renamed into place. Answers its fields."""
        name = check_name(name)
        want = None
        if sha256 not in (None, ""):
            want = sha256.strip().lower() if isinstance(sha256, str) else ""
            if not _SHA256_RE.match(want):
                raise WorkstationError("bad_request", "“sha256” is 64 hexadecimal characters.")
        if isinstance(length, bool) or not isinstance(length, int) or length <= 0:
            raise WorkstationError("bad_request", "An image is uploaded with its size "
                                                  "(Content-Length), and is not empty.")
        if length > P.OWN_IMAGE_MAX_BYTES:
            raise WorkstationError("too_large", f"This image is {_gib(length)}; this host takes "
                                                f"an image of at most "
                                                f"{_gib(P.OWN_IMAGE_MAX_BYTES)}.")
        free = self.free_bytes()
        if free is not None and length > free:
            raise WorkstationError("too_large", f"This image is {_gib(length)} and this host has "
                                                f"room for {_gib(free)} more (it keeps "
                                                f"{_gib(FREE_MARGIN_BYTES)} free for the "
                                                "machines). Remove an image or free space first.")
        work = self.root / f".upload-{secrets.token_hex(8)}"
        work.mkdir(mode=0o700)
        try:
            part = work / "image.part"
            digest, head = self._receive(reader, length, part)
            if want is not None and digest != want:
                raise WorkstationError("bad_request", "The image's bytes do not match the "
                                                      "“sha256” given with it: it changed on "
                                                      "the way, or the hash is another file's.")
            fmt = detect_format(head, length)
            if fmt is None:
                raise WorkstationError("bad_request", NOT_AN_IMAGE)
            virtual = length
            if fmt == "qcow2":
                virtual = check_qcow2(part, self.runner)
            file = work / IMAGE_FILE[fmt]
            os.replace(part, file)
            os.chmod(file, 0o400)  # what the machine is booted from is never written
            image = self._new_id()
            meta = {"id": image, "name": name, "format": fmt, "bytes": length,
                    "sha256": digest, "added": int(time.time()), "virtual_bytes": virtual}
            _write_json(work / META_FILE, meta)
            with self._lock:
                os.rename(work, self.root / image)
        except BaseException:
            shutil.rmtree(work, ignore_errors=True)
            raise
        logger.info("own image %s added: %s, %s, %s", image, name, fmt, _gib(length))
        return {k: meta[k] for k in P.OWN_IMAGE_FIELDS}

    def _receive(self, reader, length: int, part: Path) -> Tuple[str, bytes]:
        h = hashlib.sha256()
        head = bytearray()
        left = length
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as out:
            while left:
                try:
                    chunk = reader.read(min(CHUNK_BYTES, left))
                except OSError as e:
                    raise WorkstationError("bad_request", f"The upload stopped after "
                                                          f"{length - left:,} of {length:,} "
                                                          f"bytes ({type(e).__name__}).")
                if not chunk:
                    raise WorkstationError("bad_request", f"The upload ended after "
                                                          f"{length - left:,} of {length:,} "
                                                          "bytes.")
                h.update(chunk)
                if len(head) < HEAD_BYTES:
                    head += chunk[:HEAD_BYTES - len(head)]
                try:
                    out.write(chunk)
                except OSError as e:
                    raise WorkstationError("unavailable", f"The image could not be kept: "
                                                          f"{e.strerror or e}.")
                left -= len(chunk)
        return h.hexdigest(), bytes(head)

    def _new_id(self) -> str:
        while True:
            image = "img-" + secrets.token_hex(6)
            if not (self.root / image).exists():
                return image

    def remove(self, image: str) -> bool:
        """The image's folder, gone; whoever ran it is the caller's to move
        (`unassign`), first."""
        folder = self._folder(image)
        if folder is None:
            return False
        with self._lock:
            gone = self.root / f".upload-gone-{secrets.token_hex(4)}"
            os.rename(folder, gone)  # out of every listing at once
        shutil.rmtree(gone, ignore_errors=True)
        logger.info("own image %s removed", image)
        return True

    # -- who runs which ------------------------------------------------------

    def people(self) -> Dict[str, str]:
        cached = self._people
        if cached is not None:
            return dict(cached)
        try:
            raw = json.loads((self.root / PEOPLE_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        people = {a: i for a, i in sorted(raw.items())
                  if isinstance(a, str) and P.ACCOUNT_RE.match(a)
                  and isinstance(i, str) and P.OWN_IMAGE_ID_RE.match(i)}
        self._people = people
        return dict(people)

    def _save_people(self, people: Dict[str, str]) -> None:
        people = dict(sorted(people.items()))
        _write_json(self.root / PEOPLE_FILE, people)
        self._people = people

    def set_people(self, people: Dict[str, str]) -> Dict[str, str]:
        """The whole map, replaced; an id the library does not hold is `400`."""
        people = check_people({"people": people})
        missing = sorted({i for i in people.values() if self.path(i) is None})
        if missing:
            raise WorkstationError("bad_request", f"The library holds no image {missing[0]}. "
                                                  "Add it first, or choose another.")
        with self._lock:
            self._save_people(people)
        return self.people()

    def unassign(self, image: str) -> List[str]:
        """Everyone who ran `image`, back on Pantheon's desktop; who they were."""
        with self._lock:
            people = self.people()
            moved = sorted(a for a, i in people.items() if i == image)
            if moved:
                self._save_people({a: i for a, i in people.items() if i != image})
        return moved

    def image_of(self, account: str) -> Optional[Dict]:
        """The image this person runs, its fields — None when they run
        Pantheon's own desktop, or theirs is no longer in the library."""
        image = self.people().get(account)
        if image is None or self.path(image) is None:
            return None
        return self.get(image)


# ── the screen and the input, in QMP's words ──────────────────────────────────

#: QEMU's absolute pointer axis runs 0..ABS_MAX across the whole display.
ABS_MAX = 0x7FFF
KEY_HOLD_S = 0.02      # between a key's press and its release
CLICK_GAP_S = 0.06     # between the clicks of a double click (well inside 400 ms)
DRAG_STEPS = 10
SCROLL_GAP_S = 0.02

#: xdotool's key names (lower-cased) -> QEMU's qcode. Single characters go
#: through `CHARS` instead, case and all.
KEYS: Dict[str, str] = {
    "ctrl": "ctrl", "control": "ctrl", "control_l": "ctrl", "control_r": "ctrl_r",
    "alt": "alt", "alt_l": "alt", "alt_r": "alt_r", "altgr": "alt_r",
    "shift": "shift", "shift_l": "shift", "shift_r": "shift_r",
    "super": "meta_l", "super_l": "meta_l", "super_r": "meta_r",
    "meta": "meta_l", "meta_l": "meta_l", "meta_r": "meta_r", "win": "meta_l",
    "return": "ret", "enter": "ret", "kp_enter": "kp_enter", "tab": "tab",
    "escape": "esc", "esc": "esc", "backspace": "backspace", "delete": "delete",
    "del": "delete", "insert": "insert", "home": "home", "end": "end",
    "page_up": "pgup", "prior": "pgup", "pageup": "pgup",
    "page_down": "pgdn", "next": "pgdn", "pagedown": "pgdn",
    "up": "up", "down": "down", "left": "left", "right": "right",
    "space": "spc", "menu": "menu", "print": "print", "sys_req": "sysrq", "pause": "pause",
    "caps_lock": "caps_lock", "num_lock": "num_lock", "scroll_lock": "scroll_lock",
    **{f"f{n}": f"f{n}" for n in range(1, 13)},
}
#: xdotool's names for the characters a key token cannot spell itself.
KEYSYM_CHARS: Dict[str, str] = {
    "minus": "-", "equal": "=", "plus": "+", "underscore": "_",
    "bracketleft": "[", "bracketright": "]", "braceleft": "{", "braceright": "}",
    "semicolon": ";", "colon": ":", "apostrophe": "'", "quoteright": "'", "quotedbl": '"',
    "grave": "`", "quoteleft": "`", "asciitilde": "~", "backslash": "\\", "bar": "|",
    "comma": ",", "period": ".", "slash": "/", "less": "<", "greater": ">",
    "question": "?", "exclam": "!", "at": "@", "numbersign": "#", "dollar": "$",
    "percent": "%", "asciicircum": "^", "ampersand": "&", "asterisk": "*",
    "parenleft": "(", "parenright": ")",
}


def _us_layout() -> Dict[str, Tuple[str, bool]]:
    """Each character a US keyboard types -> (qcode, with shift)."""
    out: Dict[str, Tuple[str, bool]] = {}
    for c in "abcdefghijklmnopqrstuvwxyz":
        out[c] = (c, False)
        out[c.upper()] = (c, True)
    for digit, shifted in zip("1234567890", "!@#$%^&*()"):
        out[digit] = (digit, False)
        out[shifted] = (digit, True)
    for plain, shifted, qcode in (("-", "_", "minus"), ("=", "+", "equal"),
                                  ("[", "{", "bracket_left"), ("]", "}", "bracket_right"),
                                  ("\\", "|", "backslash"), (";", ":", "semicolon"),
                                  ("'", '"', "apostrophe"), ("`", "~", "grave_accent"),
                                  (",", "<", "comma"), (".", ">", "dot"), ("/", "?", "slash")):
        out[plain] = (qcode, False)
        out[shifted] = (qcode, True)
    out[" "] = ("spc", False)
    out["\n"] = ("ret", False)
    out["\t"] = ("tab", False)
    return out


CHARS: Dict[str, Tuple[str, bool]] = _us_layout()


def _key(qcode: str, down: bool) -> Dict:
    return {"type": "key", "data": {"down": down, "key": {"type": "qcode", "data": qcode}}}


def _btn(button: str, down: bool) -> Dict:
    return {"type": "btn", "data": {"down": down, "button": button}}


def _abs(x: int, y: int, width: int, height: int) -> List[Dict]:
    """A pixel of the picture on QEMU's absolute axes (0..`ABS_MAX` across
    the display the picture is of)."""
    ax = min(ABS_MAX, int(x) * (ABS_MAX + 1) // max(1, int(width)))
    ay = min(ABS_MAX, int(y) * (ABS_MAX + 1) // max(1, int(height)))
    return [{"type": "abs", "data": {"axis": "x", "value": ax}},
            {"type": "abs", "data": {"axis": "y", "value": ay}}]


def key_combo(token: str) -> List[Tuple[str, bool]]:
    """One xdotool combination (`ctrl+l`, `alt+Tab`, `Return`) -> its keys,
    each `(qcode, needs shift)`, in the order they are pressed. A name this
    keyboard does not have is `bad_request` naming it."""
    keys: List[Tuple[str, bool]] = []
    for name in token.split("+"):
        if len(name) == 1 and name in CHARS:
            keys.append(CHARS[name])
        elif name.lower() in KEYS:
            keys.append((KEYS[name.lower()], False))
        elif name.lower() in KEYSYM_CHARS:
            keys.append(CHARS[KEYSYM_CHARS[name.lower()]])
        else:
            raise WorkstationError("bad_request", f"“{name or token}” is not a key this "
                                                  "machine's keyboard has.")
    return keys


def _press(keys: List[Tuple[str, bool]]) -> List[Step]:
    qcodes = [q for q, _ in keys]
    if any(shift for _, shift in keys) and not {"shift", "shift_r"} & set(qcodes):
        qcodes.insert(0, "shift")
    return [[_key(q, True) for q in qcodes], KEY_HOLD_S,
            [_key(q, False) for q in reversed(qcodes)]]


def _click(button: str, count: int = 1) -> List[Step]:
    steps: List[Step] = []
    for n in range(count):
        if n:
            steps.append(CLICK_GAP_S)
        steps += [[_btn(button, True)], KEY_HOLD_S, [_btn(button, False)]]
    return steps


def action_steps(action: Dict, width: int, height: int) -> List[Step]:
    """One validated action (`agentd._validated_action`) as QMP steps, its
    pixels on a picture `width` x `height`. Every key and character is
    looked up before anything is sent, so a refused one sends nothing."""
    name = action["action"]
    at = (lambda x, y: [_abs(x, y, width, height)])
    if name == "wait":
        return [action.get("ms", 1000) / 1000]
    if name == "move":
        return at(action["x"], action["y"])
    clicks = {"click": ("left", 1), "double_click": ("left", 2), "triple_click": ("left", 3),
              "right_click": ("right", 1), "middle_click": ("middle", 1)}
    if name in clicks:
        button, count = clicks[name]
        return at(action["x"], action["y"]) + _click(button, count)
    if name in ("mouse_down", "mouse_up"):
        steps: List[Step] = at(action["x"], action["y"]) if "x" in action and "y" in action \
            else []
        return steps + [[_btn("left", name == "mouse_down")]]
    if name == "drag":
        x0, y0, x1, y1 = action["x"], action["y"], action["to_x"], action["to_y"]
        steps = at(x0, y0) + [[_btn("left", True)], KEY_HOLD_S]
        for n in range(1, DRAG_STEPS + 1):
            steps += at(x0 + (x1 - x0) * n // DRAG_STEPS, y0 + (y1 - y0) * n // DRAG_STEPS)
            steps.append(KEY_HOLD_S)
        return steps + [[_btn("left", False)]]
    if name == "scroll":
        steps = at(action["x"], action["y"])
        for amount, minus, plus in ((action.get("dy", 0), "wheel-up", "wheel-down"),
                                    (action.get("dx", 0), "wheel-left", "wheel-right")):
            wheel = plus if amount > 0 else minus
            for _ in range(abs(int(amount))):
                steps += [[_btn(wheel, True), _btn(wheel, False)], SCROLL_GAP_S]
        return steps
    if name == "type":
        text = action["text"]
        unknown = next((c for c in text if c not in CHARS), None)
        if unknown is not None:
            raise WorkstationError("bad_request", f"“{unknown}” cannot be typed on this "
                                                  "machine's keyboard (a US layout).")
        steps = []
        for c in text:
            steps += _press([CHARS[c]])
        return steps
    if name == "key":
        combos = [key_combo(token) for token in action["keys"].split(" ")]
        steps = []
        for keys in combos:
            steps += _press(keys)
        return steps
    raise WorkstationError("bad_request", f"“{name}” is not an action this machine takes.")


def send_steps(call: QmpCall, steps: List[Step], sleep: Callable[[float], None] = time.sleep
               ) -> None:
    for step in steps:
        if isinstance(step, list):
            call("input-send-event", {"events": step})
        else:
            sleep(step)


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def png_size(data: bytes) -> Tuple[int, int]:
    """A PNG's width and height, from its IHDR chunk."""
    if data[:8] != PNG_SIGNATURE or data[12:16] != b"IHDR" or len(data) < 24:
        raise WorkstationError("unavailable", "The machine's screen did not come back as "
                                              "a picture.")
    return struct.unpack(">II", data[16:24])


def ppm_to_png(ppm: bytes) -> bytes:
    """A binary PPM (P6, 8 bits), which is what `screendump` writes when its
    QEMU was built without libpng, as a PNG — the protocol's picture."""
    parts = ppm.split(maxsplit=4)
    if len(parts) < 5 or parts[0] != b"P6" or parts[3] != b"255":
        raise WorkstationError("unavailable", "The machine's screen did not come back as "
                                              "a picture.")
    width, height = int(parts[1]), int(parts[2])
    pixels = parts[4]
    stride = width * 3
    if width <= 0 or height <= 0 or len(pixels) < stride * height:
        raise WorkstationError("unavailable", "The machine's screen came back cut short.")
    raw = b"".join(b"\x00" + pixels[y * stride:(y + 1) * stride] for y in range(height))

    def chunk(kind: bytes, body: bytes) -> bytes:
        return (struct.pack(">I", len(body)) + kind + body
                + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF))
    return (PNG_SIGNATURE + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def screendump(call: QmpCall, out: Path) -> Tuple[bytes, int, int]:
    """A PNG of the machine's display — QMP's `screendump`, which writes it
    to `out` (QEMU 7.1+ takes `format`; the service image's is Noble's 8.2).
    A QEMU without libpng refuses `png` ("Enable PNG support with libpng");
    its PPM is turned into a PNG here instead."""
    try:
        try:
            call("screendump", {"filename": str(out), "format": "png"})
            data = out.read_bytes()
        except WorkstationError:
            raise
        except Exception as e:  # noqa: BLE001 — only QEMU's "no PNG here" is retried
            if "png" not in str(e).lower():
                raise
            call("screendump", {"filename": str(out)})
            data = ppm_to_png(out.read_bytes())
    finally:
        try:
            out.unlink()
        except FileNotFoundError:
            pass  # QEMU wrote nothing: the error above says why
    width, height = png_size(data)
    return data, width, height


class OwnImageScreen(Screen):
    """A machine running an image of its own, as `agentd.Screen`: grabbed and
    driven through QEMU (its `machine` has `screen_png()` and
    `send_steps(steps)`). It cannot tell whether it moved since a frame (no
    damage watch reaches into an arbitrary guest), so every conditional
    screenshot grabs and compares digests (`Workstation.screenshot_unless`)."""

    def __init__(self, machine) -> None:
        self.machine = machine
        self.width, self.height = P.SCREEN_WIDTH, P.SCREEN_HEIGHT
        self.seen = False  # a frame told us the real size

    @property
    def desktop_why(self) -> str:
        return P.OWN_IMAGE_SCREEN_WHY

    def grab(self, fmt: str) -> Tuple[bytes, str]:
        # Always a PNG: `screendump`'s other choice is PPM. The answer's
        # "mime" says which the caller got when it asked for a JPEG.
        data, width, height = self.machine.screen_png()
        self.width, self.height, self.seen = width, height, True
        return data, "image/png"

    def size(self) -> Tuple[int, int]:
        """The display's size in pixels — read from a frame if none has been
        taken, so a click before the first screenshot still lands right."""
        if not self.seen:
            self.grab("png")
        return self.width, self.height

    def send(self, action: Dict) -> None:
        self.machine.send_steps(action_steps(action, self.width, self.height))

    def marks(self) -> Dict:
        raise WorkstationError("unavailable", P.OWN_IMAGE_SCREEN_WHY)


__all__ = ["CHARS", "FREE_MARGIN_BYTES", "IMAGE_FILE", "KEYS", "KEYSYM_CHARS", "Library",
           "NOT_AN_IMAGE", "OwnImageScreen", "action_steps", "check_name", "check_people",
           "check_qcow2", "detect_format", "key_combo", "png_size", "ppm_to_png", "screendump",
           "send_steps"]
