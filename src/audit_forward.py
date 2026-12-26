# SPDX-License-Identifier: AGPL-3.0-or-later
"""The audit trails, sent to a system the admin chose (`B2747`).

A hash chain shows that a row was changed. It cannot stop someone who can
write the whole database from recomputing it. A copy somewhere they cannot
write does, so every audit row can be sent on, with its hashes, as it is
written: sign-ins (`auth`), what admins changed (`admin_audit`), groups and
shares (`access_audit`), labeled chats (`label_audit`).

NOTHING IS SENT UNTIL AN ADMIN GIVES AN ADDRESS (`Law 16`), and there is no
address filled in. Five kinds of destination, which between them reach every
SIEM in common use:

  * `syslog` RFC 5424 over TLS, TCP or UDP, the message as JSON or CEF, each
    preceded by its length (RFC 5425, RFC 6587) or, for a server that reads
    lines, ended with a new line: Wazuh, Graylog, QRadar, ArcSight, rsyslog,
    syslog-ng, Security Onion, the Microsoft Sentinel forwarder;
  * `splunk` Splunk's HTTP Event Collector;
  * `elastic` Elasticsearch and OpenSearch, through `_bulk`;
  * `otlp` OpenTelemetry logs over HTTP (`/v1/logs`): any collector, Grafana
    Loki, the Datadog agent;
  * `webhook` a POST of JSON lines.

IN ORDER, AND NONE LOST. Each destination has a cursor per kind of row, kept
in the database. One copy of Pantheon (the duties lease) reads what is past
it, sends a batch, and moves it only when the far end took the batch. A
destination that is down is tried again, less and less often, up to every
five minutes, and rows wait in the database meanwhile: retention does not
remove a row that a destination still has to get (`sent_floor`). A stop
between the answer and the move sends that batch again. So a row can arrive
twice and never not at all; its `row_hash` says it is the same one, and
Elasticsearch is told to keep one.

A CURSOR PER KIND, because `events.id` is given when a row is written and seen
when it is committed. Within a kind one writer at a time holds the chain, so
ids are seen in order; between kinds they are not, and one cursor over all of
them could step past a row that had an earlier id and committed later.

WHAT "TOOK IT" MEANS. HTTP destinations answer. Syslog has no answer: over
TCP and TLS each batch is one connection, closed the clean way, and the far
end closing its side in turn is what says it read to the end. UDP says
nothing, ever, and the page says so.

TLS is Python's default context, which offers X25519MLKEM768 first
(`src/pq_tls.py`), against the usual authorities plus one the admin pastes in.
There is no switch that stops checking the certificate.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import socket
import ssl
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

from src.audit_chain import KINDS as ROW_KINDS
from src.audit_chain import AUTH, hashed_owner, payload_of

logger = logging.getLogger(__name__)

KINDS = ("syslog", "splunk", "elastic", "otlp", "webhook")
KIND_WORDS = {"syslog": "syslog", "splunk": "Splunk", "elastic": "Elasticsearch / OpenSearch",
              "otlp": "OpenTelemetry logs", "webhook": "HTTPS POST"}
TRANSPORTS = ("tls", "tcp", "udp")
FORMATS = ("json", "cef")
#: How a server on TCP or TLS tells one message from the next.
FRAMINGS = ("length", "lines")
#: The sign-ins each kind takes, its own first.
AUTHS = {"syslog": ("none",), "splunk": ("splunk",), "elastic": ("api_key", "basic", "none"),
         "otlp": ("none", "bearer", "basic"), "webhook": ("bearer", "none")}

MAX_DESTINATIONS = 10
MAX_NAME_CHARS = 60
BATCH_ROWS = 200
POLL_SECONDS = 5.0
FIRST_RETRY_SECONDS = 5.0
LAST_RETRY_SECONDS = 300.0
CONNECT_SECONDS = 10.0
CLOSE_SECONDS = 5.0

_INDEX = re.compile(r"^[a-z0-9][a-z0-9._-]{0,199}$")
_SOURCE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,62}$")


class ForwardError(Exception):
    """A sentence for the admin: why a destination was not saved, or what the
    far end said to a batch it did not take."""


# ── the store ────────────────────────────────────────────────────────────────

def _session():
    from core.database import SessionLocal
    return SessionLocal()


def _json(raw: Optional[str]) -> Dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except ValueError:
        value = {}
    return value if isinstance(value, dict) else {}


def _iso(ts) -> Optional[str]:
    return ts.isoformat() + "Z" if ts else None


def _public(row, *, waiting: Optional[int] = None) -> Dict[str, Any]:
    """Everything but the secret; only whether one is set."""
    return {"id": row.id, "name": row.name, "kind": row.kind, "address": row.address,
            "options": _json(row.options), "auth": row.auth or "none", "username": row.username or "",
            "has_secret": bool(row.secret), "enabled": bool(row.enabled),
            "sent_rows": int(row.sent_rows or 0), "last_sent_at": _iso(row.last_sent_at),
            "failing_since": _iso(row.failing_since), "last_error": row.last_error or "",
            "waiting": waiting}


def _with_secret(row) -> Dict[str, Any]:
    return {**_public(row), "secret": row.secret or "", "cursor": _json(row.cursor)}


def _pem(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if "PRIVATE KEY" in text:
        raise ForwardError("That is a private key. Paste the authority's certificate only.")
    try:
        ssl.create_default_context(cadata=text)
    except (ssl.SSLError, ValueError):
        raise ForwardError("That is not a certificate. Paste the PEM text, from -----BEGIN "
                           "CERTIFICATE----- to -----END CERTIFICATE-----.") from None
    return text + "\n"


def _host_port(raw: Any, transport: str) -> str:
    text = re.sub(r"^(tls|tcp|udp|syslog)://", "", str(raw or "").strip(), flags=re.IGNORECASE)
    if not text or any(c in text for c in "/@ ?#"):
        raise ForwardError("Give the log server as a host and a port, like siem.example.lan:6514.")
    default = 6514 if transport == "tls" else 514
    if text.count(":") > 1 and not text.startswith("["):
        text = f"[{text}]"     # a bare IPv6 address
    try:
        parts = urlsplit(f"//{text}")
        host, port = parts.hostname, default if parts.port is None else parts.port
    except ValueError:
        host, port = None, 0
    if not host or not 1 <= port <= 65535:
        raise ForwardError("Give the log server as a host and a port, like siem.example.lan:6514.")
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def _url(raw: Any, ending: str = "") -> str:
    text = str(raw or "").strip().rstrip("/")
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ForwardError("The address starts with https:// (or http://) and names a host.")
    if parts.username or parts.password:
        raise ForwardError("Put the user name and password in the sign-in fields, not in the address.")
    if parts.query or parts.fragment:
        raise ForwardError("Leave out the ? or # part of the address.")
    return text if not ending or parts.path.endswith(ending) else text + ending


def validate(data: Dict[str, Any], *, existing: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """A cleaned destination, or `ForwardError` with the sentence that says why
    not. On an edit a blank secret keeps the stored one."""
    old = existing or {}

    def given(key: str, fallback: Any = "") -> Any:
        return data[key] if key in data else old.get(key, fallback)

    name = str(given("name") or "").strip()
    if not name or len(name) > MAX_NAME_CHARS:
        raise ForwardError(f"Give it a name of 1 to {MAX_NAME_CHARS} characters.")
    kind = str(given("kind") or "syslog").strip().lower()
    if kind not in KINDS:
        raise ForwardError(f"The kind is one of {', '.join(KINDS)}.")
    asked = dict(old.get("options") or {}) if old.get("kind") == kind else {}
    if isinstance(data.get("options"), dict):
        asked.update(data["options"])
    options: Dict[str, Any] = {}
    source = str(asked.get("source") or "").strip()
    if source and not _SOURCE.match(source):
        raise ForwardError("The name this Pantheon sends as has letters, digits, dots and dashes only.")
    if source:
        options["source"] = source

    if kind == "syslog":
        transport = str(asked.get("transport") or "tls").lower()
        fmt = str(asked.get("format") or "json").lower()
        if transport not in TRANSPORTS or fmt not in FORMATS:
            raise ForwardError("Syslog goes over tls, tcp or udp, as json or cef.")
        framing = str(asked.get("framing") or "length").lower()
        if framing not in FRAMINGS:
            raise ForwardError("Each message is told from the next by its length or by a new line.")
        options.update(transport=transport, format=fmt, framing=framing)
        address = _host_port(given("address"), transport)
        encrypted = transport == "tls"
    else:
        address = _url(given("address"), "/v1/logs" if kind == "otlp" else "")
        encrypted = address.startswith("https://")
    if kind == "elastic":
        index = str(asked.get("index") or "pantheon-audit").strip()
        if not _INDEX.match(index):
            raise ForwardError("An index name is lower case, with no spaces, like pantheon-audit.")
        options["index"] = index
    if kind == "splunk" and str(asked.get("index") or "").strip():
        index = str(asked["index"]).strip()
        if not _INDEX.match(index):
            raise ForwardError("A Splunk index name is lower case, with no spaces.")
        options["index"] = index
    ca = _pem(asked.get("ca_pem"))
    if ca and encrypted:
        options["ca_pem"] = ca

    auth = str(given("auth") or "").strip().lower()
    if auth not in AUTHS[kind]:
        auth = AUTHS[kind][0]
    username = str(given("username") or "").strip() if auth == "basic" else ""
    if auth == "basic" and not username:
        raise ForwardError("Give the user name to sign in with.")
    secret = "" if data.get("secret") is None else str(data["secret"]).strip()
    moved = bool(old) and (old.get("address") != address or old.get("kind") != kind)
    keeps = bool(old.get("has_secret")) and not secret and old.get("auth") == auth and not moved
    if auth != "none" and not secret and not keeps:
        what = {"splunk": "the HTTP Event Collector's token", "api_key": "the API key",
                "bearer": "the token", "basic": "the password"}[auth]
        raise ForwardError(f"Give {what}." + (" The address changed, so the one stored is not sent to it."
                                              if moved and old.get("has_secret") else ""))
    enabled = given("enabled", True)
    return {"name": name, "kind": kind, "address": address, "options": options, "auth": auth,
            "username": username or None, "secret": secret or None if auth != "none" else None,
            "keeps_secret": keeps, "enabled": bool(enabled), "encrypted": encrypted}


def _newest(db) -> Dict[str, int]:
    from sqlalchemy import func
    from core.database import Event
    rows = (db.query(Event.kind, func.max(Event.id)).filter(Event.kind.in_(ROW_KINDS))
            .group_by(Event.kind).all())
    return {kind: int(top) for kind, top in rows}


def _waiting(db, cursor: Dict[str, Any]) -> int:
    from sqlalchemy import and_, func, or_
    from core.database import Event
    return int(db.query(func.count(Event.id)).filter(or_(*[
        and_(Event.kind == k, Event.id > int(cursor.get(k) or 0)) for k in ROW_KINDS])).scalar() or 0)


def list_destinations() -> List[Dict[str, Any]]:
    """Every destination, with how many rows it still has to get."""
    from core.database import AuditDestination
    db = _session()
    try:
        return [_public(r, waiting=_waiting(db, _json(r.cursor)) if r.enabled else None)
                for r in db.query(AuditDestination).order_by(AuditDestination.name).all()]
    finally:
        db.close()


def load(destination_id: str) -> Optional[Dict[str, Any]]:
    """One destination with its secret, for sending."""
    from core.database import AuditDestination
    db = _session()
    try:
        row = db.query(AuditDestination).filter(AuditDestination.id == destination_id).first()
        return _with_secret(row) if row is not None else None
    finally:
        db.close()


def save(data: Dict[str, Any], destination_id: Optional[str] = None) -> Dict[str, Any]:
    """Add one, or change one. `data["start"]` is `all` (everything kept, the
    default for a new one) or `now` (only what is recorded from here on); on
    an edit, giving it starts over from there."""
    from core.database import AuditDestination
    db = _session()
    try:
        row = None
        if destination_id:
            row = db.query(AuditDestination).filter(AuditDestination.id == destination_id).first()
            if row is None:
                raise ForwardError("That destination is not here any more.")
        elif db.query(AuditDestination).count() >= MAX_DESTINATIONS:
            raise ForwardError(f"{MAX_DESTINATIONS} destinations is the most Pantheon sends to.")
        clean = validate(data, existing=_public(row) if row is not None else None)
        clash = db.query(AuditDestination).filter(AuditDestination.name == clean["name"]).first()
        if clash is not None and (row is None or clash.id != row.id):
            raise ForwardError(f"A destination is already called “{clean['name']}”.")
        start = str(data.get("start") or ("" if row is not None else "all"))
        if row is None:
            row = AuditDestination(id=uuid.uuid4().hex, sent_rows=0)
            db.add(row)
        row.name, row.kind, row.address = clean["name"], clean["kind"], clean["address"]
        row.options = json.dumps(clean["options"], sort_keys=True)
        row.auth, row.username = clean["auth"], clean["username"]
        if not clean["keeps_secret"]:
            row.secret = clean["secret"]
        row.enabled = clean["enabled"]
        if start:
            row.cursor = json.dumps({} if start == "all" else _newest(db), sort_keys=True)
        # What it said before may be what was just fixed.
        row.failing_since = None
        row.last_error = None
        db.commit()
        db.refresh(row)
        out = _public(row, waiting=_waiting(db, _json(row.cursor)) if row.enabled else None)
    finally:
        db.close()
    _backoff.pop(out["id"], None)
    return out


def delete(destination_id: str) -> Optional[str]:
    """Forget one and its credential. Its name, or None if it was not there."""
    from core.database import AuditDestination
    db = _session()
    try:
        row = db.query(AuditDestination).filter(AuditDestination.id == destination_id).first()
        if row is None:
            return None
        name = row.name
        db.delete(row)
        db.commit()
    finally:
        db.close()
    _backoff.pop(destination_id, None)
    return name


def sent_floor(kind: str) -> Optional[int]:
    """The newest row of `kind` that every destination that is on already has,
    or None when none is on: what retention may not go past."""
    from sqlalchemy.exc import OperationalError, ProgrammingError
    from core.database import AuditDestination
    db = _session()
    try:
        rows = db.query(AuditDestination.cursor).filter(AuditDestination.enabled.is_(True)).all()
    except (OperationalError, ProgrammingError):   # a database from before this table
        return None
    finally:
        db.close()
    return min((int(_json(c).get(kind) or 0) for (c,) in rows), default=None)


# ── what is sent ─────────────────────────────────────────────────────────────

def _version() -> str:
    try:
        from src.constants import APP_VERSION
        return str(APP_VERSION)
    except Exception:  # noqa: BLE001 — a record without a version is still a record
        return ""


def record(ev) -> Dict[str, Any]:
    """One audit row as it is sent. `time`, `owner`, `session_id` and `payload`
    are exactly what `row_hash` was made from, so the copy can be checked on
    its own (`scripts/verify_audit_copy.py`); the rest is the same facts
    where a SIEM's search looks for them."""
    from src.events import names_in
    d = _json(ev.detail)
    who = names_in(ev.kind, ev, d)
    erased = "erased" in d
    out = {
        "product": "Pantheon", "version": _version(),
        "id": ev.id, "time": _iso(ev.ts), "kind": ev.kind, "action": ev.name or "",
        "outcome": ev.outcome or "ok", "actor": who["actor"], "subject": who["subject"],
        "ip": (who["detail"] or {}).get("ip"),
        "owner": None if erased else hashed_owner(ev.owner, d), "session_id": ev.session_id,
        "payload": None if erased else payload_of(ev.kind, ev.name, ev.outcome, d),
        "prev_hash": d.get("prev_hash"), "row_hash": d.get("row_hash"),
    }
    if erased:
        out["erased"] = d["erased"]
    elif ev.kind == AUTH and not d.get("row_hash"):
        out["unchained"] = True   # written before the trail was a chain
    return out


