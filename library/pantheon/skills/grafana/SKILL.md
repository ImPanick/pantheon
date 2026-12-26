---
name: grafana
description: Check Grafana's health, data sources, dashboards and firing alerts, and add silences, annotations and data sources.
version: 1.0.0
category: gear
tags: [grafana, dashboards, alerts, silences, data sources, annotations]
fits: [grafana]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

Grafana 11, 12 and 13 on a person's own server, port 3000.

## Procedure

1. **Login:** a service account token as the secret, with no user name: Administration, Users and access, Service accounts. The role Viewer looks, Editor also silences and annotates, Admin changes data sources. A user name and password work too, as HTTP Basic, unless Basic was turned off.
2. **Look:** `GET /api/health` version and whether its database answers.
   `GET /api/alertmanager/grafana/api/v2/alerts` what fires now, with labels.
   `GET /api/prometheus/grafana/api/v1/rules` every alert rule and its state.
   `GET /api/alertmanager/grafana/api/v2/silences` silences.
   `GET /api/datasources` data sources, `GET /api/datasources/uid/P8045C56BDA891CB2/health` whether one answers.
   `GET /api/search?type=dash-db&query=network` dashboards by name.
   `GET /api/dashboards/uid/cIBgcSjkk` one dashboard. On 13 the newer path is `GET /apis/dashboard.grafana.app/v1/namespaces/default/dashboards/cIBgcSjkk`.
   `GET /api/annotations?limit=20` latest marks and alert changes.
3. **Change:** silence an alert for a while: `POST /api/alertmanager/grafana/api/v2/silences {"matchers": [{"name": "alertname", "value": "HostDown", "isRegex": false, "isEqual": true}, {"name": "instance", "value": "web1", "isRegex": false, "isEqual": true}], "startsAt": "2027-01-05T20:00:00Z", "endsAt": "2027-01-05T22:00:00Z", "createdBy": "Apollo", "comment": "web1 patching"}` with `"save": {"quiet": "silenceID"}`
   Mark a moment on the graphs: `POST /api/annotations {"text": "web1 patched", "tags": ["maintenance"], "time": 1799179200000}` with `"save": {"mark": "id"}`
   Add a data source: `POST /api/datasources {"name": "Prometheus-2", "type": "prometheus", "url": "http://192.0.2.30:9090", "access": "proxy"}`
4. **Back:** `DELETE /api/alertmanager/grafana/api/v2/silence/{quiet}` (silence, not silences), `DELETE /api/annotations/{mark}`, `DELETE /api/datasources/name/Prometheus-2`.

## Pitfalls

- All matchers of a silence must fit. Copy the label names and values from the firing alert. Times are UTC and need the Z.
- An alert rule changed through `/api/v1/provisioning/alert-rules` can no longer be edited on the web page, unless the request carries the header `X-Disable-Provenance: true`.
- Leave dashboards and rules that come from files alone. Change the file.
- A dashboard is saved whole and answers here may be cut short, so never save one back from a read.
- From 13 on `/api` paths are deprecated in favor of `/apis`. They still work.

## Verification

- Read the silences again: the new one has `status.state` active or pending. For a data source, read its health.

## Reference

Checked against Grafana 11.6, 12.0 and 13.4, https://github.com/grafana/grafana/tree/v13.4.1/docs/sources/developer-resources/api-reference/http-api, https://github.com/grafana/grafana/blob/v13.4.1/docs/sources/shared/alerts/alerting_provisioning.md, https://github.com/grafana/grafana/blob/v13.4.1/pkg/services/ngalert/api/tooling/definitions/alertmanager.go, https://github.com/prometheus/alertmanager/blob/main/api/v2/openapi.yaml, 2026-12-26.
