# SPDX-License-Identifier: AGPL-3.0-or-later
"""The three big clouds' own monitoring, read like any other source
(`B2631`, phase 12 of the telemetry plan).

The owner, 2026-12-20: *"add more than just Grafana and Prometheus.. but more
of the other big name exporters as well (industry based). Make it easy"*, and
*"realistically we need to be as intensively inclusive to it all as we can
be"*.

  * **Amazon CloudWatch** — an access key pair, signed with Signature Version
    4 here (no SDK). `query` is Metrics Insights SQL through `GetMetricData`;
    `health` and `alerts` are the alarms in ALARM (`DescribeAlarms`).
  * **Azure Monitor** — an app registration's client id and secret, traded
    at the token endpoint the admin copies from the registration. `query`
    reads a resource's platform metrics; `health` and `alerts` are the fired
    alerts in the subscription (Alerts Management), Sev0 and Sev1 critical.
  * **Google Cloud Monitoring** — a service account's JSON key. Cloud
    Monitoring answers PromQL, so the source is a Prometheus API signed with
    a short-lived token: `query`, `range`, `health` and `anomalies` work as
    on any Prometheus, and `health` falls back to Compute Engine's own CPU
    per instance when no host exporter is there.

No cloud address ships in a default: the admin types the endpoint, the token
endpoint, or pastes the key that names its own (`Law 16`). Every request goes
through `telemetry_sources.request`. Tokens are kept in memory until shortly
before they expire, never written anywhere.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode, urlsplit

from src.telemetry_sources import TelemetryError

KINDS = ("cloudwatch", "azuremonitor", "gcp")
TITLES = {
    "cloudwatch": "Amazon CloudWatch (Metrics Insights and alarms)",
    "azuremonitor": "Azure Monitor (platform metrics and fired alerts)",
    "gcp": "Google Cloud Monitoring (PromQL)",
}
LANGUAGE = {
    "cloudwatch": 'Metrics Insights SQL, like SELECT AVG(CPUUtilization) FROM SCHEMA("AWS/EC2", InstanceId) '
                  "GROUP BY InstanceId",
    "azuremonitor": "a resource id, a bar, then metric names, like /subscriptions/…/virtualMachines/vm1 | "
                    "Percentage CPU, Available Memory Bytes",
    "gcp": "PromQL",
}
_REGION = re.compile(r"^[a-z]{2}(-gov|-iso[a-z]*)?-[a-z]+-\d{1,2}$")
_UUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
_GCP_PROJECT = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
_TOKENS: Dict[Tuple[str, str], Tuple[str, float]] = {}
_AZ_API = {"alerts": "2019-05-05-preview", "metrics": "2023-10-01"}


# ── options and sign-in ──────────────────────────────────────────────────────

def _https(raw: Any, what: str) -> str:
    text = str(raw or "").strip()
    parts = urlsplit(text)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise TelemetryError(f"Give the {what}, a full https:// address.")
    return text


def gcp_key(secret: str) -> Dict[str, Any]:
    try:
        key = json.loads(secret)
    except ValueError:
        raise TelemetryError("Paste the service account's whole JSON key as the secret.") from None
    if not isinstance(key, dict) or key.get("type") != "service_account" or not all(
            key.get(k) for k in ("client_email", "private_key", "token_uri")):
        raise TelemetryError("That is not a service account key: it needs type service_account, "
                             "client_email, private_key and token_uri.")
    _https(key["token_uri"], "key's token_uri")
    return key


def validate_options(kind: str, raw: Dict[str, Any]) -> Dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    if kind == "cloudwatch":
        region = str(raw.get("region") or "").strip().lower()
        if not _REGION.match(region):
            raise TelemetryError("Give the AWS region, like us-east-1.")
        return {"region": region}
    if kind == "azuremonitor":
        sub = str(raw.get("subscription_id") or "").strip()
        if not _UUID.match(sub):
            raise TelemetryError("Give the Azure subscription id (a GUID).")
        return {"subscription_id": sub.lower(),
                "token_endpoint": _https(raw.get("token_endpoint"),
                                         "app registration's OAuth 2.0 token endpoint (v2), from its Endpoints")}
    project = str(raw.get("project_id") or "").strip()
    if project and not _GCP_PROJECT.match(project):
        raise TelemetryError("A Google Cloud project id is 6 to 30 lower-case letters, digits and hyphens.")
    return {"project_id": project} if project else {}


def validate_secret(kind: str, auth: str, secret: str, keeps: bool, username: str = "") -> None:
    if kind in ("cloudwatch", "azuremonitor") and auth != "basic":
        raise TelemetryError({"cloudwatch": "CloudWatch signs in with an access key: pick User name and password, "
                                            "then the access key id and the secret access key.",
                              "azuremonitor": "Azure signs in with an app registration: pick User name and "
                                              "password, then its client id and client secret."}[kind])
    if kind == "gcp":
        if auth != "bearer":
            raise TelemetryError("Google Cloud signs in with a service account key: pick Bearer token and "
                                 "paste the whole JSON key.")
        if secret:
            gcp_key(secret)


def language_of(source: Dict[str, Any]) -> str:
    return LANGUAGE.get(source.get("kind"), "PromQL")


# ── CloudWatch: Signature Version 4 ──────────────────────────────────────────

def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def sigv4_headers(*, access_key: str, secret_key: str, region: str, service: str, host: str,
                  target: str, body: bytes, now: Optional[datetime] = None) -> Dict[str, str]:
    """The headers that sign one AWS JSON 1.0 POST to `/` (AWS's documented
    Signature Version 4: canonical request, string to sign, derived key)."""
    now = now or datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    day = now.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(body).hexdigest()
    headers = {"content-type": "application/x-amz-json-1.0", "host": host, "x-amz-date": amz_date,
               "x-amz-target": target}
    signed = ";".join(sorted(headers))
    canonical = "\n".join(["POST", "/", "", "".join(f"{k}:{headers[k]}\n" for k in sorted(headers)),
                           signed, payload_hash])
    scope = f"{day}/{region}/{service}/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    k = _sign(_sign(_sign(_sign(("AWS4" + secret_key).encode(), day), region), service), "aws4_request")
    signature = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    return {"Content-Type": headers["content-type"], "X-Amz-Date": amz_date, "X-Amz-Target": target,
            "Authorization": f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={signed}, "
                             f"Signature={signature}"}


def signed_host(url: str) -> str:
    """The Host header as the client sends it, which is what is signed: no
    default port (botocore signs the same)."""
    parts = urlsplit(url)
    default = {"https": 443, "http": 80}.get(parts.scheme)
    return (parts.hostname or "") + (f":{parts.port}" if parts.port and parts.port != default else "")


async def _cw(source: Dict[str, Any], action: str, body: Dict[str, Any]) -> Dict[str, Any]:
    from src import telemetry_sources as T
    raw_body = json.dumps(body).encode()
    url = source["url"].rstrip("/") + "/"
    headers = sigv4_headers(access_key=source.get("username") or "", secret_key=source.get("secret") or "",
                            region=(source.get("options") or {}).get("region", ""), service="monitoring",
                            host=signed_host(url), target=f"GraniteServiceVersion20100801.{action}",
                            body=raw_body)
    status, raw = await T.request(source, "POST", "", url=url, content=raw_body, headers=headers, signed=False)
    try:
        payload = json.loads(raw.decode("utf-8", "replace")) if raw else {}
    except ValueError:
        payload = None
    if status >= 400 or not isinstance(payload, dict):
        said = (payload or {}).get("message") or (payload or {}).get("Message") if isinstance(payload, dict) else None
        raise TelemetryError(f"{source.get('name') or 'CloudWatch'} said: {said or f'HTTP {status}'}")
    return payload


def _when(ts: Any) -> str:
    try:
        return datetime.fromtimestamp(float(ts), timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError):
        return str(ts or "")


async def _cw_alarms(source: Dict[str, Any]) -> List[Dict[str, Any]]:
    data = await _cw(source, "DescribeAlarms", {"StateValue": "ALARM", "MaxRecords": 100,
                                                "AlarmTypes": ["MetricAlarm", "CompositeAlarm"]})
    out = []
    for a in (data.get("MetricAlarms") or []) + (data.get("CompositeAlarms") or []):
        dims = ", ".join(f"{d.get('Name')}={d.get('Value')}" for d in a.get("Dimensions") or [])
        out.append({"name": str(a.get("AlarmName") or ""), "reason": str(a.get("StateReason") or "")[:300],
                    "since": _when(a.get("StateUpdatedTimestamp")), "where": dims,
                    "metric": str(a.get("MetricName") or "")})
    return out


async def _cw_query(source: Dict[str, Any], sql: str, minutes: int) -> str:
    from src.telemetry_backends import series_text
    end = int(time.time())
    period = max(60, (minutes * 60 // 240) // 60 * 60)
    data = await _cw(source, "GetMetricData", {
        "MetricDataQueries": [{"Id": "q1", "Expression": sql, "Period": period, "ReturnData": True}],
        "StartTime": end - minutes * 60, "EndTime": end, "MaxDatapoints": 10000, "ScanBy": "TimestampAscending"})
    errors = [m.get("Value") for m in data.get("Messages") or [] if m.get("Code") not in (None, "")]
    series = []
    for r in data.get("MetricDataResults") or []:
        for m in r.get("Messages") or []:
            errors.append(m.get("Value"))
        series.append({"target": r.get("Label") or r.get("Id"),
                       "datapoints": [[v, t] for v, t in zip(r.get("Values") or [], r.get("Timestamps") or [])]})
    text = series_text(series, minutes=minutes)
    return text + ("\n(" + "; ".join(str(e) for e in errors if e)[:500] + ")" if any(errors) else "")


# ── Azure Monitor ────────────────────────────────────────────────────────────

async def _token(source: Dict[str, Any], url: str, form: Dict[str, str],
                 cache_as: Dict[str, str] | None = None) -> str:
    """*cache_as* names the credential when *form* changes on every call:
    Google's signed assertion carries `iat`, so keyed on the form a call one
    second later missed the cache and signed in again (`B2669`)."""
    from src import telemetry_sources as T
    key = (source.get("id") or source.get("name") or "", hashlib.sha256(
        (url + json.dumps(cache_as if cache_as is not None else form, sort_keys=True)).encode()).hexdigest())
    cached = _TOKENS.get(key)
    if cached and cached[1] > time.time() + 60:
        return cached[0]
    status, raw = await T.request(source, "POST", "", url=url, content=urlencode(form).encode(), signed=False,
                                  headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        payload = json.loads(raw.decode("utf-8", "replace")) if raw else {}
    except ValueError:
        payload = {}
    token = payload.get("access_token") if isinstance(payload, dict) else None
    if status >= 400 or not token:
        said = (payload.get("error_description") or payload.get("error")) if isinstance(payload, dict) else None
        said = str(said or f"HTTP {status}").splitlines()[0][:300]
        raise TelemetryError(f"{source.get('name') or 'The cloud'} would not sign in: {said}")
    _TOKENS[key] = (token, time.time() + float(payload.get("expires_in") or 600))
    return token


async def _az(source: Dict[str, Any], path: str, params: Dict[str, Any]) -> Dict[str, Any]:
    from src import telemetry_sources as T
    o = source.get("options") or {}
    base = source["url"].rstrip("/")
    token = await _token(source, o["token_endpoint"], {
        "grant_type": "client_credentials", "client_id": source.get("username") or "",
        "client_secret": source.get("secret") or "", "scope": base + "/.default"})
    status, raw = await T.request(source, "GET", "", url=base + path, params=params, signed=False,
                                  headers={"Authorization": f"Bearer {token}"})
    try:
        payload = json.loads(raw.decode("utf-8", "replace")) if raw else {}
    except ValueError:
        payload = None
    if status >= 400 or not isinstance(payload, dict):
        err = (payload or {}).get("error") if isinstance(payload, dict) else None
        said = err.get("message") if isinstance(err, dict) else None
        raise TelemetryError(f"{source.get('name') or 'Azure Monitor'} said: {said or f'HTTP {status}'}")
    return payload


_AZ_RANK = {"Sev0": "critical", "Sev1": "critical", "Sev2": "warning", "Sev3": "warning", "Sev4": "info"}


async def _az_alerts(source: Dict[str, Any]) -> List[Dict[str, Any]]:
    sub = (source.get("options") or {}).get("subscription_id", "")
    data = await _az(source, f"/subscriptions/{sub}/providers/Microsoft.AlertsManagement/alerts", {
        "api-version": _AZ_API["alerts"], "monitorCondition": "Fired", "alertState": "New,Acknowledged",
        "timeRange": "30d", "pageCount": "250", "sortBy": "severity", "sortOrder": "asc"})
    out = []
    for a in data.get("value") or []:
        e = ((a.get("properties") or {}).get("essentials") or {})
        out.append({"name": str(a.get("name") or e.get("alertRule") or ""), "severity": str(e.get("severity") or ""),
                    "target": str(e.get("targetResourceName") or ""), "since": str(e.get("startDateTime") or ""),
                    "id": str(a.get("id") or "")})
    return out


async def _az_query(source: Dict[str, Any], text: str, minutes: int) -> str:
    from src.telemetry_backends import series_text
    resource, bar, names = text.partition("|")
    resource, names = resource.strip(), names.strip()
    if not bar or not resource.startswith("/subscriptions/") or not names:
        raise TelemetryError("Ask Azure Monitor with a resource id, a bar, then metric names: "
                             "/subscriptions/…/virtualMachines/vm1 | Percentage CPU")
    if ".." in resource or "?" in resource or "#" in resource:
        raise TelemetryError("That resource id has characters no resource id has.")
    interval = "PT1M" if minutes <= 240 else "PT1H"
    data = await _az(source, f"{resource.rstrip('/')}/providers/Microsoft.Insights/metrics", {
        "api-version": _AZ_API["metrics"], "metricnames": ",".join(n.strip() for n in names.split(",")),
        "timespan": f"PT{minutes}M", "interval": interval, "aggregation": "Average,Maximum"})
    series = []
    for metric in data.get("value") or []:
        name = (metric.get("name") or {}).get("localizedValue") or (metric.get("name") or {}).get("value")
        unit = metric.get("unit") or ""
        for ts in metric.get("timeseries") or []:
            dims = ", ".join(f"{m.get('name', {}).get('value')}={m.get('value')}" for m in ts.get("metadatavalues") or [])
            points = [[p.get("average"), p.get("timeStamp")] for p in ts.get("data") or []]
            series.append({"target": f"{name} ({unit})" + (f" {{{dims}}}" if dims else ""), "datapoints": points})
    return series_text(series, minutes=minutes)


# ── Google Cloud Monitoring ──────────────────────────────────────────────────

GCP_SCOPE = "https://www.googleapis.com/auth/monitoring.read"


async def gcp_token(source: Dict[str, Any]) -> str:
    import jwt
    key = gcp_key(source.get("secret") or "")
    now = int(time.time())
    try:
        assertion = jwt.encode({"iss": key["client_email"], "scope": GCP_SCOPE, "aud": key["token_uri"],
                                "iat": now, "exp": now + 3600}, key["private_key"], algorithm="RS256",
                               headers={"kid": key.get("private_key_id")} if key.get("private_key_id") else None)
    except Exception as exc:  # noqa: BLE001 — a key that cannot sign is the admin's to fix
        raise TelemetryError(f"The service account key could not sign ({exc.__class__.__name__}).") from None
    return await _token(source, key["token_uri"], {
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion},
        cache_as={"iss": key["client_email"], "scope": GCP_SCOPE,
                  "kid": key.get("private_key_id") or "",
                  "key": hashlib.sha256(str(key["private_key"]).encode()).hexdigest()})


def gcp_project(source: Dict[str, Any]) -> str:
    project = (source.get("options") or {}).get("project_id")
    if not project:
        try:
            project = gcp_key(source.get("secret") or "").get("project_id")
        except TelemetryError:
            project = None
    if not project:
        raise TelemetryError("Give the Google Cloud project id; the key names none.")
    return str(project)


def gcp_base(source: Dict[str, Any]) -> str:
    return f"{source['url'].rstrip('/')}/v1/projects/{gcp_project(source)}/location/global/prometheus"


async def gcp_instances(source: Dict[str, Any], host: Optional[str]) -> str:
    """Compute Engine's own CPU per instance, for a project with no host
    exporter: the agent still learns which VM is busy."""
    from src import telemetry_sources as T
    from src.telemetry_backends import hosts_text
    data = await T.ask(source, "query", {
        "query": "max by (instance_name) (avg_over_time(compute_googleapis_com:instance_cpu_utilization[10m])) * 100"})
    readings: Dict[str, Dict[str, float]] = {"cpu": {}}
    for r in (data or {}).get("result") or []:
        name = (r.get("metric") or {}).get("instance_name")
        try:
            v = float((r.get("value") or [0, "nan"])[1])
        except (TypeError, ValueError):
            continue
        if name and math.isfinite(v):
            readings["cpu"][name] = v
    return hosts_text(readings, host, [], empty="No Compute Engine instance reported CPU in the last 10 minutes.")


# ── the tool's actions ───────────────────────────────────────────────────────

async def health(source: Dict[str, Any], host: Optional[str] = None) -> str:
    kind = source.get("kind")
    if kind == "cloudwatch":
        alarms = await _cw_alarms(source)
        if host:
            alarms = [a for a in alarms if host.lower() in (a["name"] + a["where"]).lower()]
        lines = [f"{len(alarms)} CloudWatch alarms in ALARM" + (":" if alarms else ".")]
        lines += [f"- {a['name']}" + (f" ({a['where']})" if a["where"] else "") + f": {a['reason']} "
                  f"(since {a['since']})" for a in alarms[:60]]
        return "\n".join(lines)
    if kind == "azuremonitor":
        alerts = await _az_alerts(source)
        if host:
            alerts = [a for a in alerts if host.lower() in (a["name"] + a["target"]).lower()]
        lines = [f"{len(alerts)} Azure Monitor alerts fired" + (":" if alerts else ".")]
        lines += [f"- {a['target'] or '?'}: {a['name']} ({a['severity']}, since {a['since']})" for a in alerts[:60]]
        return "\n".join(lines)
    return await gcp_instances(source, host)


async def query(source: Dict[str, Any], text: str, *, minutes: int = 60) -> str:
    if source.get("kind") == "cloudwatch":
        return await _cw_query(source, text, minutes)
    return await _az_query(source, text, minutes)


async def alerts(source: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
    kind = source.get("kind")
    if kind == "cloudwatch":
        return [{"labels": {"alertname": a["name"][:200], "severity": "warning",
                            **({"cloudwatch_dimensions": a["where"]} if a["where"] else {})},
                 "annotations": {"summary": f"{a['name']}: {a['reason']}"}, "since": a["since"]}
                for a in await _cw_alarms(source)]
    if kind == "azuremonitor":
        return [{"labels": {"alertname": a["name"][:200], "severity": _AZ_RANK.get(a["severity"], "warning"),
                            "instance": a["target"], "azure_severity": a["severity"]},
                 "annotations": {"summary": f"{a['target']}: {a['name']}" if a["target"] else a["name"]},
                 "since": a["since"]}
                for a in await _az_alerts(source)]
    return None


async def test(source: Dict[str, Any]) -> str:
    name = source.get("name") or "The source"
    kind = source.get("kind")
    try:
        if kind == "cloudwatch":
            await _cw(source, "DescribeAlarms", {"MaxRecords": 1})
            return f"{name} answered: signed in to CloudWatch in {(source.get('options') or {}).get('region')}."
        if kind == "azuremonitor":
            alerts_now = await _az_alerts(source)
            return f"{name} answered: signed in to Azure, {len(alerts_now)} alerts fired."
        from src import telemetry_sources as T
        data = await T.ask(source, "query", {"query": "vector(1)"})
        return f"{name} answered: Cloud Monitoring's PromQL for project {gcp_project(source)}." if data else \
            f"{name} answered."
    except TelemetryError as exc:
        return str(exc)
