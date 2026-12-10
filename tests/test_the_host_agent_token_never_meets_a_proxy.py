# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2475` — the network agent's credential goes to the agent and nowhere else.

Every request to the network agent carries its bearer token. It went out on
`paced_http`'s own client, which reads `HTTP_PROXY` from the environment and
follows redirects, so with a proxy set and the agent on a plain-http address
the proxy received `Authorization: Bearer pan_...` in the clear. The calls now
use a client that reads no proxy settings and follows no redirect, as
`workstation_client` already does for the workstation's credential.
"""

from __future__ import annotations

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import src.netagent_client as nac


class _Recorder(BaseHTTPRequestHandler):
    seen: list = []
    answer = (200, {"agent": "pantheon-netagent", "version": 1, "ok": True})

    def _answer(self):
        self.seen.append((self.command, self.path, self.headers.get("Authorization")))
        status, body = self.answer
        data = json.dumps(body).encode()
        self.send_response(status)
        if status in (301, 302, 307, 308):
            self.send_header("Location", body.get("location", "/"))
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    do_GET = _answer
    do_POST = _answer

    def log_message(self, *a):
        pass


def _serve(answer=None):
    handler = type("H", (_Recorder,), {"seen": [],
                                        "answer": answer or _Recorder.answer})
    httpd = HTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, handler


@pytest.fixture
def agent_and_proxy(monkeypatch):
    agent, agent_seen = _serve()
    proxy, proxy_seen = _serve()
    port = agent.server_address[1]
    settings = {"netagent_url": f"http://127.0.0.1:{port}",
                "netagent_token": "pan_" + "a" * 40}
    monkeypatch.setattr(nac, "_setting", lambda key: settings.get(key, ""))
    proxy_url = f"http://127.0.0.1:{proxy.server_address[1]}"
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, proxy_url)
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    yield agent_seen, proxy_seen
    agent.shutdown(); proxy.shutdown()
    agent.server_close(); proxy.server_close()


def test_a_question_to_the_agent_skips_the_proxy(agent_and_proxy):
    agent_seen, proxy_seen = agent_and_proxy
    result = asyncio.run(nac.call("health"))
    assert result.get("ok") is True, result
    assert proxy_seen.seen == [], "the proxy received the agent's credential"
    assert [(m, p) for m, p, _ in agent_seen.seen] == [("GET", "/health")]
    assert agent_seen.seen[0][2].startswith("Bearer pan_")


def test_a_host_command_skips_the_proxy(agent_and_proxy):
    agent_seen, proxy_seen = agent_and_proxy
    asyncio.run(nac.exec_on_host("uptime"))
    assert proxy_seen.seen == [], "the proxy received the agent's credential"
    assert [(m, p) for m, p, _ in agent_seen.seen] == [("POST", "/exec")]


def test_a_redirect_from_the_agent_is_not_followed(monkeypatch):
    elsewhere, elsewhere_seen = _serve()
    target = f"http://127.0.0.1:{elsewhere.server_address[1]}/collect"
    agent, agent_seen = _serve((302, {"location": target}))
    settings = {"netagent_url": f"http://127.0.0.1:{agent.server_address[1]}",
                "netagent_token": "pan_" + "b" * 40}
    monkeypatch.setattr(nac, "_setting", lambda key: settings.get(key, ""))
    try:
        result = asyncio.run(nac.call("health"))
    finally:
        for s in (agent, elsewhere):
            s.shutdown(); s.server_close()
    assert result["exit_code"] == 1 and "302" in result["error"]
    assert elsewhere_seen.seen == [], "a redirect carried the request elsewhere"
