---
name: netbox
description: Look up and change NetBox, the record of prefixes, free addresses, devices, racks and cables, through its REST API.
version: 1.0.0
category: gear
tags: [netbox, ipam, dcim, prefixes, addresses, devices, cables]
fits: [netbox, net box]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

NetBox 4.x. It is a record of the network: a change here changes no switch and no cable.

## Procedure

1. **Login:** an API token, made in NetBox under the person's own profile, API Tokens. Leave write enabled off if it should only look, and give its user only the objects it needs. The whole token is the secret and the user name stays empty. From 4.5 a token starts with `nbt_` and is sent as Bearer. An older one (v1) is sent as `Token` and stops working in NetBox 5.0.
2. **Look:** `GET /api/status/` versions.
   `GET /api/ipam/prefixes/?contains=192.0.2.10` the prefixes an address is in. `?prefix=192.0.2.0/24` finds one.
   `GET /api/ipam/prefixes/7/available-ips/?limit=5` free addresses in prefix 7.
   `GET /api/ipam/ip-addresses/?address=192.0.2.10` who has an address.
   `GET /api/dcim/devices/?name=sw1` a device: site, rack, role, addresses. `?q=sw` searches.
   `GET /api/dcim/interfaces/?device=sw1&limit=100` its ports and what each is cabled to.
   `GET /api/dcim/interfaces/45/trace/` the cable path from port 45.
   `GET /api/core/object-changes/?limit=20` who changed what.
3. **Change:** take the next free address: `POST /api/ipam/prefixes/7/available-ips/ {"description": "nas", "dns_name": "nas.example.com", "status": "active"}` with `"save": {"ip": "id"}`
   Change fields: `PATCH /api/dcim/devices/12/ {"status": "offline", "changelog_message": "disk replaced"}`
   Record a cable: `POST /api/dcim/cables/ {"a_terminations": [{"object_type": "dcim.interface", "object_id": 45}], "b_terminations": [{"object_type": "dcim.interface", "object_id": 78}], "status": "connected"}` with `"save": {"cable": "id"}`
4. **Back:** `DELETE /api/ipam/ip-addresses/{ip}/`, `DELETE /api/dcim/cables/{cable}/`, or the same PATCH with the old values, read first. The change log keeps what each object was, but nothing puts it back by itself.

## Pitfalls

- Every path ends with `/`. Without it NetBox answers a redirect, which is not followed.
- Lists come 50 at a time. `count` is the real number: ask for more with `limit` and `offset`.
- Use PATCH. A PUT needs the whole object.
- Look up ids first. They differ in every NetBox. Status and role are read as `{"value", "label"}` and written as the plain value.
- 409 on available-ips means the prefix is full. 403 means a wrong or read-only token, or a right its user lacks.

## Verification

- Read the object again by its id.

## Reference

Checked against NetBox 4.5 to 4.7, https://github.com/netbox-community/netbox/blob/main/docs/integrations/rest-api.md, https://github.com/netbox-community/netbox/blob/main/docs/release-notes/version-4.5.md, https://github.com/netbox-community/netbox/blob/main/docs/release-notes/version-4.7.md, https://github.com/netbox-community/netbox/blob/main/netbox/ipam/api/urls.py, https://github.com/netbox-community/netbox/blob/main/netbox/dcim/api/serializers_/cables.py, 2026-12-26.
