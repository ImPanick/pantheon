# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2631` — Amazon CloudWatch, Azure Monitor and Google Cloud Monitoring are
linked as sources (phase 12 of the telemetry plan).

The owner, 2026-12-20: *"add more than just Grafana and Prometheus.. but more
of the other big name exporters as well (industry based). Make it easy"*, and
*"realistically we need to be as intensively inclusive to it all as we can
be"*.

**Measured before this file:** a workload on AWS, Azure or Google Cloud was
readable only if the person ran their own exporters and a Prometheus beside
it. The clouds' own metrics and alarms could not be linked.

Driven: `src/telemetry_clouds.py` and the `telemetry` tool against a fake on
loopback that answers in each API's documented shapes: CloudWatch's AWS JSON
1.0 `DescribeAlarms` and `GetMetricData`, whose every request's Signature
Version 4 is recomputed from the headers the fake received; Azure's OAuth 2.0
client-credentials token, Alerts Management and Insights metrics; Google's
service-account JWT exchange, verified with the key's public half, and Cloud
Monitoring's Prometheus API. The signing itself is pinned to AWS's published
derived-key example, and was matched against botocore's own signer for two
regions, with and without a port, where this was written.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from src import telemetry_alerts as A
from src import telemetry_backends as B
from src import telemetry_clouds as C
from src import telemetry_sources as T
from src.agent_tools import telemetry_tools as TT

NOW = int(time.time())
AK, SK = "AKIDEXAMPLE", "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY"
SUB = "0b1f6471-1bf0-4dda-aec3-111122223333"
_PRIV = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PEM = _PRIV.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                          serialization.NoEncryption()).decode()


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@pytest.fixture()
def world(tmp_path, monkeypatch):
    import core.database as cdb
    import src.secret_storage as ss
    engine = create_engine(f"sqlite:///{tmp_path / 't.db'}", connect_args={"check_same_thread": False},
                           poolclass=NullPool)
    cdb.Base.metadata.create_all(engine, tables=[cdb.TelemetrySource.__table__])
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(cdb, "SessionLocal", factory)
    monkeypatch.setattr(ss, "_KEY_PATH", tmp_path / ".app_key")
    monkeypatch.setattr(ss, "_ring", None)
    monkeypatch.setattr(T, "store_in_use", lambda: False)
    monkeypatch.setattr(T, "may_query", lambda owner: True)
    C._TOKENS.clear()
    return factory


@pytest.fixture()
def loopback_https_ok(monkeypatch):
    """The fake is plain HTTP on loopback; the https rule is tested on its own."""
    real = C._https
    monkeypatch.setattr(C, "_https", lambda raw, what: str(raw).strip() if str(raw).startswith("http://127.0.0.1")
                        else real(raw, what))


