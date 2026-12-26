# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2456`: single sign-on with OIDC and SAML, off until an admin turns it on.

Off, every door answers 404 and nothing reaches out. On, a sign-in is
accepted only when the provider's own signature checks out, the answer
belongs to a request this browser started, and an account has been linked
to that identity (or the admin lets sign-on make accounts). A name or email
that happens to match an account never signs anyone in. An account that
needs a second factor isn't signed in by SSO unless the admin says the
identity provider checks one.
"""
import base64
import datetime as dt
import json
import time
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from tests.helpers.sqlite_db import make_temp_sqlite

BASE = "https://pantheon.test"
ISSUER = "https://idp.test"
IDP_ENTITY = "https://idp.test/saml"


def _rsa():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _cert(key):
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "idp.test")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(1)
            .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=30))
            .sign(key, hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.PEM).decode()


@pytest.fixture
def am(monkeypatch, tmp_path):
    import core.auth as auth_mod
    import core.database as cdb
    from src import secret_storage, sso
    SessionLocal, engine, _ = make_temp_sqlite(cdb.Base.metadata)
    monkeypatch.setattr(cdb, "SessionLocal", SessionLocal)
    monkeypatch.setattr(secret_storage, "_KEY_PATH", tmp_path / ".app_key")
    secret_storage.reset_cache()
    monkeypatch.setattr(auth_mod, "_hash_password", lambda p: f"hash:{p}")
    monkeypatch.setattr(auth_mod, "_verify_password", lambda p, h: h == f"hash:{p}")
    manager = auth_mod.AuthManager(str(tmp_path / "auth.json"))
    assert manager.create_user("root", "password1", is_admin=True)
    assert manager.create_user("bob", "password1")
    monkeypatch.setattr(auth_mod, "_SHARED_AUTH_MANAGER", manager)
    sso._pending.clear()
    sso._discovery.clear()
    yield manager
    secret_storage.reset_cache()
    engine.dispose()


def _app(am):
    from fastapi import FastAPI
    from routes.auth_routes import setup_auth_routes
    app = FastAPI()
    app.include_router(setup_auth_routes(am))
    return app


def _browser(am):
    from fastapi.testclient import TestClient
    return TestClient(_app(am), base_url="https://testserver", follow_redirects=False)


def _admin(am):
    from fastapi.testclient import TestClient
    from tests.helpers.signed_in import as_person
    app = _app(am)
    as_person(app, "root", auth_manager=am)
    return TestClient(app, base_url="https://testserver")


# ── OIDC ──────────────────────────────────────────────────────────────────────

@pytest.fixture
def idp(monkeypatch):
    """A stand-in OIDC provider: discovery, a JWKS and a token endpoint whose
    ID token the test decides."""
    from src import sso
    key = _rsa()
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwk.update(kid="k1", use="sig", alg="RS256")
    state = {"claims": {}, "posted": None, "key": key}

    def get_json(url):
        if url == f"{ISSUER}/.well-known/openid-configuration":
            return {"issuer": ISSUER, "authorization_endpoint": f"{ISSUER}/authorize",
                    "token_endpoint": f"{ISSUER}/token", "jwks_uri": f"{ISSUER}/jwks"}
        if url == f"{ISSUER}/jwks":
            return {"keys": [jwk]}
        raise AssertionError(url)

    def post_form(url, data, auth):
        state["posted"] = (url, data, auth)
        token = jwt.encode(state["claims"], state["key"], algorithm="RS256", headers={"kid": "k1"})
        return {"id_token": token, "access_token": "x"}

    monkeypatch.setattr(sso, "_http_get_json", get_json)
    monkeypatch.setattr(sso, "_http_post_form", post_form)
    return state


def _turn_on_oidc(am, **extra):
    cfg = {"enabled": True, "public_url": BASE,
           "oidc": {"enabled": True, "name": "Keycloak", "issuer": ISSUER, "client_id": "pantheon",
                    "client_secret": "s3cret"}}
    cfg.update(extra)
    r = _admin(am).put("/api/auth/sso", json={"password": "password1", "config": cfg})
    assert r.status_code == 200, r.text
    return r.json()


def _oidc_round(am, idp, *, sub="u-123", nonce=None, aud="pantheon", iss=ISSUER, browser=None):
    c = browser or _browser(am)
    start = c.get("/api/auth/sso/oidc/start")
    assert start.status_code == 303, start.text
    q = parse_qs(urlsplit(start.headers["location"]).query)
    now = int(time.time())
    idp["claims"] = {"iss": iss, "aud": aud, "sub": sub, "iat": now, "exp": now + 300,
                     "nonce": nonce or q["nonce"][0], "preferred_username": "carol"}
    return c, c.get("/api/auth/sso/oidc/callback", params={"state": q["state"][0], "code": "abc"})


def test_everything_is_off_on_a_new_install(am):
    from src import sso
    c = _browser(am)
    for path in ("/api/auth/sso/oidc/start", "/api/auth/sso/saml/start", "/api/auth/sso/saml/metadata"):
        assert c.get(path).status_code == 404
    assert c.post("/api/auth/sso/saml/acs", data={"SAMLResponse": "x", "RelayState": "y"}).status_code == 404
    assert sso.providers(sso.config(am)) == []
    assert am._config.get("sso") is None


def test_the_admin_sets_it_up_and_the_secret_is_sealed_and_never_shown(am):
    view = _turn_on_oidc(am)
    assert view["oidc"]["client_secret_set"] is True and "client_secret" not in view["oidc"]
    assert am._config["sso"]["oidc"]["client_secret"].startswith("enc:")
    assert view["urls"]["oidc_redirect_uri"] == f"{BASE}/api/auth/sso/oidc/callback"
    # A blank secret keeps the stored one.
    again = _admin(am).put("/api/auth/sso", json={"password": "password1", "config": {
        "enabled": True, "public_url": BASE,
        "oidc": {"enabled": True, "issuer": ISSUER, "client_id": "pantheon", "client_secret": ""}}})
    assert again.json()["oidc"]["client_secret_set"] is True
    bad = _admin(am).put("/api/auth/sso", json={"password": "password1", "config": {
        "enabled": True, "public_url": "http://pantheon.lan", "oidc": {"enabled": True, "issuer": ISSUER,
                                                                       "client_id": "p"}}})
    assert bad.status_code == 400 and "https" in bad.json()["detail"]
    assert _admin(am).put("/api/auth/sso", json={"password": "nope", "config": {}}).status_code == 403


def test_an_unlinked_identity_signs_nobody_in_even_when_the_name_matches(am, idp):
    _turn_on_oidc(am)
    _, r = _oidc_round(am, idp, sub="u-bob")
    idp["claims"]["preferred_username"] = "bob"
    assert r.status_code == 400 and "No Pantheon account is linked" in r.text
    assert "pantheon_session" not in r.cookies


def test_a_sign_in_never_makes_an_account_over_an_earlier_ones_data(am, idp):
    import core.database as cdb
    from core.database import Note
    with cdb.SessionLocal() as db:
        db.add(Note(id="n1", owner="carol"))
        db.commit()
    _turn_on_oidc(am, auto_create=True)
    _, r = _oidc_round(am, idp, sub="u-carol")
    assert r.status_code == 400 and "earlier account" in r.text
    assert "carol" not in am.users and "carol" in am.held_names


def test_a_person_links_their_account_then_signs_in_with_it(am, idp):
    _turn_on_oidc(am)
    c = _browser(am)
    c.cookies.set("pantheon_session", am.create_session_trusted("bob"))
    start = c.get("/api/auth/sso/oidc/start", params={"link": 1})
    q = parse_qs(urlsplit(start.headers["location"]).query)
    assert q["code_challenge_method"] == ["S256"] and q["redirect_uri"] == [f"{BASE}/api/auth/sso/oidc/callback"]
    now = int(time.time())
    idp["claims"] = {"iss": ISSUER, "aud": "pantheon", "sub": "u-bob", "iat": now, "exp": now + 300,
                     "nonce": q["nonce"][0]}
    linked = c.get("/api/auth/sso/oidc/callback", params={"state": q["state"][0], "code": "abc"})
    assert linked.status_code == 303 and linked.headers["location"].endswith("?sso=linked")
    assert am.users["bob"]["sso_subjects"] == [f"oidc:{ISSUER}|u-bob"]
    url, data, auth = idp["posted"]
    assert data["code_verifier"] and auth == ("pantheon", "s3cret")

    _, r = _oidc_round(am, idp, sub="u-bob")
    assert r.status_code == 303 and r.headers["location"] == f"{BASE}/"
    assert am.get_username_for_token(r.cookies["pantheon_session"]) == "bob"


def test_linking_starts_only_from_pantheons_own_page(am, idp):
    """Linking adds a way into the account, and it starts with a plain link
    the session cookie travels on, so it is taken from Settings alone. Signing
    in, which changes nobody's account, starts from anywhere."""
    _turn_on_oidc(am)
    c = _browser(am)
    c.cookies.set("pantheon_session", am.create_session_trusted("bob"))
    for site in ("cross-site", "same-site"):
        r = c.get("/api/auth/sso/oidc/start", params={"link": 1}, headers={"sec-fetch-site": site})
        assert r.status_code == 403 and "Settings" in r.json()["detail"]
        assert c.get("/api/auth/sso/oidc/start", headers={"sec-fetch-site": site}).status_code == 303
    r = c.get("/api/auth/sso/oidc/start", params={"link": 1}, headers={"sec-fetch-site": "same-origin"})
    assert r.status_code == 303


