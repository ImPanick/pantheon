# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2456`: single sign-on with OpenID Connect and SAML 2.0, off by default.

Ready to connect, never on by itself. An admin points Pantheon at their own
identity provider (Admin > Users > Single sign-on) and turns it on; until then
nothing here opens a connection or answers a sign-in.

What it does:

* OIDC: authorization code flow with PKCE, state and nonce. The ID token is
  checked against the provider's published keys (signature, issuer, audience,
  expiry, nonce) before anything trusts a claim in it.
* SAML: SP-initiated, HTTP-Redirect AuthnRequest out, HTTP-POST Response in.
  Only the part of the document the IdP's certificate signed is read; the
  assertion must answer a request this server made, to this server's ACS URL
  and audience, inside its validity window. Encrypted assertions are not
  supported.

Who it signs in: the account whose recorded subject matches (`sso_subjects`
on the account, `oidc:<issuer>|<sub>` or `saml:<idp>|<NameID>`). A subject is
recorded only when the account's own person links it while signed in, or when
the admin has turned on "make accounts" and no account has that name. Nothing
is ever matched on a username or an email address, because an identity
provider's user can pick either.

Both flows refuse a sign-in an account's second factor would have stopped,
unless the admin says the identity provider checks one (`trust_idp_mfa`).
"""
from __future__ import annotations

import base64
import hashlib
import logging
import re
import secrets
import threading
import time
import zlib
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlencode, urlsplit

logger = logging.getLogger(__name__)

PENDING_TTL = 600          # seconds a started sign-in waits for its answer
CLOCK_SKEW = 120           # seconds of clock difference allowed either way
OIDC_ALGORITHMS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512")
BIND_COOKIE = "pantheon_sso"

DEFAULTS: Dict[str, Any] = {
    "enabled": False,
    "public_url": "",
    "auto_create": False,
    "trust_idp_mfa": False,
    "oidc": {
        "enabled": False, "name": "", "issuer": "", "client_id": "", "client_secret": "",
        "scopes": "openid email profile", "username_claim": "preferred_username",
    },
    "saml": {
        "enabled": False, "name": "", "idp_entity_id": "", "idp_sso_url": "", "idp_cert": "",
        "sp_entity_id": "", "username_attribute": "",
    },
}

SAML_NS = {
    "samlp": "urn:oasis:names:tc:SAML:2.0:protocol",
    "saml": "urn:oasis:names:tc:SAML:2.0:assertion",
}


class SSOError(Exception):
    """A sign-in that must not go ahead. The message is safe to show."""


# ── configuration ─────────────────────────────────────────────────────────────

def config(auth_manager) -> Dict[str, Any]:
    """The stored configuration over the defaults, secrets still sealed."""
    stored = auth_manager._config.get("sso") or {}
    out = {k: v for k, v in DEFAULTS.items() if not isinstance(v, dict)}
    out.update({k: v for k, v in stored.items() if k in out})
    for kind in ("oidc", "saml"):
        out[kind] = dict(DEFAULTS[kind])
        out[kind].update({k: v for k, v in (stored.get(kind) or {}).items() if k in DEFAULTS[kind]})
    return out


def is_local_host(host: str) -> bool:
    from src.local_hosts import LOOPBACK_NAMES   # `B2177`: the one list of local names
    return host in LOOPBACK_NAMES


def _check_url(value: str, what: str, *, required: bool) -> str:
    value = (value or "").strip().rstrip("/")
    if not value:
        if required:
            raise SSOError(f"{what} is needed.")
        return ""
    parts = urlsplit(value)
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise SSOError(f"{what} must be a full web address.")
    if parts.scheme == "http" and not is_local_host(parts.hostname):
        raise SSOError(f"{what} must use https (plain http only for localhost).")
    if parts.username or parts.password:
        raise SSOError(f"{what} must not carry a user name or password.")
    return value


def _check_cert(pem: str) -> str:
    pem = (pem or "").strip()
    if not pem:
        return ""
    if "BEGIN CERTIFICATE" not in pem:
        body = re.sub(r"\s+", "", pem)
        pem = "-----BEGIN CERTIFICATE-----\n" + "\n".join(
            body[i:i + 64] for i in range(0, len(body), 64)) + "\n-----END CERTIFICATE-----"
    from cryptography import x509
    try:
        x509.load_pem_x509_certificate(pem.encode())
    except ValueError as e:
        raise SSOError("The identity provider's certificate can't be read.") from e
    return pem


def validate(new: Dict[str, Any], current: Dict[str, Any]) -> Dict[str, Any]:
    """The configuration to store, checked. A blank client secret keeps the
    one already stored; a new one is sealed with the data key."""
    from src.secret_storage import encrypt
    out = config_from(new)
    oidc, saml = out["oidc"], out["saml"]
    turning_on = out["enabled"] and (oidc["enabled"] or saml["enabled"])
    out["public_url"] = _check_url(out["public_url"], "Pantheon's own address", required=turning_on)
    if oidc["enabled"]:
        oidc["issuer"] = _check_url(oidc["issuer"], "The OIDC issuer", required=True)
        if not oidc["client_id"].strip():
            raise SSOError("The OIDC client ID is needed.")
        if "openid" not in oidc["scopes"].split():
            raise SSOError("The OIDC scopes must include openid.")
    secret = (new.get("oidc") or {}).get("client_secret")
    oidc["client_secret"] = encrypt(secret) if secret else current["oidc"].get("client_secret", "")
    if saml["enabled"]:
        saml["idp_sso_url"] = _check_url(saml["idp_sso_url"], "The IdP sign-in URL", required=True)
        if not saml["idp_entity_id"].strip():
            raise SSOError("The IdP entity ID is needed.")
        if not saml["idp_cert"].strip():
            raise SSOError("The IdP's signing certificate is needed.")
    saml["idp_cert"] = _check_cert(saml["idp_cert"])
    return out


def config_from(raw: Dict[str, Any]) -> Dict[str, Any]:
    out = {k: v for k, v in DEFAULTS.items() if not isinstance(v, dict)}
    for k in out:
        if k in raw:
            out[k] = raw[k] if k == "public_url" else bool(raw[k])
    out["public_url"] = str(out["public_url"] or "")
    for kind in ("oidc", "saml"):
        section = dict(DEFAULTS[kind])
        for k, default in DEFAULTS[kind].items():
            if k in (raw.get(kind) or {}):
                value = raw[kind][k]
                section[k] = bool(value) if isinstance(default, bool) else str(value or "").strip()
        out[kind] = section
    return out


def public_view(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """The configuration for the admin page: the client secret only as set
    or not, plus the addresses to give the identity provider."""
    view = {k: (dict(v) if isinstance(v, dict) else v) for k, v in cfg.items()}
    view["oidc"]["client_secret_set"] = bool(cfg["oidc"].get("client_secret"))
    view["oidc"].pop("client_secret", None)
    base = cfg.get("public_url") or ""
    view["urls"] = {
        "oidc_redirect_uri": f"{base}/api/auth/sso/oidc/callback" if base else "",
        "saml_acs_url": f"{base}/api/auth/sso/saml/acs" if base else "",
        "saml_metadata_url": f"{base}/api/auth/sso/saml/metadata" if base else "",
        "saml_sp_entity_id": sp_entity_id(cfg) if base else "",
    }
    return view


def providers(cfg: Dict[str, Any]) -> list:
    """What the sign-in page offers: names only."""
    if not cfg.get("enabled") or not cfg.get("public_url"):
        return []
    out = []
    for kind, default in (("oidc", "single sign-on"), ("saml", "single sign-on (SAML)")):
        if cfg[kind].get("enabled"):
            out.append({"kind": kind, "name": cfg[kind].get("name") or default})
    return out


def kind_on(cfg: Dict[str, Any], kind: str) -> bool:
    return bool(cfg.get("enabled") and cfg.get("public_url") and cfg.get(kind, {}).get("enabled"))


def sp_entity_id(cfg: Dict[str, Any]) -> str:
    return cfg["saml"].get("sp_entity_id") or f"{cfg['public_url']}/api/auth/sso/saml/metadata"


def secure_base(cfg: Dict[str, Any]) -> bool:
    return urlsplit(cfg.get("public_url") or "").scheme == "https"


# ── started sign-ins ──────────────────────────────────────────────────────────

_pending: Dict[str, Dict[str, Any]] = {}
_pending_lock = threading.Lock()


def _remember(entry: Dict[str, Any]) -> str:
    state = secrets.token_urlsafe(32)
    now = time.time()
    with _pending_lock:
        for key in [k for k, v in _pending.items() if now - v["at"] > PENDING_TTL]:
            _pending.pop(key, None)
        _pending[state] = dict(entry, at=now)
    return state


def take_pending(state: str, kind: str) -> Dict[str, Any]:
    """The started sign-in this answer belongs to, used up. Refused when it is
    unknown, of the other kind, or older than `PENDING_TTL`."""
    with _pending_lock:
        entry = _pending.pop(state or "", None)
    if not entry or entry.get("kind") != kind or time.time() - entry["at"] > PENDING_TTL:
        raise SSOError("This sign-in has expired or was already used. Start again from the sign-in page.")
    return entry


def bind_value(state: str) -> str:
    """What the browser's binding cookie holds: a hash of the state, so the
    answer is accepted only in the browser that started the sign-in."""
    return hashlib.sha256(state.encode()).hexdigest()


def check_binding(state: str, cookie: Optional[str]) -> None:
    if not cookie or not secrets.compare_digest(cookie, bind_value(state)):
        raise SSOError("This sign-in was started in another browser. Start again from the sign-in page.")


# ── OIDC ──────────────────────────────────────────────────────────────────────

_discovery: Dict[str, Tuple[float, Dict[str, Any]]] = {}


def _client(url: str):
    """An httpx client routed the way every outbound client here is: an
    identity provider on the operator's own network (a `NO_PROXY` range) is
    reached direct, not through their proxy. It follows no redirect, so the
    code and secret go only to the address the provider published. Calls on
    it go through `paced_http`, which paces them per host."""
    import httpx
    from src import paced_http
    return httpx.Client(timeout=10.0, follow_redirects=False,
                        mounts=paced_http.direct_mounts(url))


def _http_get_json(url: str) -> Dict[str, Any]:
    import httpx
    from src import paced_http
    try:
        with _client(url) as client:
            r = paced_http.get_sync(url, client=client)
        r.raise_for_status()
        return r.json()
    except (httpx.HTTPError, ValueError) as e:
        raise SSOError("Pantheon couldn't reach the identity provider.") from e


def _http_post_form(url: str, data: Dict[str, str], auth: Optional[Tuple[str, str]]) -> Dict[str, Any]:
    import httpx
    from src import paced_http
    try:
        with _client(url) as client:
            r = paced_http.post_sync(url, client=client, data=data, auth=auth,
                                     headers={"Accept": "application/json"})
    except httpx.HTTPError as e:
        raise SSOError("Pantheon couldn't reach the identity provider.") from e
    if r.status_code >= 400:
        raise SSOError("The identity provider refused the sign-in code.")
    try:
        return r.json()
    except ValueError as e:
        raise SSOError("The identity provider's answer can't be read.") from e


def discover(issuer: str) -> Dict[str, Any]:
    cached = _discovery.get(issuer)
    if cached and time.time() - cached[0] < 3600:
        return cached[1]
    try:
        doc = _http_get_json(f"{issuer}/.well-known/openid-configuration")
    except Exception as e:  # noqa: BLE001 — reported to the person as one sentence
        logger.warning("OIDC discovery for %s failed: %s", issuer, e)
        raise SSOError("Pantheon couldn't reach the identity provider.") from e
    if str(doc.get("issuer", "")).rstrip("/") != issuer.rstrip("/"):
        raise SSOError("The identity provider names a different issuer than the one set up here.")
    for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        if not doc.get(key):
            raise SSOError("The identity provider's settings are missing its sign-in addresses.")
    _discovery[issuer] = (time.time(), doc)
    return doc


def oidc_start(cfg: Dict[str, Any], *, link_uid: Optional[str] = None) -> Tuple[str, str]:
    """(state, the provider's sign-in address to send the browser to)."""
    o = cfg["oidc"]
    doc = discover(o["issuer"])
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    nonce = secrets.token_urlsafe(24)
    state = _remember({"kind": "oidc", "verifier": verifier, "nonce": nonce, "link_uid": link_uid})
    query = urlencode({
        "response_type": "code", "client_id": o["client_id"],
        "redirect_uri": f"{cfg['public_url']}/api/auth/sso/oidc/callback",
        "scope": o["scopes"], "state": state, "nonce": nonce,
        "code_challenge": challenge, "code_challenge_method": "S256",
    })
    sep = "&" if "?" in doc["authorization_endpoint"] else "?"
    return state, f"{doc['authorization_endpoint']}{sep}{query}"


def _signing_key(jwks_uri: str, token: str):
    import jwt
    header = jwt.get_unverified_header(token)
    alg = header.get("alg")
    if alg not in OIDC_ALGORITHMS:
        raise SSOError("The identity provider signed the sign-in with an algorithm Pantheon doesn't accept.")
    keys = (_http_get_json(jwks_uri) or {}).get("keys") or []
    kid = header.get("kid")
    for jwk in keys:
        if kid is None or jwk.get("kid") == kid:
            if jwk.get("use", "sig") != "sig":
                continue
            return jwt.PyJWK(jwk, algorithm=alg).key, alg
    raise SSOError("The identity provider's signing key wasn't found.")


def oidc_finish(cfg: Dict[str, Any], entry: Dict[str, Any], code: str) -> Tuple[str, Dict[str, Any]]:
    """(subject key, claims) for a checked ID token."""
    import jwt
    from src.secret_storage import decrypt
    o = cfg["oidc"]
    doc = discover(o["issuer"])
    secret = decrypt(o["client_secret"]) if o.get("client_secret") else ""
    data = {"grant_type": "authorization_code", "code": code,
            "redirect_uri": f"{cfg['public_url']}/api/auth/sso/oidc/callback",
            "code_verifier": entry["verifier"]}
    auth = None
    if secret:
        auth = (o["client_id"], secret)
    else:
        data["client_id"] = o["client_id"]
    tokens = _http_post_form(doc["token_endpoint"], data, auth)
    id_token = tokens.get("id_token")
    if not id_token:
        raise SSOError("The identity provider sent no ID token.")
    key, alg = _signing_key(doc["jwks_uri"], id_token)
    try:
        claims = jwt.decode(id_token, key, algorithms=[alg], audience=o["client_id"],
                            issuer=doc["issuer"], leeway=CLOCK_SKEW,
                            options={"require": ["exp", "iat", "iss", "aud", "sub"]})
    except jwt.PyJWTError as e:
        raise SSOError("The identity provider's sign-in didn't check out.") from e
    if not secrets.compare_digest(str(claims.get("nonce", "")), entry["nonce"]):
        raise SSOError("The sign-in answer doesn't belong to this request.")
    aud = claims.get("aud")
    if isinstance(aud, list) and len(aud) > 1 and claims.get("azp") != o["client_id"]:
        raise SSOError("The sign-in was issued to another application.")
    return f"oidc:{doc['issuer'].rstrip('/')}|{claims['sub']}", claims


# ── SAML ──────────────────────────────────────────────────────────────────────

def _iso(t: datetime) -> str:
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_time(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    value = value.strip().replace("Z", "+00:00")
    if "." in value:
        head, _, tail = value.partition(".")
        frac = re.match(r"\d+", tail)
        rest = tail[frac.end():] if frac else tail
        value = head + rest
    try:
        t = datetime.fromisoformat(value)
    except ValueError as e:
        raise SSOError("The SAML answer carries a time Pantheon can't read.") from e
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def saml_start(cfg: Dict[str, Any], *, link_uid: Optional[str] = None) -> Tuple[str, str]:
    """(state, the IdP's sign-in address with the AuthnRequest on it)."""
    from xml.sax.saxutils import escape, quoteattr
    s = cfg["saml"]
    request_id = "_" + secrets.token_hex(20)
    acs = f"{cfg['public_url']}/api/auth/sso/saml/acs"
    xml = (
        '<samlp:AuthnRequest xmlns:samlp="urn:oasis:names:tc:SAML:2.0:protocol" '
        'xmlns:saml="urn:oasis:names:tc:SAML:2.0:assertion" '
        f'ID={quoteattr(request_id)} Version="2.0" IssueInstant="{_iso(datetime.now(timezone.utc))}" '
        f'Destination={quoteattr(s["idp_sso_url"])} AssertionConsumerServiceURL={quoteattr(acs)} '
        'ProtocolBinding="urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST">'
        f'<saml:Issuer>{escape(sp_entity_id(cfg))}</saml:Issuer>'
        '<samlp:NameIDPolicy AllowCreate="true"/>'
        '</samlp:AuthnRequest>'
    )
    deflated = zlib.compress(xml.encode())[2:-4]
    state = _remember({"kind": "saml", "request_id": request_id, "link_uid": link_uid})
    query = urlencode({"SAMLRequest": base64.b64encode(deflated).decode(), "RelayState": state})
    sep = "&" if "?" in s["idp_sso_url"] else "?"
    return state, f"{s['idp_sso_url']}{sep}{query}"


def saml_metadata(cfg: Dict[str, Any]) -> str:
    from xml.sax.saxutils import quoteattr
    acs = f"{cfg['public_url']}/api/auth/sso/saml/acs"
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<md:EntityDescriptor xmlns:md="urn:oasis:names:tc:SAML:2.0:metadata" entityID={quoteattr(sp_entity_id(cfg))}>'
        '<md:SPSSODescriptor AuthnRequestsSigned="false" WantAssertionsSigned="true" '
        'protocolSupportEnumeration="urn:oasis:names:tc:SAML:2.0:protocol">'
        '<md:NameIDFormat>urn:oasis:names:tc:SAML:1.1:nameid-format:unspecified</md:NameIDFormat>'
        '<md:AssertionConsumerService Binding="urn:oasis:names:tc:SAML:2.0:bindings:HTTP-POST" '
        f'Location={quoteattr(acs)} index="0" isDefault="true"/>'
        '</md:SPSSODescriptor></md:EntityDescriptor>\n'
    )


def _one(node, path: str):
    found = node.findall(path, SAML_NS)
    if len(found) != 1:
        raise SSOError("The SAML answer isn't shaped as expected.")
    return found[0]


def saml_finish(cfg: Dict[str, Any], entry: Dict[str, Any], saml_response_b64: str) -> Tuple[str, Dict[str, Any]]:
    """(subject key, attributes) for a checked SAML Response."""
    from signxml import XMLVerifier
    from signxml.exceptions import InvalidInput, InvalidSignature
    s = cfg["saml"]
    try:
        raw = base64.b64decode(saml_response_b64 or "", validate=False)
    except ValueError as e:
        raise SSOError("The SAML answer can't be read.") from e
    if b"<!DOCTYPE" in raw.upper() or b"<!ENTITY" in raw.upper():
        raise SSOError("The SAML answer can't be read.")
    if b"EncryptedAssertion" in raw:
        raise SSOError("Encrypted SAML assertions aren't supported yet. Turn assertion encryption off at the IdP.")
    try:
        verified = XMLVerifier().verify(raw, x509_cert=s["idp_cert"])
    except (InvalidSignature, InvalidInput, ValueError) as e:
        logger.warning("SAML signature check failed: %s", e)
        raise SSOError("The SAML answer's signature didn't check out.") from e
    signed = verified.signed_xml
    tag = signed.tag.rsplit("}", 1)[-1]
    if tag == "Response":
        status = _one(signed, "samlp:Status/samlp:StatusCode").get("Value", "")
        if not status.endswith(":Success"):
            raise SSOError("The identity provider didn't approve the sign-in.")
        if signed.get("InResponseTo") != entry["request_id"]:
            raise SSOError("The SAML answer doesn't belong to this request.")
        assertion = _one(signed, "saml:Assertion")
    elif tag == "Assertion":
        assertion = signed
    else:
        raise SSOError("The SAML answer isn't shaped as expected.")

    now = datetime.now(timezone.utc)
    skew = timedelta(seconds=CLOCK_SKEW)
    acs = f"{cfg['public_url']}/api/auth/sso/saml/acs"
    issuer = (_one(assertion, "saml:Issuer").text or "").strip()
    if issuer != s["idp_entity_id"].strip():
        raise SSOError("The SAML answer comes from a different identity provider.")
    subject = _one(assertion, "saml:Subject")
    name_id = (_one(subject, "saml:NameID").text or "").strip()
    if not name_id:
        raise SSOError("The SAML answer names nobody.")
    ok_confirmation = False
    for conf in subject.findall("saml:SubjectConfirmation", SAML_NS):
        if conf.get("Method") != "urn:oasis:names:tc:SAML:2.0:cm:bearer":
            continue
        data = conf.find("saml:SubjectConfirmationData", SAML_NS)
        if data is None:
            continue
        not_after = _parse_time(data.get("NotOnOrAfter"))
        if (data.get("Recipient") == acs and data.get("InResponseTo") == entry["request_id"]
                and not_after is not None and now < not_after + skew):
            ok_confirmation = True
    if not ok_confirmation:
        raise SSOError("The SAML answer wasn't issued for this sign-in.")
    conditions = assertion.find("saml:Conditions", SAML_NS)
    if conditions is None:
        raise SSOError("The SAML answer has no validity window.")
    not_before = _parse_time(conditions.get("NotBefore"))
    not_after = _parse_time(conditions.get("NotOnOrAfter"))
    if (not_before and now + skew < not_before) or (not_after and now >= not_after + skew):
        raise SSOError("The SAML answer is outside its validity window. Check both clocks.")
    audiences = [(a.text or "").strip() for a in conditions.findall("saml:AudienceRestriction/saml:Audience", SAML_NS)]
    if sp_entity_id(cfg) not in audiences:
        raise SSOError("The SAML answer was issued to another application.")
    attributes: Dict[str, Any] = {}
    for attr in assertion.findall("saml:AttributeStatement/saml:Attribute", SAML_NS):
        values = [(v.text or "").strip() for v in attr.findall("saml:AttributeValue", SAML_NS)]
        attributes[attr.get("Name", "")] = values[0] if len(values) == 1 else values
    attributes["NameID"] = name_id
    return f"saml:{issuer}|{name_id}", attributes


# ── accounts ──────────────────────────────────────────────────────────────────

_NAME_OK = re.compile(r"[^a-z0-9._-]+")


def username_from(claims: Dict[str, Any], key: str) -> str:
    value = claims.get(key) if key else None
    if isinstance(value, list):
        value = value[0] if value else None
    value = str(value or "").strip().lower()
    if "@" in value and key in ("email", "preferred_username", "upn", "NameID"):
        value = value.split("@", 1)[0]
    return _NAME_OK.sub("", value)[:32]


def account_for(auth_manager, subject: str) -> Optional[str]:
    for name, rec in auth_manager.users.items():
        if subject in (rec.get("sso_subjects") or []):
            return name
    return None


def link(auth_manager, username: str, subject: str) -> None:
    other = account_for(auth_manager, subject)
    if other and other != username:
        raise SSOError("That identity is already linked to another Pantheon account.")
    with auth_manager._config_lock:
        rec = auth_manager._config["users"][username]
        subjects = list(rec.get("sso_subjects") or [])
        if subject not in subjects:
            subjects.append(subject)
        rec["sso_subjects"] = subjects
        auth_manager._save()


def unlink(auth_manager, username: str, kind: str) -> int:
    with auth_manager._config_lock:
        rec = auth_manager._config["users"].get(username) or {}
        before = list(rec.get("sso_subjects") or [])
        rec["sso_subjects"] = [s for s in before if not s.startswith(kind + ":")]
        if len(before) != len(rec["sso_subjects"]):
            auth_manager._save()
        return len(before) - len(rec["sso_subjects"])


def linked_kinds(auth_manager, username: str) -> list:
    rec = auth_manager.users.get(username) or {}
    return sorted({s.split(":", 1)[0] for s in rec.get("sso_subjects") or []})


def resolve(auth_manager, cfg: Dict[str, Any], subject: str, claims: Dict[str, Any],
            kind: str, app_state: Any = None) -> Tuple[str, bool]:
    """(username, made) for a checked sign-in, or SSOError."""
    name = account_for(auth_manager, subject)
    made = False
    if not cfg.get("trust_idp_mfa") and auth_manager.require_2fa:
        raise SSOError(_NEEDS_MFA)
    if name is None:
        if not cfg.get("auto_create"):
            raise SSOError("No Pantheon account is linked to this sign-in. Sign in with your "
                           "password once and link it under Settings > Account.")
        key = cfg["oidc"]["username_claim"] if kind == "oidc" else (cfg["saml"]["username_attribute"] or "NameID")
        name = username_from(claims, key)
        if not name:
            raise SSOError("The identity provider sent no user name Pantheon can use.")
        if name in auth_manager.users or name in auth_manager.held_names:
            raise SSOError(f"An account named {name} already exists. Its person can link this "
                           "sign-in under Settings > Account.")
        from src.account_data import held_or_owned
        if held_or_owned(name, auth_manager, app_state):
            raise SSOError(f"An earlier account's data is still kept under the name {name}. An admin "
                           "can erase it under Settings > Users > Left behind.")
        if not auth_manager.create_user(name, secrets.token_urlsafe(48)):
            raise SSOError("Pantheon couldn't make an account for this sign-in.")
        link(auth_manager, name, subject)
        made = True
    if not cfg.get("trust_idp_mfa") and auth_manager.totp_enabled(name):
        raise SSOError(_NEEDS_MFA)
    return name, made


def fill_profile(auth_manager, username: str, claims: Dict[str, Any], kind: str) -> list:
    """`B2552`. The names and work email the organization's sign-in supplied,
    written to the profile and locked there, at every sign-in; its display
    name only where the person has none. Answers the fields written. A value
    the profile won't take (an address that isn't one) is left out, and the
    sign-in goes on."""
    from core.auth import clean_profile
    from src.profiles import FROM_SIGN_IN, from_sign_in
    supplied = from_sign_in(claims or {}, kind)
    current = auth_manager.get_profile(username) or {}
    changes = {f: v for f, v in supplied.items() if f in FROM_SIGN_IN}
    if supplied.get("display_name") and not current.get("display_name"):
        changes["display_name"] = supplied["display_name"]
    for field in list(changes):
        try:
            clean_profile({field: changes[field]})
        except ValueError:
            changes.pop(field)
    was_locked = any(f.get("locked") for f in current.get("fields") or [])
    if not changes and not was_locked:
        return []
    auth_manager.update_profile(username, changes, from_sign_in=True)
    return sorted(changes)


_NEEDS_MFA = ("This account needs a second factor, and Pantheon hasn't been told the identity "
              "provider checks one. Sign in with your password and code, or ask an admin to turn "
              "on \"The identity provider checks a second factor\".")
