# SPDX-License-Identifier: AGPL-3.0-or-later
"""Images of your own: Pantheon's half — the settings, the push to the VM
host, the client's streamed upload, and the admin's routes.

The owner, 2026-12-10: *"Direct image upload, and the link. For admin
controls, admin only. Admins provide the image to the backend. Running it
method = yes."* The VM host keeps the library and runs the image; Pantheon
takes the image from an admin (a file, or a link it fetches) and hands it on,
and says who runs which. What is pinned, and why each is a defect if it breaks:

  * **two settings**, shipped empty and at 16 GiB, validated at the door (a
    person who has no account, an id that is not one, too many people), shown
    to the admin, and walls the agent may not move;
  * **the push**: `sync_config` sends who runs which image only to a host that
    reports `own_images`, only when it differs, by workstation account; a map
    the host refuses is said once and not sent again on every tool call, and
    the placement pushed beside it is not held up by it;
  * **the client** sends an image as the body itself, streamed, with its
    `Content-Length` and the token, never `Transfer-Encoding: chunked`, and
    stops a file that is not the size it was sent as; a workstation with no
    library says which one does;
  * **the routes** are an admin's alone, and adding or removing is a person's
    act (not a token's or the agent's); an upload over the cap is refused
    before any of it is read, a SHA-256 that does not match keeps nothing,
    a link to a private address is never fetched, a download over the cap
    stops and leaves nothing behind, and removing an image takes it out of
    the admin's map.

Every route test calls the real endpoint with a real Starlette request; the
VM host is a small HTTP server here (the client tests) or a recording stand-in
(the route tests), because the host's half of the library is built beside
this one.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from src import workstation_access as wa
from src import workstation_own_images as oi
from src.workstation_client import (OWN_IMAGES_NOT_HERE, WorkstationClient, WorkstationError,
                                    account_for)
from workstation import protocol as P

DEBIAN, ALPINE = "img-0123456789ab", "img-ba9876543210"
ADMIN, PLAIN = "ada", "bob"
TOKEN = "t0ken-for-the-test"


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _fresh():
    """Module state is per process: no refusal, no job, no busy slot carried
    from one test to the next."""
    wa.forget_own_images_refusal()
    oi._jobs.clear()
    oi._slots.update(upload=False, link=False)
    oi._send_lock = None
    yield
    wa.forget_own_images_refusal()
    oi._jobs.clear()
    oi._slots.update(upload=False, link=False)
    oi._send_lock = None


@pytest.fixture
def datadir(tmp_path, monkeypatch):
    """Settings of our own (`B130`: rebind the names, never reload)."""
    import src.constants
    import src.settings

    settings_file = str(tmp_path / "settings.json")
    monkeypatch.setenv("PANTHEON_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(src.constants, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(src.constants, "SETTINGS_FILE", settings_file)
    monkeypatch.setattr(src.settings, "SETTINGS_FILE", settings_file)
    monkeypatch.setattr(src.constants, "FEATURES_FILE", str(tmp_path / "features.json"))
    monkeypatch.setattr(src.settings, "FEATURES_FILE", str(tmp_path / "features.json"))
    src.settings._invalidate_caches()
    yield tmp_path
    src.settings._invalidate_caches()


def _store(people=None, **more):
    from src.settings import load_settings, save_settings
    settings = dict(load_settings())
    if people is not None:
        settings["workstation_own_image_people"] = people
    settings.update(more)
    save_settings(settings)


# ── the settings ──────────────────────────────────────────────────────────────

def test_the_settings_ship_empty_and_at_sixteen_gib():
    from src.settings import DEFAULT_SETTINGS, int_setting_ranges
    assert DEFAULT_SETTINGS["workstation_own_image_people"] == {}
    assert DEFAULT_SETTINGS["workstation_own_image_max_gib"] == 16
    assert int_setting_ranges()["workstation_own_image_max_gib"] == (
        1, P.OWN_IMAGE_MAX_BYTES // 1024 ** 3) == (1, 128)
    assert wa._DEFAULTS["workstation_own_image_people"] == {}
    assert wa._DEFAULTS["workstation_own_image_max_gib"] == 16


def test_an_admin_names_each_person_by_their_account(monkeypatch):
    monkeypatch.setattr(wa, "_known_usernames", lambda: {"ann": "Ann", "bob": "bob", "cy": "cy"})
    stored = wa.validate_setting("workstation_own_image_people",
                                 {"ANN": " IMG-0123456789AB ", "bob": None, "cy": ""})
    assert stored == {"Ann": DEBIAN}, "the store's spelling, the id lowercased; empty is none"
    assert wa.validate_setting("workstation_own_image_people", None) == {}


@pytest.mark.parametrize("bad,words", [
    (["ann"], "maps each username"),
    ({"zed": DEBIAN}, "no account called zed"),
    ({"ann": "debian.iso"}, "image is an id"),
    ({"ann": 7}, "image is an id"),
    ({"": DEBIAN}, "is not a username"),
])
def test_a_map_that_is_not_one_is_refused_at_the_door(monkeypatch, bad, words):
    monkeypatch.setattr(wa, "_known_usernames", lambda: {"ann": "ann"})
    with pytest.raises(ValueError, match=words):
        wa.validate_setting("workstation_own_image_people", bad)


def test_at_most_as_many_people_as_placement_names(monkeypatch):
    monkeypatch.setattr(wa, "_known_usernames", lambda: None)
    many = {f"p{i}": DEBIAN for i in range(P.MAX_PLACEMENT_PEOPLE + 1)}
    with pytest.raises(ValueError, match="at most"):
        wa.validate_setting("workstation_own_image_people", many)
    fewer = dict(list(many.items())[:P.MAX_PLACEMENT_PEOPLE])
    assert len(wa.validate_setting("workstation_own_image_people", fewer)) == len(fewer)


def test_the_cap_is_held_to_the_hosts_ceiling_whatever_is_stored(monkeypatch):
    for stored, gib in ((16, 16), (500, 128), (0, 16), (True, 16), ("8", 16)):
        monkeypatch.setattr(wa, "_setting", lambda key, v=stored: v)
        assert wa.own_image_max_bytes() == gib * 1024 ** 3, stored


def test_the_admin_is_shown_both(datadir, monkeypatch):
    _store({"ann": DEBIAN}, workstation_own_image_max_gib=32)
    view = wa.settings_view()
    assert view["own_image_people"] == {"ann": DEBIAN}
    assert view["own_image_max_gib"] == 32


def test_the_agent_may_not_choose_what_a_machine_runs():
    from src.agent_tools.admin_tools import _SELF_RESTRAINT_KEYS
    assert {"workstation_own_image_people", "workstation_own_image_max_gib"} <= _SELF_RESTRAINT_KEYS


# ── the push ──────────────────────────────────────────────────────────────────

class _Host:
    """`health` and `config`, as the VM host answers them; `refuse` makes
    `config(own_images=…)` answer the host's `bad_request`."""

    def __init__(self, own_images=None, placement=None, refuse=None):
        self.health_answer = {"backend": "vm", "sudo": True, "network": "full", "admins": []}
        if own_images is not None:
            self.health_answer["own_images"] = own_images
        if placement is not None:
            self.health_answer["placement"] = placement
        self.refuse = refuse
        self.sent = []

    async def health(self):
        return json.loads(json.dumps(self.health_answer))

    async def config(self, **kw):
        self.sent.append(kw)
        if "own_images" in kw and self.refuse:
            raise WorkstationError(self.refuse[0], self.refuse[1], 400)
        return {k: v for k, v in kw.items() if k != "own_images"} | (
            {"own_images": kw["own_images"]} if "own_images" in kw else {})


