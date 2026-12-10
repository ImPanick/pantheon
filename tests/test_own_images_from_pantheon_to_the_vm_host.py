# SPDX-License-Identifier: AGPL-3.0-or-later
"""Own images, end to end: Pantheon's own client against the VM host itself.

The owner, 2026-12-10: *"Direct image upload, and the link. For admin
controls, admin only. Admins provide the image to the backend."* The two
halves have tests of their own (`test_own_images_for_the_workstation.py` for
Pantheon, `test_a_person_runs_the_image_an_admin_gave_them.py` for the host);
this file joins them. The host here is the shipped `workstation.vm` server
with QEMU taken out (`FakeOwnMachine`), and Pantheon reaches it through the
shipped `WorkstationClient` and `send_to_host`, so the wire between them —
paths, query, headers, body, answers — is checked as it really runs."""

from __future__ import annotations

import asyncio
import hashlib

import pytest

from src import workstation_own_images as oi
from src.workstation_client import WorkstationClient, WorkstationError
from tests.test_a_person_runs_the_image_an_admin_gave_them import (ANN, TOKEN, host,
                                                                   iso_bytes)
from workstation import protocol as P


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _fresh():
    oi._send_lock = None
    yield
    oi._send_lock = None


def test_an_image_goes_from_pantheon_to_the_host_and_runs_and_goes(tmp_path):
    data = iso_bytes()
    image = tmp_path / "live.iso"
    image.write_bytes(data)
    with host(tmp_path) as (fleet, url):
        client = WorkstationClient(url, TOKEN)
        room = run(client.own_images())
        assert room["images"] == [] and room["max_bytes"] == P.OWN_IMAGE_MAX_BYTES

        answer = run(client.own_image_add(image, size=len(data), name="Live ISO",
                                          sha256=hashlib.sha256(data).hexdigest()))
        kept = answer["image"]
        assert P.OWN_IMAGE_ID_RE.match(kept["id"])
        assert kept["format"] == "iso" and kept["bytes"] == len(data)
        assert run(client.own_images())["images"] == [kept]

        settings = run(client.config(own_images={"people": {ANN: kept["id"]}}))
        assert settings["own_images"] == {"people": {ANN: kept["id"]}, "count": 1}
        assert run(client.health())["own_images"]["people"] == {ANN: kept["id"]}
        assert fleet.ready(ANN).running()

        gone = run(client.own_image_remove(kept["id"]))
        assert gone == {"removed": True, "people": [ANN]}
        assert run(client.own_images())["images"] == []


def test_a_wrong_checksum_is_refused_by_the_host_and_nothing_is_kept(tmp_path):
    data = iso_bytes()
    image = tmp_path / "live.iso"
    image.write_bytes(data)
    with host(tmp_path) as (_fleet, url):
        client = WorkstationClient(url, TOKEN)
        with pytest.raises(WorkstationError):
            run(client.own_image_add(image, size=len(data), name="Live ISO", sha256="0" * 64))
        assert run(client.own_images())["images"] == []


def test_send_to_host_reaches_the_shipped_host(tmp_path, monkeypatch):
    data = iso_bytes()
    image = tmp_path / "live.iso"
    image.write_bytes(data)
    with host(tmp_path) as (_fleet, url):
        monkeypatch.setattr(oi, "host_client", lambda: WorkstationClient(url, TOKEN))
        kept = run(oi.send_to_host(image, size=len(data), name="Live ISO",
                                   sha256=hashlib.sha256(data).hexdigest()))
        assert kept["format"] == "iso"
        assert [i["id"] for i in run(WorkstationClient(url, TOKEN).own_images())["images"]] \
            == [kept["id"]]


def test_an_image_bigger_than_the_hosts_free_room_is_named_before_it_is_sent(tmp_path,
                                                                              monkeypatch):
    """A host refuses an image it has no room for before it reads the body,
    which a client still sending sees only as a reset connection. So Pantheon
    asks the room first and says which number the image is over."""
    data = iso_bytes()
    image = tmp_path / "live.iso"
    image.write_bytes(data)
    with host(tmp_path) as (fleet, url):
        monkeypatch.setattr(fleet.own_images, "free_bytes", lambda: 1024)
        monkeypatch.setattr(oi, "host_client", lambda: WorkstationClient(url, TOKEN))
        with pytest.raises(WorkstationError, match="free") as e:
            run(oi.send_to_host(image, size=len(data), name="Live ISO", sha256=None))
        assert e.value.code == "too_large"
        assert "Remove an image" in e.value.message
        assert fleet.own_images.list() == []