class _Fake:
    def __init__(self):
        self.seen = []
        self.tokens_issued = 0
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body, ctype="application/json"):
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _read(self):
                n = int(self.headers.get("Content-Length") or 0)
                return self.rfile.read(n) if n else b""

            def do_POST(self):
                p = urlsplit(self.path)
                body = self._read()
                fake.seen.append(("POST", p.path, dict(self.headers), body))
                target = self.headers.get("X-Amz-Target")
                if p.path == "/" and target:                      # CloudWatch
                    when = datetime.strptime(self.headers["X-Amz-Date"], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
                    want = C.sigv4_headers(access_key=AK, secret_key=SK, region="us-east-1", service="monitoring",
                                           host=self.headers["Host"], target=target, body=body, now=when)
                    if self.headers.get("Authorization") != want["Authorization"]:
                        return self._send(403, {"__type": "SignatureDoesNotMatch", "message": "signature mismatch"})
                    call = json.loads(body)
                    if target.endswith(".DescribeAlarms"):
                        if call.get("MaxRecords") == 1:
                            return self._send(200, {"MetricAlarms": [], "CompositeAlarms": []})
                        assert call["StateValue"] == "ALARM"
                        return self._send(200, {"MetricAlarms": [
                            {"AlarmName": "web1 CPU high", "MetricName": "CPUUtilization",
                             "StateReason": "Threshold Crossed: 1 datapoint [95.0] was greater than 90.0",
                             "StateUpdatedTimestamp": NOW - 300,
                             "Dimensions": [{"Name": "InstanceId", "Value": "i-0abc"}]}],
                            "CompositeAlarms": [{"AlarmName": "checkout degraded", "StateReason": "child in ALARM",
                                                 "StateUpdatedTimestamp": NOW - 60}]})
                    if target.endswith(".GetMetricData"):
                        q = call["MetricDataQueries"][0]
                        if "nope" in q["Expression"]:
                            return self._send(400, {"__type": "InvalidParameterValueException",
                                                    "message": "Query is invalid: nope"})
                        return self._send(200, {"MetricDataResults": [
                            {"Id": "q1", "Label": "i-0abc", "StatusCode": "Complete",
                             "Timestamps": [NOW - 120, NOW - 60, NOW], "Values": [40.0, 95.0, 70.0]},
                            {"Id": "q1", "Label": "i-0def", "StatusCode": "Complete",
                             "Timestamps": [NOW - 60, NOW], "Values": [3.0, 5.0]}], "Messages": []})
                if p.path == "/tenant-1/oauth2/v2.0/token":         # Azure
                    form = {k: v[0] for k, v in parse_qs(body.decode()).items()}
                    if form != {"grant_type": "client_credentials", "client_id": "app-1", "client_secret": "s3cret",
                                "scope": f"{fake.url}/.default"}:
                        return self._send(401, {"error": "invalid_client",
                                                "error_description": "AADSTS7000215: Invalid client secret provided."})
                    fake.tokens_issued += 1
                    return self._send(200, {"access_token": "aztok", "expires_in": 3599, "token_type": "Bearer"})
                if p.path == "/token":                              # Google
                    form = {k: v[0] for k, v in parse_qs(body.decode()).items()}
                    claims = jwt.decode(form["assertion"], _PRIV.public_key(), algorithms=["RS256"],
                                        audience=f"{fake.url}/token")
                    assert form["grant_type"] == "urn:ietf:params:oauth:grant-type:jwt-bearer"
                    assert claims["iss"] == "reader@proj-123.iam.gserviceaccount.example"
                    assert claims["scope"] == C.GCP_SCOPE and claims["exp"] - claims["iat"] == 3600
                    fake.tokens_issued += 1
                    return self._send(200, {"access_token": "gtok", "expires_in": 3599, "token_type": "Bearer"})
                return self._send(404, {"error": "not found"})

            def do_GET(self):
                p = urlsplit(self.path)
                q = {k: v[0] for k, v in parse_qs(p.query).items()}
                fake.seen.append(("GET", p.path, dict(self.headers), q))
                auth = self.headers.get("Authorization")
                if p.path == f"/subscriptions/{SUB}/providers/Microsoft.AlertsManagement/alerts":
                    if auth != "Bearer aztok":
                        return self._send(401, {"error": {"code": "InvalidAuthenticationToken", "message": "bad"}})
                    return self._send(200, {"value": [
                        {"id": "/a/1", "name": "VM CPU above 90", "properties": {"essentials": {
                            "severity": "Sev1", "targetResourceName": "vm-web1", "monitorCondition": "Fired",
                            "startDateTime": "2026-12-20T10:00:00Z", "alertRule": "cpu"}}},
                        {"id": "/a/2", "name": "Disk queue long", "properties": {"essentials": {
                            "severity": "Sev3", "targetResourceName": "vm-db1", "monitorCondition": "Fired",
                            "startDateTime": "2026-12-20T09:00:00Z"}}}]})
                if p.path.endswith("/providers/Microsoft.Insights/metrics"):
                    assert auth == "Bearer aztok"
                    return self._send(200, {"value": [{"name": {"value": "Percentage CPU",
                                                                 "localizedValue": "Percentage CPU"},
                                                        "unit": "Percent", "timeseries": [{"metadatavalues": [],
                                                                                           "data": [
                        {"timeStamp": "2026-12-20T10:00:00Z", "average": 20.0},
                        {"timeStamp": "2026-12-20T10:01:00Z", "average": 60.0}]}]}]})
                if p.path.startswith("/v1/projects/proj-123/location/global/prometheus/api/v1/"):
                    if auth != "Bearer gtok":
                        return self._send(401, {"status": "error", "error": "unauthenticated"})
                    if p.path.endswith("/query"):
                        if "compute_googleapis_com" in q["query"]:
                            return self._send(200, {"status": "success", "data": {"resultType": "vector", "result": [
                                {"metric": {"instance_name": "gce-web"}, "value": [NOW, "93.5"]},
                                {"metric": {"instance_name": "gce-db"}, "value": [NOW, "12"]}]}})
                        return self._send(200, {"status": "success", "data": {"resultType": "vector", "result": []}})
                return self._send(404, {"error": "not found"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture()
def fake():
    f = _Fake()
    yield f
    f.close()


def _link(fake, **kw):
    data = {"name": kw.pop("name", "src"), "url": kw.pop("url", fake.url), **kw}
    return T._load(T.save_source(data)["id"])


def _tool(content):
    return _run(TT.run_telemetry(content, owner="admin"))


def _gcp_key(fake, **over):
    key = {"type": "service_account", "project_id": "proj-123", "private_key_id": "kid1", "private_key": PEM,
           "client_email": "reader@proj-123.iam.gserviceaccount.example", "token_uri": f"{fake.url}/token"}
    key.update(over)
    return json.dumps(key)


# ── signing ──────────────────────────────────────────────────────────────────

def test_the_signing_key_matches_awss_published_example():
    # AWS's "Examples of how to derive a signing key for Signature Version 4".
    k = C._sign(C._sign(C._sign(C._sign(("AWS4" + SK).encode(), "20120215"), "us-east-1"), "iam"), "aws4_request")
    assert k.hex() == "f4780e2d9f65fa895f9c67b32ce1baf0b0d8a43505a000a1a9e090d414db404d"


def test_a_request_is_signed_exactly_as_botocore_signs_it():
    # botocore 1.x's SigV4Auth, at this fixed time, for this body, region and
    # host (its :443 dropped): canonical request, string to sign, signature.
    body = b'{"StateValue": "ALARM", "MaxRecords": 100}'
    h = C.sigv4_headers(access_key=AK, secret_key=SK, region="eu-west-2", service="monitoring",
                        host=C.signed_host("https://monitoring.example:443/"),
                        target="GraniteServiceVersion20100801.DescribeAlarms", body=body,
                        now=datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc))
    assert h["Authorization"].endswith(
        "Signature=12147438d8cfa20882876f744c853aa4123eb2a36db0097a1f9e08504be6f600")


@pytest.mark.parametrize("url,host", [("https://monitoring.example:443/", "monitoring.example"),
                                      ("https://monitoring.example/", "monitoring.example"),
                                      ("http://10.0.0.5:8080/", "10.0.0.5:8080"),
                                      ("http://h.lan:80/", "h.lan")])
def test_the_signed_host_is_the_one_sent(url, host):
    assert C.signed_host(url) == host


def test_a_signature_names_its_scope_and_every_signed_header():
    h = C.sigv4_headers(access_key=AK, secret_key=SK, region="eu-west-2", service="monitoring",
                        host="monitoring.example", target="T.X", body=b"{}",
                        now=datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc))
    assert h["X-Amz-Date"] == "20261220T120000Z" and h["X-Amz-Target"] == "T.X"
    assert h["Authorization"].startswith(f"AWS4-HMAC-SHA256 Credential={AK}/20261220/eu-west-2/monitoring/aws4_request, "
                                         "SignedHeaders=content-type;host;x-amz-date;x-amz-target, Signature=")


# ── linking ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("data,says", [
    ({"kind": "cloudwatch", "auth": "bearer", "secret": "x", "options": {"region": "us-east-1"}}, "access key"),
    ({"kind": "cloudwatch", "auth": "basic", "username": AK, "secret": SK, "options": {"region": "mars"}}, "AWS region"),
    ({"kind": "azuremonitor", "auth": "basic", "username": "a", "secret": "s",
      "options": {"subscription_id": "nope", "token_endpoint": "https://t.example/x"}}, "subscription id"),
    ({"kind": "azuremonitor", "auth": "basic", "username": "a", "secret": "s",
      "options": {"subscription_id": SUB, "token_endpoint": "http://t.example/x"}}, "https://"),
    ({"kind": "gcp", "auth": "bearer", "secret": "not json"}, "whole JSON key"),
    ({"kind": "gcp", "auth": "bearer", "secret": json.dumps({"type": "authorized_user"})}, "not a service account key"),
    ({"kind": "gcp", "auth": "basic", "username": "u", "secret": "p"}, "service account key"),
])
def test_a_cloud_without_what_it_signs_in_with_is_refused(world, fake, data, says):
    with pytest.raises(T.TelemetryError) as err:
        _link(fake, **data)
    assert says in str(err.value)