def test_record() -> Dict[str, Any]:
    from core.database import utcnow_naive
    return {"product": "Pantheon", "version": _version(), "id": 0, "time": _iso(utcnow_naive()),
            "kind": "test", "action": "forwarding_test", "outcome": "ok", "actor": "system",
            "subject": None, "ip": None, "owner": None, "session_id": None,
            "payload": {"note": "A test from Settings, Audit trail. No audit row was sent."},
            "prev_hash": None, "row_hash": None}


def _failed(rec: Dict[str, Any]) -> bool:
    return rec["outcome"] != "ok"


def next_batch(destination: Dict[str, Any], limit: int = BATCH_ROWS
               ) -> Tuple[List[Dict[str, Any]], Dict[str, int]]:
    """(rows past the cursor, oldest first; the cursor once they are taken)."""
    from sqlalchemy import func
    from core.database import Event
    cursor = {k: int(destination["cursor"].get(k) or 0) for k in ROW_KINDS}
    db = _session()
    try:
        top = int(db.query(func.max(Event.id)).scalar() or 0)
        found: List[Any] = []
        for kind in ROW_KINDS:
            if cursor[kind] > top:
                # The table was emptied or restored and counts from lower down
                # again. Sending twice is harmless; skipping is not.
                cursor[kind] = 0
            found += (db.query(Event).filter(Event.kind == kind, Event.id > cursor[kind])
                      .order_by(Event.id.asc()).limit(limit).all())
        found.sort(key=lambda ev: ev.id)
        found = found[:limit]
        for ev in found:
            cursor[ev.kind] = ev.id
        return [record(ev) for ev in found], cursor
    finally:
        db.close()


