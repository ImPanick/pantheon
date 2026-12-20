# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2630` — Datadog, Elasticsearch or OpenSearch, and New Relic are linked as
sources and read in their own language (phase 11 of the telemetry plan).

The owner, 2026-12-20: *"add more than just Grafana and Prometheus.. but more
of the other big name exporters as well (industry based). Make it easy"*, and
*"realistically we need to be as intensively inclusive to it all as we can
be"*.

**Measured before this file:** phase 10 read InfluxDB, Graphite and Zabbix.
Hosts monitored by Datadog's agent, Metricbeat into Elasticsearch or
OpenSearch, or New Relic's infrastructure agent could not be linked, and their
monitors and incidents never reached the alert watcher.

Driven: `src/telemetry_backends.py` and the `telemetry` tool against a fake on
loopback that answers in each API's documented shapes: Datadog
`/api/v1/query`, `/api/v1/monitor`, `/api/v1/hosts/totals` and
`/api/v1/validate`; Elasticsearch `/`, `/_cluster/health`, `/_query` (ES|QL),
`/_sql` and a Metricbeat `_search`; OpenSearch `/_plugins/_sql` and
`/_plugins/_ppl`; New Relic NerdGraph's `nrql`. Every request's path,
parameters, sign-in and body is asserted.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from src import telemetry_alerts as A
from src import telemetry_backends as B
from src import telemetry_sources as T
from src.agent_tools import telemetry_tools as TT

NOW = int(time.time())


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
    monkeypatch.setattr(ss, "_fernet", None)
    monkeypatch.setattr(T, "store_in_use", lambda: False)
    monkeypatch.setattr(T, "may_query", lambda owner: True)
    return factory


