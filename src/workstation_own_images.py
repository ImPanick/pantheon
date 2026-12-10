# SPDX-License-Identifier: AGPL-3.0-or-later
"""Images of your own, Pantheon's side — the owner, 2026-12-10.

*"Direct image upload, and the link. For admin controls, admin only. Admins
provide the image to the backend. Running it method = yes."*

An admin gives the workstation's VM host an operating-system image of their
own — a live ISO, a raw disk image or a qcow2 — and chooses who runs it. A
person assigned one gets, as their workstation machine, that image booted on a
throwaway disk made fresh at every start; Pantheon's own software is not in
it, so the agent and the person reach it through its screen, keyboard and
mouse only. The VM host keeps the library and runs the machines
(`workstation/protocol.py`, `ROUTES["own_images"]` and the two beside it);
this module is how an image gets there, for `routes/workstation_routes.py`'s
admin routes:

  * **an upload** — the request body itself, streamed to a file under
    Pantheon's data folder while its SHA-256 is worked out, checked against
    the one the admin gave (if any), then streamed on to the host
    (`WorkstationClient.own_image_add`) with that digest, so the host checks
    the bytes it kept are the ones Pantheon received. Never held in memory.
    One upload at a time: a second is refused with a sentence, because two
    images of gigabytes each landing at once fill a disk twice as fast and a
    person adding images is one admin at a time.
  * **a link** — fetched in the background through the guarded download
    (`src/outbound_fetch.download_public_url`: public addresses only, checked
    again at every redirect and pinned against DNS rebinding), stopped the
    moment it passes the cap, then sent the same way. The admin's page polls
    the job. Jobs live in this process's memory: a restart forgets them (and
    the half-fetched file, which the next job's start clears). One link at a
    time, for the upload's reason.

Either way the temporary file is removed when the job ends, however it ends.
Assigning images to people is an ordinary setting
(`workstation_own_image_people`), pushed by `workstation_access.sync_config`.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
import uuid
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional
from urllib.parse import urlsplit

from src import workstation_access as wa
from src import workstation_client as wc
from src.workstation_client import WorkstationClient, WorkstationError
from workstation import protocol as P

logger = logging.getLogger(__name__)

#: Under Pantheon's data folder: where an image waits between arriving and
#: going on to the host. Emptied of anything left over when a job starts.
INCOMING_DIRNAME = "own-images-incoming"
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
#: A finished link job is shown for this long, so the admin sees how it ended.
JOB_KEPT_S = 3600.0
_JOBS_KEPT = 20
#: Written to disk in pieces about this big, off the event loop.
_WRITE_EVERY = 4 * 1024 * 1024

UPLOAD_BUSY = "Another image is being uploaded. Wait for it to finish, then try again."
LINK_BUSY = "Another image is being fetched from a link. Wait for it to finish, then try again."
LINK_STARTED = "Fetching the image. This page shows how far it has got."

STATE_FETCHING = "fetching"
STATE_SENDING = "sending"
STATE_DONE = "done"
STATE_FAILED = "failed"

_slots = {"upload": False, "link": False}
_send_lock: Optional[asyncio.Lock] = None
_jobs: Dict[str, Dict[str, Any]] = {}
_tasks: Dict[str, "asyncio.Task[None]"] = {}


class Busy(Exception):
    """Another transfer of the same kind is running: the sentence says so."""


# ── checks ────────────────────────────────────────────────────────────────────

def checked_name(name: Any) -> str:
    """The image's name as the host takes it, or `ValueError` with a sentence."""
    text = name.strip() if isinstance(name, str) else ""
    if not text or len(text) > P.OWN_IMAGE_NAME_MAX or not text.isprintable():
        raise ValueError(f"Give the image a name: 1 to {P.OWN_IMAGE_NAME_MAX} ordinary "
                         "characters, such as “Kali 2026.4”.")
    return text


