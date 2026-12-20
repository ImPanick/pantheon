# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2629` — InfluxDB, Graphite and Zabbix are linked as sources and read in
their own language (phase 10 of the telemetry plan).

The owner, 2026-12-20: *"add more than just Grafana and Prometheus.. but more
of the other big name exporters as well (industry based). Make it easy"*, and
*"realistically we need to be as intensively inclusive to it all as we can
be"*.

**Measured before this file:** a source was a Prometheus API or a Grafana in
front of one. Telegraf writing to InfluxDB, collectd or statsd writing to
Graphite, and every install monitored by Zabbix could not be linked, so the
agent had nothing to read there and a Zabbix disaster never reached the alert
watcher.

Driven: `src/telemetry_backends.py` and the `telemetry` tool against a fake on
loopback that answers in each backend's documented shapes (InfluxDB 1.x
`/query`, 2.x `/api/v2/query` CSV, 3.x `/api/v3/query_sql` and
`/api/v3/query_influxql`; Graphite `/render` and `/metrics/find`; Zabbix's
JSON-RPC 2.0 `apiinfo.version`, `user.login`, `trigger.get`, `host.get`,
`item.get`). The servers themselves could not be fetched where this was
written, so the shapes follow each project's API reference. Every request is
recorded and its method, path, parameters, sign-in and body asserted.
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import sqlite3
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

def _now() -> int:
    """The fake servers' clock, read when they answer. A module constant was
    read at collection, so in a long run "10 min ago" came out "40 min ago"."""
    return int(time.time())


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


def _flux_csv(rows):
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\r\n")
    w.writerow(["", "result", "table", "host", "_value"])
    for i, (host, v) in enumerate(rows):
        w.writerow(["", "_result", i, host, v])
    return out.getvalue() + "\r\n"