class _Fake:
    def __init__(self):
        self.seen = []
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body):
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _note(self, method):
                p = urlsplit(self.path)
                q = {k: v[0] for k, v in parse_qs(p.query).items()}
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n).decode() if n else None
                hdr = {k: self.headers.get(k) for k in ("Authorization", "DD-API-KEY", "DD-APPLICATION-KEY", "API-Key")}
                fake.seen.append((method, p.path, q, hdr, body))
                return p.path, q, hdr, body

            def do_GET(self):
                path, q, hdr, _ = self._note("GET")
                if path.startswith("/api/v1/"):                  # Datadog
                    if hdr["DD-API-KEY"] != "ddapi" or hdr["DD-APPLICATION-KEY"] != "ddapp":
                        return self._send(403, {"errors": ["Forbidden"]})
                    if path == "/api/v1/validate":
                        return self._send(200, {"valid": True})
                    if path == "/api/v1/hosts/totals":
                        return self._send(200, {"total_active": 3, "total_up": 2})
                    if path == "/api/v1/monitor":
                        return self._send(200, [
                            {"id": 7, "name": "Disk almost full on nas", "overall_state": "Warn", "tags": ["host:nas"],
                             "overall_state_modified": "2026-12-20T09:00:00+00:00"},
                            {"id": 8, "name": "web1 is down", "overall_state": "Alert", "tags": ["host:web1"],
                             "overall_state_modified": "2026-12-20T10:00:00+00:00"},
                            {"id": 9, "name": "Quiet one", "overall_state": "OK", "tags": []}])
                    if path == "/api/v1/query":
                        if "bad" in q["query"]:
                            return self._send(400, {"errors": ["Error parsing query: bad"]})
                        ms = 1000 * NOW
                        return self._send(200, {"status": "ok", "series": [
                            {"metric": "system.cpu.user", "scope": "host:web1",
                             "expression": "avg:system.cpu.user{host:web1}",
                             "pointlist": [[ms - 120000, 10.0], [ms - 60000, None], [ms, 30.0]]},
                            {"metric": "system.cpu.user", "scope": "host:db1",
                             "expression": "avg:system.cpu.user{host:db1}",
                             "pointlist": [[ms - 60000, 80.0], [ms, 90.0]]}]})
                if path == "/":                                   # Elasticsearch / OpenSearch
                    return self._send(200, {"name": "n1", "cluster_name": "lab",
                                            "version": {"number": "8.15.0"}})
                if path == "/_cluster/health":
                    return self._send(200, {"cluster_name": "lab", "status": "yellow", "number_of_nodes": 3,
                                            "unassigned_shards": 4})
                return self._send(404, {"error": {"type": "not_found", "reason": "no such path"}})

            def do_POST(self):
                path, q, hdr, body = self._note("POST")
                data = json.loads(body or "{}")
                if path == "/_query":
                    if "nope" in data["query"]:
                        return self._send(400, {"error": {"type": "verification_exception",
                                                          "reason": "Unknown column [nope]"}})
                    return self._send(200, {"columns": [{"name": "host.name", "type": "keyword"},
                                                        {"name": "cpu", "type": "double"}],
                                            "values": [["web1", 0.42], ["db1", 0.97]]})
                if path == "/_sql":
                    return self._send(200, {"columns": [{"name": "host.name", "type": "keyword"}],
                                            "rows": [["web1"], ["db1"]]})
                if path in ("/_plugins/_sql", "/_plugins/_ppl"):
                    return self._send(200, {"schema": [{"name": "host", "type": "keyword"}, {"name": "c", "type": "long"}],
                                            "datarows": [["web1", 12]], "total": 1, "size": 1, "status": 200})
                if path.endswith("/_search"):
                    return self._send(200, {"aggregations": {"hosts": {"buckets": [
                        {"key": "web1", "cpu": {"value": 0.20}, "mem": {"value": 0.40}, "disk": {"value": 0.30}},
                        {"key": "db1", "cpu": {"value": 0.30}, "mem": {"value": 0.50}, "disk": {"value": 0.91}}]}}})
                if path == "/graphql":                            # New Relic
                    if hdr["API-Key"] != "NRAK-1":
                        return self._send(200, {"errors": [{"message": "Invalid API key"}]})
                    nrql = data["variables"]["nrql"]
                    assert data["variables"]["id"] == 1234567 and "nrql(query: $nrql)" in data["query"]
                    if "SystemSample FACET" in nrql:
                        res = [{"facet": "web1", "hostname": "web1", "cpu": 97.0, "mem": 20.0, "disk": 10.0},
                               {"facet": "db1", "hostname": "db1", "cpu": 5.0, "mem": 30.0, "disk": 40.0}]
                    elif "NrAiIncident" in nrql:
                        res = [{"facet": "i1", "incidentId": "i1", "state": "open", "priority": "critical",
                                "title": "CPU above 90%", "entity": "web1", "opened": (NOW - 300) * 1000},
                               {"facet": "i2", "incidentId": "i2", "state": "close", "priority": "high",
                                "title": "Old one", "entity": "db1", "opened": (NOW - 9000) * 1000}]
                    elif "count(*)" in nrql:
                        res = [{"count": 120}]
                    else:
                        res = [{"hostname": "web1", "average.cpuPercent": 12.5}]
                    return self._send(200, {"data": {"actor": {"account": {"nrql": {"results": res}}}}})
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


# ── linking ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("data,says", [
    ({"kind": "datadog", "auth": "none"}, "pick Bearer token"),
    ({"kind": "datadog", "auth": "bearer", "secret": "onlyone"}, "Give both Datadog keys"),
    ({"kind": "datadog", "auth": "bearer", "secret": "a:"}, "Give both Datadog keys"),
    ({"kind": "newrelic", "auth": "basic", "username": "u", "secret": "p", "options": {"account_id": "1"}},
     "user API key"),
    ({"kind": "newrelic", "auth": "bearer", "secret": "k", "options": {"account_id": "12a"}}, "account id"),
    ({"kind": "elasticsearch", "options": {"flavor": "solr"}}, "elasticsearch or opensearch"),
    ({"kind": "elasticsearch", "options": {"flavor": "opensearch", "language": "esql"}}, "sql or ppl"),
    ({"kind": "elasticsearch", "options": {"index": "metric beat"}}, "index pattern"),
])
def test_a_source_missing_what_it_signs_in_with_is_refused(world, fake, data, says):
    with pytest.raises(T.TelemetryError) as err:
        _link(fake, **data)
    assert says in str(err.value)


def test_each_is_linked_with_its_defaults(world, fake):
    es = _link(fake, name="es", kind="elasticsearch")
    os_ = _link(fake, name="os", kind="elasticsearch", options={"flavor": "opensearch"})
    nr = _link(fake, name="nr", kind="newrelic", auth="bearer", secret="NRAK-1", options={"account_id": "1234567"})
    assert es["options"] == {"flavor": "elasticsearch", "language": "esql", "index": "metricbeat-*"}
    assert os_["options"] == {"flavor": "opensearch", "language": "sql", "index": "metricbeat-*"}
    assert nr["options"] == {"account_id": "1234567"}
    assert B.language_of(es) == "ES|QL" and B.language_of(os_) == "SQL"


