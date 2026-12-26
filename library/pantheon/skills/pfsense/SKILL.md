---
name: pfsense
description: Read and change a pfSense firewall through the pfSense-pkg-RESTAPI package: rules, aliases, DHCP leases, DNS names, logs.
version: 1.0.0
category: gear
tags: [pfsense, firewall, rules, alias, dhcp, unbound, router]
fits: [pfsense, pf sense, netgate]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

pfSense CE 2.8.1 to 2.9.2 or Plus 25.11.1 to 26.07 with the pfSense-pkg-RESTAPI v2 package installed. This API is that package: free, from pfrest.org, not part of pfSense and not made by Netgate. No package, no answers here.

## Procedure

1. **Login:** An API key, made under System > REST API > Keys. It has the rights of the user who made it. Turn the key method on under System > REST API > Settings, Authentication Methods: only name and password is on at first. The key goes in the secret field, any label in the user name field. A local user's name and password works too.
2. **Look:** `GET /api/v2/system/version` version; `GET /api/v2/status/system` CPU, memory, uptime; `GET /api/v2/status/services` services; `GET /api/v2/status/interfaces` interfaces, addresses, errors; `GET /api/v2/status/gateways` gateways, loss, delay; `GET /api/v2/firewall/rules` rules, add `?descr__contains=web` to narrow; `GET /api/v2/status/dhcp_server/leases` leases; `GET /api/v2/status/logs/firewall?limit=100&reverse=true` firewall log, `/status/logs/system` for the system's.
3. **Change:** Rule: `POST /api/v2/firewall/rule {"type": "pass", "interface": ["lan"], "ipprotocol": "inet", "protocol": "tcp", "source": "10.0.0.0/24", "destination": "10.0.0.20", "destination_port": "443", "descr": "web to nas"}`, save `{"rule": "data.tracker"}`. Address in alias 0 (its `id` from `GET /api/v2/firewall/aliases`): `PATCH /api/v2/firewall/alias {"id": 0, "address": ["203.0.113.5"], "append": true}`. Then for both `POST /api/v2/firewall/apply`. DNS name: `POST /api/v2/services/dns_resolver/host_override {"host": "nas", "domain": "home.example", "ip": ["10.0.0.20"]}`, then `POST /api/v2/services/dns_resolver/apply`.
4. **Back:** `DELETE /api/v2/firewall/rules?tracker={rule}`. `PATCH /api/v2/firewall/alias {"id": 0, "address": ["203.0.113.5"], "remove": true}`. `DELETE /api/v2/services/dns_resolver/host_overrides?host=nas&domain=home.example`. Each needs its apply again. There is no timed rollback, and the API can list old configs but not restore one. Try a change first by adding `"dry_run": true` to its body: it is checked and nothing is written.

## Pitfalls

- Nothing works until the apply. An `id` is only a place in the list and moves when something is deleted, so read it right before use, and take a rule back by its `tracker`.
- Rules match top down and a new one goes last, below any block. `"placement": 0` puts it at that place in the whole list.
- Without `append`, an alias's `address` replaces the whole list. An update of pfSense removes the package.

## Verification

- `GET /api/v2/firewall/apply` says `applied` true with nothing pending. Then read the rule again.

## Reference

Checked against pfSense-pkg-RESTAPI 2.11.1 on pfSense CE 2.8.1 to 2.9.2 and Plus 25.11.1 to 26.07.2, https://pfrest.org/INSTALL_AND_CONFIG/, https://pfrest.org/AUTHENTICATION_AND_AUTHORIZATION/, https://pfrest.org/COMMON_CONTROL_PARAMETERS/, https://pfrest.org/WORKING_WITH_OBJECT_IDS/, https://pfrest.org/ENDPOINT_TYPES/, https://github.com/pfrest/pfSense-pkg-RESTAPI, 2026-12-26.