class _Fake:
    """InfluxDB 1/2/3, Graphite and Zabbix on one loopback port."""

    def __init__(self):
        self.seen = []
        self.zbx_header_ok = True     # False: a 5.4 to 6.2 Zabbix that wants the token in the body
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, body, ctype="application/json"):
                raw = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                p = urlsplit(self.path)
                q = {k: v[0] for k, v in parse_qs(p.query).items()}
                fake.seen.append(("GET", p.path, q, self.headers.get("Authorization"), None))
                if p.path == "/query":                      # InfluxDB 1.x
                    if "bad" in q["q"]:
                        return self._send(400, {"error": "error parsing query: found bad"})
                    key = "usage_idle" if '"cpu"' in q["q"] else "used_percent"
                    rows = {"usage_idle": [("web1", 4.0), ("db1", 70.0)],
                            "used_percent": [("web1", 50.0), ("db1", 95.5)]}[key]
                    if "SHOW" in q["q"]:
                        return self._send(200, {"results": [{"statement_id": 0, "series": [
                            {"name": "measurements", "columns": ["name"], "values": [["cpu"]]}]}]})
                    return self._send(200, {"results": [{"statement_id": 0, "series": [
                        {"name": "cpu" if key == "usage_idle" else "mem", "tags": {"host": h},
                         "columns": ["time", "v"], "values": [[_now(), v]]} for h, v in rows]}]})
                if p.path in ("/api/v3/query_sql", "/api/v3/query_influxql"):
                    if p.path.endswith("influxql"):
                        key = "cpu" if '"cpu"' in q["q"] else "mem"
                        vals = {"cpu": [("web1", 4.0)], "mem": [("web1", 91.0)]}[key]
                        return self._send(200, [{"iox::measurement": key, "time": "2026-12-20T10:00:00",
                                                 "host": h, "v": v} for h, v in vals])
                    return self._send(200, [{"host": "web1", "usage_user": 12.5}, {"host": "db1", "usage_user": 3}])
                if p.path == "/render":                     # Graphite
                    return self._send(200, [
                        {"target": "servers.web1.cpu", "tags": {}, "datapoints": [[1, _now() - 120], [None, _now() - 60], [5, _now()]]},
                        {"target": "servers.db1.cpu", "tags": {}, "datapoints": [[50, _now() - 120], [70, _now() - 60], [60, _now()]]}])
                if p.path == "/metrics/find":
                    return self._send(200, [{"id": "servers", "text": "servers", "leaf": 0},
                                            {"id": "carbon", "text": "carbon", "leaf": 0},
                                            {"id": "uptime", "text": "uptime", "leaf": 1}])
                return self._send(404, {"error": "not found"})

            def do_POST(self):
                p = urlsplit(self.path)
                q = {k: v[0] for k, v in parse_qs(p.query).items()}
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                auth = self.headers.get("Authorization")
                fake.seen.append(("POST", p.path, q, auth, body))
                if p.path == "/api/v2/query":               # InfluxDB 2.x
                    if auth != "Token tok2":
                        return self._send(401, {"code": "unauthorized", "message": "unauthorized access"})
                    flux = json.loads(body)["query"]
                    if "nonsense" in flux:
                        return self._send(400, {"code": "invalid", "message": "compilation failed: nonsense"})
                    if "usage_idle" in flux:
                        rows = [("web1", 3.0), ("db1", 60.0)]
                    elif '"disk"' in flux:
                        rows = [("web1", 40.0), ("db1", 88.0)]
                    else:
                        rows = [("web1", 30.0), ("db1", 20.0)]
                    return self._send(200, _flux_csv(rows).encode(), "text/csv")
                if p.path in ("/api_jsonrpc.php", "/zabbix/api_jsonrpc.php"):     # Zabbix
                    call = json.loads(body)
                    m = call["method"]
                    if m == "apiinfo.version":
                        assert auth is None and "auth" not in call
                        return self._send(200, {"jsonrpc": "2.0", "result": "7.0.6", "id": 1})
                    if m == "user.login":
                        ok = call["params"] == {"username": "ro", "password": "pw"}
                        return self._send(200, {"jsonrpc": "2.0", "result": "sess123", "id": 1} if ok else
                                          {"jsonrpc": "2.0", "error": {"code": -32602, "message": "Invalid params.",
                                                                       "data": "Incorrect user name or password."}, "id": 1})
                    token = (auth or "").replace("Bearer ", "") if fake.zbx_header_ok and auth else call.get("auth")
                    if token not in ("zbxtok", "sess123"):
                        return self._send(200, {"jsonrpc": "2.0", "error": {"code": -32602, "message": "Invalid params.",
                                                                            "data": "Not authorized."}, "id": 1})
                    if m == "user.logout":
                        return self._send(200, {"jsonrpc": "2.0", "result": True, "id": 1})
                    if m == "trigger.get":
                        return self._send(200, {"jsonrpc": "2.0", "id": 1, "result": [
                            {"triggerid": "101", "description": "Disk space is critically low on /", "priority": "5",
                             "lastchange": str(_now() - 600), "hosts": [{"hostid": "1", "name": "nas"}]},
                            {"triggerid": "102", "description": "High CPU utilization", "priority": "2",
                             "lastchange": str(_now() - 7200), "hosts": [{"hostid": "2", "name": "web1"}]}]})
                    if m == "host.get":
                        if call["params"].get("countOutput"):
                            return self._send(200, {"jsonrpc": "2.0", "result": "3", "id": 1})
                        if call["params"].get("search"):
                            return self._send(200, {"jsonrpc": "2.0", "result": [{"hostid": "2"}], "id": 1})
                        return self._send(200, {"jsonrpc": "2.0", "id": 1, "result": [
                            {"hostid": "1", "name": "nas", "interfaces": [{"available": "1", "type": "1"}]},
                            {"hostid": "2", "name": "web1", "interfaces": [{"available": "1", "type": "1"}]},
                            {"hostid": "3", "name": "printer", "interfaces": [{"available": "2", "type": "2"}]}]})
                    if m == "item.get":
                        return self._send(200, {"jsonrpc": "2.0", "id": 1, "result": [
                            {"name": "CPU utilization", "key_": "system.cpu.util", "lastvalue": "12.3456",
                             "units": "%", "lastclock": str(_now() - 30), "hosts": [{"name": "web1"}]}]})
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


def _link(world, fake, **kw):
    data = {"name": kw.pop("name", "src"), "url": fake.url, **kw}
    saved = T.save_source(data)
    return T._load(saved["id"])


def _tool(content):
    return _run(TT.run_telemetry(content, owner="admin"))


# ── linking ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("kind,options,saved", [
    ("influxdb", {"version": "1", "database": "telegraf"}, {"version": "1", "database": "telegraf"}),
    ("influxdb", {"version": "2", "org": "home", "bucket": "telegraf", "database": "x"},
     {"version": "2", "org": "home", "bucket": "telegraf"}),
    ("influxdb", {"version": "3", "database": "metrics"}, {"version": "3", "database": "metrics", "language": "sql"}),
    ("influxdb", {"version": "3", "database": "metrics", "language": "influxql"},
     {"version": "3", "database": "metrics", "language": "influxql"}),
    ("graphite", {"version": "9"}, {}),
    ("zabbix", {}, {}),
])
def test_each_backend_is_linked_with_what_it_needs_and_nothing_else(world, fake, kind, options, saved):
    source = _link(world, fake, kind=kind, options=options)
    assert source["kind"] == kind and source["options"] == saved
    assert "secret" not in T.list_sources()[0]