@pytest.mark.parametrize("bad", ["nonce", "aud", "iss", "key"])
def test_a_token_that_does_not_check_out_is_refused(am, idp, bad):
    from src import sso
    _turn_on_oidc(am)
    sso.link(am, "bob", f"oidc:{ISSUER}|u-bob")
    if bad == "key":
        idp["key"] = _rsa()
    _, r = _oidc_round(am, idp, sub="u-bob", nonce="other" if bad == "nonce" else None,
                       aud="someone-else" if bad == "aud" else "pantheon",
                       iss="https://evil.test" if bad == "iss" else ISSUER)
    assert r.status_code == 400 and "pantheon_session" not in r.cookies
    assert ("belong to this request" if bad == "nonce" else "check out") in r.text


def test_an_answer_is_used_once_and_only_in_the_browser_that_asked(am, idp):
    from src import sso
    _turn_on_oidc(am)
    sso.link(am, "bob", f"oidc:{ISSUER}|u-bob")
    c = _browser(am)
    start = c.get("/api/auth/sso/oidc/start")
    q = parse_qs(urlsplit(start.headers["location"]).query)
    now = int(time.time())
    idp["claims"] = {"iss": ISSUER, "aud": "pantheon", "sub": "u-bob", "iat": now, "exp": now + 300,
                     "nonce": q["nonce"][0]}
    other = _browser(am)   # the attacker's link opened in someone else's browser
    assert other.get("/api/auth/sso/oidc/callback",
                     params={"state": q["state"][0], "code": "abc"}).status_code == 400
    first = c.get("/api/auth/sso/oidc/callback", params={"state": q["state"][0], "code": "abc"})
    assert first.status_code == 303
    c.cookies.set(sso.BIND_COOKIE, sso.bind_value(q["state"][0]), path="/api/auth/sso")
    again = c.get("/api/auth/sso/oidc/callback", params={"state": q["state"][0], "code": "abc"})
    assert again.status_code == 400 and "already used" in again.text