@pytest.fixture
def pushed(monkeypatch):
    monkeypatch.setattr(wa, "sudo_wanted", lambda backend: True)
    monkeypatch.setattr(wa, "network_setting", lambda: "full")
    monkeypatch.setattr(wa, "admin_accounts", lambda: [])
    monkeypatch.setattr(wa, "account_of", lambda owner: account_for(owner))
    monkeypatch.setattr(wa, "own_image_people", lambda: {"ann": DEBIAN})
    monkeypatch.setattr(wa, "vm_placement_wanted",
                        lambda: {"default": "shared", "people": {}})


def test_who_runs_which_is_pushed_by_account_when_it_differs(pushed):
    host = _Host(own_images={"people": {}, "count": 1})
    daemon = run(wa.sync_config(host))
    assert host.sent == [{"own_images": {"people": {account_for("ann"): DEBIAN}}}]
    assert daemon["own_images"]["people"] == {account_for("ann"): DEBIAN}
    same = _Host(own_images={"people": {account_for("ann"): DEBIAN}})
    run(wa.sync_config(same))
    assert same.sent == [], "the host already holds it: nothing is sent"


def test_a_backend_without_a_library_is_sent_none(pushed):
    host = _Host()
    run(wa.sync_config(host))
    assert host.sent == []