@pytest.mark.parametrize("options,says", [
    ({"version": "4", "database": "x"}, "version is 1, 2 or 3"),
    ({"version": "1"}, "database"),
    ({"version": "2", "org": "home"}, "bucket"),
    ({"version": "1", "database": 'tele"graf'}, "without quotes"),
    ({"version": "3", "database": "m", "language": "flux"}, "sql or influxql"),
])
def test_an_influxdb_missing_what_it_needs_is_refused_with_a_sentence(world, fake, options, says):
    with pytest.raises(T.TelemetryError) as err:
        _link(world, fake, kind="influxdb", options=options)
    assert says in str(err.value)


def test_a_database_from_before_gains_the_options_column(tmp_path, monkeypatch, caplog):
    import core.database as cdb
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE telemetry_sources (id VARCHAR PRIMARY KEY, name VARCHAR, kind VARCHAR, url VARCHAR)")
    conn.commit()
    conn.close()
    monkeypatch.setattr(cdb, "DATABASE_URL", f"sqlite:///{db}")
    cdb._migrate_add_telemetry_source_options()
    cdb._migrate_add_telemetry_source_options()        # twice is a no-op
    cols = [r[1] for r in sqlite3.connect(db).execute("PRAGMA table_info(telemetry_sources)")]
    assert cols.count("options") == 1
    assert "migration failed" not in caplog.text


# ── InfluxDB ─────────────────────────────────────────────────────────────────

def test_influxdb_1_health_reads_telegrafs_hosts_problems_first(world, fake):
    _link(world, fake, kind="influxdb", options={"version": "1", "database": "telegraf"},
          auth="basic", username="ro", secret="pw")
    out = _tool({"action": "health"})
    assert out["exit_code"] == 0, out
    text = out["output"]
    assert "2 hosts, 2 needing attention" in text
    assert "- web1: CPU 96%, memory 50%, fullest disk 50%. Attention: CPU 96%" in text
    assert "db1: CPU 30%, memory 96%" in text
    gets = [s for s in fake.seen if s[1] == "/query"]
    assert len(gets) == 3 and all(s[2]["db"] == "telegraf" and s[2]["epoch"] == "s" for s in gets)
    assert all(s[3].startswith("Basic ") for s in gets)
    assert any("\"cpu\" = 'cpu-total'" in s[2]["q"] for s in gets)


def test_influxdb_1_query_is_influxql_and_its_error_is_its_own(world, fake):
    _link(world, fake, kind="influxdb", options={"version": "1", "database": "telegraf"})
    out = _tool({"action": "query", "promql": 'SELECT last("usage_idle") FROM "cpu" GROUP BY "host"'})
    assert "2 rows:" in out["output"] and "measurement=cpu, host=web1" in out["output"]
    bad = _tool({"action": "query", "promql": "bad query"})
    assert bad["exit_code"] == 1 and "error parsing query" in bad["error"]


def test_influxdb_2_is_asked_in_flux_signed_with_token(world, fake):
    _link(world, fake, kind="influxdb", options={"version": "2", "org": "home", "bucket": "telegraf"},
          auth="bearer", secret="tok2")
    text = _tool({"action": "health"})["output"]
    assert "- db1: CPU 40%, memory 20%, fullest disk 88%. Attention: fullest disk 88%" in text
    assert "web1: CPU 97%" in text
    posts = [s for s in fake.seen if s[1] == "/api/v2/query"]
    assert len(posts) == 3 and all(s[2] == {"org": "home"} and s[3] == "Token tok2" for s in posts)
    body = json.loads(posts[0][4])
    assert body["type"] == "flux" and body["dialect"]["header"] is True and 'from(bucket: "telegraf")' in body["query"]
    rows = _tool({"action": "query", "promql": 'from(bucket: "telegraf") |> range(start: -5m)'})["output"]
    assert "host=web1, _value=30" in rows and "result=" not in rows and "table=" not in rows
    bad = _tool({"action": "query", "promql": "nonsense"})
    assert "compilation failed" in bad["error"]


