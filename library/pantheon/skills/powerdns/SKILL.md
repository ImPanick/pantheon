---
name: powerdns
description: Read and change zones and DNS records on PowerDNS through its HTTP API, for the Authoritative Server and the Recursor.
version: 1.0.0
category: gear
tags: [powerdns, dns, zones, records, recursor]
fits: [powerdns, power dns, pdns]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

PowerDNS Authoritative Server 4.9 to 5.1 (port 8081) and PowerDNS Recursor 5. They are two programs with two APIs.

## Procedure

1. **Login:** the person sets `api=yes`, `api-key`, `webserver-address` and `webserver-allow-from` in `pdns.conf` and restarts it. That key is the secret; the user name stays empty. There is one key and it may do everything.
2. **Look:** `GET /api/v1/servers/localhost` answers the version and whether it is authoritative or recursor.
   `GET /api/v1/servers/localhost/zones` every zone, its kind and serial.
   `GET /api/v1/servers/localhost/zones/example.org.?rrset_name=www.example.org.&rrset_type=A` one record set. Without the query it answers the whole zone.
   `GET /api/v1/servers/localhost/search-data?q=*www*&max=50` zones, records and comments that hold a word. `max` is required.
   `GET /api/v1/servers/localhost/zones/example.org./export` the zone as text.
   `GET /api/v1/servers/localhost/statistics` counters.
3. **Change:** set a record: `PATCH /api/v1/servers/localhost/zones/example.org. {"rrsets": [{"name": "www.example.org.", "type": "A", "ttl": 3600, "changetype": "REPLACE", "records": [{"content": "192.0.2.10", "disabled": false}]}]}`
   Remove a record set: `PATCH /api/v1/servers/localhost/zones/example.org. {"rrsets": [{"name": "www.example.org.", "type": "A", "changetype": "DELETE"}]}`
   New zone: `POST /api/v1/servers/localhost/zones {"name": "example.org.", "kind": "Native", "nameservers": ["ns1.example.org.", "ns2.example.org."]}`
   Recursor, forward a zone: `POST /api/v1/servers/localhost/zones {"name": "example.com.", "type": "Zone", "kind": "Forwarded", "servers": ["192.0.2.53"], "recursion_desired": false}`
4. **Back:** read the record set first. The undo of a change is a REPLACE with the old records and ttl; the undo of a new one is DELETE. A new zone goes with `DELETE /api/v1/servers/localhost/zones/example.org.` and all its records with it.

## Pitfalls

- Every name ends with a dot, in the path and in the body, or the answer is “not canonical”.
- REPLACE puts the given list in place of every record of that name and type. To add one address, send the old ones too. From 4.9.12 and 5.0.2, `EXTEND` adds one record and `PRUNE` removes one.
- DELETE takes no `ttl` and no `records`. Never send `serial`.
- A signed zone needs `PUT /api/v1/servers/localhost/zones/example.org./rectify` after a change, unless its `api_rectify` is true.

## Verification

- Read the record set again, then ask a machine `diagnose lookup` for the name. A change answers 204 with nothing in it.

## Reference

Checked against PowerDNS Authoritative Server 5.0 and 5.1 and Recursor 5, https://github.com/PowerDNS/pdns/blob/master/docs/http-api/index.rst, https://github.com/PowerDNS/pdns/blob/master/docs/http-api/zone.rst, https://github.com/PowerDNS/pdns/blob/master/docs/http-api/openapi/authoritative-api-openapi.yaml, https://github.com/PowerDNS/pdns/blob/master/pdns/recursordist/docs/http-api/index.rst, 2026-12-26.
