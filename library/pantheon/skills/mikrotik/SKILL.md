---
name: mikrotik
description: Read and change a MikroTik router through the RouterOS 7 REST API: firewall, address lists, leases, routes, DNS, logs.
version: 1.0.0
category: gear
tags: [mikrotik, routeros, router, firewall, dhcp, dns, routes]
fits: [mikrotik, routeros, router os, routerboard]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

A MikroTik device running RouterOS 7 (7.24 to 7.26 checked).

## Procedure

1. **Login:** A user of its own under System > Users, in a group with the policies `read`, `api` and `rest-api`, plus `write` and `test` to make changes. User name and password go in the two fields. IP > Services needs `www-ssl` enabled with a certificate, since `www` is plain http.
2. **Look:** Each menu is a path. `GET /rest/system/resource` version, uptime, CPU, memory; `GET /rest/interface` ports, `running`; `GET /rest/ip/address` addresses; `GET /rest/ip/route` routes; `GET /rest/ip/dhcp-server/lease` leases; `GET /rest/ip/firewall/filter` rules in order; `GET /rest/log` log, use `find`; `GET /rest/system/history` the last 100 changes and who made them. Narrow by exact value: `GET /rest/interface?type=ether&.proplist=name,running`.
3. **Change:** PUT adds. Give each thing a `comment` of its own. Rule: `PUT /rest/ip/firewall/filter {"chain": "forward", "action": "accept", "protocol": "tcp", "src-address": "10.0.0.0/24", "dst-address": "10.0.0.20", "dst-port": "443", "comment": "pantheon-web-nas", "place-before": "*A"}`, where `*A` is the `.id` of the drop rule it must stand above. DNS name: `PUT /rest/ip/dns/static {"name": "nas.home.example", "address": "10.0.0.20", "comment": "pantheon nas"}`. Address on a list for a day, gone by itself: `PUT /rest/ip/firewall/address-list {"list": "blocked", "address": "203.0.113.5", "timeout": "1d"}`. To edit one: `PATCH /rest/ip/firewall/filter/*9 {"disabled": "true"}`.
4. **Back:** By comment: `POST /rest/execute {"script": "/ip/firewall/filter/remove [find comment=\"pantheon-web-nas\"]", "as-string": ""}`, or with the `.id` you read: `DELETE /rest/ip/firewall/filter/*9`. There is no commit and no safe mode here, so for a change that could lock you out, put a timer in first: `PUT /rest/system/scheduler {"name": "pantheon-back", "interval": "5m", "on-event": "/ip/firewall/filter/remove [find comment=\"pantheon-web-nas\"]"}`, then make the change, check it, and end with `DELETE /rest/system/scheduler/pantheon-back`.

## Pitfalls

- Every change is live at once. A rule without `place-before` goes last, after any drop, and does nothing.
- A POST with nothing to say still sends `{}`. Answers hold text: `"true"`, `"443"`.
- A request ends after 60 seconds, so give `count` to a ping: `POST /rest/ping {"address": "10.0.0.20", "count": "3"}`.
- 401 can also mean the group lacks `rest-api`.

## Verification

- `GET /rest/ip/firewall/filter?comment=pantheon-web-nas` gives rules with exactly that comment. History shows the change too.

## Reference

Checked against RouterOS 7.24 to 7.26, https://manual.mikrotik.com/docs/developer-guides/rest-api/, https://manual.mikrotik.com/docs/7.24/developer-guides/rest-api/, https://manual.mikrotik.com/docs/getting-started/configuration-management/, https://manual.mikrotik.com/docs/system-information-and-utilities/scheduler/, https://manual.mikrotik.com/docs/firewall-and-quality-of-service/firewall/filter/, https://manual.mikrotik.com/docs/network-management/dns/, https://manual.mikrotik.com/docs/cli-reference/user/group/, 2026-12-26.