# ── Datadog ──────────────────────────────────────────────────────────────────

def test_datadog_signs_with_both_keys_and_its_health_is_its_monitors(world, fake):
    _link(fake, kind="datadog", auth="bearer", secret="ddapi:ddapp")
    text = _tool({"action": "health"})["output"]
    assert "2 of 3 active hosts reporting; 2 monitors alerting or warning:" in text
    lines = text.splitlines()
    assert lines[2] == "- web1 is down (Alert, since 2026-12-20T10:00:00+00:00)"
    assert lines[3].startswith("- Disk almost full on nas (Warn")
    assert "Quiet one" not in text
    monitor = next(s for s in fake.seen if s[1] == "/api/v1/monitor")
    assert monitor[2]["group_states"] == "alert,warn,no data"
    assert all(s[3]["Authorization"] is None for s in fake.seen)


def test_datadog_query_and_range_are_metric_queries_summarised(world, fake):
    _link(fake, kind="datadog", auth="bearer", secret="ddapi:ddapp")
    out = _tool({"action": "range", "promql": "avg:system.cpu.user{*} by {host}", "minutes": 15})["output"]
    assert out.splitlines()[2].startswith("- avg:system.cpu.user{host:db1}: last 90, min 80, max 90")
    assert "- avg:system.cpu.user{host:web1}: last 30, min 10, max 30, mean 20, 1 of 3 points empty" in out
    q = next(s for s in fake.seen if s[1] == "/api/v1/query")[2]
    assert int(q["to"]) - int(q["from"]) == 900 and q["query"] == "avg:system.cpu.user{*} by {host}"
    bad = _tool({"action": "query", "promql": "bad"})
    assert "Error parsing query" in bad["error"]


def test_datadog_wrong_keys_are_a_refused_sign_in(world, fake):
    src = _link(fake, kind="datadog", auth="bearer", secret="ddapi:wrong")
    assert "refused the sign-in (HTTP 403)" in _run(B.test(src))
    good = _link(fake, name="good", kind="datadog", auth="bearer", secret="ddapi:ddapp")
    assert _run(B.test(good)).endswith("both keys valid, 3 active hosts.")


def test_datadog_monitors_reach_the_alert_watcher(world, fake):
    src = _link(fake, kind="datadog", auth="bearer", secret="ddapi:ddapp")
    shaped = [A._alert(src, a["labels"], a["annotations"], a["since"]) for a in _run(B.alerts(src))]
    assert [(a["alertname"], a["severity"]) for a in shaped] == [("web1 is down", "critical"),
                                                                 ("Disk almost full on nas", "warning")]
    assert "2 monitors alerting or warning:" in _tool({"action": "alerts"})["output"]


# ── Elasticsearch and OpenSearch ─────────────────────────────────────────────

def test_elasticsearch_health_is_the_cluster_and_metricbeats_hosts(world, fake):
    _link(fake, kind="elasticsearch", auth="bearer", secret="ZW5jb2RlZA==")
    text = _tool({"action": "health"})["output"]
    assert "Cluster lab is yellow: 3 nodes, 4 unassigned shards." in text
    assert "- db1: CPU 30%, memory 50%, fullest disk 91%. Attention: fullest disk 91%" in text
    search = next(s for s in fake.seen if s[1] == "/metricbeat-*/_search")
    assert search[3]["Authorization"] == "ApiKey ZW5jb2RlZA=="
    agg = json.loads(search[4])
    assert agg["aggs"]["hosts"]["terms"]["field"] == "host.name" and agg["query"]["range"]["@timestamp"]["gte"] == "now-10m"


