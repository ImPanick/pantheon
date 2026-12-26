# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2747`: the audit trail is sent to the system an admin chose, in order and
with none lost.

Real receivers on this machine: a syslog server on TLS with its own
certificate authority, on TCP and on UDP, and an HTTP server that refuses,
breaks and comes back. Nothing of the sender is stubbed.
"""
from __future__ import annotations

import asyncio
import datetime
import http.server
import ipaddress
import json
import socket
import socketserver
import ssl
import threading
from datetime import timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import core.database as cdb
from src import audit_chain, audit_forward as fwd, events


# ── receivers ───────────────────────────────────────────────────────────────

def _certificates(folder, host="127.0.0.1"):
    """A throwaway authority and a server certificate it signed."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID
    now = datetime.datetime.now(datetime.timezone.utc)

    def name(cn):
        return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])

    def build(subject, issuer, public, signer, ca):
        b = (x509.CertificateBuilder().subject_name(name(subject)).issuer_name(name(issuer))
             .public_key(public).serial_number(x509.random_serial_number())
             .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=2))
             .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True))
        if ca:
            b = b.add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False),
                                critical=True)
            b = b.add_extension(x509.SubjectKeyIdentifier.from_public_key(public), critical=False)
        else:
            b = b.add_extension(x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address(host)), x509.DNSName("siem.example.lan")]), critical=False)
            b = b.add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()),
                                critical=False)
        return b.sign(signer, hashes.SHA256())

    ca_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    ca = build("Example Lan CA", "Example Lan CA", ca_key.public_key(), ca_key, True)
    cert = build("siem", "Example Lan CA", key.public_key(), ca_key, False)
    pem = serialization.Encoding.PEM
    (folder / "server.pem").write_bytes(
        cert.public_bytes(pem) + key.private_bytes(pem, serialization.PrivateFormat.PKCS8,
                                                   serialization.NoEncryption()))
    return ca.public_bytes(pem).decode(), str(folder / "server.pem")


class SyslogServer(socketserver.ThreadingTCPServer):
    """RFC 6587 octet counting, over TLS when given a certificate."""
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, cert=None, port=0):
        self.messages = []
        self.cut_after = None      # hang up after this many messages, once
        self.context = None
        if cert:
            self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self.context.load_cert_chain(cert)
        super().__init__(("127.0.0.1", port), _SyslogHandler)
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    @property
    def port(self):
        return self.server_address[1]

    def stop(self):
        self.shutdown()
        self.server_close()

    def handle_error(self, request, client_address):
        pass

    def rows(self):
        out = []
        for m in self.messages:
            head, _, body = m.partition(b" - {")
            assert head.startswith(b"<"), m[:80]
            out.append(json.loads(b"{" + body))
        return out


class _SyslogHandler(socketserver.BaseRequestHandler):
    def handle(self):
        sock = self.request
        if self.server.context:
            sock = self.server.context.wrap_socket(sock, server_side=True)
        f = sock.makefile("rb")
        while True:
            size = b""
            while (c := f.read(1)) not in (b" ", b""):
                size += c
            if not size:
                break
            self.server.messages.append(f.read(int(size)))
            if self.server.cut_after is not None and len(self.server.messages) >= self.server.cut_after:
                self.server.cut_after = None
                # Closing with data unread resets the connection.
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, b"\1\0\0\0\0\0\0\0")
                sock.close()
                return
        if self.server.context:
            sock.unwrap()
        sock.close()


class HttpServer(http.server.ThreadingHTTPServer):
    """Answers from `script` (status, body), then from `answer(request)`."""
    daemon_threads = True

    def __init__(self, answer=None, cert=None):
        self.asked = []
        self.script = []
        self.answer = answer or (lambda path, body: (200, b"{}"))
        super().__init__(("127.0.0.1", 0), _HttpHandler)
        if cert:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(cert)
            self.socket = context.wrap_socket(self.socket, server_side=True)
        self.base = f"http{'s' if cert else ''}://127.0.0.1:{self.server_address[1]}"
        threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()

    def stop(self):
        self.shutdown()
        self.server_close()

    def handle_error(self, request, client_address):
        pass