def test_influxdb_3_is_asked_in_sql_and_its_health_in_influxql(world, fake):
    _link(world, fake, kind="influxdb", options={"version": "3", "database": "metrics"}, auth="bearer", secret="t3")
    rows = _tool({"action": "query", "promql": "SELECT host, usage_user FROM cpu LIMIT 2"})["output"]
    assert "host=web1, usage_user=12.5" in rows
    sql = [s for s in fake.seen if s[1] == "/api/v3/query_sql"][0]
    assert sql[2]["db"] == "metrics" and sql[2]["format"] == "json" and sql[3] == "Bearer t3"
    text = _tool({"action": "health"})["output"]
    assert "web1: CPU 96%, memory 91%" in text and "Attention: CPU 96%; memory 91%" in text
    assert any(s[1] == "/api/v3/query_influxql" for s in fake.seen)


def test_influxdb_3_asked_in_influxql_names_the_measurement(world, fake):
    _link(world, fake, kind="influxdb", options={"version": "3", "database": "metrics", "language": "influxql"})
    rows = _tool({"action": "query", "promql": 'SELECT last("usage_idle") AS "v" FROM "cpu" GROUP BY "host"'})["output"]
    assert "- measurement=cpu, time=2026-12-20T10:00:00, host=web1, v=4" in rows
    assert "iox::" not in rows


def test_hosts_needing_attention_come_first_and_a_name_narrows():
    text = B.hosts_text({"cpu": {"a": 10.0, "b": 95.0}, "mem": {"a": 20.0, "b": 30.0}}, None, [], empty="none")
    assert text.splitlines()[1].startswith("- b: CPU 95%") and text.splitlines()[2].startswith("- a: CPU 10%")
    assert "1 hosts, 0 needing" in B.hosts_text({"cpu": {"alpha": 1.0, "b": 95.0}}, "ALP", [], empty="none")
    assert B.hosts_text({}, None, ["cpu: refused"], empty="Nothing.") == "Nothing.\n(cpu: refused)"


# ── Graphite ─────────────────────────────────────────────────────────────────

def test_graphite_query_is_a_render_target_summarised_per_series(world, fake):
    _link(world, fake, kind="graphite")
    out = _tool({"action": "query", "promql": "servers.*.cpu", "minutes": 30})["output"]
    assert "2 series over the last 30 minutes:" in out
    lines = out.splitlines()
    assert lines[2].startswith("- servers.db1.cpu: last 60, min 50, max 70, mean 60")
    assert "- servers.web1.cpu: last 5, min 1, max 5, mean 3, 1 of 3 points empty" in out
    render = [s for s in fake.seen if s[1] == "/render"][0]
    assert render[2] == {"target": "servers.*.cpu", "from": "-30min", "until": "now", "format": "json",
                         "maxDataPoints": "240"}
    ranged = _tool({"action": "range", "promql": "servers.*.cpu", "minutes": 120})
    assert "over the last 120 minutes" in ranged["output"]


def test_graphite_health_shows_the_top_of_the_tree(world, fake):
    _link(world, fake, kind="graphite")
    text = _tool({"action": "health"})["output"]
    assert "no fixed host schema" in text and "servers.*, carbon.*, uptime" in text


# ── Zabbix ───────────────────────────────────────────────────────────────────

def test_zabbix_health_is_its_problems_and_unreachable_hosts(world, fake):
    _link(world, fake, kind="zabbix", url=fake.url + "/zabbix", auth="bearer", secret="zbxtok")
    text = _tool({"action": "health"})["output"]
    assert "3 monitored hosts, 1 with an interface Zabbix cannot reach; 2 problems." in text
    assert "- nas: Disk space is critically low on / (disaster, since 10 min ago)" in text
    assert "- web1: High CPU utilization (warning, since 2 h ago)" in text
    assert "Unreachable: printer" in text
    calls = [s for s in fake.seen if s[1] == "/zabbix/api_jsonrpc.php"]
    assert all(s[3] == "Bearer zbxtok" for s in calls)
    trig = json.loads(calls[0][4])
    assert trig["method"] == "trigger.get" and trig["params"]["only_true"] is True
    assert trig["params"]["expandDescription"] is True and "auth" not in trig


def test_zabbix_before_6_4_gets_its_token_in_the_body(world, fake):
    fake.zbx_header_ok = False
    _link(world, fake, kind="zabbix", url=fake.url + "/zabbix/api_jsonrpc.php", auth="bearer", secret="zbxtok")
    assert "2 problems" in _tool({"action": "health"})["output"]
    assert any('"auth": "zbxtok"' in (s[4] or "") for s in fake.seen)