def test_elasticsearch_query_is_esql_or_sql_and_its_error_is_its_own(world, fake):
    _link(fake, kind="elasticsearch", auth="basic", username="ro", secret="pw")
    out = _tool({"action": "query", "promql": "FROM metricbeat-* | STATS cpu = MAX(system.cpu.total.norm.pct) BY host.name"})
    assert "- host.name=web1, cpu=0.42" in out["output"]
    assert next(s for s in fake.seen if s[1] == "/_query")[3]["Authorization"].startswith("Basic ")
    bad = _tool({"action": "query", "promql": "FROM x | KEEP nope"})
    assert "Unknown column [nope]" in bad["error"]
    _link(fake, name="sql", kind="elasticsearch", options={"language": "sql"})
    rows = _tool({"action": "query", "source": "sql", "promql": "SELECT host.name FROM \"metricbeat-*\""})["output"]
    assert "host.name=db1" in rows and next(s for s in fake.seen if s[1] == "/_sql")[2] == {"format": "json"}


@pytest.mark.parametrize("language,path", [("sql", "/_plugins/_sql"), ("ppl", "/_plugins/_ppl")])
def test_opensearch_is_asked_through_its_plugins(world, fake, language, path):
    _link(fake, kind="elasticsearch", options={"flavor": "opensearch", "language": language})
    out = _tool({"action": "query", "promql": "source=metricbeat-* | stats count() by host"})["output"]
    assert "- host=web1, c=12" in out
    call = next(s for s in fake.seen if s[1] == path)
    assert call[2] == {"format": "jdbc"} and json.loads(call[4])["query"].startswith("source=")


# ── New Relic ────────────────────────────────────────────────────────────────

def test_new_relic_health_is_nrql_over_systemsample(world, fake):
    _link(fake, kind="newrelic", auth="bearer", secret="NRAK-1", options={"account_id": "1234567"})
    text = _tool({"action": "health"})["output"]
    assert text.splitlines()[1] == "2 hosts, 1 needing attention:"
    assert "- web1: CPU 97%, memory 20%, fullest disk 10%. Attention: CPU 97%" in text
    call = next(s for s in fake.seen if s[1] == "/graphql")
    assert call[3]["API-Key"] == "NRAK-1" and call[3]["Authorization"] is None


def test_new_relic_query_is_nrql_and_a_bad_key_is_its_own_words(world, fake):
    _link(fake, kind="newrelic", auth="bearer", secret="NRAK-1", options={"account_id": "1234567"})
    out = _tool({"action": "query", "promql": "SELECT average(cpuPercent) FROM SystemSample SINCE 1 hour ago FACET hostname"})
    assert "hostname=web1, average.cpuPercent=12.5" in out["output"]
    bad = _link(fake, name="bad", kind="newrelic", auth="bearer", secret="NRAK-2", options={"account_id": "1234567"})
    assert "Invalid API key" in _run(B.test(bad))


def test_new_relic_open_incidents_are_alerts_and_closed_ones_are_not(world, fake):
    src = _link(fake, kind="newrelic", auth="bearer", secret="NRAK-1", options={"account_id": "1234567"})
    found = _run(B.alerts(src))
    assert len(found) == 1
    alert = A._alert(src, found[0]["labels"], found[0]["annotations"], found[0]["since"])
    assert (alert["alertname"], alert["severity"], alert["instance"]) == ("CPU above 90%", "critical", "web1")
    assert alert["summary"] == "web1: CPU above 90%" and alert["since"].startswith("20")
    assert "1 open incidents:" in _tool({"action": "alerts"})["output"]


def test_the_url_may_be_the_graphql_endpoint_itself(world, fake):
    src = _link(fake, kind="newrelic", url=fake.url + "/graphql", auth="bearer", secret="NRAK-1",
                options={"account_id": "1234567"})
    assert _run(B.test(src)).endswith("120 host samples in the last hour.")


# ── around them ──────────────────────────────────────────────────────────────

def test_the_form_offers_them_and_their_fields():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    html = (root / "static/index.html").read_text(encoding="utf-8")
    js = (root / "static/js/telemetrySettings.js").read_text(encoding="utf-8")
    for kind in ("datadog", "elasticsearch", "newrelic"):
        assert f'<option value="{kind}">' in html
    for el in ("telemetry-es-flavor", "telemetry-es-lang", "telemetry-es-index", "telemetry-nr-account",
               "telemetry-appkey"):
        assert f'id="{el}"' in html and el in js
    assert "body.secret = `${secretBox.value}:${appKey ? appKey.value : ''}`;" in js
    assert set(T.KINDS) == set(T.PROMQL_KINDS) | set(B.KINDS)