def _taken(destination_id: str, cursor: Dict[str, int], count: int) -> None:
    from core.database import AuditDestination, utcnow_naive
    db = _session()
    try:
        db.query(AuditDestination).filter(AuditDestination.id == destination_id).update({
            "cursor": json.dumps(cursor, sort_keys=True), "last_sent_at": utcnow_naive(),
            "sent_rows": AuditDestination.sent_rows + count, "failing_since": None, "last_error": None,
        }, synchronize_session=False)
        db.commit()
    finally:
        db.close()


def _not_taken(destination_id: str, why: str) -> None:
    from core.database import AuditDestination, utcnow_naive
    db = _session()
    try:
        row = db.query(AuditDestination).filter(AuditDestination.id == destination_id).first()
        if row is not None:
            row.failing_since = row.failing_since or utcnow_naive()
            row.last_error = why[:500]
            db.commit()
    finally:
        db.close()


# ── the wire: HTTP ───────────────────────────────────────────────────────────

def _source_name(destination: Dict[str, Any]) -> str:
    given = (destination.get("options") or {}).get("source")
    if given:
        return str(given)
    try:
        from src.settings import get_setting
        host = urlsplit(str(get_setting("app_public_url", "") or "")).hostname
    except Exception:  # noqa: BLE001 — a plain name is still a name
        host = None
    return host or "pantheon"


