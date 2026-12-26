---
name: adguard-home
description: Read and change AdGuard Home through its API, from DNS rewrites, clients, filters and protection to the query log.
version: 1.0.0
category: gear
tags: [adguard, dns, blocking, rewrites, filters, query log]
fits: [adguard, adguard home, adguardhome]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

AdGuard Home 0.107 and 1.0, the server a person runs. Not the AdGuard DNS cloud service.

## Procedure

1. **Login:** the web page's own user name and password, sent as HTTP Basic. There are no API keys and no smaller rights.
2. **Look:** `GET /control/status` version, whether it runs, whether protection is on.
   `GET /control/querylog?search=example.com&limit=50` who asked for a name, the answer and the reason. `search` takes a client address too.
   `GET /control/filtering/check_host?name=www.example.com&client=192.0.2.20` whether a name is blocked for a client, and by which rule.
   `GET /control/rewrite/list` its own DNS answers.
   `GET /control/clients` known clients. `GET /control/filtering/status` the filter lists and own rules.
   `GET /control/dns_info` upstream servers. `GET /control/dhcp/status` its DHCP server and leases.
   `GET /control/stats` totals.
3. **Change:** answer a name itself: `POST /control/rewrite/add {"domain": "nas.example.com", "answer": "192.0.2.10"}`
   Change one: `PUT /control/rewrite/update {"target": {"domain": "nas.example.com", "answer": "192.0.2.10"}, "update": {"domain": "nas.example.com", "answer": "192.0.2.11"}}`
   Pause protection for five minutes, in milliseconds: `POST /control/protection {"enabled": false, "duration": 300000}`
   Subscribe to a list: `POST /control/filtering/add_url {"name": "Example list", "url": "https://example.com/filter.txt", "whitelist": false}`
4. **Back:** `POST /control/rewrite/delete {"domain": "nas.example.com", "answer": "192.0.2.10"}`, the same PUT with target and update swapped, `POST /control/protection {"enabled": true}`, `POST /control/filtering/remove_url {"url": "https://example.com/filter.txt", "whitelist": false}`.

## Pitfalls

- `POST /control/filtering/set_rules {"rules": ["@@||www.example.com^"]}` replaces every rule the person wrote. Read `user_rules` in the filtering status first and send all of them with the new one.
- A rewrite is named by its domain and its answer together. Both must match to change or delete it.
- A client update replaces the client's data, so read it first and send it whole.
- Version 1.0 removed old paths such as `/control/clients/find`, `/control/querylog_info` and `/control/stats_info`.

## Verification

- Read the list again, then ask a machine `diagnose lookup` for the name. Changes hold at once, but devices keep old answers until their ttl ends.

## Reference

Checked against AdGuard Home 1.0.3 and 0.107.80, https://github.com/AdguardTeam/AdGuardHome/blob/master/openapi/openapi.yaml, https://github.com/AdguardTeam/AdGuardHome/blob/master/openapi/CHANGELOG.md, 2026-12-26.
