# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2790`. From when an admin marks a network out-of-band, nothing of Pantheon's
reaches a machine in it but its console: a host set up before is neither asked nor
changed, however its way in writes the address (`oob.host_in`). The same address is
what its zone and its gear are told by (`zones.host_refusal`)."""
import asyncio
import socket

import pytest

from src import host_ssh as S
from src import host_way_in as W
from src import hosts as H
from src import infra as I
from src import netagent_client as NC
from src import oob
from src import zones as Z
from test_a_person_maps_their_infrastructure import _run, world  # noqa: F401
from test_zones_are_drawn_and_kept import LAB, SHOW, drawn  # noqa: F401

WAYS = [{"backend": "ssh", "address": "10.9.0.5"}, {"backend": "netagent", "address": "http://10.9.0.5:7010"},
        {"backend": "ssh", "address": "ilo-3.lan"}, {"backend": "netagent", "address": "http://ilo-3.lan:7010"}]


@pytest.fixture()
def marked(drawn, monkeypatch):  # noqa: F811
    Z.update("ada", LAB, {"kept": "out-of-band", "range": "10.9.0.0/24"}, admin=True)
    names = {"ilo-3.lan": "10.9.0.5", "web.lan": "10.1.0.8"}

    def look_up(name, *a, **kw):
        if name not in names:
            raise socket.gaierror("no such name")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (names[name], 0))]
    monkeypatch.setattr(socket, "getaddrinfo", look_up)
    sent = []

    async def got(*a, **kw):
        sent.append(a)
        return {"output": "ok", "exit_code": 0, "verbs": []}
    for where, name in ((S, "run"), (NC, "diag"), (NC, "change"), (NC, "verbs"), (S, "scan")):
        monkeypatch.setattr(where, name, got, raising=False)
    monkeypatch.setattr(H, "backend_refusal", lambda *a: None)
    return sent


@pytest.mark.parametrize("way", WAYS)
def test_it_is_neither_asked_nor_changed(marked, way):
    host = {"name": "old", "options": {}, **way}
    for got in (_run(H.diagnose(host, "uptime")), _run(H.verbs(host)), _run(H.change(host, "uptime")),
                _run(H.change(host, "uptime", planned="step")), _run(H.change(host, "uptime", planned="back"))):
        assert "out-of-band network" in got["error"], got
    assert marked == []


@pytest.mark.parametrize("address", ["10.1.0.8", "web.lan", "nowhere.lan"])
def test_any_other_host_is_asked_as_before(marked, address):
    host = {"name": "web", "backend": "ssh", "address": address, "options": {}}
    assert not _run(H.diagnose(host, "uptime")).get("error") and marked


def test_apollo_is_not_let_in_there_by_a_name_either(marked):
    with pytest.raises(W.WayInRefused, match="out-of-band"):
        asyncio.run(W.look("ada", {"name": "x", "at": "ilo-3.lan"}, 22, admin=True))
    assert marked == []


def test_a_zone_and_its_gear_are_told_by_the_machines_address(drawn):  # noqa: F811
    db, _ = drawn
    Z._gear_cache.clear()
    I.forget()
    edge = {"name": "edge", "backend": "netagent", "address": "http://10.1.0.1:7010"}
    assert "gear the edges" in Z.host_refusal(edge, "systemctl restart nginx")
    shop = {"name": "shop", "backend": "netagent", "address": "http://10.2.0.5:7010"}
    assert f"from “{SHOW}” to" in Z.host_refusal(shop, "curl http://10.1.0.9/")
    assert oob.host_in(edge) is None