def test_a_refused_map_is_said_once_and_not_sent_on_every_call(pushed, monkeypatch, caplog):
    host = _Host(own_images={"people": {}}, placement={"default": "own", "people": {}},
                 refuse=("bad_request", "img-0123456789ab is not an image this host holds."))
    daemon = run(wa.sync_config(host))
    assert host.sent[0] == {"placement": {"default": "shared", "people": {}}}, \
        "placement went first and is not held up"
    assert host.sent[1] == {"own_images": {"people": {account_for("ann"): DEBIAN}}}
    assert "is not an image this host holds" in daemon["own_images_error"]
    assert "Images of your own" in daemon["own_images_error"]
    assert wa.own_images_refusal() == daemon["own_images_error"]
    assert any("refused the own-image" in r.getMessage() for r in caplog.records)

    host.sent.clear()
    again = run(wa.sync_config(host))
    assert [k for s in host.sent for k in s] == ["placement"], "the same map is not sent again"
    assert again["own_images_error"] == daemon["own_images_error"]

    monkeypatch.setattr(wa, "own_image_people", lambda: {"ann": ALPINE})
    host.sent.clear()
    run(wa.sync_config(host))
    assert {"own_images": {"people": {account_for("ann"): ALPINE}}} in host.sent, \
        "a different map goes at once"

    monkeypatch.setattr(wa, "OWN_IMAGES_RETRY_S", 0.0)
    host.sent.clear()
    run(wa.sync_config(host))
    assert any("own_images" in s for s in host.sent), "and the same map again after a while"


def test_a_change_in_the_library_sends_the_map_again(pushed):
    host = _Host(own_images={"people": {}}, refuse=("bad_request", "no such image."))
    run(wa.sync_config(host))
    wa.forget_own_images_refusal()
    host.sent.clear()
    run(wa.sync_config(host))
    assert any("own_images" in s for s in host.sent)


def test_any_other_failure_of_the_push_is_an_error(pushed):
    host = _Host(own_images={"people": {}}, refuse=("unauthorized", "token refused"))
    with pytest.raises(WorkstationError) as e:
        run(wa.sync_config(host))
    assert e.value.code == "unauthorized"
    assert wa.own_images_refusal() is None


# ── the client ────────────────────────────────────────────────────────────────

