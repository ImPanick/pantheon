---
name: opnsense
description: Read and change an OPNsense firewall through its API: rules, aliases, DHCP leases, DNS host overrides, health and updates.
version: 1.0.0
category: gear
tags: [opnsense, firewall, rules, alias, dhcp, unbound, router]
fits: [opnsense, opn sense]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

An OPNsense firewall, 25.7 to 26.7 (core API, no plugin needed).

## Procedure

1. **Login:** An API key: System > Access > Users, the ticket button on a user downloads it once. The key goes in the user name field, the secret in the secret field. Give that user only the privileges it needs.
2. **Look:** `GET /api/diagnostics/system/system_information` version; `GET /api/core/service/search` services, `running` 1 or 0; `GET /api/interfaces/overview/interfaces_info` interfaces and addresses; `GET /api/routes/gateway/status` gateways, loss, delay; `GET /api/firewall/filter/search_rule?interface=lan&show_all=1` one interface's rules; `GET /api/diagnostics/firewall/log?limit=200` latest passes and blocks; `GET /api/unbound/settings/search_host_override` DNS overrides; `GET /api/core/firmware/status` last update check. Leases, by the DHCP server in use: `GET /api/dnsmasq/leases/search`, `GET /api/kea/leases4/search`, or old ISC `GET /api/dhcpv4/leases/search_lease`.
3. **Change:** Rule: `POST /api/firewall/filter/add_rule {"rule": {"action": "pass", "interface": "lan", "direction": "in", "ipprotocol": "inet", "protocol": "TCP", "source_net": "10.0.0.0/24", "destination_net": "10.0.0.20", "destination_port": "443", "description": "web to nas"}}`, save `{"rule": "uuid"}`, then `POST /api/firewall/filter/apply`. Address in an existing host alias, live at once: `POST /api/firewall/alias_util/add/blocked_hosts {"address": "203.0.113.5"}`. DNS name: `POST /api/unbound/settings/add_host_override {"host": {"hostname": "nas", "domain": "home.example", "rr": "A", "server": "10.0.0.20"}}`, save `{"host": "uuid"}`, then `POST /api/unbound/service/reconfigure`.
4. **Back:** `POST /api/firewall/filter/del_rule/{rule}` then apply. `POST /api/firewall/alias_util/delete/blocked_hosts {"address": "203.0.113.5"}`. `POST /api/unbound/settings/del_host_override/{host}` then reconfigure. Only up to 26.1, a rule change can undo itself: `POST /api/firewall/filter/savepoint` first, save `{"rev": "revision"}`; make the change; `POST /api/firewall/filter/apply/{rev}`; then `POST /api/firewall/filter/cancel_rollback/{rev}` within 60 seconds keeps it. 26.7 removed this, so read the version first.

## Pitfalls

- A rule does nothing until apply, a DNS name until reconfigure. A wrong field answers `"result": "failed"` with `validations`, still with status 200.
- Rules made on the legacy rules pages have no API. They show in the list but can't be changed here.
- 403 means the key's user lacks that privilege.

## Verification

- Read the rule or override list again and find the description or name. For traffic, read the firewall log.

## Reference

Checked against OPNsense 25.7, 26.1 and 26.7.11, https://docs.opnsense.org/development/api.html, https://docs.opnsense.org/development/api/core/firewall.html, https://docs.opnsense.org/development/how-tos/api.html, https://docs.opnsense.org/manual/how-tos/user-local.html, https://docs.opnsense.org/releases/CE_26.7.html, https://github.com/opnsense/core/tree/26.1, https://github.com/opnsense/core/tree/26.7.11, 2026-12-26.
