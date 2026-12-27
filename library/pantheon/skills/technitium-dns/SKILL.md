---
name: technitium-dns
description: Read and change zones, records, blocking and DHCP leases on a Technitium DNS Server through its HTTP API.
version: 1.0.0
category: gear
tags: [technitium, dns, zones, records, blocking, dhcp]
fits: [technitium, technitium dns, technitium dns server]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

Technitium DNS Server 13, 14 and 15, web console on port 5380.

## Procedure

1. **Login:** in the web console, make a user under Administration, Users with only the rights the work needs, then Administration, Sessions, Create Token. That token is the secret and does not expire. Version 15 takes it as a Bearer header, which Pantheon sends. Version 13 and 14 have no header for it: send every call, a look too, as a POST with `form` true and `"token": "{secret}"` among the fields, never `?token=` in the path.
2. **Look:** `GET /api/zones/list` every zone, its type and whether it is disabled.
   `GET /api/zones/records/get?domain=www.example.com&zone=example.com` the records of one name. Add `&listZone=true` for the whole zone.
   `GET /api/dnsClient/resolve?server=this-server&domain=www.example.com&type=A&protocol=Udp` what this server answers.
   `GET /api/dashboard/stats/get?type=LastHour&utc=true` queries, failures and blocks.
   `GET /api/settings/get` version and every setting.
   `GET /api/dhcp/leases/list` leases. `GET /api/logs/list` the log files, `GET /api/logs/download?fileName=2026-12-26&limit=1` one of them, at most 1 MB.
3. **Change:** each with `form` true. Add a record: `POST /api/zones/records/add {"domain": "www.example.com", "zone": "example.com", "type": "A", "ttl": "3600", "ipAddress": "192.0.2.10"}`
   Change its address: `POST /api/zones/records/update {"domain": "www.example.com", "zone": "example.com", "type": "A", "ttl": "3600", "ipAddress": "192.0.2.10", "newIpAddress": "192.0.2.11"}`
   New zone: `POST /api/zones/create {"zone": "example.com", "type": "Primary"}`
   Let a blocked name through: `POST /api/allowed/add {"domain": "example.net"}`
4. **Back:** `POST /api/zones/records/delete {"domain": "www.example.com", "zone": "example.com", "type": "A", "ipAddress": "192.0.2.10"}` for an added record, the update with the two addresses swapped for a changed one, `POST /api/zones/delete {"zone": "example.com"}` for a new zone, `POST /api/allowed/delete {"domain": "example.net"}`.

## Pitfalls

- This API obeys a GET as well as a POST, so a GET on a path that ends in add, set, update, delete, enable, disable or flush changes things. Look only with the paths under Look, and send changes as POST.
- An error also answers 200. Read `status`: `ok`, `error` with `errorMessage`, or `invalid-token`.
- `overwrite` true on an add removes the other records of that type. An update without `ttl` sets it to 3600.

## Verification

- `status` is `ok`, and the resolve read above answers the new record.

## Reference

Checked against Technitium DNS Server 13.6, 14.3 and 15.6, https://github.com/TechnitiumSoftware/DnsServer/blob/master/APIDOCS.md, https://github.com/TechnitiumSoftware/DnsServer/blob/v14.3.0/APIDOCS.md, https://github.com/TechnitiumSoftware/DnsServer/blob/master/CHANGELOG.md, 2026-12-26.
