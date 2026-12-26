# SPDX-License-Identifier: AGPL-3.0-or-later
"""A signed-in browser changes things only from Pantheon's own pages.

The session cookie is `SameSite=Lax`, and a browser counts another port of the
same host, or a neighbour under the same domain, as the same site. So the
cookie alone does not say which page a request was sent from; the browser does,
in `Sec-Fetch-Site`, or on plain HTTP in `Origin`. `AuthMiddleware` reads that
for every request that carries a session and may change something.

Held through the real app, booted out of process:

* a change sent from another origin is refused before any route sees it, with
  a sentence that names the setting that allows one;
* Pantheon's own pages, an origin in `ALLOWED_ORIGINS`, a reverse proxy that
  rewrites `Host`, a program that sends none of these headers, an API token and
  every read answer as they always did.
"""
import pytest

from tests.helpers.gated_app import gated_app_probe

_PROBE = r'''
c = client(ADMIN, base_url="https://pantheon.example.org")
FORM = {"name": "a chat", "endpoint_url": "http://127.0.0.1:9/v1", "model": "m", "skip_validation": "true"}

def post(headers):
    r = c.post("/api/session", data=FORM, headers=headers)
    return [r.status_code, r.text[:400]]

neighbour = {"origin": "https://wiki.example.org", "sec-fetch-site": "same-site"}
RESULT["neighbour"] = post(neighbour)
RESULT["elsewhere"] = post({"origin": "https://example.net", "sec-fetch-site": "cross-site"})
RESULT["own page"] = post({"origin": "https://pantheon.example.org", "sec-fetch-site": "same-origin"})
RESULT["own page, Host rewritten"] = post({"origin": "https://pantheon.example.org",
                                           "sec-fetch-site": "same-origin", "host": "127.0.0.1:7000"})
RESULT["allowed origin"] = post({"origin": "https://app.example.org", "sec-fetch-site": "same-site"})
RESULT["a program"] = post({})
RESULT["read"] = [c.get("/api/sessions", headers=neighbour).status_code, ""]
RESULT["chats"] = len(c.get("/api/sessions").json())
'''


@pytest.fixture(scope="module")
def asked(tmp_path_factory):
    return gated_app_probe(tmp_path_factory.mktemp("own-pages"), _PROBE,
                           {"ALLOWED_ORIGINS": "http://localhost, https://app.example.org"})


@pytest.mark.parametrize("who", ["neighbour", "elsewhere"])
def test_a_change_from_another_origin_is_refused(asked, who):
    status, body = asked[who]
    assert status == 403, body
    assert "ALLOWED_ORIGINS" in body


@pytest.mark.parametrize("who", ["own page", "own page, Host rewritten", "allowed origin", "a program", "read"])
def test_everything_else_answers_as_it_did(asked, who):
    status, body = asked[who]
    assert status == 200, body


@pytest.mark.parametrize("headers,refused", [
    # Plain HTTP on a home network: the browser sends no Sec-Fetch-Site.
    ({"host": "192.168.1.5:7000", "origin": "http://192.168.1.5:7000"}, False),
    ({"host": "192.168.1.5:7000", "origin": "http://192.168.1.5:8080"}, True),
    ({"host": "192.168.1.5:7000", "origin": "http://192.168.1.5"}, True),
    # A proxy that rewrites Host, or drops its port, is not another origin.
    ({"host": "127.0.0.1:7000", "origin": "http://pantheon.lan"}, False),
    ({"host": "pantheon.lan", "origin": "http://pantheon.lan:8080"}, False),
    ({"host": "192.168.1.5:7000", "origin": "http://192.168.1.5", "x-forwarded-for": "192.168.1.9"}, False),
    ({"host": "[fd00::5]:7000", "origin": "http://[fd00::5]:9000"}, True),
    # An odd Origin is left to the browser's own rules, never an error.
    ({"host": "192.168.1.5:7000", "origin": "null"}, False),
    ({"host": "192.168.1.5:7000", "origin": "http://192.168.1.5:port"}, False),
    ({"host": "192.168.1.5:7000"}, False),
])
def test_on_plain_http_the_origin_says_which_port_a_page_came_from(headers, refused):
    from core.middleware import sent_from_another_origin
    assert sent_from_another_origin("POST", headers, ()) is refused
    assert sent_from_another_origin("GET", headers, ()) is False