def checked_sha256(value: Any) -> Optional[str]:
    """64 hex digits in lower case, None for none given, else `ValueError`."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    text = value.strip().lower() if isinstance(value, str) else ""
    if not _SHA256_RE.match(text):
        raise ValueError("A SHA-256 is 64 letters and digits (0-9, a-f), as the image's "
                         "download page lists it. Leave it empty to skip the check.")
    return text


def checked_link(url: Any) -> str:
    """An http(s) address with a host and no credentials in it, or
    `ValueError`. Whether the host is public is `outbound_fetch`'s question,
    asked by the caller (it resolves the name) and again at every hop."""
    text = url.strip() if isinstance(url, str) else ""
    try:
        parts = urlsplit(text)
    except ValueError:
        parts = None
    if not text or parts is None or parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("The link is an http:// or https:// address of the image file itself.")
    if parts.username or parts.password:
        raise ValueError("Take the name and password out of the link: Pantheon fetches only "
                         "links anyone may open.")
    return text


def gib(n: int) -> str:
    return f"{n / 1024 ** 3:.1f} GiB"


# ── the host ──────────────────────────────────────────────────────────────────

def host_client() -> WorkstationClient:
    """The workstation Pantheon talks to, as `status_for` reaches it: asked
    whether or not it is switched on, so an admin can fill its library first."""
    base, _source = wc.resolve_base()
    if not base:
        raise WorkstationError("unconfigured", wa.UNCONFIGURED_SENTENCE)
    return WorkstationClient(base, wc.configured_token())


def incoming_dir() -> Path:
    from src import constants
    folder = Path(constants.DATA_DIR) / INCOMING_DIRNAME
    folder.mkdir(parents=True, exist_ok=True)
    try:
        folder.chmod(0o700)
    except OSError:  # a filesystem that keeps no modes; the data folder is ours anyway
        pass
    return folder


def _clear_leftovers() -> None:
    """Files a job left when the process stopped under it. Only when nothing
    is running, so a live job's file is never taken from under it."""
    if any(_slots.values()):
        return
    for leftover in incoming_dir().glob("*.part"):
        try:
            leftover.unlink()
        except OSError as e:
            logger.warning("could not remove a leftover own image %s: %s", leftover.name, e)


def _lock() -> asyncio.Lock:
    global _send_lock
    if _send_lock is None:
        _send_lock = asyncio.Lock()
    return _send_lock


async def send_to_host(path: Path, *, size: int, name: str, sha256: str,
                       on_sent=None) -> Dict[str, Any]:
    """One image on to the host, one at a time; the image the host kept.

    The host's own room is asked first: a host refuses an image that is too
    big before it reads the body, and a client still sending can see that
    refusal only as a reset connection — a sentence nobody can act on. So the
    two numbers the host reports (`ROUTES["own_images"]`) are held here, and
    the admin is told which one the image is over."""
    async with _lock():
        client = host_client()
        room = await client.own_images()
        host_max = room.get("max_bytes")
        if isinstance(host_max, int) and not isinstance(host_max, bool) and size > host_max:
            raise WorkstationError("too_large", f"The image is {gib(size)}, over the "
                                                f"{gib(host_max)} the workstation host takes.")
        free = room.get("free_bytes")
        if isinstance(free, int) and not isinstance(free, bool) and size > free:
            raise WorkstationError("too_large", f"The image is {gib(size)} and the workstation "
                                                f"host has {gib(free)} free. Remove an image "
                                                "or free some space on the host first.")
        answer = await client.own_image_add(path, size=size, name=name, sha256=sha256,
                                                   on_sent=on_sent)
    wa.forget_own_images_refusal()
    return answer["image"]


def _remove(path: Optional[Path]) -> None:
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError as e:
        logger.warning("could not remove the own image file %s: %s", path.name, e)


# ── an upload ─────────────────────────────────────────────────────────────────