class _Library(BaseHTTPRequestHandler):
    """The VM host's three own-image routes, recording what arrived."""

    server_version = "fake-vm-host"
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):  # quiet
        pass

    def _answer(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _gone(self):
        if self.server.old:
            self._answer(404, {"error": "not_found", "message": "no such route"})
            return True
        return False

    def do_GET(self):  # noqa: N802
        if self._gone():
            return
        self._answer(200, {"images": [], "max_bytes": P.OWN_IMAGE_MAX_BYTES,
                           "free_bytes": 5 * 1024 ** 3})

    def do_DELETE(self):  # noqa: N802
        if self._gone():
            return
        self.server.seen.append({"method": "DELETE", "path": self.path,
                                 "auth": self.headers.get("Authorization")})
        self._answer(200, {"removed": True, "people": []})

    def do_PUT(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        got = bytearray()
        try:
            while len(got) < length:
                piece = self.rfile.read(min(65536, length - len(got)))
                if not piece:
                    break
                got += piece
        except OSError:
            pass
        split = urlsplit(self.path)
        self.server.seen.append({
            "method": "PUT", "path": split.path, "query": parse_qs(split.query),
            "auth": self.headers.get("Authorization"), "length": self.headers.get("Content-Length"),
            "chunked": self.headers.get("Transfer-Encoding"), "type": self.headers.get("Content-Type"),
            "body": bytes(got)})
        if len(got) < length:
            self.close_connection = True
            return
        if self._gone():
            return
        self._answer(200, {"image": {"id": DEBIAN, "name": "Debian 12", "format": "iso",
                                     "bytes": len(got),
                                     "sha256": hashlib.sha256(got).hexdigest(), "added": 1}})


@pytest.fixture
def library():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Library)
    server.daemon_threads = True
    server.seen, server.old = [], False
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


def test_an_image_is_sent_as_the_body_streamed_with_its_length_and_the_token(library, tmp_path):
    server, url = library
    image = tmp_path / "debian.iso"
    data = bytes(range(256)) * (4096 * 3 + 7)      # three pieces and a bit
    image.write_bytes(data)
    heard = []
    answer = run(WorkstationClient(url, TOKEN).own_image_add(
        image, size=len(data), name=" Debian 12 ", sha256="A" * 64, on_sent=heard.append))
    [put] = server.seen
    assert put["method"] == "PUT" and put["path"] == "/v1/own-images"
    assert put["query"] == {"name": ["Debian 12"], "sha256": ["a" * 64]}
    assert put["auth"] == f"Bearer {TOKEN}"
    assert put["length"] == str(len(data)) and put["chunked"] is None
    assert put["type"] == "application/octet-stream"
    assert put["body"] == data
    assert len(heard) > 1 and heard[-1] == len(data), "sent in pieces, each one heard"
    assert answer["image"]["sha256"] == hashlib.sha256(data).hexdigest()


def test_an_open_file_is_sent_and_left_open_for_its_owner(library, tmp_path):
    server, url = library
    image = tmp_path / "a.img"
    image.write_bytes(b"x" * 1000)
    with open(image, "rb") as fh:
        run(WorkstationClient(url, TOKEN).own_image_add(fh, size=1000, name="A"))
        assert not fh.closed
    assert server.seen[0]["body"] == b"x" * 1000


@pytest.mark.parametrize("size,words", [(2000, "shorter"), (500, "longer")])
def test_a_file_that_is_not_the_size_it_was_sent_as_stops(library, tmp_path, size, words):
    _server, url = library
    image = tmp_path / "a.img"
    image.write_bytes(b"x" * 1000)
    with pytest.raises(WorkstationError, match=words) as e:
        run(WorkstationClient(url, TOKEN).own_image_add(image, size=size, name="A"))
    assert e.value.code == "bad_request"


@pytest.mark.parametrize("kw,words", [
    ({"size": 0, "name": "A"}, "whole number"),
    ({"size": P.OWN_IMAGE_MAX_BYTES + 1, "name": "A"}, "at most"),
    ({"size": 10, "name": "  "}, "name"),
    ({"size": 10, "name": "A", "sha256": "abc"}, "64 hexadecimal"),
])
def test_what_the_host_would_refuse_is_refused_before_anything_is_sent(library, kw, words):
    server, url = library
    with pytest.raises(WorkstationError, match=words):
        run(WorkstationClient(url, TOKEN).own_image_add(b"", **kw))
    assert server.seen == []


def test_a_workstation_with_no_library_says_which_one_has_one(library, tmp_path):
    server, url = library
    server.old = True
    client = WorkstationClient(url, TOKEN)
    with pytest.raises(WorkstationError) as listed:
        run(client.own_images())
    assert listed.value.code == "not_found" and listed.value.message == OWN_IMAGES_NOT_HERE
    image = tmp_path / "a.img"
    image.write_bytes(b"x" * 10)
    with pytest.raises(WorkstationError) as added:
        run(client.own_image_add(image, size=10, name="A"))
    assert added.value.message == OWN_IMAGES_NOT_HERE
    assert "Virtual machine" in OWN_IMAGES_NOT_HERE


def test_removing_names_the_image_and_refuses_what_is_not_an_id(library):
    server, url = library
    client = WorkstationClient(url, TOKEN)
    assert run(client.own_image_remove(DEBIAN))["removed"] is True
    assert server.seen == [{"method": "DELETE", "path": f"/v1/own-images/{DEBIAN}",
                            "auth": f"Bearer {TOKEN}"}]
    with pytest.raises(WorkstationError):
        run(client.own_image_remove("../accounts"))


# ── the routes ────────────────────────────────────────────────────────────────

class _Auth:
    is_configured = True
    users = {ADMIN: {"is_admin": True}, PLAIN: {}, "cy": {}}

    def is_admin(self, user):
        return user == ADMIN


class _FakeHost:
    """What the routes reach through `oi.host_client()`."""

    def __init__(self):
        self.added, self.removed = [], []
        self.library = {"images": [
            {"id": DEBIAN, "name": "Debian 12", "format": "iso", "bytes": 10, "sha256": "a" * 64,
             "added": 1, "extra": "dropped"},
            {"id": "not-an-id", "name": "x"}], "max_bytes": P.OWN_IMAGE_MAX_BYTES,
            "free_bytes": 1 << 40}

    async def own_images(self):
        return self.library

    async def own_image_add(self, path, *, size, name, sha256, on_sent=None):
        with open(path, "rb") as fh:
            body = fh.read()
        self.added.append({"body": body, "size": size, "name": name, "sha256": sha256})
        if on_sent:
            on_sent(size)
        return {"image": {"id": DEBIAN, "name": name, "format": "iso", "bytes": size,
                          "sha256": sha256, "added": 1}}

    async def own_image_remove(self, image):
        self.removed.append(image)
        return {"removed": True, "people": []}


@pytest.fixture
def host(monkeypatch, datadir):
    fake = _FakeHost()
    monkeypatch.setattr(oi, "host_client", lambda: fake)
    monkeypatch.setattr(wa, "_known_usernames", lambda: {n: n for n in _Auth.users})
    return fake


def _endpoint(method, path):
    from routes.workstation_routes import setup_workstation_routes
    for route in setup_workstation_routes().routes:
        if route.path == path and method in getattr(route, "methods", set()):
            return route.endpoint
    raise AssertionError(f"no {method} {path}")


def _request(method, path, *, user=ADMIN, body=b"", headers=None, token=False, pieces=None):
    """A real Starlette request: the app with its auth manager, the person the
    middleware named, and a body that arrives in `pieces`."""
    app = SimpleNamespace(state=SimpleNamespace(auth_manager=_Auth()))
    raw = [(k.lower().encode(), str(v).encode()) for k, v in (headers or {}).items()]
    chunks = list(pieces) if pieces is not None else [body]
    read = []

    async def receive():
        if chunks:
            piece = chunks.pop(0)
            read.append(len(piece))
            return {"type": "http.request", "body": piece, "more_body": bool(chunks)}
        return {"type": "http.disconnect"}

    request = Request({"type": "http", "method": method, "path": path, "headers": raw,
                       "query_string": b"", "app": app, "state": {}}, receive)
    request.state.current_user = user
    if token:
        request.state.api_token = True
    request.read_pieces = read
    return request


def _status(coro) -> int:
    with pytest.raises(HTTPException) as e:
        run(coro)
    return e.value.status_code


UPLOAD = "/api/workstation/own-images/upload"
LINK = "/api/workstation/own-images/link"
LIST = "/api/workstation/own-images"
REMOVE = "/api/workstation/own-images/{image}"


def test_only_an_admin_reaches_any_of_them(host):
    assert _status(_endpoint("GET", LIST)(_request("GET", LIST, user=PLAIN))) == 403
    assert _status(_endpoint("PUT", UPLOAD)(_request("PUT", UPLOAD, user=PLAIN,
                                                     headers={"Content-Length": 3}),
                                            name="A")) == 403
    assert _status(_endpoint("POST", LINK)(_request("POST", LINK, user=PLAIN))) == 403
    assert _status(_endpoint("DELETE", REMOVE)(_request("DELETE", LIST, user=PLAIN),
                                               image=DEBIAN)) == 403
    assert host.added == [] and host.removed == []


def test_an_admins_token_may_look_but_not_add_or_remove(host):
    view = run(_endpoint("GET", LIST)(_request("GET", LIST, token=True)))
    assert view["available"] is True
    put = _request("PUT", UPLOAD, token=True, body=b"abc", headers={"Content-Length": 3})
    assert _status(_endpoint("PUT", UPLOAD)(put, name="A")) == 403
    assert _status(_endpoint("DELETE", REMOVE)(_request("DELETE", LIST, token=True),
                                               image=DEBIAN)) == 403
    assert host.added == [] and host.removed == []


def test_the_library_says_who_runs_each_image(host):
    _store({"bob": DEBIAN, "cy": ALPINE})
    view = run(_endpoint("GET", LIST)(_request("GET", LIST)))
    assert view["available"] is True
    assert view["images"] == [{"id": DEBIAN, "name": "Debian 12", "format": "iso", "bytes": 10,
                               "sha256": "a" * 64, "added": 1, "people": ["bob"]}]
    assert view["everyone"] == ["ada", "bob", "cy"]
    assert view["people"] == {"bob": DEBIAN, "cy": ALPINE}
    assert view["max_gib"] == 16 and view["free_bytes"] == 1 << 40


def test_a_workstation_with_no_library_is_said_so(host, monkeypatch):
    async def gone():
        raise WorkstationError("not_found", OWN_IMAGES_NOT_HERE, 404)
    monkeypatch.setattr(host, "own_images", gone)
    view = run(_endpoint("GET", LIST)(_request("GET", LIST)))
    assert view["available"] is False and view["why"] == OWN_IMAGES_NOT_HERE


def test_an_upload_is_kept_checked_sent_on_and_removed(host, datadir):
    data = b"an operating system" * 1000
    request = _request("PUT", UPLOAD, headers={"Content-Length": len(data)},
                       pieces=[data[:7000], data[7000:12000], data[12000:]])
    answer = run(_endpoint("PUT", UPLOAD)(request, name=" Debian 12 ",
                                          sha256=hashlib.sha256(data).hexdigest().upper()))
    assert answer["ok"] is True and answer["image"]["id"] == DEBIAN
    assert answer["sentence"] == "Added Debian 12."
    [sent] = host.added
    assert sent == {"body": data, "size": len(data), "name": "Debian 12",
                    "sha256": hashlib.sha256(data).hexdigest()}
    assert list((datadir / oi.INCOMING_DIRNAME).iterdir()) == [], "nothing left behind"
    assert oi._slots["upload"] is False


def test_an_upload_over_the_cap_is_refused_before_any_of_it_is_read(host, datadir, monkeypatch):
    monkeypatch.setattr(wa, "own_image_max_bytes", lambda: 1024)
    request = _request("PUT", UPLOAD, headers={"Content-Length": 1025}, body=b"x" * 1025)
    with pytest.raises(HTTPException) as e:
        run(_endpoint("PUT", UPLOAD)(request, name="Big"))
    assert e.value.status_code == 413 and "limit" in e.value.detail
    assert request.read_pieces == [] and host.added == []


def test_an_upload_with_no_length_is_refused(host):
    request = _request("PUT", UPLOAD, body=b"abc")
    assert _status(_endpoint("PUT", UPLOAD)(request, name="A")) == 411


def test_an_upload_whose_sha256_does_not_match_keeps_nothing(host, datadir):
    request = _request("PUT", UPLOAD, headers={"Content-Length": 3}, body=b"abc")
    with pytest.raises(HTTPException) as e:
        run(_endpoint("PUT", UPLOAD)(request, name="A", sha256="0" * 64))
    assert e.value.status_code == 400 and "not the one given" in e.value.detail
    assert host.added == []
    assert list((datadir / oi.INCOMING_DIRNAME).iterdir()) == []


def test_an_upload_that_stops_short_keeps_nothing(host, datadir):
    request = _request("PUT", UPLOAD, headers={"Content-Length": 10}, body=b"abc")
    with pytest.raises(HTTPException) as e:
        run(_endpoint("PUT", UPLOAD)(request, name="A"))
    assert e.value.status_code == 400 and "stopped at 3" in e.value.detail
    assert host.added == [] and list((datadir / oi.INCOMING_DIRNAME).iterdir()) == []


def test_one_upload_at_a_time(host):
    oi._slots["upload"] = True
    request = _request("PUT", UPLOAD, headers={"Content-Length": 3}, body=b"abc")
    with pytest.raises(HTTPException) as e:
        run(_endpoint("PUT", UPLOAD)(request, name="A"))
    assert e.value.status_code == 409 and e.value.detail == oi.UPLOAD_BUSY


@pytest.mark.parametrize("name,sha", [("", ""), ("x" * (P.OWN_IMAGE_NAME_MAX + 1), ""),
                                      ("A", "not-a-digest")])
def test_an_upload_without_a_good_name_or_digest_is_refused(host, name, sha):
    request = _request("PUT", UPLOAD, headers={"Content-Length": 3}, body=b"abc")
    assert _status(_endpoint("PUT", UPLOAD)(request, name=name, sha256=sha)) == 400


def _link(body, **kw):
    return _request("POST", LINK, body=json.dumps(body).encode(),
                    headers={"Content-Type": "application/json"}, **kw)


@pytest.mark.parametrize("url", [
    "http://127.0.0.1/a.iso", "http://localhost/a.iso", "http://10.0.0.5/a.iso",
    "http://192.168.1.2/a.iso", "http://169.254.169.254/latest/meta-data",
    "http://[::1]/a.iso", "file:///etc/passwd", "ftp://example.org/a.iso",
    "https://user:pw@example.org/a.iso", "not a link",
])
def test_a_link_pantheon_will_not_fetch_is_refused(host, url):
    with pytest.raises(HTTPException) as e:
        run(_endpoint("POST", LINK)(_link({"url": url, "name": "A"})))
    assert e.value.status_code == 400
    assert oi._jobs == {} and oi._slots["link"] is False


class _Answer:
    def __init__(self, status, headers, pieces):
        self.status = status
        self.headers = [(k.encode(), v.encode()) for k, v in headers.items()]
        self._pieces = pieces

    def iter_stream(self):
        yield from self._pieces

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _Pool:
    """`pinned_stream_pool`'s shape: each GET answered from `answers[url]`,
    and the addresses each connect was pinned to recorded."""

    def __init__(self, answers, opened):
        self.answers, self.opened = answers, opened

    def __call__(self, ips):
        self.opened.append([str(ip) for ip in ips])
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def stream(self, method, url, headers=None, extensions=None):
        return self.answers[url]


PUBLIC = "http://93.184.216.34"


def _download_through(monkeypatch, answers):
    """The real guarded download, with the network replaced by `answers` and
    the name lookup by literal addresses only (no DNS in a test)."""
    import ipaddress

    from src import outbound_fetch

    real = outbound_fetch.download_public_url
    opened = []

    def resolve(url):
        host = urlsplit(url).hostname
        ip = ipaddress.ip_address(host)
        if outbound_fetch._is_private_address(ip):
            raise outbound_fetch.httpx.RequestError(f"Blocked non-public IP literal: {host}")
        return [ip]

    def download(url, dest, **kw):
        return real(url, dest, pool_factory=_Pool(answers, opened), resolve_public_ips=resolve,
                    **kw)

    monkeypatch.setattr(outbound_fetch, "download_public_url", download)
    return opened


async def _until_ended(job_id, limit=5.0):
    loop = asyncio.get_running_loop()
    end = loop.time() + limit
    while loop.time() < end:
        job = next((j for j in oi.jobs_view() if j["id"] == job_id), None)
        if job and job["ended"]:
            return job
        await asyncio.sleep(0.01)
    raise AssertionError("the job never ended")


def test_a_link_is_fetched_checked_and_handed_on(host, datadir, monkeypatch):
    data = b"\x00iso" * 4000
    opened = _download_through(monkeypatch, {
        f"{PUBLIC}/f.iso?sig=secret": _Answer(302, {"Location": "/d/f.iso"}, []),
        f"{PUBLIC}/d/f.iso": _Answer(200, {"Content-Length": str(len(data))},
                                     [data[:5000], data[5000:]])})

    async def go():
        answer = await _endpoint("POST", LINK)(_link({
            "url": f"{PUBLIC}/f.iso?sig=secret", "name": "Fedora",
            "sha256": hashlib.sha256(data).hexdigest()}))
        assert answer["ok"] is True and answer["sentence"] == oi.LINK_STARTED
        assert "secret" not in json.dumps(answer["job"]), "a link's query is never shown again"
        assert answer["job"]["source"] == "93.184.216.34/…/f.iso"
        return await _until_ended(answer["job"]["id"])

    job = run(go())
    assert job["state"] == "done" and job["image"]["id"] == DEBIAN, job
    assert host.added[0]["body"] == data and host.added[0]["name"] == "Fedora"
    assert opened == [["93.184.216.34"], ["93.184.216.34"]], "each hop checked and pinned"
    assert list((datadir / oi.INCOMING_DIRNAME).iterdir()) == []
    assert oi._slots["link"] is False


def test_a_download_over_the_cap_stops_and_leaves_nothing(host, datadir, monkeypatch):
    monkeypatch.setattr(wa, "own_image_max_bytes", lambda: 2 * 1024 * 1024)
    piece = b"z" * (1024 * 1024)
    _download_through(monkeypatch, {f"{PUBLIC}/big.iso": _Answer(200, {}, [piece] * 3)})

    async def go():
        answer = await _endpoint("POST", LINK)(_link({"url": f"{PUBLIC}/big.iso", "name": "Big"}))
        return await _until_ended(answer["job"]["id"])

    job = run(go())
    assert job["state"] == "failed" and "passed the 0.0 GiB limit" in job["sentence"]
    assert host.added == []
    assert list((datadir / oi.INCOMING_DIRNAME).iterdir()) == []
    assert oi._slots["link"] is False


def test_a_declared_length_over_the_cap_is_refused_before_the_body(host, datadir, monkeypatch):
    monkeypatch.setattr(wa, "own_image_max_bytes", lambda: 1024)

    def never():
        raise AssertionError("the body was read")
        yield b""  # pragma: no cover

    answer = _Answer(200, {"Content-Length": "4096"}, [])
    answer.iter_stream = never
    _download_through(monkeypatch, {f"{PUBLIC}/big.iso": answer})

    async def go():
        started = await _endpoint("POST", LINK)(_link({"url": f"{PUBLIC}/big.iso", "name": "B"}))
        return await _until_ended(started["job"]["id"])

    job = run(go())
    assert job["state"] == "failed" and "over the" in job["sentence"]


def test_a_redirect_to_a_private_address_is_not_followed(host, datadir, monkeypatch):
    opened = _download_through(monkeypatch, {
        f"{PUBLIC}/f.iso": _Answer(302, {"Location": "http://127.0.0.1:7040/v1/health"}, [])})

    async def go():
        started = await _endpoint("POST", LINK)(_link({"url": f"{PUBLIC}/f.iso", "name": "F"}))
        return await _until_ended(started["job"]["id"])

    job = run(go())
    assert job["state"] == "failed" and "public addresses" in job["sentence"]
    assert opened == [["93.184.216.34"]], "nothing was opened to the private address"
    assert host.added == []


def test_a_link_whose_sha256_does_not_match_is_not_handed_on(host, datadir, monkeypatch):
    _download_through(monkeypatch, {f"{PUBLIC}/f.iso": _Answer(200, {}, [b"abc"])})

    async def go():
        started = await _endpoint("POST", LINK)(_link({"url": f"{PUBLIC}/f.iso", "name": "F",
                                                        "sha256": "0" * 64}))
        return await _until_ended(started["job"]["id"])

    job = run(go())
    assert job["state"] == "failed" and "not the one given" in job["sentence"]
    assert host.added == [] and list((datadir / oi.INCOMING_DIRNAME).iterdir()) == []


def test_one_link_at_a_time(host):
    oi._slots["link"] = True
    with pytest.raises(HTTPException) as e:
        run(_endpoint("POST", LINK)(_link({"url": f"{PUBLIC}/f.iso", "name": "F"})))
    assert e.value.status_code == 409 and e.value.detail == oi.LINK_BUSY


def test_removing_an_image_takes_it_out_of_the_admins_map(host):
    from src.settings import load_settings
    _store({"bob": DEBIAN, "cy": ALPINE})
    wa._own_images_refused.update(people={"x": DEBIAN}, sentence="refused", at=0.0)
    answer = run(_endpoint("DELETE", REMOVE)(_request("DELETE", LIST), image=DEBIAN))
    assert host.removed == [DEBIAN]
    assert answer["ok"] is True and answer["people"] == ["bob"]
    assert answer["sentence"] == "Removed. Back on Pantheon's desktop: bob."
    assert load_settings()["workstation_own_image_people"] == {"cy": ALPINE}
    assert wa.own_images_refusal() is None, "the next sync sends the map again"


def test_removing_what_is_not_an_image_id_is_refused(host):
    assert _status(_endpoint("DELETE", REMOVE)(_request("DELETE", LIST),
                                               image="../../accounts")) == 400
    assert host.removed == []