def test_making_accounts_is_the_admins_choice_and_never_takes_an_existing_name(am, idp):
    _turn_on_oidc(am, auto_create=True)
    _, r = _oidc_round(am, idp, sub="u-carol")
    assert r.status_code == 303 and "carol" in am.users
    assert am.users["carol"]["sso_subjects"] == [f"oidc:{ISSUER}|u-carol"]
    _, r = _oidc_round(am, idp, sub="u-other")   # also says preferred_username carol
    assert r.status_code == 400 and "already exists" in r.text


def test_a_second_factor_is_not_skipped_unless_the_idp_is_trusted_to_check_one(am, idp):
    from src import sso
    _turn_on_oidc(am)
    sso.link(am, "bob", f"oidc:{ISSUER}|u-bob")
    am.require_2fa = True
    _, r = _oidc_round(am, idp, sub="u-bob")
    assert r.status_code == 400 and "second factor" in r.text
    _turn_on_oidc(am, trust_idp_mfa=True)
    _, r = _oidc_round(am, idp, sub="u-bob")
    assert r.status_code == 303


# ── SAML ──────────────────────────────────────────────────────────────────────

@pytest.fixture
def saml_idp():
    key = _rsa()
    return {"key": key, "key_pem": key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()), "cert": _cert(key)}


def _turn_on_saml(am, cert):
    r = _admin(am).put("/api/auth/sso", json={"password": "password1", "config": {
        "enabled": True, "public_url": BASE,
        "saml": {"enabled": True, "name": "Okta", "idp_entity_id": IDP_ENTITY,
                 "idp_sso_url": "https://idp.test/sso", "idp_cert": cert}}})
    assert r.status_code == 200, r.text
    return r.json()


