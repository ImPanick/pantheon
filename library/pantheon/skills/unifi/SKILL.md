---
name: unifi
description: Read and change a UniFi network through its official API: devices, clients, networks, WiFi, firewall policies, restarts.
version: 1.0.0
category: gear
tags: [unifi, ubiquiti, wifi, access point, switch, gateway, vlan, firewall]
fits: [unifi, ubiquiti, unifi network, unifi os, udm, udm pro, udm se, dream machine, cloud key, uckg2]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

UniFi Network 10.x on a UniFi console such as a Dream Machine or Cloud Key. 9.x has only the version, sites, devices, clients, restarts and guest vouchers.

## Procedure

1. **Login:** An API key: UniFi Network > Integrations > Create New API Key, shown once. It goes in the secret field, the user name field stays empty.
2. **Look:** `GET /proxy/network/integration/v1/info` version; `GET /proxy/network/integration/v1/sites` sites and their ids. The long id below is an example site, put the real one in its place: `GET /proxy/network/integration/v1/sites/88f7af54-98f8-306a-a1c7-c9349722b1f6/devices?limit=200` devices and state. In place of `devices`: `clients`, `networks`, `wifi/broadcasts`, `firewall/zones`, `firewall/policies`. Load and uptime of one device: `GET /proxy/network/integration/v1/sites/88f7af54-98f8-306a-a1c7-c9349722b1f6/devices/3fa85f64-5717-4562-b3fc-2c963f66afa6/statistics/latest`.
3. **Change:** VLAN: `POST /proxy/network/integration/v1/sites/88f7af54-98f8-306a-a1c7-c9349722b1f6/networks {"name": "cameras", "management": "UNMANAGED", "enabled": true, "vlanId": 30}`, save `{"net": "id"}`. `UNMANAGED` is a VLAN only, with no address range from the gateway. Restart a device: `POST /proxy/network/integration/v1/sites/88f7af54-98f8-306a-a1c7-c9349722b1f6/devices/3fa85f64-5717-4562-b3fc-2c963f66afa6/actions {"action": "RESTART"}`. Power a camera or access point off and on at switch port 5: `POST /proxy/network/integration/v1/sites/88f7af54-98f8-306a-a1c7-c9349722b1f6/devices/3fa85f64-5717-4562-b3fc-2c963f66afa6/interfaces/ports/5/actions {"action": "POWER_CYCLE"}`. All live at once.
4. **Back:** `DELETE /proxy/network/integration/v1/sites/88f7af54-98f8-306a-a1c7-c9349722b1f6/networks/{net}`. First read the same address with `/references` at its end, which lists what uses it. A restart has no way back. The API has no savepoint.

## Pitfalls

- Everything goes by id, never by name. Read the list first.
- A list gives 25 rows unless `limit` says more. Compare with `totalCount`, go on with `offset`.
- PUT replaces a whole network or policy: read it, change one field, send all of it. PATCH on a policy only turns its logging on or off.
- `vlanId` is 2 to 4009. 1 is the default network.
- No client action blocks a device, they only let a guest in or out.

## Verification

- Read `networks` again. After a restart, the device's `state` is ONLINE again.

## Reference

Checked against UniFi Network API v9.3.43 and v10.6.106, https://developer.ui.com/network/v10.6.106/gettingstarted, https://developer.ui.com/network/v10.6.106/createnetwork, https://developer.ui.com/network/v10.6.106/deletenetwork, https://developer.ui.com/network/v10.6.106/executeportaction, https://developer.ui.com/network/v10.6.106/patchfirewallpolicy, https://developer.ui.com/network/v10.6.106/filtering, https://developer.ui.com/network/v9.3.43/getdevicedetails, 2026-12-26.
