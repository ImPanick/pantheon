---
name: vyos
description: Read and change a VyOS router through its HTTPS API: config, firewall rules, routes, DNS names, with a commit that undoes itself.
version: 1.0.0
category: gear
tags: [vyos, router, firewall, routes, nat, commit]
fits: [vyos]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

A VyOS router, 1.4 or 1.5, with its HTTPS API turned on.

## Procedure

1. **Login:** An API key, set in the router's configuration: `service https api keys id pantheon key` and a long random value; 1.5 also needs `service https api rest`. The key goes in the secret field, its id in the user name field. Every key has full rights. It travels in the body of each request as `"key": "{secret}"`, and Pantheon fills it in.
2. **Look:** Every read but one is a POST. State: `POST /show {"key": "{secret}", "op": "show", "path": ["version"]}`. Other paths: `["interfaces"]`, `["ip", "route"]`, `["firewall"]` rules with counters, `["dhcp", "server", "leases"]`, `["log", "tail", "50"]`, `["system", "commit"]` who changed what and when. Config: `POST /retrieve {"key": "{secret}", "op": "showConfig", "path": ["firewall", "ipv4"]}`, an empty path gives all of it. `GET /info` version and name, 1.5 only.
3. **Change:** All parts of one thing in one request, since each request is a commit. Rule: `POST /configure {"key": "{secret}", "commands": [{"op": "set", "path": ["firewall", "ipv4", "forward", "filter", "rule", "110", "action", "accept"]}, {"op": "set", "path": ["firewall", "ipv4", "forward", "filter", "rule", "110", "protocol", "tcp"]}, {"op": "set", "path": ["firewall", "ipv4", "forward", "filter", "rule", "110", "destination", "address", "10.0.0.20"]}, {"op": "set", "path": ["firewall", "ipv4", "forward", "filter", "rule", "110", "destination", "port", "443"]}], "confirm_time": 5}`. On 1.5 `confirm_time` undoes it after 5 minutes unless `POST /config-file {"key": "{secret}", "op": "confirm"}` follows. Once it works, `POST /config-file {"key": "{secret}", "op": "save"}`. A route is the path `["protocols", "static", "route", "10.0.50.0/24", "next-hop", "10.0.0.2"]`.
4. **Back:** `POST /configure {"key": "{secret}", "op": "delete", "path": ["firewall", "ipv4", "forward", "filter", "rule", "110"]}`, then save. Check first that the rule number is free: `"op": "exists"` on `/retrieve`.

## Pitfalls

- Without save, a change is live but gone after a reboot.
- 1.4 has no `confirm_time`: there a change stays, with no timer. On 1.5 an unconfirmed change reboots the router to the saved config, unless `system config-management commit-confirm action` is `reload`.
- `delete` takes everything under its path. `showConfig` on an empty path answers 400, which means nothing is set there.

## Verification

- `showConfig` on the same path shows it. `["firewall"]` on `/show` counts its packets.

## Reference

Checked against VyOS 1.4 and 1.5, https://docs.vyos.io/en/1.5/automation/vyos-api.html, https://docs.vyos.io/en/1.5/configuration/service/https.html, https://docs.vyos.io/en/1.5/configuration/firewall/ipv4.html, https://docs.vyos.io/en/1.4/automation/vyos-api.html, https://github.com/vyos/vyos-documentation, https://github.com/vyos/vyos-1x, 2026-12-26.