async def receive_upload(chunks: AsyncIterator[bytes], *, length: int, name: str,
                         sha256: Optional[str], max_bytes: int) -> Dict[str, Any]:
    """The request body, `length` bytes of it, kept and checked and sent on.
    `WorkstationError` (the host's, or `too_large` / `bad_request` here) or
    `Busy`; the temporary file is gone either way."""
    if length > max_bytes:
        raise WorkstationError("too_large", f"The image is {gib(length)}, over the "
                                            f"{gib(max_bytes)} limit set for images.")
    if _slots["upload"]:
        raise Busy(UPLOAD_BUSY)
    _clear_leftovers()
    _slots["upload"] = True
    path: Optional[Path] = incoming_dir() / f"upload-{uuid.uuid4().hex}.part"
    try:
        digest = hashlib.sha256()
        got = 0
        pending = bytearray()
        with open(path, "wb") as out:
            async for chunk in chunks:
                if not chunk:
                    continue
                got += len(chunk)
                if got > length:
                    raise WorkstationError("bad_request", "The upload was longer than it said "
                                                          "it would be.")
                digest.update(chunk)
                pending += chunk
                if len(pending) >= _WRITE_EVERY:
                    await asyncio.to_thread(out.write, bytes(pending))
                    pending.clear()
            if pending:
                await asyncio.to_thread(out.write, bytes(pending))
        if got != length:
            raise WorkstationError("bad_request", f"The upload stopped at {got:,} of {length:,} "
                                                  "bytes. Try again.")
        found = digest.hexdigest()
        if sha256 and found != sha256:
            raise WorkstationError("bad_request", f"The file's SHA-256 is {found}, not the one "
                                                  "given, so it was not kept. Check you have "
                                                  "the right file.")
        image = await send_to_host(path, size=got, name=name, sha256=found)
        logger.info("own image %s (%s, %s) uploaded", image.get("id"), name, gib(got))
        return image
    finally:
        _remove(path)
        _slots["upload"] = False


# ── a link ────────────────────────────────────────────────────────────────────

def _job_view(job: Dict[str, Any]) -> Dict[str, Any]:
    keep = ("id", "name", "source", "state", "bytes", "total", "sent", "sentence", "image",
            "started", "ended")
    return {k: job.get(k) for k in keep}


def jobs_view() -> List[Dict[str, Any]]:
    """The link jobs, newest first: running ones, and finished ones for an hour."""
    now = time.time()
    for job_id, job in list(_jobs.items()):
        if job.get("ended") and now - job["ended"] > JOB_KEPT_S:
            _jobs.pop(job_id, None)
    return [_job_view(j) for j in sorted(_jobs.values(), key=lambda j: -j["started"])]


async def start_link(url: str, *, name: str, sha256: Optional[str],
                     max_bytes: int) -> Dict[str, Any]:
    """Check the link and start fetching it; the job as the page shows it.
    `ValueError` for a link Pantheon will not fetch, `Busy` while another runs."""
    from src.outbound_fetch import _public_http_url
    url = checked_link(url)
    if not await asyncio.to_thread(_public_http_url, url):
        raise ValueError("Pantheon fetches images only from public addresses: that link's "
                         "server is on this machine, your local network, or does not resolve.")
    if _slots["link"]:
        raise Busy(LINK_BUSY)
    _clear_leftovers()
    _slots["link"] = True
    job_id = uuid.uuid4().hex[:12]
    parts = urlsplit(url)
    # The host and the file's name, not the whole address: a link can carry
    # a signature in its query, and this list is shown again.
    leaf = parts.path.rsplit("/", 1)[-1]
    job = {"id": job_id, "name": name, "source": f"{parts.hostname}{'/…/' + leaf if leaf else ''}",
           "state": STATE_FETCHING, "bytes": 0, "total": None, "sent": 0, "sentence": "",
           "image": None, "started": time.time(), "ended": None}
    _jobs[job_id] = job
    while len(_jobs) > _JOBS_KEPT:
        oldest = min((j for j in _jobs.values() if j.get("ended")), default=None,
                     key=lambda j: j["started"])
        if oldest is None:
            break
        _jobs.pop(oldest["id"], None)
    task = asyncio.create_task(_run_link(job, url, sha256, max_bytes))
    _tasks[job_id] = task
    task.add_done_callback(lambda _t: _tasks.pop(job_id, None))
    return _job_view(job)