def _ms(rec: Dict[str, Any]) -> int:
    from datetime import datetime
    return int(datetime.fromisoformat(rec["time"].replace("Z", "+00:00")).timestamp() * 1000)


def splunk_body(records: List[Dict[str, Any]], source: str, index: Optional[str]) -> bytes:
    out = []
    for rec in records:
        event: Dict[str, Any] = {"time": _ms(rec) / 1000, "host": source, "source": "pantheon",
                                 "sourcetype": "pantheon:audit", "event": rec}
        if index:
            event["index"] = index
        out.append(json.dumps(event))
    return "\n".join(out).encode()


def elastic_body(records: List[Dict[str, Any]], source: str, index: str) -> bytes:
    """`_bulk` lines. The row's hash is the document's id and `create` refuses
    a second one, so a batch sent twice is one copy. `payload` goes as text:
    its values change type from one action to the next, which an index refuses."""
    lines = []
    for rec in records:
        doc = {
            "@timestamp": rec["time"],
            "event": {"kind": "event", "dataset": "pantheon.audit", "action": rec["action"],
                      "id": str(rec["id"]), "outcome": "failure" if _failed(rec) else "success"},
            "host": {"name": source}, "observer": {"product": "Pantheon", "version": rec["version"]},
            "pantheon": {**{k: v for k, v in rec.items() if k not in ("product", "version", "payload")},
                         "payload": json.dumps(rec["payload"], sort_keys=True)},
        }
        if rec["actor"]:
            doc["user"] = {"name": rec["actor"]}
        if rec["ip"]:
            doc["source"] = {"address": rec["ip"]}
        op: Dict[str, Any] = {"_index": index}
        if rec["row_hash"]:
            op["_id"] = rec["row_hash"]
        elif rec["id"]:
            op["_id"] = f"{source}-{rec['id']}-{_ms(rec)}"
        lines += [json.dumps({"create": op}), json.dumps(doc)]
    return ("\n".join(lines) + "\n").encode()


