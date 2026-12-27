# SPDX-License-Identifier: AGPL-3.0-or-later
"""Telemetry sources: the Prometheus-compatible APIs an admin links, and the
read-only questions Pantheon asks them. `B2595`, phase 1 of the telemetry plan.

The owner, 2026-12-19: *"Making Pantheon able to receive prometheus/grafana
telemetry from various endpoints... pointed at pantheon.. giving the agent a
real actionable 'hows my network/servers etc' capability"*, and on the plan:
*"Concur with 2"* — a bundled Prometheus behind Pantheon's auth, with linking
the operator's own Prometheus or Grafana working beside it. This module is the
linking half and the one query path both halves use: the bundled store, when
it lands, is one more row here.

WHAT A SOURCE IS. A base address that answers the Prometheus HTTP API:
Prometheus itself, Thanos, Mimir, VictoriaMetrics — or a Grafana, through its
datasource proxy (`/api/datasources/proxy/uid/{uid}`), which reaches the
Prometheus datasource behind it with Grafana's service-account token and
nothing else. Same paths either way, so one client.

READ-ONLY BY CONSTRUCTION. `READ_PATHS` is the whole list of paths this
module will ask, every one a GET: no `/api/v1/admin/*`, no snapshot, no
series delete, whatever the model writes. The query text is the model's; the
path is never.

`Law 16`. Nothing ships linked. A source is an address an admin typed, which
is the clause-4 test (*who owns the far end?*) answered by construction.

OUTBOUND, the way `integrations.api_call` does it (`FORBIDDEN.md` Part 2):
`check_outbound_url` resolves once (link-local and cloud metadata refused;
the LAN allowed, since the operator's Prometheus is on it), the request is
pinned to the addresses the guard approved, and it goes through
`paced_http`. TLS is verified against `pinned_trust()` — `SSL_CERT_FILE`
names a private CA — and never switched off.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import uuid
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

KINDS = ("prometheus", "grafana", "influxdb", "graphite", "zabbix", "datadog", "elasticsearch", "newrelic",
         "cloudwatch", "azuremonitor", "gcp")
# Asked in PromQL through the Prometheus API. `B2629`: the rest are read by
# `src/telemetry_backends.py` in their own language. `B2631`: Google Cloud
# Monitoring answers PromQL too, signed with a token (`telemetry_clouds`).
PROMQL_KINDS = ("prometheus", "grafana", "gcp")
# Those whose `/api/v1/alerts` the alert watcher reads.
ALERTS_API_KINDS = ("prometheus", "grafana")
AUTHS = ("none", "bearer", "basic")
PRIVILEGE = "can_query_telemetry"

# The only paths asked, by name. `B2595`: read-only is the path list.
READ_PATHS = {
    "query": "/api/v1/query",
    "query_range": "/api/v1/query_range",
    "alerts": "/api/v1/alerts",
    "targets": "/api/v1/targets",
    "buildinfo": "/api/v1/status/buildinfo",
    # `B2597`: the bundled store's retention, for Settings → Telemetry.
    "flags": "/api/v1/status/flags",
}

# `B2597`, phase 3. The bundled Prometheus, when Receive is on: a source no
# one types, listed first, read like any other. Its address is the compose
# service unless the operator says otherwise.
BUNDLED_ID = "bundled"
BUNDLED_NAME = "Pantheon (received)"
_BUNDLED_DEFAULT = "http://prometheus:9090"


def store_url() -> str:
    return (os.getenv("PANTHEON_TELEMETRY_STORE") or _BUNDLED_DEFAULT).strip().rstrip("/")


def receive_on() -> bool:
    """Only a stored `true` is yes (`B2597`, the `forge_model_hubs` rule)."""
    try:
        from src.settings import get_setting
        return get_setting("telemetry_receive", False) is True
    except Exception:  # noqa: BLE001 — unreadable settings are off
        logger.debug("telemetry_receive unreadable", exc_info=True)
        return False


def store_in_use() -> bool:
    """The bundled store is a source when it receives pushes (Receive) or
    polls a device (`B2621`, Watch a device)."""
    if receive_on():
        return True
    from src import telemetry_targets
    return telemetry_targets.any_enabled()


def bundled_source() -> Dict[str, Any]:
    return {"id": BUNDLED_ID, "name": BUNDLED_NAME, "kind": "prometheus", "url": store_url(),
            "datasource_uid": "", "auth": "none", "username": "", "has_secret": False,
            "enabled": True, "bundled": True}

TIMEOUT_SECONDS = 20.0
MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_QUERY_CHARS = 4000
MAX_NAME_CHARS = 60
_UID = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")


class TelemetryError(Exception):
    """A sentence for the person or the model: what went wrong, in words."""


# ── the store ────────────────────────────────────────────────────────────────

def _session():
    from core.database import SessionLocal
    return SessionLocal()


def _row_dict(row) -> Dict[str, Any]:
    """Everything but the secret; only that one is set."""
    return {
        "id": row.id,
        "name": row.name,
        "kind": row.kind,
        "url": row.url,
        "datasource_uid": row.datasource_uid or "",
        "auth": row.auth or "none",
        "username": row.username or "",
        "has_secret": bool(row.secret),
        "enabled": bool(row.enabled),
        "options": _options(row),
    }


def _options(row) -> Dict[str, Any]:
    try:
        value = json.loads(getattr(row, "options", None) or "{}")
    except ValueError:
        value = {}
    return value if isinstance(value, dict) else {}


GROUPS_KEY = "groups"


def granted_groups(source: Dict[str, Any]) -> List[str]:
    """`B2676`. The groups a source is granted to; empty is everyone who may
    read telemetry, as before grants."""
    raw = (source.get("options") or {}).get(GROUPS_KEY)
    return [str(g) for g in raw if g] if isinstance(raw, list) else []


def readable(source: Dict[str, Any], reader: Optional[str], *,
             groups: Optional[List[str]] = None) -> bool:
    """`B2676`. Whether `reader` may read `source`: an admin any; anyone else
    a source granted to nobody in particular, or to a group they are in now."""
    granted = granted_groups(source)
    if not granted:
        return True
    from src.tool_execution import _owner_is_admin
    if reader and _owner_is_admin(reader):
        return True
    if groups is None:
        groups = _groups_of(reader)
    return bool(set(granted) & set(groups))


def _groups_of(reader: Optional[str]) -> List[str]:
    if not reader:
        return []
    try:
        from src.auth_manager_access import shared_auth_manager
        from src import groups as G
        return G.groups_of(shared_auth_manager().account_id(reader))
    except Exception:  # noqa: BLE001 — no groups readable is no group's sources
        logger.debug("groups of %r unreadable", reader, exc_info=True)
        return []


def list_sources(*, include_disabled: bool = True, reader: Optional[str] = None) -> List[Dict[str, Any]]:
    """Every source, or (`B2676`) with `reader`, the ones they may read."""
    from core.database import TelemetrySource
    db = _session()
    try:
        q = db.query(TelemetrySource)
        if not include_disabled:
            q = q.filter(TelemetrySource.enabled.is_(True))
        rows = [_row_dict(r) for r in q.order_by(TelemetrySource.name).all()]
    finally:
        db.close()
    out = ([bundled_source()] if store_in_use() else []) + rows
    if reader is not None:
        groups = _groups_of(reader)
        out = [src for src in out if readable(src, reader, groups=groups)]
    return out


def any_enabled() -> bool:
    try:
        return bool(list_sources(include_disabled=False))
    except Exception:  # noqa: BLE001 — no table yet is no source
        logger.debug("telemetry sources unreadable", exc_info=True)
        return False


def _load(source_id: str):
    """The row with its secret, for asking. Detached, so its values outlive
    the session."""
    if source_id == BUNDLED_ID:
        return dict(bundled_source(), secret="") if store_in_use() else None
    from core.database import TelemetrySource
    db = _session()
    try:
        row = db.query(TelemetrySource).filter(TelemetrySource.id == source_id).first()
        if row is None:
            return None
        data = _row_dict(row)
        data["secret"] = row.secret or ""
        return data
    finally:
        db.close()


def _clean_url(raw: str) -> str:
    url = str(raw or "").strip().rstrip("/")
    if not url:
        raise TelemetryError("Give the source's address, like http://192.168.1.20:9090.")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise TelemetryError("The address starts with http:// or https:// and names a host.")
    if parts.username or parts.password:
        raise TelemetryError("Put the user name and password in the sign-in fields, "
                             "not in the address.")
    if parts.query or parts.fragment:
        raise TelemetryError("The address is the base only, with no ? or # part.")
    return url


def validate(data: Dict[str, Any], *, existing: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """A cleaned source, or `TelemetryError` with the sentence that says why
    not. `existing` is the row being edited: a blank secret keeps its own."""
    name = str(data.get("name") or (existing or {}).get("name") or "").strip()
    if not name or len(name) > MAX_NAME_CHARS:
        raise TelemetryError(f"Give the source a name of 1 to {MAX_NAME_CHARS} characters.")
    if name.lower() == BUNDLED_NAME.lower():
        raise TelemetryError(f"“{BUNDLED_NAME}” is the bundled store's name; pick another.")
    kind = str(data.get("kind") or (existing or {}).get("kind") or "prometheus").strip().lower()
    if kind not in KINDS:
        raise TelemetryError(f"The kind is one of {', '.join(KINDS)}.")
    url = _clean_url(data.get("url") if "url" in data else (existing or {}).get("url"))
    uid = str(data.get("datasource_uid") if "datasource_uid" in data
              else (existing or {}).get("datasource_uid") or "").strip()
    if kind == "grafana":
        if not _UID.match(uid):
            raise TelemetryError("A Grafana source names its Prometheus datasource by uid "
                                 "(Connections → Data sources → the datasource's address ends in it).")
    else:
        uid = ""
    auth = str(data.get("auth") or (existing or {}).get("auth") or "none").strip().lower()
    if auth not in AUTHS:
        raise TelemetryError("Sign-in is none, bearer or basic.")
    username = str(data.get("username") if "username" in data
                   else (existing or {}).get("username") or "").strip()
    secret = data.get("secret")
    secret = "" if secret is None else str(secret)
    keeps_secret = existing is not None and not secret and existing.get("auth") == auth
    if auth == "basic" and not username:
        raise TelemetryError("Basic sign-in needs a user name.")
    if auth in ("bearer", "basic") and not secret and not keeps_secret:
        raise TelemetryError("Give the token or password for this sign-in.")
    if auth != "basic":
        username = ""
    enabled = data.get("enabled", (existing or {}).get("enabled", True))
    from src import telemetry_backends as B
    B.validate_secret(kind, auth, secret, keeps_secret)
    if kind == "gcp" and keeps_secret is False and not secret:
        raise TelemetryError("Paste the service account's whole JSON key as the secret.")
    raw_options = (data.get("options") if isinstance(data.get("options"), dict)
                   else (existing or {}).get("options") or {})
    options = B.validate_options(kind, {k: v for k, v in raw_options.items() if k != GROUPS_KEY})
    # `B2676`. Which groups may read it; none listed is everyone who may read
    # telemetry. Kept apart from the backend's own options.
    granted = data.get(GROUPS_KEY) if GROUPS_KEY in data else granted_groups(existing or {})
    granted = _clean_groups(granted)
    if granted:
        options = dict(options, **{GROUPS_KEY: granted})
    return {"name": name, "kind": kind, "url": url, "datasource_uid": uid or None,
            "auth": auth, "username": username or None, "options": options,
            "secret": None if auth == "none" else (secret or None),
            "keeps_secret": keeps_secret, "enabled": bool(enabled)}


def _clean_groups(raw: Any) -> List[str]:
    if raw in (None, ""):
        return []
    if not isinstance(raw, list) or len(raw) > 64:
        raise TelemetryError("Grant the source to a list of groups.")
    from core.database import Group
    wanted = [str(g).strip() for g in raw if str(g or "").strip()]
    if not wanted:
        return []
    db = _session()
    try:
        known = {g.id for g in db.query(Group.id).filter(Group.id.in_(wanted),
                                                        Group.archived_at.is_(None)).all()}
    finally:
        db.close()
    missing = [g for g in wanted if g not in known]
    if missing:
        raise TelemetryError("A group it was granted to is not here any more; pick again.")
    return sorted(set(wanted))


_BUNDLED_REFUSAL = ("The received telemetry is the bundled store's: Receive, above, turns it on "
                    "and off, and it has no address or sign-in to change.")


def save_source(data: Dict[str, Any], source_id: Optional[str] = None) -> Dict[str, Any]:
    if source_id == BUNDLED_ID:
        raise TelemetryError(_BUNDLED_REFUSAL)
    from core.database import TelemetrySource
    db = _session()
    try:
        row = None
        if source_id:
            row = db.query(TelemetrySource).filter(TelemetrySource.id == source_id).first()
            if row is None:
                raise TelemetryError("That source is not here any more.")
        existing = None
        if row is not None:
            existing = _row_dict(row)
        clean = validate(data, existing=existing)
        clash = db.query(TelemetrySource).filter(TelemetrySource.name == clean["name"]).first()
        if clash is not None and (row is None or clash.id != row.id):
            raise TelemetryError(f"A source is already called “{clean['name']}”.")
        if row is None:
            row = TelemetrySource(id=uuid.uuid4().hex)
            db.add(row)
        row.name = clean["name"]
        row.kind = clean["kind"]
        row.url = clean["url"]
        row.datasource_uid = clean["datasource_uid"]
        row.options = json.dumps(clean["options"], sort_keys=True)
        row.auth = clean["auth"]
        row.username = clean["username"]
        if not clean["keeps_secret"]:
            row.secret = clean["secret"]
        row.enabled = clean["enabled"]
        db.commit()
        db.refresh(row)
        return _row_dict(row)
    finally:
        db.close()


def delete_source(source_id: str) -> bool:
    if source_id == BUNDLED_ID:
        raise TelemetryError(_BUNDLED_REFUSAL)
    from core.database import TelemetrySource
    db = _session()
    try:
        n = db.query(TelemetrySource).filter(TelemetrySource.id == source_id).delete()
        db.commit()
        return bool(n)
    finally:
        db.close()


def pick_source(name: Optional[str], reader: Optional[str] = None) -> Dict[str, Any]:
    """The enabled source called `name`, or the only one there is; with
    `reader` (`B2676`), among the ones they may read."""
    enabled = list_sources(include_disabled=False, reader=reader)
    if not enabled:
        if reader is not None and list_sources(include_disabled=False):
            raise TelemetryError("No telemetry source is shared with you. An admin grants a source "
                                 "to your group in Settings → Telemetry.")
        raise TelemetryError("No telemetry source is linked. An admin links one in "
                             "Settings → Telemetry.")
    wanted = str(name or "").strip()
    if not wanted:
        if len(enabled) == 1:
            return _load(enabled[0]["id"])
        names = ", ".join(f"“{s['name']}”" for s in enabled)
        raise TelemetryError(f"Say which source: {names}.")
    for s in enabled:
        if s["name"].lower() == wanted.lower():
            return _load(s["id"])
    names = ", ".join(f"“{s['name']}”" for s in enabled)
    raise TelemetryError(f"No enabled source is called “{wanted}”. The sources are {names}.")


# ── who may ask ──────────────────────────────────────────────────────────────

def may_query(owner: Optional[str]) -> bool:
    """`owner` holds `can_query_telemetry` (every admin does), resolved the
    one way every privilege is. An unanswerable question is a no."""
    if not owner:
        return False
    try:
        from src.auth_manager_access import shared_auth_manager
        from src.auth_helpers import resolve_privilege
        auth = shared_auth_manager()
        if not getattr(auth, "is_configured", False):
            return False
        privs = auth.get_privileges(owner) or {}
        return resolve_privilege(privs if isinstance(privs, dict) else {}, PRIVILEGE) is True
    except Exception as exc:  # noqa: BLE001 — a no, said in the log
        logger.warning("could not resolve %s for %r: %s", PRIVILEGE, owner, exc)
        return False


# ── asking ───────────────────────────────────────────────────────────────────

def base_url(source: Dict[str, Any]) -> str:
    url = source["url"].rstrip("/")
    if source.get("kind") == "gcp":
        from src import telemetry_clouds as C
        return C.gcp_base(source)
    if source.get("kind") == "grafana":
        return f"{url}/api/datasources/proxy/uid/{source['datasource_uid']}"
    return url


def _credentials(source: Dict[str, Any]) -> Tuple[Dict[str, str], Any]:
    import httpx
    auth = source.get("auth") or "none"
    secret = source.get("secret") or ""
    if auth == "bearer" and secret:
        return {"Authorization": f"Bearer {secret}"}, None
    if auth == "basic" and secret:
        return {}, httpx.BasicAuth(source.get("username") or "", secret)
    return {}, None


async def request(source: Dict[str, Any], method: str, path: str, *,
                  params: Optional[Dict[str, Any]] = None, content: Optional[bytes] = None,
                  headers: Optional[Dict[str, str]] = None, signed: bool = True,
                  url: Optional[str] = None) -> Tuple[int, bytes]:
    """One read from `source`: (HTTP status, body), through the same outbound
    checks, address pinning, pacing and size cap for every kind. `signed`
    adds the source's own sign-in; a backend that signs another way passes
    its own header and False. `B2629`: Prometheus and the other backends
    (`src/telemetry_backends.py`) share this."""
    url = url or (base_url(source) + path)
    name = source.get("name") or "the source"
    sent, basic = _credentials(source) if signed else ({}, None)
    sent.update(headers or {})
    sent.setdefault("Accept", "application/json")
    status, body, _ = await send_pinned(
        name, method, url, headers=sent, auth=basic, params=params, content=content,
        authenticated=signed and (source.get("auth") or "none") != "none" or "Authorization" in sent)
    if len(body) > MAX_BODY_BYTES:
        raise TelemetryError(f"{name} answered with more than {MAX_BODY_BYTES // (1024 * 1024)} MB. "
                             "Narrow the query.")
    if status in (401, 403):
        raise TelemetryError(f"{name} refused the sign-in (HTTP {status}). "
                             "An admin checks the token or password in Settings → Telemetry.")
    return status, body


async def approved_addresses(name: str, url: str) -> List[Any]:
    """The addresses `url`'s host resolves to, once, if the outbound guard
    allows every one of them; `TelemetryError` with its reason if not."""
    from src.integrations import _validated_ips
    from src.url_safety import _default_resolver, check_outbound_url
    resolved: List[str] = []

    def _recording_resolver(host: str) -> List[str]:
        ips = _default_resolver(host)
        resolved[:] = ips
        return ips

    ok, reason = await asyncio.to_thread(
        check_outbound_url, url, block_private=False, resolver=_recording_resolver)
    if not ok:
        raise TelemetryError(f"{name}: the address was refused ({reason}).")
    pinned = _validated_ips(resolved)
    if not pinned:
        raise TelemetryError(f"{name}: the address did not resolve to a usable address.")
    return pinned


async def send_pinned(name: str, method: str, url: str, *, headers: Dict[str, str], auth: Any = None,
                      params: Optional[Dict[str, Any]] = None, content: Optional[bytes] = None,
                      authenticated: bool = False, ca_pem: Optional[str] = None,
                      ) -> Tuple[int, bytes, Dict[str, str]]:
    """One request to an address an admin gave: checked by the outbound guard,
    pinned to what the guard approved, paced. (status, body, headers). Shared
    by the sources read here and the audit trail sent out (`B2747`,
    `src/audit_forward.py`)."""
    import httpx
    from src import paced_http
    from src.networks import NetworkScopeViolation
    from src.pinned_transport import PinnedAsyncTransport
    from src.rate_limiter import OutboundRateLimited

    pinned = await approved_addresses(name, url)
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS,
                                     transport=PinnedAsyncTransport(pinned, ca_pem=ca_pem)) as client:
            response = await paced_http.request(
                method, url, client=client, authenticated=authenticated,
                params=params or None, headers=headers, auth=auth,
                **({"content": content} if content is not None else {}))
    except OutboundRateLimited as exc:
        raise TelemetryError(f"{name}: {exc}") from exc
    except NetworkScopeViolation as exc:
        raise TelemetryError(str(exc)) from exc
    except httpx.TimeoutException as exc:
        raise TelemetryError(f"{name} did not answer within {int(TIMEOUT_SECONDS)} seconds.") from exc
    except httpx.RequestError as exc:
        raise TelemetryError(f"{name} could not be reached: {exc.__class__.__name__}.") from exc
    return response.status_code, response.content or b"", dict(response.headers)


async def ask(source: Dict[str, Any], op: str, params: Optional[Dict[str, Any]] = None) -> Any:
    """GET one of `READ_PATHS` from `source`; the API's `data`, or
    `TelemetryError` with the source's own words when it said no."""
    if source.get("kind") not in PROMQL_KINDS:
        raise TelemetryError(f"{source.get('name') or 'The source'} is {source.get('kind')}, "
                             "not a Prometheus API; ask it with health, query or alerts.")
    name = source.get("name") or "the source"
    if source.get("kind") == "gcp":
        from src import telemetry_clouds as C
        token = await C.gcp_token(source)
        status, body = await request(source, "GET", READ_PATHS[op], params=params, signed=False,
                                     headers={"Authorization": f"Bearer {token}"})
    else:
        status, body = await request(source, "GET", READ_PATHS[op], params=params)
    try:
        payload = json.loads(body.decode("utf-8", "replace")) if body else {}
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        raise TelemetryError(f"{name} answered HTTP {status} with something that "
                             "is not the Prometheus API. Check the address (and, for Grafana, "
                             "the datasource uid).")
    if payload.get("status") != "success":
        said = payload.get("error") or payload.get("message") or f"HTTP {status}"
        kind = payload.get("errorType")
        raise TelemetryError(f"{name} said: {said}" + (f" ({kind})" if kind else ""))
    return payload.get("data")


