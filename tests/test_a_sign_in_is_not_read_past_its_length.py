# SPDX-License-Identifier: AGPL-3.0-or-later
"""The doors that answer before a sign-in read a sign-in's worth, no more.

Every route but these is behind the sign-in check, which answers before a
body is read. These answer anyone, so what they take into memory is bounded:
by the length a request says, and by what it sends when it says none. Held
through the real app; a real sign-in, and a SAML answer of a realistic size,
are read as they were.
"""
import pytest

from tests.helpers.gated_app import gated_app_probe

_PROBE = r'''
from tests.helpers.signed_in import PASSWORD
c = client(None)
BIG = 8 * 1024 * 1024
taken = [0]

def pieces():
    for _ in range(BIG // 65536):
        taken[0] += 65536
        yield b" " * 65536

for path in ("/api/auth/login", "/api/auth/setup", "/api/auth/signup", "/api/auth/logout"):
    r = c.post(path, content=b" " * BIG, headers={"content-type": "application/json"})
    RESULT["said " + path] = r.status_code
    if path != "/api/auth/logout":        # it reads no body at all
        r = c.post(path, content=pieces(), headers={"content-type": "application/json"})
        RESULT["unsaid " + path] = r.status_code
r = c.post("/api/auth/sso/saml/acs", content=pieces(),
           headers={"content-type": "application/x-www-form-urlencoded"})
RESULT["unsaid saml"] = r.status_code
RESULT["a real saml answer"] = c.post("/api/auth/sso/saml/acs", data={"SAMLResponse": "A" * 400_000}).status_code
RESULT["a real sign-in"] = c.post("/api/auth/login", json={"username": ADMIN, "password": PASSWORD}).status_code
SETTINGS = {"x": "y" * (2 * 1024 * 1024)}      # the read of this path is public, the save is not
RESULT["a large save on a public read's path"] = client(ADMIN).post("/api/auth/settings", json=SETTINGS).status_code
RESULT["the same from a stranger"] = client(None).post("/api/auth/settings", json=SETTINGS).status_code
RESULT["a large change, signed in"] = client(ADMIN).post(
    "/api/session", data={"name": "x" * (2 * 1024 * 1024)}).status_code
'''


@pytest.fixture(scope="module")
def asked(tmp_path_factory):
    return gated_app_probe(tmp_path_factory.mktemp("doors"), _PROBE)


@pytest.mark.parametrize("what", [
    "said /api/auth/login", "said /api/auth/setup", "said /api/auth/signup", "said /api/auth/logout",
    "unsaid /api/auth/login", "unsaid /api/auth/setup", "unsaid /api/auth/signup", "unsaid saml"])
def test_more_than_a_sign_in_is_refused_unread(asked, what):
    assert asked[what] == 413


def test_a_sign_in_is_read_as_it_was(asked):
    assert asked["a real sign-in"] == 200
    assert asked["a real saml answer"] == 404      # read, and SAML is off here
    assert asked["a large change, signed in"] != 413


def test_a_signed_in_save_is_not_a_sign_in_whatever_its_path_reads(asked):
    assert asked["a large save on a public read's path"] == 200
    assert asked["the same from a stranger"] == 401
