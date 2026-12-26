# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every answer carries the security headers, a refusal included.

`THREAT_MODEL.md` says the headers are set on every response. They were set
inside the sign-in check, so the answers that check gives itself (nobody is
signed in, go to the sign-in page, a change from another origin) went out with
none, over HTTPS without `Strict-Transport-Security` too. Held through the
real app.
"""
import pytest

from tests.helpers.gated_app import gated_app_probe

_PROBE = r'''
HEADERS = ("x-content-type-options", "referrer-policy", "permissions-policy", "x-frame-options",
           "content-security-policy", "strict-transport-security")

def seen(r):
    return [r.status_code, [h for h in HEADERS if h not in r.headers]]

https = {"base_url": "https://testserver", "follow_redirects": False}
anon, admin = client(None, **https), client(ADMIN, **https)
RESULT["signed out, the API"] = seen(anon.get("/api/sessions"))
RESULT["signed out, a page"] = seen(anon.get("/"))
RESULT["a wrong token"] = seen(anon.get("/api/sessions", headers={"authorization": "Bearer pnth_not-a-token-of-ours"}))
RESULT["another origin"] = seen(admin.post("/api/session", headers={"sec-fetch-site": "same-site"}))
RESULT["the sign-in page"] = seen(anon.get("/login"))
RESULT["signed in"] = seen(admin.get("/"))
RESULT["scripts"] = "'sha256-" in admin.get("/").headers["content-security-policy"]
'''


@pytest.fixture(scope="module")
def asked(tmp_path_factory):
    return gated_app_probe(tmp_path_factory.mktemp("headers"), _PROBE)


@pytest.mark.parametrize("who,status", [
    ("signed out, the API", 401), ("signed out, a page", 302), ("a wrong token", 401),
    ("another origin", 403), ("the sign-in page", 200), ("signed in", 200)])
def test_no_answer_goes_out_without_them(asked, who, status):
    assert asked[who] == [status, []]


def test_a_page_still_authorises_its_own_scripts(asked):
    assert asked["scripts"] is True
