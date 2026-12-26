---
name: aruba-cx-command-line
description: Read and change an HPE Aruba CX switch over its command line: ports, VLANs, neighbors, errors, routing.
version: 1.0.0
category: gear
tags: [aruba, aos-cx, hpe, cli, ssh, switch, vlan, bgp, vsx]
fits: [command line hpe aruba aos cx]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

An HPE Aruba CX switch, reached over SSH, with its command line set up on the Network page.

## Procedure

1. **Look:** `infra read` with “say”, one line or a list of them. `show interface brief` every port, up or not, its VLAN; `show vlan` VLANs and their ports; `show mac-address-table` and `show lldp neighbor-info` what is on a port; `show interface 1/1/14` one port with its errors; `show bgp all-vrf all summary`; `show ip route all-vrfs`; `show running-config interface 1/1/14`; `show version`; `show system`; `show vsf detail`.
2. **Change:** A step of an `infra change` with “type”, only the lines themselves: {"on": "NAME", "type": ["vlan 30", "name cameras", "interface 1/1/14", "description AP lobby", "no routing", "vlan access 30"], "undo": ["interface 1/1/14", "no description", "vlan access 1", "no vlan 30"]}. `shutdown` and `no shutdown` turn a port off and on. A trunk is `vlan trunk allowed 30`, which adds to its list.
3. **Back:** “undo” is the lines that bring back what the port had, so read its lines before you write it.
4. **Prove:** A check on the same thing: {"on": "NAME", "say": "show vlan", "expect": "cameras"}. Going in, the device's own timer, signing in again and saving are done for you, so never write them.

## Pitfalls

- A port is a routed one until `no routing`, on the models that route.
- Port names are 1/1/14, with no word in front.

## Verification

- `show vlan 30` lists the port, `show interface 1/1/14` says `Access VLAN: 30`.

## Reference

Checked against AOS-CX 10.13 Layer 2 bridging guide, 10.16 fundamentals guide and the look commands of ntc-templates, https://arubanetworking.hpe.com/techdocs/AOS-CX/10.13/PDF/l2_bridging_8100-83xx-9300-10000.pdf, https://arubanetworking.hpe.com/techdocs/AOS-CX/10.16/PDF/fundamentals_4100i-6000-6100.pdf, https://github.com/networktocode/ntc-templates, 2026-12-26.