class _HttpHandler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.asked.append((self.path, dict(self.headers), body))
        status, out = self.server.script.pop(0) if self.server.script else self.server.answer(self.path, body)
        self.send_response(status)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


@pytest.fixture
def serve(tmp_path):
    made = []

    def start(what, **kw):
        s = what(**kw)
        made.append(s)
        return s
    yield start
    for s in made:
        s.stop()


@pytest.fixture
def db(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'fwd.db'}", connect_args={"timeout": 30})
    cdb.Base.metadata.create_all(engine)
    make = sessionmaker(bind=engine)
    monkeypatch.setattr(cdb, "SessionLocal", make)
    monkeypatch.setattr(events, "_maybe_prune", lambda: None)
    fwd._backoff.clear()
    yield make
    engine.dispose()


def _record(count, start=0):
    """Rows of three trails, mixed, in the order they were written."""
    for n in range(start, start + count):
        if n % 3 == 0:
            assert events.record_auth_event("login", actor=f"p{n}", outcome="error" if n % 2 else "ok",
                                            detail={"ip": "10.0.0.9"})
        elif n % 3 == 1:
            assert events.record_admin_audit("settings_change", actor=f"p{n}", via="browser",
                                             detail={"changes": [{"setting": "a", "from": n, "to": "x|=\n"}]})
        else:
            assert events.record_access_audit("grant", actor=f"p{n}", subject="bob")


def _want(make):
    with make() as s:
        return [e.id for e in s.query(cdb.Event).filter(cdb.Event.kind.in_(audit_chain.KINDS))
                .order_by(cdb.Event.id)]


def _go():
    fwd._backoff.clear()
    return asyncio.run(fwd.forward_once())


def _status():
    [d] = fwd.list_destinations()
    return d


def _syslog(server, ca="", **options):
    return fwd.save({"name": "siem", "kind": "syslog", "address": f"127.0.0.1:{server.port}",
                     "options": {"transport": "tls" if server.context else "tcp", "ca_pem": ca, **options}})


# ── syslog ──────────────────────────────────────────────────────────────────

def test_every_row_arrives_once_and_in_order_over_tls(db, serve, tmp_path):
    ca, cert = _certificates(tmp_path)
    server = serve(SyslogServer, cert=cert)
    _record(450)
    _syslog(server, ca)
    assert _go() == 450
    assert [r["id"] for r in server.rows()] == _want(db)
    assert _go() == 0
    _record(3, start=450)
    assert _go() == 3
    assert [r["id"] for r in server.rows()] == _want(db)
    d = _status()
    assert (d["sent_rows"], d["waiting"], d["last_error"]) == (453, 0, "") and d["last_sent_at"]


def test_the_message_is_rfc_5424(db, serve):
    server = serve(SyslogServer)
    _record(2)
    _syslog(server, source="pan1")
    _go()
    head = server.messages[0].split(b" ", 7)
    assert head[0] == b"<110>1" and head[2:6] == [b"pan1", b"Pantheon", b"-", b"auth"]
    datetime.datetime.fromisoformat(head[1].decode().replace("Z", "+00:00"))
    events.record_auth_event("login", actor="eve", outcome="error")
    _go()
    assert server.messages[-1].startswith(b"<108>1 ")   # a failure is a warning


def test_the_copy_can_be_checked_without_the_database(db, serve):
    """What a SIEM holds is enough to work out every hash again."""
    server = serve(SyslogServer)
    _record(30)
    events.record_label_audit("open", owner="ann", session_id="c1", labels=["health"], detail={"rows": 2})
    _syslog(server)
    _go()
    prev = {}
    for r in server.rows():
        assert audit_chain.row_hash(r["time"][:-1], r["owner"], r["session_id"], r["payload"]) == r["row_hash"]
        assert r["prev_hash"] == prev.get(r["kind"], audit_chain.GENESIS)
        prev[r["kind"]] = r["row_hash"]
    assert set(prev) == {"auth", "admin_audit", "access_audit", "label_audit"}