def test_a_gcp_key_whose_token_uri_is_not_https_is_refused(world, fake):
    with pytest.raises(T.TelemetryError) as err:
        _link(fake, kind="gcp", auth="bearer", secret=_gcp_key(fake))
    assert "token_uri" in str(err.value)


# ── CloudWatch ───────────────────────────────────────────────────────────────

def test_cloudwatch_health_is_its_alarms_signed_per_request(world, fake):
    _link(fake, kind="cloudwatch", auth="basic", username=AK, secret=SK, options={"region": "us-east-1"})
    text = _tool({"action": "health"})["output"]
    assert "2 CloudWatch alarms in ALARM:" in text
    assert "- web1 CPU high (InstanceId=i-0abc): Threshold Crossed: 1 datapoint [95.0] was greater than 90.0" in text
    assert "- checkout degraded: child in ALARM" in text
    call = next(s for s in fake.seen if s[2].get("X-Amz-Target", "").endswith("DescribeAlarms"))
    assert call[2]["Content-Type"] == "application/x-amz-json-1.0"


def test_cloudwatch_query_is_metrics_insights_over_the_window(world, fake):
    _link(fake, kind="cloudwatch", auth="basic", username=AK, secret=SK, options={"region": "us-east-1"})
    sql = 'SELECT AVG(CPUUtilization) FROM SCHEMA("AWS/EC2", InstanceId) GROUP BY InstanceId'
    out = _tool({"action": "range", "promql": sql, "minutes": 180})["output"]
    assert out.splitlines()[2] == "- i-0abc: last 70, min 40, max 95, mean 68.33"
    body = json.loads(next(s for s in fake.seen if s[2].get("X-Amz-Target", "").endswith("GetMetricData"))[3])
    assert body["MetricDataQueries"][0]["Expression"] == sql and body["EndTime"] - body["StartTime"] == 10800
    assert body["MetricDataQueries"][0]["Period"] % 60 == 0
    assert "Query is invalid: nope" in _tool({"action": "query", "promql": "SELECT nope"})["error"]