async def test_source(source: Dict[str, Any]) -> str:
    """One sentence: what answered, or why nothing did."""
    if source.get("kind") not in PROMQL_KINDS:
        from src import telemetry_backends as B
        return await B.test(source)
    try:
        data = await ask(source, "buildinfo")
    except TelemetryError as exc:
        return str(exc)
    version = (data or {}).get("version") if isinstance(data, dict) else None
    return (f"{source.get('name')} answered" + (f": version {version}." if version else "."))


# ── what the model reads ─────────────────────────────────────────────────────

def _labels(metric: Dict[str, Any]) -> str:
    name = metric.get("__name__", "")
    rest = ", ".join(f'{k}="{v}"' for k, v in sorted(metric.items()) if k != "__name__")
    return f"{name}{{{rest}}}" if rest or not name else name


def _num(raw: Any) -> float:
    try:
        return float(raw)
    except (TypeError, ValueError):
        return math.nan


def _fmt(v: float) -> str:
    if math.isnan(v):
        return "NaN"
    if math.isinf(v):
        return "+Inf" if v > 0 else "-Inf"
    if v == int(v) and abs(v) < 1e15:
        return str(int(v))
    return f"{v:.4g}"


def _sort_key(v: float) -> float:
    return -math.inf if math.isnan(v) else v