async def _run_link(job: Dict[str, Any], url: str, sha256: Optional[str],
                    max_bytes: int) -> None:
    from src.outbound_fetch import DownloadRefused, download_public_url
    path: Optional[Path] = incoming_dir() / f"link-{job['id']}.part"

    def progress(n: int, total: Optional[int]) -> None:
        job["bytes"], job["total"] = n, total

    def sent(n: int) -> None:
        job["sent"] = n

    try:
        got = await asyncio.to_thread(download_public_url, url, str(path),
                                      max_bytes=max_bytes, on_progress=progress)
        if sha256 and got["sha256"] != sha256:
            raise WorkstationError("bad_request", f"The file's SHA-256 is {got['sha256']}, not "
                                                  "the one given, so it was not kept. Check the "
                                                  "link is the right file.")
        job.update(state=STATE_SENDING, bytes=got["bytes"], total=got["bytes"])
        image = await send_to_host(path, size=got["bytes"], name=job["name"],
                                   sha256=got["sha256"], on_sent=sent)
        job.update(state=STATE_DONE, image=image, sentence=f"Added {job['name']}.")
        logger.info("own image %s (%s, %s) fetched from %s", image.get("id"), job["name"],
                    gib(got["bytes"]), job["source"])
    except DownloadRefused as e:
        job.update(state=STATE_FAILED, sentence=str(e))
    except WorkstationError as e:
        job.update(state=STATE_FAILED, sentence=e.message)
    except Exception as e:  # noqa: BLE001 — a job never dies without a sentence
        logger.exception("own image link job %s failed", job["id"])
        job.update(state=STATE_FAILED,
                   sentence=f"The image could not be added ({type(e).__name__}).")
    finally:
        job["ended"] = time.time()
        _remove(path)
        _slots["link"] = False


# ── the library, as the admin's page shows it ────────────────────────────────

def _usernames(auth_manager: Any = None) -> List[str]:
    """Every account, as `vm_people_view` lists them."""
    try:
        if auth_manager is None:
            from src.auth_manager_access import shared_auth_manager
            auth_manager = shared_auth_manager()
        return sorted(n for n, rec in (getattr(auth_manager, "users", {}) or {}).items()
                      if isinstance(rec, dict))
    except Exception as e:  # noqa: BLE001 — the list is a convenience, never a gate
        logger.warning("could not list people for own images: %s", e)
        return sorted(wa.own_image_people())


async def library_view(auth_manager: Any = None) -> Dict[str, Any]:
    """Everything the admin's *Images of your own* section shows."""
    people = wa.own_image_people()
    cap = wa.own_image_max_bytes()
    out: Dict[str, Any] = {
        "available": False, "why": "", "images": [], "jobs": jobs_view(), "people": people,
        "everyone": sorted(set(_usernames(auth_manager)) | set(people)),
        "max_gib": cap // 1024 ** 3, "max_bytes": cap, "free_bytes": None,
        "upload_busy": _slots["upload"], "assign_error": wa.own_images_refusal(),
    }
    try:
        library = await host_client().own_images()
    except WorkstationError as e:
        out["why"] = e.message
        return out
    by_image: Dict[str, List[str]] = {}
    for name, image in people.items():
        by_image.setdefault(image, []).append(name)
    images = []
    for item in library.get("images") or []:
        if not isinstance(item, dict) or not P.OWN_IMAGE_ID_RE.match(str(item.get("id") or "")):
            continue
        view = {k: item.get(k) for k in P.OWN_IMAGE_FIELDS}
        view["people"] = sorted(by_image.get(item["id"], []))
        images.append(view)
    host_max = library.get("max_bytes")
    if isinstance(host_max, int) and not isinstance(host_max, bool) and 0 < host_max < cap:
        out["max_bytes"] = host_max
    free = library.get("free_bytes")
    out.update(available=True, images=images,
               free_bytes=free if isinstance(free, int) and not isinstance(free, bool) else None)
    return out


async def remove(image: str) -> Dict[str, Any]:
    """The image out of the host's library, and out of the admin's map: the
    people who ran it are back on Pantheon's own desktop."""
    answer = await host_client().own_image_remove(image)
    from src.settings import load_settings, save_settings
    settings = dict(load_settings())
    people = settings.get("workstation_own_image_people")
    people = dict(people) if isinstance(people, dict) else {}
    moved = sorted(n for n, i in people.items() if i == image)
    if moved:
        settings["workstation_own_image_people"] = {n: i for n, i in people.items()
                                                     if i != image}
        save_settings(settings)
    wa.forget_own_images_refusal()
    logger.info("own image %s removed; back on Pantheon's desktop: %s", image,
                ", ".join(moved) or "nobody")
    return {"removed": bool(answer.get("removed")), "people": moved}


__all__ = [
    "Busy", "LINK_BUSY", "LINK_STARTED", "UPLOAD_BUSY", "checked_link", "checked_name",
    "checked_sha256", "host_client", "incoming_dir", "jobs_view", "library_view",
    "receive_upload", "remove", "send_to_host", "start_link",
]