def otlp_body(records: List[Dict[str, Any]], source: str) -> bytes:
    def attr(key: str, value: Any) -> Dict[str, Any]:
        return {"key": key, "value": {"stringValue": str(value)}}

    logs = []
    for rec in records:
        ns = str(_ms(rec) * 1_000_000)   # uint64, so a string (`src/otlp_export.py`)
        attrs = [attr("event.name", f"pantheon.{rec['kind']}")]
        attrs += [attr(f"pantheon.{k}", rec[k]) for k in
                  ("id", "kind", "action", "outcome", "actor", "subject", "ip", "prev_hash", "row_hash")
                  if rec.get(k) is not None]
        logs.append({"timeUnixNano": ns, "observedTimeUnixNano": ns,
                     "severityNumber": 13 if _failed(rec) else 9,
                     "severityText": "WARN" if _failed(rec) else "INFO",
                     "body": {"stringValue": json.dumps(rec, sort_keys=True)}, "attributes": attrs})
    return json.dumps({"resourceLogs": [{
        "resource": {"attributes": [attr("service.name", "pantheon"), attr("host.name", source),
                                    attr("service.version", _version())]},
        "scopeLogs": [{"scope": {"name": "pantheon.audit"}, "logRecords": logs}]}]}).encode()


def _said(status: int, body: bytes, secret: str) -> str:
    """What the far end answered, short, on one line, and never our own token
    echoed back."""
    text = " ".join(body[:2000].decode("utf-8", "replace").split())
    if secret:
        text = text.replace(secret, "…")
    return f"HTTP {status}" + (f": {text[:300]}" if text else "")


async def _http(destination: Dict[str, Any], method: str, url: str, content: Optional[bytes],
                content_type: str, headers: Optional[Dict[str, str]] = None) -> Tuple[int, bytes]:
    import httpx
    from src import telemetry_sources as T
    secret = destination.get("secret") or ""
    auth = destination.get("auth") or "none"
    sent = {"Content-Type": content_type, "Accept": "application/json", **(headers or {})}
    basic = None
    if auth == "basic":
        basic = httpx.BasicAuth(destination.get("username") or "", secret)
    elif auth != "none":
        sent["Authorization"] = {"splunk": "Splunk ", "api_key": "ApiKey ", "bearer": "Bearer "}[auth] + secret
    try:
        status, body, _ = await T.send_pinned(
            destination["name"], method, url, headers=sent, auth=basic, content=content,
            authenticated=auth != "none", ca_pem=destination["options"].get("ca_pem"))
    except T.TelemetryError as exc:
        why = str(exc.__cause__ or "").strip()
        raise ForwardError(f"{exc}" + (f" ({why[:200]})" if why and why not in str(exc) else "")) from exc
    return status, body


def _answer(body: bytes) -> Dict[str, Any]:
    try:
        value = json.loads(body.decode("utf-8", "replace") or "{}")
    except ValueError:
        value = None
    return value if isinstance(value, dict) else {}