def instant_text(data: Any, *, limit: int) -> str:
    rtype = (data or {}).get("resultType")
    result = (data or {}).get("result")
    if rtype in ("scalar", "string"):
        return f"{rtype}: {result[1] if isinstance(result, list) and len(result) > 1 else result}"
    if rtype != "vector" or not isinstance(result, list):
        return f"The answer was a {rtype or 'shape this tool does not read'}."
    if not result:
        return "No series matched."
    rows = [(_labels(r.get("metric") or {}), _num((r.get("value") or [None, None])[1]))
            for r in result]
    rows.sort(key=lambda r: _sort_key(r[1]), reverse=True)
    lines = [f"{len(rows)} series" + (f", the {limit} highest shown:" if len(rows) > limit else ":")]
    lines += [f"- {lab} = {_fmt(v)}" for lab, v in rows[:limit]]
    return "\n".join(lines)


def _p95(values: List[float]) -> float:
    ordered = sorted(values)
    if not ordered:
        return math.nan
    idx = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return ordered[idx]


def range_text(data: Any, *, step: int, start: float, end: float, limit: int,
               raw: bool = False, raw_points: int = 60) -> str:
    """Per series: min, max, mean, p95, last and the change across the window,
    worked out here so a small model reads facts, not points."""
    result = (data or {}).get("result")
    if (data or {}).get("resultType") != "matrix" or not isinstance(result, list):
        return "The answer was not a range of values."
    if not result:
        return "No series matched in that window."
    expected = max(1, int((end - start) // step) + 1)
    rows = []
    for r in result:
        pts = [(float(t), _num(v)) for t, v in (r.get("values") or [])]
        finite = [v for _, v in pts if not math.isnan(v) and not math.isinf(v)]
        rows.append((_labels(r.get("metric") or {}), pts, finite))
    rows.sort(key=lambda r: _sort_key(max(r[2]) if r[2] else math.nan), reverse=True)
    lines = [f"{len(rows)} series over {int((end - start) // 60)} minutes at a {step}s step"
             + (f", the {limit} with the highest peak shown:" if len(rows) > limit else ":")]
    for lab, pts, finite in rows[:limit]:
        if not finite:
            lines.append(f"- {lab}: no finite values")
            continue
        mean = sum(finite) / len(finite)
        change = finite[-1] - finite[0]
        gaps = max(0, expected - len(pts))
        lines.append(
            f"- {lab}: min {_fmt(min(finite))}, max {_fmt(max(finite))}, mean {_fmt(mean)}, "
            f"p95 {_fmt(_p95(finite))}, last {_fmt(finite[-1])}, change {'+' if change >= 0 else ''}"
            f"{_fmt(change)}" + (f", {gaps} missing steps" if gaps else ""))
        if raw:
            every = max(1, math.ceil(len(pts) / raw_points))
            sample = pts[::every]
            lines.append("  points: " + ", ".join(f"{int(t)}={_fmt(v)}" for t, v in sample))
    return "\n".join(lines)


def alerts_text(data: Any, *, limit: int) -> str:
    alerts = (data or {}).get("alerts") if isinstance(data, dict) else None
    if not isinstance(alerts, list):
        return "The source did not list alerts."
    if not alerts:
        return "No alerts are firing or pending."
    order = {"firing": 0, "pending": 1}
    alerts = sorted(alerts, key=lambda a: (order.get(a.get("state"), 2),
                                           str((a.get("labels") or {}).get("alertname"))))
    firing = sum(1 for a in alerts if a.get("state") == "firing")
    pending = sum(1 for a in alerts if a.get("state") == "pending")
    lines = [f"{firing} firing, {pending} pending" + (f"; the first {limit}:" if len(alerts) > limit else ":")]
    for a in alerts[:limit]:
        labels = dict(a.get("labels") or {})
        name = labels.pop("alertname", "(no name)")
        sev = labels.pop("severity", None)
        where = ", ".join(f"{k}={v}" for k, v in sorted(labels.items()))
        ann = a.get("annotations") or {}
        say = str(ann.get("summary") or ann.get("description") or "").strip().replace("\n", " ")
        lines.append(f"- [{a.get('state')}] {name}" + (f" ({sev})" if sev else "")
                     + (f" {where}" if where else "") + f", since {a.get('activeAt') or '?'}"
                     + (f": {say[:200]}" if say else ""))
    return "\n".join(lines)


def targets_text(data: Any, *, show_all: bool, limit: int) -> str:
    active = (data or {}).get("activeTargets") if isinstance(data, dict) else None
    if not isinstance(active, list):
        return "The source did not list scrape targets (a Grafana datasource may not pass them on)."
    if not active:
        return "No scrape targets."
    by_job: Dict[str, Dict[str, int]] = {}
    for t in active:
        job = str((t.get("labels") or {}).get("job") or t.get("scrapePool") or "?")
        counts = by_job.setdefault(job, {"up": 0, "down": 0, "unknown": 0})
        counts[t.get("health") if t.get("health") in counts else "unknown"] += 1
    down = [t for t in active if t.get("health") != "up"]
    lines = [f"{len(active)} targets, {len(active) - len(down)} up, {len(down)} not up."]
    for job, c in sorted(by_job.items()):
        lines.append(f"- job {job}: {c['up']} up, {c['down']} down"
                     + (f", {c['unknown']} unknown" if c["unknown"] else ""))
    shown = active if show_all else down
    if shown:
        lines.append("Targets" + (":" if show_all else " not up:"))
        for t in shown[:limit]:
            labels = t.get("labels") or {}
            err = str(t.get("lastError") or "").strip()
            lines.append(f"- [{t.get('health')}] {labels.get('job', '?')} {labels.get('instance', t.get('scrapeUrl', '?'))}"
                         f", last scrape {t.get('lastScrape') or '?'}" + (f": {err[:200]}" if err else ""))
        if len(shown) > limit:
            lines.append(f"… and {len(shown) - limit} more.")
    return "\n".join(lines)
