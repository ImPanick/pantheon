---
name: omada
description: Read and change a TP-Link Omada network through the controller's Open API: devices, clients, switch ports, alerts, blocks.
version: 1.0.0
category: gear
tags: [omada, tp-link, wifi, access point, switch, gateway, controller, clients]
fits: [omada, tp link omada, omada sdn, omada controller, omada software controller, oc200, oc300, oc400]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

A TP-Link Omada Network Controller 6.x, or 5.12.2 or newer, with its Open API.

## Procedure

1. **Login:** In the controller's Global view: Settings > Platform Integration > Open API, add an app in Client mode, role and sites as small as will do. The client ID goes in the user name field, the client secret in the secret field. From 6.4 an API key is simpler: permission View to look, Full Access to change, the key (`AK-...`) in the secret field. The app's View page also shows the Omada ID, which every path needs, so ask for it.
2. **Look:** The Omada ID and site id below are examples, put the real ones in their place. `GET /openapi/v1/de382a0e78f4deb681f3128c3e75dbd1/sites?page=1&pageSize=20` sites and their ids; `GET /openapi/v1/de382a0e78f4deb681f3128c3e75dbd1/sites/640effd1b3f2ae5b912275ec/devices?page=1&pageSize=100` devices, `status` 1 connected, 0 not, 2 pending, with firmware and load; `GET /openapi/v1/de382a0e78f4deb681f3128c3e75dbd1/sites/640effd1b3f2ae5b912275ec/clients?page=1&pageSize=100` clients. In place of `clients?page=1&pageSize=100`: `clients/AA-BB-CC-DD-EE-FF` one client; `switches/ports/overview`; `switches/ports/poe-info`; `logs/alerts?page=1&pageSize=50&filters.timeStart=1798243200000&filters.timeEnd=1798329600000` alerts, both times in milliseconds and required.
3. **Change:** Switch port 5 off: `PUT /openapi/v1/de382a0e78f4deb681f3128c3e75dbd1/sites/640effd1b3f2ae5b912275ec/switches/AA-BB-CC-DD-EE-FF/ports/5/status {"status": 0}`. Block a client: `POST /openapi/v1/de382a0e78f4deb681f3128c3e75dbd1/sites/640effd1b3f2ae5b912275ec/clients/AA-BB-CC-DD-EE-FF/block`. Restart a device: `POST /openapi/v1/de382a0e78f4deb681f3128c3e75dbd1/sites/640effd1b3f2ae5b912275ec/devices/AA-BB-CC-DD-EE-FF/reboot`. No save step.
4. **Back:** The port request with `{"status": 1}`. The block's address with `unblock` at the end. A restart has no way back, and there is no savepoint.

## Pitfalls

- Status 200 can hold a refusal. Only `"errorCode": 0` is good, `msg` says the rest.
- -1007 means the app's role lacks that right.
- A MAC is written with dashes and capitals.
- A port in a stack, a mirror or an aggregate refuses the port request.
- Lists come in pages, starting at 1.

## Verification

- Read `switches/ports/overview`, or the client, again.

## Reference

Checked against Omada Software Controller 6.5.0 Open API documents and release notes back to 5.12.2, https://omada-northbound-docs.tplinkcloud.com/guides/organization-level-access-guide, https://omada-northbound-docs.tplinkcloud.com/models/software/6.5.0/network/getDeviceList, https://omada-northbound-docs.tplinkcloud.com/models/software/6.5.0/network/setPortModeForGivenPort_1, https://omada-northbound-docs.tplinkcloud.com/models/software/6.5.0/network/blockClient, https://support.omadanetworks.com/sa/document/139218/, https://static.tp-link.com/upload/software/2023/202307/20230712/Windows%20Release%20Note.pdf, 2026-12-26.