async def _send_splunk(d: Dict[str, Any], records: List[Dict[str, Any]]) -> str:
    base = re.sub(r"/services/collector(/.*)?$", "", d["address"])
    # A collector with indexer acknowledgment on needs a channel and answers
    # with an id to ask about; one without it ignores both.
    channel = {"X-Splunk-Request-Channel": str(uuid.uuid5(uuid.NAMESPACE_URL, f"pantheon:{d['id']}"))}
    status, body = await _http(d, "POST", f"{base}/services/collector/event",
                               splunk_body(records, _source_name(d), d["options"].get("index")),
                               "application/json", channel)
    said = _said(status, body, d["secret"])
    if status != 200 or _answer(body).get("code", 0) != 0:
        raise ForwardError(f"{d['name']} did not take it. It answered {said}")
    ack = _answer(body).get("ackId")
    if ack is None:
        return said
    for _ in range(10):
        status, body = await _http(d, "POST", f"{base}/services/collector/ack",
                                   json.dumps({"acks": [ack]}).encode(), "application/json", channel)
        if status == 200 and (_answer(body).get("acks") or {}).get(str(ack)) is True:
            return f"{said}, and the indexer has it"
        await asyncio.sleep(1.0)
    raise ForwardError(f"{d['name']} took it and its indexer has not confirmed it yet, so it is sent again.")


async def _send_elastic(d: Dict[str, Any], records: List[Dict[str, Any]]) -> str:
    base = re.sub(r"/_bulk$", "", d["address"])
    status, body = await _http(d, "POST", f"{base}/_bulk",
                               elastic_body(records, _source_name(d), d["options"]["index"]),
                               "application/x-ndjson")
    answer = _answer(body)
    if status not in (200, 201) or "items" not in answer:
        raise ForwardError(f"{d['name']} did not take it. It answered {_said(status, body, d['secret'])}")
    already = 0
    for item in answer["items"]:
        got = (item or {}).get("create") or {}
        if got.get("status") == 409:      # sent before and kept
            already += 1
        elif int(got.get("status") or 500) >= 300:
            error = got.get("error") or {}
            reason = error.get("reason") if isinstance(error, dict) else error
            raise ForwardError(f"{d['name']} refused a row: {str(reason or got)[:300]}")
    return (f"HTTP {status}: {len(records) - already} written to {d['options']['index']}"
            + (f", {already} already there" if already else ""))


async def _send_otlp(d: Dict[str, Any], records: List[Dict[str, Any]]) -> str:
    status, body = await _http(d, "POST", d["address"], otlp_body(records, _source_name(d)),
                               "application/json")
    said = _said(status, body, d["secret"])
    partial = _answer(body).get("partialSuccess") or {}
    if not 200 <= status < 300 or int(partial.get("rejectedLogRecords") or 0) > 0:
        raise ForwardError(f"{d['name']} did not take it. It answered {said}")
    return said


async def _send_webhook(d: Dict[str, Any], records: List[Dict[str, Any]]) -> str:
    body_out = "".join(json.dumps(rec) + "\n" for rec in records).encode()
    status, body = await _http(d, "POST", d["address"], body_out, "application/x-ndjson")
    said = _said(status, body, d["secret"])
    if not 200 <= status < 300:
        raise ForwardError(f"{d['name']} did not take it. It answered {said}")
    return said


# ── the wire: syslog ─────────────────────────────────────────────────────────

def _cef_header(value: Any) -> str:
    return str(value or "").replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ").replace("\r", " ")


def _cef_value(value: Any) -> str:
    return (str(value).replace("\\", "\\\\").replace("=", "\\=")
            .replace("\r", "").replace("\n", "\\n"))


def cef(rec: Dict[str, Any]) -> str:
    """ArcSight's Common Event Format, with the hashes in custom strings."""
    fields = [("rt", _ms(rec)), ("externalId", rec["id"]), ("cat", rec["kind"]), ("act", rec["action"]),
              ("outcome", "failure" if _failed(rec) else "success"), ("suser", rec["actor"]),
              ("duser", rec["subject"]), ("src", rec["ip"]),
              ("cs1Label", "rowHash"), ("cs1", rec["row_hash"]),
              ("cs2Label", "prevHash"), ("cs2", rec["prev_hash"]),
              ("msg", json.dumps(rec["payload"], sort_keys=True))]
    ext = " ".join(f"{k}={_cef_value(v)}" for k, v in fields if v not in (None, ""))
    head = "|".join(_cef_header(v) for v in ("Pantheon", "Pantheon", rec["version"] or "0", rec["kind"],
                                             rec["action"], 6 if _failed(rec) else 3))
    return f"CEF:0|{head}|{ext}"


def syslog_message(rec: Dict[str, Any], source: str, fmt: str) -> bytes:
    """RFC 5424, facility 13 (log audit), warning for anything not `ok`. No
    byte order mark: JSON goes as ASCII, and collectors stumble on one."""
    pri = 13 * 8 + (4 if _failed(rec) else 6)
    text = cef(rec) if fmt == "cef" else json.dumps(rec, sort_keys=True)
    return f"<{pri}>1 {rec['time']} {source} Pantheon - {rec['kind']} - {text}".encode()