def test_a_certificate_from_an_unknown_authority_is_refused(db, serve, tmp_path):
    _, cert = _certificates(tmp_path)
    server = serve(SyslogServer, cert=cert)
    _record(1)
    _syslog(server)
    assert _go() == 0 and server.messages == []
    assert "certificate was not accepted" in _status()["last_error"]


def test_a_connection_cut_half_way_sends_the_batch_again(db, serve):
    server = serve(SyslogServer)
    server.cut_after = 40
    _record(150)
    _syslog(server)
    assert _go() == 0
    d = _status()
    assert d["failing_since"] and d["waiting"] == 150 and d["last_error"]
    assert _go() == 150
    got = [r["id"] for r in server.rows()]
    assert got[-150:] == _want(db)           # whole and in order the second time
    assert set(got) == set(_want(db))        # and nothing missing
    assert _status()["failing_since"] is None and _status()["last_error"] == ""


def test_a_server_that_was_down_gets_everything_when_it_is_back(db, serve):
    server = serve(SyslogServer)
    port = server.port
    _syslog(server)
    _record(5)
    server.stop()
    assert _go() == 0
    assert "could not be reached" in _status()["last_error"]
    _record(5, start=5)
    again = serve(SyslogServer, port=port)
    assert _go() == 10
    assert [r["id"] for r in again.rows()] == _want(db)


def test_a_server_that_reads_lines_gets_lines(db, serve, tmp_path):
    """Wazuh's syslog listener splits on new lines and reads no lengths."""
    got = []

    class Lines(socketserver.StreamRequestHandler):
        def handle(self):
            got.extend(self.rfile.read().splitlines())
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Lines)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    _record(9)
    for fmt in ("json", "cef"):
        fwd.save({"name": fmt, "kind": "syslog", "address": f"127.0.0.1:{server.server_address[1]}",
                  "options": {"transport": "tcp", "framing": "lines", "format": fmt}})
    assert _go() == 18
    server.shutdown()
    server.server_close()
    assert len(got) == 18 and all(line.startswith(b"<1") for line in got)
    assert [json.loads(m[m.index(b"{"):])["id"] for m in got if b"CEF:0" not in m] == _want(db)


def test_cef_and_udp(db):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    sock.settimeout(5)
    _record(3)
    fwd.save({"name": "siem", "kind": "syslog", "address": f"127.0.0.1:{sock.getsockname()[1]}",
              "options": {"transport": "udp", "format": "cef"}})
    assert _go() == 3
    lines = [sock.recv(65535).decode() for _ in range(3)]
    sock.close()
    assert "CEF:0|Pantheon|Pantheon|" in lines[0] and "|auth|login|3|" in lines[0]
    assert "src=10.0.0.9" in lines[0] and "suser=p0" in lines[0] and "cs1Label=rowHash" in lines[0]
    # A bar in the header, an equals sign and a newline in a value are escaped.
    assert fwd._cef_header("a|b\\c") == "a\\|b\\\\c"
    assert "\n" not in lines[1] and "x|\\=\\\\n" in lines[1]


# ── http ────────────────────────────────────────────────────────────────────

def _lines(body):
    return [json.loads(line) for line in body.decode().splitlines() if line]


def test_a_receiver_that_fails_then_recovers_loses_nothing(db, serve):
    server = serve(HttpServer)
    server.script = [(503, b"busy"), (500, b"")]
    _record(250)
    fwd.save({"name": "hook", "kind": "webhook", "address": server.base + "/in", "auth": "bearer",
              "secret": "tok-123"})
    assert _go() == 0 and "HTTP 503: busy" in _status()["last_error"]
    since = _status()["failing_since"]
    assert _go() == 0 and _status()["failing_since"] == since
    assert _go() == 250
    taken = [r["id"] for path, _, body in server.asked[2:] for r in _lines(body)]
    assert taken == _want(db)
    assert all(h["Authorization"] == "Bearer tok-123" for _, h, _ in server.asked)