def test_zabbix_with_a_password_signs_in_and_out(world, fake):
    _link(world, fake, kind="zabbix", auth="basic", username="ro", secret="pw")
    out = _tool({"action": "query", "promql": "CPU utilization", "host": "web1"})["output"]
    assert "- web1: CPU utilization [system.cpu.util] = 12.35 % (1 min ago)" in out
    methods = [json.loads(s[4])["method"] for s in fake.seen if s[4]]
    assert methods[0] == "user.login" and methods[-1] == "user.logout"
    item = next(json.loads(s[4]) for s in fake.seen if s[4] and json.loads(s[4])["method"] == "item.get")
    assert item["params"]["search"] == {"name": "CPU utilization", "key_": "CPU utilization"}
    assert item["params"]["hostids"] == ["2"] and item["params"]["searchByAny"] is True


def test_zabbix_test_says_its_version_and_its_hosts(world, fake):
    src = _link(world, fake, kind="zabbix", auth="bearer", secret="zbxtok")
    assert _run(T.test_source(src)).endswith("answered: Zabbix 7.0.6, 3 hosts.")
    wrong = _link(world, fake, name="wrong", kind="zabbix", auth="bearer", secret="nope")
    assert "Not authorized" in _run(T.test_source(wrong))


def test_zabbix_problems_reach_the_alert_watcher_by_severity(world, fake):
    src = _link(world, fake, kind="zabbix", auth="bearer", secret="zbxtok")
    found = _run(B.alerts(src))
    shaped = [A._alert(src, a["labels"], a["annotations"], a["since"]) for a in found]
    assert [(a["alertname"], a["severity"], a["instance"]) for a in shaped] == [
        ("Disk space is critically low on /", "critical", "nas"), ("High CPU utilization", "warning", "web1")]
    assert shaped[0]["summary"] == "nas: Disk space is critically low on /"
    assert A.wants_goal(shaped[0], "critical") and not A.wants_goal(shaped[1], "critical")
    alerts = _tool({"action": "alerts"})["output"]
    assert "2 problems:" in alerts and "(disaster, since" in alerts


def test_the_watcher_reads_zabbix_and_skips_a_backend_with_no_alerts(world, fake, monkeypatch):
    _link(world, fake, name="zbx", kind="zabbix", auth="bearer", secret="zbxtok")
    _link(world, fake, name="influx", kind="influxdb", options={"version": "1", "database": "telegraf"})
    A._firing.clear()
    monkeypatch.setattr(A, "announce", lambda started, stopped: [])
    counts = _run(A.watch_once())
    assert counts["sources"] == 2 and A._last_round["problems"] == []
    assert len(next(v for v in A._firing.values())) == 2


# ── the tool around them ─────────────────────────────────────────────────────

def test_sources_says_how_each_backend_is_asked(world, fake):
    _link(world, fake, name="tele", kind="influxdb", options={"version": "2", "org": "o", "bucket": "b"})
    _link(world, fake, name="gr", kind="graphite")
    _link(world, fake, name="zbx", kind="zabbix")
    text = _tool({"action": "sources"})["output"]
    assert "“gr”: graphite, asked in a Graphite render target" in text
    assert "“tele”: influxdb, asked in Flux" in text
    assert "“zbx”: zabbix, asked in words in an item's name or key" in text
    # `B2630` widened the line to the hosted backends.
    assert "A source that is not a Prometheus answers health and query" in text


def test_a_prometheus_only_action_says_what_the_backend_answers(world, fake):
    _link(world, fake, kind="zabbix")
    out = _tool({"action": "devices"})
    assert out["exit_code"] == 1
    assert "ask it with health, query (words in an item's name or key, like CPU utilization or vfs.fs.size), or alerts" in out["error"]
    with pytest.raises(T.TelemetryError) as err:
        _run(T.ask(T.pick_source(None), "query", {"query": "up"}))
    assert "not a Prometheus API" in str(err.value)
    assert not [s for s in fake.seen if s[1].startswith("/api/v1/")]


def test_the_form_offers_the_backends_and_an_influxdbs_fields():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    html = (root / "static/index.html").read_text(encoding="utf-8")
    js = (root / "static/js/telemetrySettings.js").read_text(encoding="utf-8")
    for kind in ("influxdb", "graphite", "zabbix"):
        assert f'<option value="{kind}">' in html
    for el in ("telemetry-influx-version", "telemetry-influx-db", "telemetry-influx-org",
               "telemetry-influx-bucket", "telemetry-influx-lang"):
        assert f'id="{el}"' in html and el in js
    assert "if (d.summary)" in js and "body.options = { version:" in js
    assert set(T.KINDS) == set(T.PROMQL_KINDS) | set(B.KINDS)