def _acknowledged(sock: socket.socket) -> bool:
    """Whether the far machine's TCP has everything that was sent (Linux says)."""
    try:
        import fcntl
        import struct
        SIOCOUTQ = 0x5411
        return struct.unpack("i", fcntl.ioctl(sock.fileno(), SIOCOUTQ, b"\0" * 4))[0] == 0
    except (ImportError, OSError):
        return False


def _closed_clean(sock: socket.socket) -> str:
    """End the connection the clean way and wait for the far end to end its
    side, which it does once it has read everything. What that showed, in
    words; `ForwardError` if it cut the connection instead."""
    sock.settimeout(CLOSE_SECONDS)
    tls = isinstance(sock, ssl.SSLSocket)
    try:
        if tls:
            sock.unwrap()
        else:
            sock.shutdown(socket.SHUT_WR)
            while sock.recv(4096):
                pass
        return "read it to the end"
    except (ConnectionResetError, BrokenPipeError) as exc:
        raise ForwardError(f"it cut the connection before reading everything ({exc.strerror or exc})") from exc
    except TimeoutError:
        if _acknowledged(sock):
            return "received it"
        raise ForwardError(f"it did not finish reading within {int(CLOSE_SECONDS)} seconds") from None
    except (ssl.SSLError, OSError) as exc:
        # It closed its side without TLS's own goodbye. Its socket had nothing
        # unread, or this would have been a reset.
        if isinstance(exc, (ssl.SSLEOFError, ssl.SSLZeroReturnError, ssl.SSLSyscallError)) or not exc.errno:
            return "read it to the end"
        raise ForwardError(f"the connection broke while closing ({exc})") from exc


def _connected(addresses: List[Any], port: int, kind: int) -> socket.socket:
    """A socket to the first approved address that answers, within one budget."""
    deadline = time.monotonic() + CONNECT_SECONDS
    last: Optional[OSError] = None
    for ip in addresses:
        family = socket.AF_INET6 if ip.version == 6 else socket.AF_INET
        sock = socket.socket(family, kind)
        try:
            sock.settimeout(max(0.1, deadline - time.monotonic()))
            sock.connect((str(ip), port))
            return sock
        except OSError as exc:
            sock.close()
            last = exc
    raise last or OSError("no address to connect to")


def _framed(messages: List[bytes], framing: str) -> bytes:
    """One stream of them. Neither JSON nor CEF as written here holds a new
    line, so ending with one is safe."""
    if framing == "lines":
        return b"".join(m + b"\n" for m in messages)
    return b"".join(b"%d " % len(m) + m for m in messages)


def _syslog_write(host: str, port: int, addresses: List[Any], transport: str,
                  messages: List[bytes], ca_pem: Optional[str], framing: str) -> str:
    """Send, in a worker thread. What the far end showed, in words."""
    from src.pinned_transport import pinned_trust
    if transport == "udp":
        sock = _connected(addresses, port, socket.SOCK_DGRAM)
        with sock:
            for message in messages:
                sock.send(message)
                # Nothing slows a UDP sender down but itself: a burst of 500
                # lost a fifth of them in a real rsyslog's socket buffer.
                time.sleep(0.002)
            # A closed port answers with an ICMP error, which the next call sees.
            sock.settimeout(0.3)
            try:
                sock.recv(1)
            except TimeoutError:
                pass   # silence is what an open port answers
        return "UDP says nothing back, so this shows only that it was sent"
    raw = _connected(addresses, port, socket.SOCK_STREAM)
    sock: socket.socket = raw
    try:
        over = "TCP, not encrypted"
        if transport == "tls":
            sock = pinned_trust(ca_pem).wrap_socket(raw, server_hostname=host)
            group = getattr(sock, "group", None)
            over = f"{sock.version()}" + (f" with {group()}" if callable(group) and group() else "")
        sock.sendall(_framed(messages, framing))
        return f"it {_closed_clean(sock)}, over {over}"
    finally:
        sock.close()


async def _send_syslog(d: Dict[str, Any], records: List[Dict[str, Any]]) -> str:
    from src import telemetry_sources as T
    parts = urlsplit(f"//{d['address']}")
    host, port = str(parts.hostname), int(parts.port or 6514)
    shown = f"[{host}]" if ":" in host else host
    try:
        addresses = await T.approved_addresses(d["name"], f"https://{shown}:{port}/")
    except T.TelemetryError as exc:
        raise ForwardError(str(exc)) from exc
    source, fmt = _source_name(d), d["options"]["format"]
    messages = [syslog_message(rec, source, fmt) for rec in records]
    try:
        return await asyncio.to_thread(_syslog_write, host, port, addresses, d["options"]["transport"],
                                       messages, d["options"].get("ca_pem"),
                                       d["options"].get("framing") or "length")
    except ForwardError as exc:
        raise ForwardError(f"{d['name']} did not take it: {exc}") from exc
    except ssl.SSLCertVerificationError as exc:
        raise ForwardError(f"{d['name']}'s certificate was not accepted: {exc.verify_message}. If it is "
                           "signed by your own authority, paste that authority's certificate.") from exc
    except OSError as exc:
        raise ForwardError(f"{d['name']} could not be reached at {d['address']}: "
                           f"{exc.strerror or exc}") from exc


