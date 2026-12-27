---
name: aruba-cx
description: Read and change an Aruba CX switch through its REST API: ports, VLANs, LLDP, BGP, event log, checkpoints with a timer.
version: 1.0.0
category: gear
tags: [aruba, aos-cx, hpe, switch, vlan, bgp, checkpoint, rest]
fits: [aruba cx, aos cx, aoscx, arubaos cx, cx 6200, cx 6300, cx 6400, cx 8325, cx 8360]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

An HPE Aruba Networking CX switch on AOS-CX 10.13 or newer. On 10.10 to 10.12 write `v10.09` for `v10.13` in every path.

## Procedure

1. **Login:** A switch user, name in the user name field, password in the secret field. Group operators to look, administrators to change. The switch needs `https-server rest access-mode read-write` and `https-server vrf mgmt` for the VRF you reach it on. Pantheon logs in and out by itself.
2. **Look:** `GET /rest/v10.13/firmware` version; `GET /rest/v10.13/system/interfaces?depth=2` ports; `GET /rest/v10.13/system/interfaces/1%2F1%2F14` port 1/1/14; `GET /rest/v10.13/system/vlans?depth=2`; `GET /rest/v10.13/system/interfaces/%2A/lldp_neighbors?depth=2` neighbors; `GET /rest/v10.13/system/vrfs/default/bgp_routers/65001/bgp_neighbors?depth=2` (65001 is the switch's own AS); `GET /rest/v10.13/logs/event?limit=100&priority=4` log; `GET /rest/v10.13/system/subsystems?attributes=power_supplies,fans,resource_utilization&depth=2` health.
3. **Change:** Start a timer that takes everything back after ten minutes: `POST /rest/v10.13/configs/autocheckpoint {"minutes": 10}`. VLAN: `POST /rest/v10.13/system/vlans {"id": 30, "name": "cameras", "type": "static", "admin": "up"}`. Port: `PATCH /rest/v10.13/system/interfaces/1%2F1%2F14 {"description": "AP lobby", "vlan_mode": "access", "vlan_tag": "/rest/v10.13/system/vlans/30"}`. Live at once. Check, then keep it: `PUT /rest/v10.13/configs/autocheckpoint {}`. Save for the next boot: `PUT /rest/v10.13/fullconfigs/startup-config?from=/rest/v10.13/fullconfigs/running-config`.
4. **Back:** Let the timer run out. Or `DELETE /rest/v10.13/system/vlans/30`, and PATCH the port with the values read before. Or a named checkpoint before the change: `PUT /rest/v10.13/fullconfigs/before-vlan30?from=/rest/v10.13/fullconfigs/running-config`, and back to it: `PUT /rest/v10.13/fullconfigs/running-config?from=/rest/v10.13/fullconfigs/before-vlan30`.

## Pitfalls

- Not kept before the timer ends means gone. Not saved means gone after a reboot.
- Use PATCH. A PUT on a port or VLAN replaces all of it.
- Without `depth=2` a list holds only addresses, no values.
- A slash in a port name is `%2F` in the path.
- A user has six sessions at once by default. A session dies after 20 idle minutes.
- A checkpoint with a used name, or the same content as another, answers 400.

## Verification

- Read the port or the VLAN list again.

## Reference

Checked against AOS-CX REST guides 10.15 and 10.16 and API reference v10.13 and v10.18, https://arubanetworking.hpe.com/techdocs/AOS-CX/10.16/PDF/rest_v10-0x.pdf, https://arubanetworking.hpe.com/techdocs/AOS-CX/10.15/HTML/rest_v10-0x/Content/Chp_Use_curl/ex-cnf-man-usi-res.htm, https://arubanetworking.hpe.com/techdocs/AOS-CX/10.15/HTML/rest_v10-0x/Content/Chp_Use_curl/ex-pat-met.htm, https://developer.arubanetworks.com/aoscx/docs/introduction, https://developer.arubanetworks.com/aoscx/reference/post_configs-autocheckpoint, https://developer.arubanetworks.com/aoscx/reference/put_configs-autocheckpoint, https://developer.arubanetworks.com/aoscx/reference/get_logs-event, https://developer.arubanetworks.com/aoscx/reference/post_system-vlans, https://github.com/aruba/pyaoscx, 2026-12-26.