def test_cloudwatch_wrong_secret_is_refused_and_alarms_reach_the_watcher(world, fake):
    bad = _link(fake, name="bad", kind="cloudwatch", auth="basic", username=AK, secret="wrong",
                options={"region": "us-east-1"})
    assert "refused the sign-in (HTTP 403)" in _run(B.test(bad))
    good = _link(fake, kind="cloudwatch", auth="basic", username=AK, secret=SK, options={"region": "us-east-1"})
    assert _run(B.test(good)).endswith("signed in to CloudWatch in us-east-1.")
    found = _run(B.alerts(good))
    a = A._alert(good, found[0]["labels"], found[0]["annotations"], found[0]["since"])
    assert (a["alertname"], a["severity"]) == ("web1 CPU high", "warning")
    assert a["labels"]["cloudwatch_dimensions"] == "InstanceId=i-0abc" and a["since"].startswith("20")


# ── Azure Monitor ────────────────────────────────────────────────────────────

def test_azure_signs_in_once_and_reads_its_fired_alerts(world, fake, loopback_https_ok):
    _link(fake, kind="azuremonitor", auth="basic", username="app-1", secret="s3cret",
          options={"subscription_id": SUB, "token_endpoint": f"{fake.url}/tenant-1/oauth2/v2.0/token"})
    text = _tool({"action": "health"})["output"]
    assert "2 Azure Monitor alerts fired:" in text
    assert "- vm-web1: VM CPU above 90 (Sev1, since 2026-12-20T10:00:00Z)" in text
    assert "2 alerts fired:" in _tool({"action": "alerts"})["output"]
    assert fake.tokens_issued == 1
    q = next(s for s in fake.seen if s[1].endswith("/alerts"))[3]
    assert q["monitorCondition"] == "Fired" and q["api-version"] == "2019-05-05-preview"


def test_azure_alerts_are_ranked_by_severity_for_the_watcher(world, fake, loopback_https_ok):
    src = _link(fake, kind="azuremonitor", auth="basic", username="app-1", secret="s3cret",
                options={"subscription_id": SUB, "token_endpoint": f"{fake.url}/tenant-1/oauth2/v2.0/token"})
    shaped = [A._alert(src, a["labels"], a["annotations"], a["since"]) for a in _run(B.alerts(src))]
    assert [(a["alertname"], a["severity"], a["instance"]) for a in shaped] == [
        ("VM CPU above 90", "critical", "vm-web1"), ("Disk queue long", "warning", "vm-db1")]


def test_azure_query_is_a_resources_metrics(world, fake, loopback_https_ok):
    _link(fake, kind="azuremonitor", auth="basic", username="app-1", secret="s3cret",
          options={"subscription_id": SUB, "token_endpoint": f"{fake.url}/tenant-1/oauth2/v2.0/token"})
    rid = f"/subscriptions/{SUB}/resourceGroups/rg/providers/Microsoft.Compute/virtualMachines/vm-web1"
    out = _tool({"action": "query", "promql": f"{rid} | Percentage CPU", "minutes": 30})["output"]
    assert "- Percentage CPU (Percent): last 60, min 20, max 60, mean 40" in out
    call = next(s for s in fake.seen if s[1].endswith("/metrics"))
    assert call[1] == rid + "/providers/Microsoft.Insights/metrics"
    assert call[3]["metricnames"] == "Percentage CPU" and call[3]["timespan"] == "PT30M"
    assert "resource id, a bar" in _tool({"action": "query", "promql": "vm-web1"})["error"]
    assert "resource id, a bar" in _tool({"action": "query", "promql": "vm-web1 | Percentage CPU"})["error"]
    assert "resource id, a bar" in _tool({"action": "query", "promql": f"{rid} |"})["error"]