_SENDERS: Dict[str, Callable[..., Any]] = {
    "syslog": _send_syslog, "splunk": _send_splunk, "elastic": _send_elastic,
    "otlp": _send_otlp, "webhook": _send_webhook}


async def deliver(destination: Dict[str, Any], records: List[Dict[str, Any]]) -> str:
    """Send `records` in one go. What the far end said, or `ForwardError`."""
    return await _SENDERS[destination["kind"]](destination, records)


async def test(data: Dict[str, Any], destination_id: Optional[str] = None) -> Dict[str, Any]:
    """Send one test event, to a saved destination or to one as it is typed,
    and say what came back. Never an audit row, and the cursor stays."""
    existing = await asyncio.to_thread(load, destination_id) if destination_id else None
    if destination_id and existing is None:
        raise ForwardError("That destination is not here any more.")
    clean = await asyncio.to_thread(lambda: validate(data, existing=existing))
    if clean["keeps_secret"]:
        clean["secret"] = (existing or {}).get("secret")
    clean.update(id=destination_id or "test", secret=clean["secret"] or "", username=clean["username"] or "")
    try:
        said = await deliver(clean, [test_record()])
    except ForwardError as exc:
        return {"ok": False, "sentence": str(exc)}
    return {"ok": True, "sentence": f"Sent a test event to {clean['name']}: {said}."}


# ── the duty ─────────────────────────────────────────────────────────────────

#: destination id -> (times it failed in a row, when to try again). A restart
#: forgets it and tries at once.
_backoff: Dict[str, Tuple[int, float]] = {}


def retry_after(failures: int) -> float:
    """5 s, 10 s, 20 s … up to five minutes."""
    return min(LAST_RETRY_SECONDS, FIRST_RETRY_SECONDS * 2 ** min(max(0, failures - 1), 16))


def _enabled() -> List[Dict[str, Any]]:
    from core.database import AuditDestination
    db = _session()
    try:
        return [_with_secret(r) for r in db.query(AuditDestination)
                .filter(AuditDestination.enabled.is_(True)).order_by(AuditDestination.name).all()]
    finally:
        db.close()


async def send_waiting(destination: Dict[str, Any], *, batches: int = 50) -> int:
    """Send what one destination has not had, batch by batch, until there is
    none left, it refuses one, or `batches` went. How many rows it took."""
    from src.jitter import jittered
    did = destination["id"]
    taken = 0
    for _ in range(batches):
        rows, cursor = await asyncio.to_thread(next_batch, destination)
        if not rows:
            break
        try:
            await deliver(destination, rows)
        except ForwardError as exc:
            failures = _backoff.get(did, (0, 0.0))[0] + 1
            _backoff[did] = (failures, time.monotonic() + jittered(retry_after(failures)))
            if failures == 1:
                logger.warning("Audit forwarding: %s", exc)
            await asyncio.to_thread(_not_taken, did, str(exc))
            return taken
        await asyncio.to_thread(_taken, did, cursor, len(rows))
        _backoff.pop(did, None)
        destination["cursor"] = cursor
        taken += len(rows)
    return taken


async def forward_once() -> int:
    """One round over every destination that is on and not backing off. They
    go side by side, so one that hangs does not hold up another."""
    now = time.monotonic()
    due = [d for d in await asyncio.to_thread(_enabled) if _backoff.get(d["id"], (0, 0.0))[1] <= now]

    async def one(destination: Dict[str, Any]) -> int:
        try:
            return await send_waiting(destination)
        except Exception as exc:  # noqa: BLE001 — a fault in one stays with that one, and is shown
            logger.warning("Audit forwarding to %s failed", destination["name"], exc_info=True)
            failures = _backoff.get(destination["id"], (0, 0.0))[0] + 1
            _backoff[destination["id"]] = (failures, time.monotonic() + retry_after(failures))
            await asyncio.to_thread(_not_taken, destination["id"], f"{type(exc).__name__}: {exc}")
            return 0

    return sum(await asyncio.gather(*[one(d) for d in due]))


async def forward_loop() -> None:
    """The duty: one copy runs it (`src/leader.py`). With no destination on, a
    round is one small query."""
    from src.jitter import sleep_jittered
    while True:
        await sleep_jittered(POLL_SECONDS)
        try:
            await forward_once()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — one bad round never ends the duty
            logger.warning("Audit forwarding round failed", exc_info=True)
