---
name: pihole
description: Read and change a Pi-hole through its REST API, from blocking, lists and domains to local DNS records and queries.
version: 1.0.0
category: gear
tags: [pihole, dns, blocking, adlist, blocklist, local dns]
fits: [pihole, pi hole]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

Pi-hole 6 (FTL 6.x). The old `/admin/api.php` of version 5 is another API and none of this fits it.

## Procedure

1. **Login:** the secret is the web password, or better an app password, which needs no two-factor code. The user name stays empty. An app password may look and change lists and domains, but may change settings, local DNS records among them, only when the person turned on `webserver.api.app_sudo` in Settings, All Settings. Pantheon opens the session and ends it.
2. **Look:** `GET /api/dns/blocking` blocking on or off, and the timer.
   `GET /api/stats/summary` queries, blocked, clients.
   `GET /api/queries?domain=*example.com*&length=50` who asked for a name and what became of it. `client_ip` and `status` filter too.
   `GET /api/lists` the subscribed lists. `GET /api/domains` names allowed and denied by hand.
   `GET /api/config/dns/hosts` local records, `GET /api/config/dns/cnameRecords` local CNAMEs, `GET /api/config/dns/upstreams` who it asks.
   `GET /api/info/messages` its own warnings. `GET /api/info/version` versions.
3. **Change:** a local record, address and name with `%20` between them: `PUT /api/config/dns/hosts/192.0.2.10%20nas.example.com`
   Blocking off for five minutes: `POST /api/dns/blocking {"blocking": false, "timer": 300}`
   Allow a name: `POST /api/domains/allow/exact {"domain": "cdn.example.com", "comment": "needed by the TV", "groups": [0], "enabled": true}`
   Add a blocklist: `POST /api/lists?type=block {"address": "https://example.com/hosts.txt", "comment": "ads", "groups": [0], "enabled": true}` and then `POST /api/action/gravity` to download it.
4. **Back:** `DELETE /api/config/dns/hosts/192.0.2.10%20nas.example.com`, `POST /api/dns/blocking {"blocking": true, "timer": null}`, `DELETE /api/domains/allow/exact/cdn.example.com`, `POST /api/lists:batchDelete [{"item": "https://example.com/hosts.txt", "type": "block"}]` and gravity again.

## Pitfalls

- A list does nothing until gravity ran. It can take minutes, and only one run at a time is accepted.
- There are 16 sessions at most. A 429 means no seat is free or too many tries: wait.
- To change a local record, delete the old item and add the new one. Items are matched as whole text.
- Blocking off without `timer` stays off.

## Verification

- Read the same path again, then ask a machine `diagnose lookup` for the name.

## Reference

Checked against Pi-hole FTL 6.9, https://github.com/pi-hole/FTL/tree/master/src/api/docs/content/specs, https://github.com/pi-hole/FTL/blob/master/src/config/config.c, https://github.com/pi-hole/FTL/blob/master/src/api/config.c, 2026-12-26.