def test_azure_wrong_secret_says_azures_words(world, fake, loopback_https_ok):
    src = _link(fake, kind="azuremonitor", auth="basic", username="app-1", secret="wrong",
                options={"subscription_id": SUB, "token_endpoint": f"{fake.url}/tenant-1/oauth2/v2.0/token"})
    assert "refused the sign-in" in _run(B.test(src))


# ── Google Cloud Monitoring ──────────────────────────────────────────────────

def test_gcp_is_promql_signed_with_a_service_account_token(world, fake, loopback_https_ok):
    _link(fake, kind="gcp", auth="bearer", secret=_gcp_key(fake))
    out = _tool({"action": "query", "promql": "up"})
    assert out["exit_code"] == 0, out
    call = next(s for s in fake.seen if s[1].endswith("/api/v1/query"))
    assert call[1] == "/v1/projects/proj-123/location/global/prometheus/api/v1/query"
    assert call[2]["Authorization"] == "Bearer gtok"
    _tool({"action": "query", "promql": "up"})
    assert fake.tokens_issued == 1      # kept until shortly before it expires


def test_gcp_keeps_its_token_when_the_clock_ticks_between_queries(world, fake, loopback_https_ok, monkeypatch):
    # The signed request carries the second it was made, so a busy machine that crosses a
    # second between two queries must still find the token it already has. Only the module's
    # own clock moves (starting in the past, so Google's side still takes the signature).
    _link(fake, kind="gcp", auth="bearer", secret=_gcp_key(fake))
    clock = [time.time() - 30]
    monkeypatch.setattr(C, "time", type("Clock", (), {"time": staticmethod(lambda: clock[0])}))
    assert _tool({"action": "query", "promql": "up"})["exit_code"] == 0
    clock[0] += 5
    assert _tool({"action": "query", "promql": "up"})["exit_code"] == 0
    assert fake.tokens_issued == 1
    C._TOKENS.update({k: (tok, clock[0] + 30) for k, (tok, _) in C._TOKENS.items()})
    assert _tool({"action": "query", "promql": "up"})["exit_code"] == 0
    assert fake.tokens_issued == 2      # and a new one once the kept one is close to running out


def test_gcp_health_falls_back_to_compute_engines_cpu(world, fake, loopback_https_ok):
    _link(fake, kind="gcp", auth="bearer", secret=_gcp_key(fake), options={"project_id": "proj-123"})
    text = _tool({"action": "health"})["output"]
    assert "2 hosts, 1 needing attention:" in text and "- gce-web: CPU 94%. Attention: CPU 94%" in text
    assert "Google Cloud Monitoring, whose alerting" in _tool({"action": "alerts"})["error"]


def test_gcp_is_skipped_by_the_alert_watcher(world, fake, loopback_https_ok, monkeypatch):
    _link(fake, kind="gcp", auth="bearer", secret=_gcp_key(fake))
    A._firing.clear()
    monkeypatch.setattr(A, "announce", lambda started, stopped: [])
    _run(A.watch_once())
    assert A._last_round["problems"] == [] and not [s for s in fake.seen if s[1].endswith("/alerts")]


# ── around them ──────────────────────────────────────────────────────────────

def test_the_form_offers_the_clouds_and_their_fields():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    html = (root / "static/index.html").read_text(encoding="utf-8")
    js = (root / "static/js/telemetrySettings.js").read_text(encoding="utf-8")
    for kind in ("cloudwatch", "azuremonitor", "gcp"):
        assert f'<option value="{kind}">' in html
    for el in ("telemetry-aws-region", "telemetry-az-sub", "telemetry-az-token", "telemetry-gcp-project"):
        assert f'id="{el}"' in html and el in js
    src = (root / "src/telemetry_clouds.py").read_text(encoding="utf-8")
    for host in ("amazonaws.com", "management.azure.com", "login.microsoftonline.com", "oauth2.googleapis.com",
                 "monitoring.googleapis.com"):
        assert host not in src and host not in js, host
    assert set(T.KINDS) == set(T.PROMQL_KINDS) | set(B.KINDS)
