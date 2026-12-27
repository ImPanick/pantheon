---
name: juniper-junos
description: Read and change a Juniper Junos switch, router or firewall over its REST API: ports, VLANs, BGP, alarms, timed commits.
version: 1.0.0
category: gear
tags: [juniper, junos, switch, router, srx, vlan, bgp, commit]
fits: [juniper, junos, juniper ex, juniper qfx, juniper mx, juniper srx, vsrx, vmx, vqfx]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

A Juniper EX, QFX, MX or SRX on Junos 23 or 24 with the REST service on.

## Procedure

1. **Login:** A Junos login user, name in the user name field, password in the secret field. Class `read-only` looks, changing needs configure rights. The box needs `set system services rest https`, which answers on port 3443. Port 3000 is plain http, so leave it off.
2. **Look:** `GET /rpc/get-software-information@format=json` version; `GET /rpc/get-interface-information@format=json` ports; `GET /rpc/get-interface-information?interface-name=ge-0/0/10` one port, as XML; `GET /rpc/get-vlan-information@format=json`; `GET /rpc/get-lldp-neighbors-information@format=json`; `GET /rpc/get-bgp-summary-information@format=json`; `GET /rpc/get-alarm-information@format=json` alarms; `GET /rpc/get-route-engine-information@format=json` processor, memory, uptime; `GET /rpc/get-commit-information@format=json` who changed what, when.
3. **Change:** One POST with headers `Content-Type: application/xml` and `Accept: application/json`, a body of XML in this order, set lines inside `configuration-set`: `POST /rpc?stop-on-error=1 <lock-configuration/><load-configuration action="set" format="text"><configuration-set>set vlans cameras vlan-id 30</configuration-set></load-configuration><commit-configuration><confirmed/><confirm-timeout>10</confirm-timeout></commit-configuration><unlock-configuration/>`. It is live for ten minutes. Check, then keep it: `POST /rpc?stop-on-error=1 <commit-configuration/>`. That also saves it, there is no other save step.
4. **Back:** Don't keep it, and the box goes back by itself. After it was kept, the same POST with `<load-configuration compare="rollback" rollback="1"/>` in place of the load, which is the config before the last commit, or with the opposite line, such as `delete vlans cameras`.

## Pitfalls

- Without `stop-on-error=1` the box ignores a failed line and commits the rest.
- Not kept within the time means gone.
- Status 200 can hold an error. Read every part of the answer for `error`.
- Only names that start with `get-` are a look. Others, such as a reboot, run by a plain GET too.
- Rollback 1 takes back the last commit, whoever made it. Read the commit list first.
- 64 connections at most by default.

## Verification

- Read the VLAN or port again. The commit list shows the new commit on top. Read once more when the ten minutes are over, to be sure it stayed.

## Reference

Checked against the Juniper Junos REST API Guide of December 2025 and the Junos 24.4 YANG models, https://www.juniper.net/documentation/us/en/software/junos/rest-api/rest-api.pdf, https://www.juniper.net/documentation/us/en/software/junos/rest-api/topics/task/rest-api-submitting-get-request.html, https://www.juniper.net/documentation/us/en/software/junos/junos-xml-protocol/topics/ref/tag/junos-xml-protocol-commit-configuration.html, https://www.juniper.net/documentation/us/en/software/junos/junos-xml-protocol/topics/task/junos-xml-protocol-configuration-committing-with-confirmation.html, https://www.juniper.net/documentation/us/en/software/junos/junos-xml-protocol/topics/task/junos-xml-protocol-configuration-data-uploading-format.html, https://github.com/Juniper/yang/tree/master/24.4, https://github.com/Juniper/py-junos-eznc, 2026-12-26.