def _saml_response(saml_idp, request_id, *, name_id="bob@corp", audience=None, recipient=None,
                   signer_key=None, tamper=False):
    from lxml import etree
    from signxml import XMLSigner
    from signxml.algorithms import CanonicalizationMethod
    now = dt.datetime.now(dt.timezone.utc)
    t = lambda d: (now + d).strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
    audience = audience or f"{BASE}/api/auth/sso/saml/metadata"
    recipient = recipient or f"{BASE}/api/auth/sso/saml/acs"
    assertion = etree.fromstring(
        f'<saml:Assertion xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion" ID="_a1" Version="2.0" '
        f'IssueInstant="{t(dt.timedelta())}"><saml:Issuer>{IDP_ENTITY}</saml:Issuer>'
        f'<saml:Subject><saml:NameID>{name_id}</saml:NameID>'
        f'<saml:SubjectConfirmation Method="urn:oasis:names:tc:SAML:2.0:cm:bearer">'
        f'<saml:SubjectConfirmationData InResponseTo="{request_id}" Recipient="{recipient}" '
        f'NotOnOrAfter="{t(dt.timedelta(minutes=5))}"/></saml:SubjectConfirmation></saml:Subject>'
        f'<saml:Conditions NotBefore="{t(-dt.timedelta(minutes=1))}" NotOnOrAfter="{t(dt.timedelta(minutes=5))}">'
        f'<saml:AudienceRestriction><saml:Audience>{audience}</saml:Audience></saml:AudienceRestriction>'
        f'</saml:Conditions></saml:Assertion>')
    signed = XMLSigner(c14n_algorithm=CanonicalizationMethod.EXCLUSIVE_XML_CANONICALIZATION_1_0).sign(
        assertion, key=signer_key or saml_idp["key_pem"], cert=saml_idp["cert"])
    response = etree.fromstring(
        f'<samlp:Response xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" ID="_r1" Version="2.0" '
        f'InResponseTo="{request_id}" IssueInstant="{t(dt.timedelta())}">'
        '<samlp:Status><samlp:StatusCode Value="urn:oasis:names:tc:SAML:2.0:status:Success"/></samlp:Status>'
        '</samlp:Response>')
    response.append(signed)
    raw = etree.tostring(response)
    if tamper:
        raw = raw.replace(name_id.encode(), b"root@corp")
    return base64.b64encode(raw).decode()


def _saml_start(c):
    import zlib
    from lxml import etree
    start = c.get("/api/auth/sso/saml/start")
    assert start.status_code == 303, start.text
    q = parse_qs(urlsplit(start.headers["location"]).query)
    xml = zlib.decompress(base64.b64decode(q["SAMLRequest"][0]), -15)
    return q["RelayState"][0], etree.fromstring(xml).get("ID")


def test_saml_signs_in_a_linked_account_from_a_signed_answer(am, saml_idp):
    from src import sso
    view = _turn_on_saml(am, saml_idp["cert"])
    assert view["urls"]["saml_acs_url"] == f"{BASE}/api/auth/sso/saml/acs"
    sso.link(am, "bob", f"saml:{IDP_ENTITY}|bob@corp")
    c = _browser(am)
    meta = c.get("/api/auth/sso/saml/metadata")
    assert meta.status_code == 200 and f"{BASE}/api/auth/sso/saml/acs" in meta.text
    relay, request_id = _saml_start(c)
    r = c.post("/api/auth/sso/saml/acs", data={"RelayState": relay,
                                               "SAMLResponse": _saml_response(saml_idp, request_id)})
    assert r.status_code == 303, r.text
    assert am.get_username_for_token(r.cookies["pantheon_session"]) == "bob"


@pytest.mark.parametrize("bad", ["tamper", "other_key", "audience", "recipient", "request"])
def test_a_saml_answer_that_does_not_check_out_is_refused(am, saml_idp, bad):
    from src import sso
    _turn_on_saml(am, saml_idp["cert"])
    sso.link(am, "bob", f"saml:{IDP_ENTITY}|bob@corp")
    sso.link(am, "root", f"saml:{IDP_ENTITY}|root@corp")
    c = _browser(am)
    relay, request_id = _saml_start(c)
    other = _rsa().private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                 serialization.NoEncryption())
    body = _saml_response(
        saml_idp, "_not-ours" if bad == "request" else request_id,
        tamper=bad == "tamper", signer_key=other if bad == "other_key" else None,
        audience="https://another.app" if bad == "audience" else None,
        recipient="https://another.app/acs" if bad == "recipient" else None)
    r = c.post("/api/auth/sso/saml/acs", data={"RelayState": relay, "SAMLResponse": body})
    assert r.status_code == 400, r.text
    reason = {"tamper": "signature", "other_key": "signature", "audience": "another application",
              "recipient": "for this sign-in", "request": "for this sign-in"}[bad]
    assert reason in r.text
    assert "pantheon_session" not in r.cookies


def test_each_person_sees_and_removes_their_own_links(am):
    from src import sso
    sso.link(am, "bob", f"saml:{IDP_ENTITY}|bob@corp")
    c = _browser(am)
    c.cookies.set("pantheon_session", am.create_session_trusted("bob"))
    assert c.get("/api/auth/sso/links").json()["linked"] == ["saml"]
    assert c.delete("/api/auth/sso/links/saml").json() == {"ok": True, "removed": 1}
    assert am.users["bob"]["sso_subjects"] == []
    with pytest.raises(sso.SSOError):
        sso.link(am, "root", f"saml:{IDP_ENTITY}|x") or sso.link(am, "bob", f"saml:{IDP_ENTITY}|x")
