# SPDX-License-Identifier: AGPL-3.0-or-later
"""Several local model servers on one machine, each its own endpoint.

The owner, 2026-12-07 (Cybertooth, Docker dev build): LM Studio and Strata on
the same host, different ports, both behind a key. Strata's line read
"Strata isn't answering." while LM Studio listed, Retry included, and came back
when LM Studio was switched off. Asked for: "ensure that multiple local AI
Endpoints can be used", for GPU servers with dedicated models and for
confidential endpoints not every person may see.

Driven, not read (`Law 20`): the real model routes over a real SQLite file,
against local list servers reached through `host.docker.internal` (resolved to
127.0.0.1 in this process), as the Docker build reaches the host. What this
pins:

  * any number of keyed local endpoints on one host list side by side, and
    each server is asked only with its own key;
  * one that stops answering takes none of the others' names, and Retry on it
    asks it alone;
  * an endpoint kept to one person is listed for them and not for a member;
  * a server that fails says how: an HTTP answer, or a list that took too
    long. "isn't answering" said all of these alike, which is why the cause
    was not on the screen.
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tests.helpers.model_lists import point_hosts_at
from tests.test_only_listed_models_are_offered import world  # noqa: F401  (fixture)

HOST = "host.docker.internal"


class KeyedServer:
    """An OpenAI-shaped model server that lists only for its own key, and can
    be told to answer a status or to be slow instead."""

    def __init__(self, models, key, *, status=200, delay=0.0):
        self.models, self.key, self.status, self.delay = list(models), key, status, delay
        self.keys_seen = []
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                return

            def do_GET(self):  # noqa: N802
                auth = self.headers.get("authorization", "")
                server.keys_seen.append(auth)
                if server.delay:
                    time.sleep(server.delay)
                if auth != f"Bearer {server.key}":
                    code, body = 401, {"error": "bad key"}
                elif server.status != 200:
                    code, body = server.status, {"error": "no"}
                elif self.path.rstrip("/").endswith("/models"):
                    code, body = 200, {"object": "list", "data": [{"id": m} for m in server.models]}
                else:
                    code, body = 404, {"error": "not found"}
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                try:
                    self.wfile.write(raw)
                except OSError:
                    pass

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        self.port = self._httpd.server_address[1]
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()

    @property
    def base(self):
        return f"http://{HOST}:{self.port}/v1"

    def stop(self):
        self._httpd.shutdown()
        self._httpd.server_close()


@pytest.fixture
def servers(monkeypatch):
    point_hosts_at(monkeypatch, {HOST: 0})
    made = []

    def make(*a, **k):
        s = KeyedServer(*a, **k)
        made.append(s)
        return s

    yield make
    for s in made:
        try:
            s.stop()
        except Exception:
            pass


def _enroll(client, name, srv, **extra):
    """The admin page's Local form: URL, key, kind local, listed now."""
    res = client.post("/api/model-endpoints", data={
        "name": name, "base_url": srv.base, "api_key": srv.key,
        "endpoint_kind": "local", "model_refresh_mode": "auto",
        "skip_probe": "false", "model_type": "llm", **extra})
    assert res.status_code == 200, res.text
    return res.json()["id"]


def _items(client, **params):
    res = client.get("/api/models", params=params)
    assert res.status_code == 200, res.text
    return {i["endpoint_name"]: i for i in res.json()["items"]}


def _names(item):
    return sorted(item["models"] + item["models_extra"])


def test_three_keyed_local_servers_on_one_host_all_list(world, servers):
    lm = servers(["gemma-4-e4b", "glm-4.6v-flash"], "lm-key")
    strata = servers(["qwen3.8-flash-next"], "strata-key")
    gpu = servers(["gemma-4-26b-a4b-qat"], "gpu-key")
    c = world.client()
    for name, srv in (("LM Studio", lm), ("Strata", strata), ("GPU box", gpu)):
        _enroll(c, name, srv)

    for params in ({"refresh": "true"}, {"refresh": "false"}):
        items = _items(c, **params)
        assert _names(items["LM Studio"]) == ["gemma-4-e4b", "glm-4.6v-flash"]
        assert _names(items["Strata"]) == ["qwen3.8-flash-next"]
        assert _names(items["GPU box"]) == ["gemma-4-26b-a4b-qat"]
        assert not any(i.get("offline") for i in items.values())

    # Every ask carried that server's own key, never a neighbour's.
    for srv in (lm, strata, gpu):
        assert srv.keys_seen and set(srv.keys_seen) == {f"Bearer {srv.key}"}


def test_one_that_stops_takes_none_of_the_others_names(world, servers):
    lm = servers(["gemma-4-e4b"], "lm-key")
    strata = servers(["qwen3.8-flash-next"], "strata-key")
    c = world.client()
    _enroll(c, "LM Studio", lm)
    strata_id = _enroll(c, "Strata", strata)
    strata.stop()

    asked_lm = len(lm.keys_seen)
    items = _items(c, retry=strata_id)
    assert items["Strata"]["offline"] is True
    assert items["Strata"]["down_line"] == "Nothing is listening at Strata's address."
    assert _names(items["LM Studio"]) == ["gemma-4-e4b"]
    assert len(lm.keys_seen) == asked_lm, "Retry on Strata asked LM Studio too"


def test_a_private_endpoint_is_listed_for_its_person_only(world, servers):
    shared = servers(["gemma-4-e4b"], "lm-key")
    private = servers(["confidential-70b"], "vault-key")
    admin = world.client(user="ada")
    _enroll(admin, "LM Studio", shared)
    _enroll(admin, "Vault GPU", private, shared="false")

    assert set(_items(admin, refresh="true")) == {"LM Studio", "Vault GPU"}
    member = _items(world.client(user="bob"), refresh="true")
    assert set(member) == {"LM Studio"}


@pytest.mark.parametrize("status", [404, 503])
def test_a_server_that_answers_an_error_says_which(world, servers, status):
    lm = servers(["gemma-4-e4b"], "lm-key")
    strata = servers(["qwen3.8-flash-next"], "strata-key")
    c = world.client()
    _enroll(c, "LM Studio", lm)
    strata_id = _enroll(c, "Strata", strata)
    strata.status = status

    items = _items(c, retry=strata_id)
    assert items["Strata"]["down_line"] == (
        f"Strata answered HTTP {status} when asked for its models.")
    assert _names(items["LM Studio"]) == ["gemma-4-e4b"]


def test_a_server_too_slow_to_list_says_so(world, servers):
    strata = servers(["qwen3.8-flash-next"], "strata-key")
    c = world.client()
    strata_id = _enroll(c, "Strata", strata, model_refresh_timeout="1")
    strata.delay = 2.5

    items = _items(c, retry=strata_id)
    assert items["Strata"]["down_line"] == "Strata didn't answer in time."


def test_a_server_up_with_no_model_loaded_says_so(world, servers):
    # Strata answers an empty list until a model is loaded.
    strata = servers([], "strata-key")
    lm = servers(["qwen/qwen3.8-27b"], "lm-key")
    c = world.client()
    strata_id = _enroll(c, "Strata", strata)
    _enroll(c, "LM Studio", lm)

    items = _items(c, retry=strata_id)
    assert items["Strata"]["down_line"] == "Strata answered, but has no model loaded."
    assert _names(items["LM Studio"]) == ["qwen/qwen3.8-27b"]