def test_a_failing_receiver_is_asked_less_and_less_often(db, serve):
    server = serve(HttpServer, answer=lambda p, b: (503, b""))
    _record(1)
    fwd.save({"name": "hook", "kind": "webhook", "address": server.base, "auth": "none"})
    asyncio.run(fwd.forward_once())
    asyncio.run(fwd.forward_once())
    assert len(server.asked) == 1            # it is waiting, not asking again at once
    assert [fwd.retry_after(n) for n in (1, 2, 3, 4)] == [5, 10, 20, 40]
    assert fwd.retry_after(50) == 300


def test_a_stop_between_the_answer_and_the_cursor_repeats_and_never_skips(db, serve, monkeypatch):
    server = serve(HttpServer)
    _record(10)
    fwd.save({"name": "hook", "kind": "webhook", "address": server.base, "auth": "none"})
    real = fwd._taken
    monkeypatch.setattr(fwd, "_taken", lambda *a: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        _go()
    monkeypatch.setattr(fwd, "_taken", real)
    _record(2, start=10)
    assert _go() == 12
    first, second = (_lines(b) for _, _, b in server.asked)
    assert [r["id"] for r in second] == _want(db)
    assert [r["row_hash"] for r in first] == [r["row_hash"] for r in second[:10]]


def test_one_destination_down_does_not_hold_up_another(db, serve):
    up, down = serve(HttpServer), serve(HttpServer, answer=lambda p, b: (500, b""))
    fwd.save({"name": "a", "kind": "webhook", "address": down.base, "auth": "none"})
    fwd.save({"name": "b", "kind": "webhook", "address": up.base, "auth": "none"})
    _record(4)
    assert _go() == 4
    a, b = fwd.list_destinations()
    assert (a["waiting"], b["waiting"]) == (4, 0)


def test_splunk_gets_events_with_its_token_and_confirms_them(db, serve):
    polled = []

    def answer(path, body):
        if path.endswith("/ack"):
            polled.append(json.loads(body))
            return 200, json.dumps({"acks": {"7": len(polled) > 1}}).encode()
        return 200, b'{"text":"Success","code":0,"ackId":7}'
    server = serve(HttpServer, answer=answer)
    _record(3)
    fwd.save({"name": "splunk", "kind": "splunk", "address": server.base, "secret": "hec-token",
              "options": {"index": "audit"}})
    assert _go() == 3
    path, headers, body = server.asked[0]
    assert path == "/services/collector/event" and headers["Authorization"] == "Splunk hec-token"
    assert headers["X-Splunk-Request-Channel"]
    event = _lines(body)[0]
    assert event["sourcetype"] == "pantheon:audit" and event["index"] == "audit"
    assert event["event"]["action"] == "login" and isinstance(event["time"], float)
    assert polled == [{"acks": [7]}, {"acks": [7]}]


def test_splunk_saying_no_with_a_200_is_a_no(db, serve):
    server = serve(HttpServer, answer=lambda p, b: (200, b'{"text":"Invalid index","code":7}'))
    _record(1)
    fwd.save({"name": "splunk", "kind": "splunk", "address": server.base, "secret": "hec-token"})
    assert _go() == 0 and "Invalid index" in _status()["last_error"]


def test_elasticsearch_keeps_one_of_a_row_sent_twice(db, serve):
    kept = {}

    def bulk(path, body):
        lines, items = _lines(body), []
        for op, doc in zip(lines[::2], lines[1::2]):
            key = (op["create"]["_index"], op["create"]["_id"])
            items.append({"create": {"status": 409 if key in kept else 201}})
            kept.setdefault(key, doc)
        return 200, json.dumps({"errors": False, "items": items}).encode()
    server = serve(HttpServer, answer=bulk)
    _record(6)
    saved = fwd.save({"name": "es", "kind": "elastic", "address": server.base, "auth": "api_key",
                      "secret": "k"})
    assert _go() == 6
    fwd.save({"start": "all"}, saved["id"])
    assert _go() == 6 and len(kept) == 6
    assert server.asked[0][0] == "/_bulk" and server.asked[0][1]["Authorization"] == "ApiKey k"
    doc = next(iter(kept.values()))
    assert doc["event"]["dataset"] == "pantheon.audit" and doc["user"]["name"] == "p0"
    assert isinstance(doc["pantheon"]["payload"], str)


def test_elasticsearch_refusing_a_row_stops_there(db, serve):
    no = {"errors": True, "items": [{"create": {"status": 400, "error": {"reason": "mapping says no"}}}]}
    server = serve(HttpServer, answer=lambda p, b: (200, json.dumps(no).encode()))
    _record(1)
    fwd.save({"name": "es", "kind": "elastic", "address": server.base, "auth": "none"})
    assert _go() == 0 and "mapping says no" in _status()["last_error"]


def test_an_opentelemetry_collector_gets_logs(db, serve):
    server = serve(HttpServer)
    _record(2)
    fwd.save({"name": "otel", "kind": "otlp", "address": server.base + "/otlp"})
    assert _go() == 2
    path, _, body = server.asked[0]
    assert path == "/otlp/v1/logs"
    [log, _] = json.loads(body)["resourceLogs"][0]["scopeLogs"][0]["logRecords"]
    assert isinstance(log["timeUnixNano"], str) and json.loads(log["body"]["stringValue"])["kind"] == "auth"
    server.answer = lambda p, b: (200, b'{"partialSuccess":{"rejectedLogRecords":"1"}}')
    _record(1, start=2)
    assert _go() == 0


def test_https_with_the_admins_own_authority(db, serve, tmp_path):
    ca, cert = _certificates(tmp_path)
    server = serve(HttpServer, cert=cert)
    _record(1)
    saved = fwd.save({"name": "hook", "kind": "webhook", "address": server.base, "auth": "none"})
    assert _go() == 0 and "certificate verify failed" in _status()["last_error"].lower()
    fwd.save({"options": {"ca_pem": ca}}, saved["id"])
    assert _go() == 1


# ── what an admin sets ──────────────────────────────────────────────────────

def test_nothing_is_sent_until_an_admin_gives_an_address(db):
    _record(3)
    assert fwd.list_destinations() == [] and _go() == 0
    with pytest.raises(fwd.ForwardError):
        fwd.save({"name": "x", "kind": "webhook", "address": ""})


def test_a_new_one_may_start_from_now(db, serve):
    server = serve(HttpServer)
    _record(5)
    fwd.save({"name": "hook", "kind": "webhook", "address": server.base, "auth": "none", "start": "now"})
    assert _status()["waiting"] == 0
    _record(2, start=5)
    assert _go() == 2


def test_the_credential_is_sealed_and_never_shown(db, serve):
    from sqlalchemy import text
    saved = fwd.save({"name": "s", "kind": "splunk", "address": "https://splunk.example.lan:8088",
                      "secret": "hec-token"})
    assert saved["has_secret"] and "hec-token" not in json.dumps(fwd.list_destinations())
    with db() as s:
        assert "hec-token" not in s.execute(text("SELECT secret FROM audit_destinations")).scalar()


def test_a_stored_credential_is_not_sent_to_a_new_address(db):
    saved = fwd.save({"name": "s", "kind": "splunk", "address": "https://splunk.example.lan:8088",
                      "secret": "hec-token"})
    fwd.save({"name": "renamed"}, saved["id"])
    with pytest.raises(fwd.ForwardError, match="address changed"):
        fwd.save({"address": "https://elsewhere.example.com:8088"}, saved["id"])
    assert fwd.load(saved["id"])["secret"] == "hec-token"


def test_a_change_of_one_thing_leaves_the_rest(db):
    saved = fwd.save({"name": "s", "kind": "syslog", "address": "h:514",
                      "options": {"transport": "tcp", "format": "cef", "framing": "lines", "source": "pan1"}})
    changed = fwd.save({"options": {"source": "pan2"}, "enabled": False}, saved["id"])
    assert changed["options"] == {"transport": "tcp", "format": "cef", "framing": "lines", "source": "pan2"}
    assert changed["enabled"] is False and changed["address"] == "h:514"


def test_a_key_rotation_reaches_the_credential():
    from src.key_rotation import _sealed_columns
    assert ("audit_destinations", "secret") in {(t.name, c) for t, c in _sealed_columns()}


@pytest.mark.parametrize("data, says", [
    ({"kind": "syslog", "address": "http://x/y"}, "host and a port"),
    ({"kind": "syslog", "address": "h:0"}, "host and a port"),
    ({"kind": "webhook", "address": "ftp://x", "auth": "none"}, "https://"),
    ({"kind": "webhook", "address": "https://u:p@x", "auth": "none"}, "sign-in fields"),
    ({"kind": "elastic", "address": "https://x", "auth": "none", "options": {"index": "Bad Name"}}, "index"),
    ({"kind": "syslog", "address": "h", "options": {"ca_pem": "nope"}}, "not a certificate"),
    ({"kind": "syslog", "address": "h", "options": {"ca_pem": "-----BEGIN PRIVATE KEY-----"}}, "private key"),
    ({"kind": "carrier pigeon", "address": "h"}, "kind"),
])
def test_what_cannot_work_is_refused_in_words(db, data, says):
    with pytest.raises(fwd.ForwardError, match=says):
        fwd.save({"name": "x", **data})


def test_a_metadata_address_is_never_reached(db):
    _record(1)
    fwd.save({"name": "x", "kind": "syslog", "address": "169.254.169.254:514", "options": {"transport": "tcp"}})
    assert _go() == 0 and "refused" in _status()["last_error"]


def test_the_test_button_says_what_came_back(db, serve, tmp_path):
    _record(2)
    ca, cert = _certificates(tmp_path)
    tls, plain = serve(SyslogServer, cert=cert), serve(HttpServer, answer=lambda p, b: (403, b"bad token tok-9"))
    typed = {"name": "siem", "kind": "syslog", "address": f"127.0.0.1:{tls.port}", "options": {"ca_pem": ca}}
    out = asyncio.run(fwd.test(typed))
    assert out["ok"] and "read it to the end" in out["sentence"] and "TLSv1.3" in out["sentence"]
    assert tls.rows()[0]["action"] == "forwarding_test" and len(tls.messages) == 1
    out = asyncio.run(fwd.test({"name": "hook", "kind": "webhook", "address": plain.base, "secret": "tok-9"}))
    assert not out["ok"] and "HTTP 403: bad token …" in out["sentence"]
    assert fwd.list_destinations() == []     # typed, not saved


# ── retention, erasure and the self check ───────────────────────────────────

def test_retention_waits_for_a_destination_that_is_behind(db, serve):
    server = serve(HttpServer)
    server.script = [(503, b"")]
    _record(9)
    with db() as s:
        s.query(cdb.Event).update({"ts": cdb.utcnow_naive() - timedelta(days=4000)})
        s.commit()
    fwd.save({"name": "hook", "kind": "webhook", "address": server.base, "auth": "none"})
    _go()
    before = _want(db)
    events.prune_events(0, auth_days=1, budget_seconds=0)
    assert _want(db) == before
    assert _go() == 9
    events.prune_events(0, auth_days=1, budget_seconds=0)
    assert _want(db) == []


def test_a_person_erased_before_a_row_was_sent_is_not_in_it(db, serve):
    server = serve(HttpServer)
    events.record_auth_event("login", actor="alice", detail={"ip": "10.0.0.9"})
    audit_chain.erase_person(("auth",), ["alice"])
    fwd.save({"name": "hook", "kind": "webhook", "address": server.base, "auth": "none"})
    assert _go() == 2
    body = server.asked[0][2]
    assert b"alice" not in body and b"10.0.0.9" not in body
    assert _lines(body)[0]["erased"] and _lines(body)[1]["action"] == "rows_erased"


def test_a_table_that_counts_from_lower_down_again_is_sent_again(db, serve):
    server = serve(HttpServer)
    _record(3)
    saved = fwd.save({"name": "hook", "kind": "webhook", "address": server.base, "auth": "none"})
    with db() as s:
        s.get(cdb.AuditDestination, saved["id"]).cursor = json.dumps({k: 9999 for k in audit_chain.KINDS})
        s.commit()
    assert _go() == 3


def test_the_self_check_says_when_it_has_been_failing(db, serve):
    from src.self_checks import CHECKS, audit_forwarding
    assert audit_forwarding in CHECKS and audit_forwarding()["status"] == "ok"
    server = serve(HttpServer, answer=lambda p, b: (500, b"disk full"))
    _record(2)
    fwd.save({"name": "Splunk", "kind": "webhook", "address": server.base, "auth": "none"})
    _go()
    assert audit_forwarding()["status"] == "ok"      # a minute of trouble is not news
    for hours, status in ((1, "attention"), (30, "stuck")):
        with db() as s:
            s.query(cdb.AuditDestination).update({"failing_since": cdb.utcnow_naive() - timedelta(hours=hours)})
            s.commit()
        found = audit_forwarding()
        assert found["status"] == status and "disk full" in found["summary"] and found["count"] == 2


def test_the_duty_runs_on_one_copy_and_sends(db, serve, monkeypatch):
    server = serve(HttpServer)
    fwd.save({"name": "hook", "kind": "webhook", "address": server.base, "auth": "none"})
    monkeypatch.setattr(fwd, "POLL_SECONDS", 0.05)
    _record(3)

    async def go():
        task = asyncio.create_task(fwd.forward_loop())
        for _ in range(100):
            await asyncio.sleep(0.05)
            if server.asked:
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(go())
    assert len(_lines(server.asked[0][2])) == 3


# ── the routes, on the real app ─────────────────────────────────────────────

_PROBE = r'''
from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN
from src.events import audit_trail
admin, member = client(ADMIN), client(MEMBER)
loop = TestClient(app_module.app, client=("127.0.0.1", 5000))
assistant = {INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN, "X-Pantheon-Owner": ADMIN}
base = "/api/admin/audit/destinations"
new = {"name": "Splunk", "kind": "splunk", "address": "https://splunk.example.lan:8088", "secret": "hec-secret",
       "enabled": False}
RESULT["member"] = [member.get(base).status_code, member.post(base, json=new).status_code,
                    member.post(base + "/test", json=new).status_code]
RESULT["assistant"] = [loop.post(base, json=new, headers=assistant).status_code]
made = admin.post(base, json=new)
RESULT["made"] = [made.status_code, made.json()]
one = f"{base}/{made.json()['destination']['id']}"
RESULT["assistant"] += [loop.patch(one, json={"enabled": False}, headers=assistant).status_code,
                        loop.delete(one, headers=assistant).status_code]
RESULT["bad"] = admin.post(base, json={"name": "x", "kind": "webhook", "address": "nope"}).json()
RESULT["renamed"] = admin.patch(one, json={"name": "Splunk main"}).json()["destination"]["name"]
RESULT["tested"] = admin.post(base + "/test", json={"id": made.json()["destination"]["id"]}).json()
RESULT["gone"] = [admin.delete(one).status_code, admin.delete(one).status_code]
RESULT["rows"] = [r for r in reversed(audit_trail(kinds=["admin_audit"], limit=100))]
'''


@pytest.fixture(scope="module")
def probe(tmp_path_factory):
    from tests.helpers.gated_app import gated_app_probe
    return gated_app_probe(tmp_path_factory.mktemp("b2747"), _PROBE)


def test_only_the_admin_themselves_says_where_the_trail_goes(probe):
    """Not a member, and not the admin's assistant, whatever a page told it."""
    assert probe["member"] == [403, 403, 403]
    assert probe["assistant"] == [403, 403, 403]


def test_an_admin_adds_changes_tests_and_forgets_one(probe):
    status, body = probe["made"]
    assert status == 200 and body["destination"]["has_secret"] and "hec-secret" not in json.dumps(probe)
    assert probe["renamed"] == "Splunk main"
    assert "https://" in probe["bad"]["detail"]
    assert probe["tested"]["ok"] is False and "Splunk main" in probe["tested"]["sentence"]
    assert probe["gone"] == [200, 404]


def test_changing_where_it_goes_is_in_the_trail(probe):
    named = [(r["action"], r["subject"]) for r in probe["rows"] if r["action"].startswith("audit_destination")]
    assert named == [("audit_destination_add", "Splunk"), ("audit_destination_change", "Splunk main"),
                     ("audit_destination_remove", "Splunk main")]
