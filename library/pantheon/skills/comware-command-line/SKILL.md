---
name: comware-command-line
description: Read and change a H3C switch over its command line: ports, VLANs, neighbors, errors, routing.
version: 1.0.0
category: gear
tags: [h3c, hpe, comware, cli, ssh, switch, vlan]
fits: [command line h3c or hpe comware]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

A H3C switch, or an HPE one on Comware, reached over SSH, with its command line set up on the Network page.

## Procedure

1. **Look:** `infra read` with “say”, one line or a list of them. `display interface brief` every port, up or not, its VLAN; `display vlan brief` VLANs and their ports; `display mac-address` and `display lldp neighbor-information list` what is on a port; `display interface GigabitEthernet1/0/14` one port with its CRC errors; `display bgp peer ipv4`; `display ip routing-table`; `display link-aggregation verbose`; `display current-configuration interface GigabitEthernet1/0/14`; `display version`; `display device manuinfo`.
2. **Change:** A step of an `infra change` with “type”, only the lines themselves: {"on": "NAME", "type": ["vlan 30", "name cameras", "quit", "interface GigabitEthernet1/0/14", "description AP lobby", "port link-type access", "port access vlan 30"], "undo": ["interface GigabitEthernet1/0/14", "undo description", "undo port access vlan", "quit", "undo vlan 30"]}. `shutdown` and `undo shutdown` turn a port off and on. A trunk is `port trunk permit vlan 30`, and `undo port trunk permit vlan 30`.
3. **Back:** “undo” is the lines that bring back what the port had, so read its lines before you write it.
4. **Prove:** A check on the same thing: {"on": "NAME", "say": "display vlan brief", "expect": "cameras"}. Going in, the device's own timer, signing in again and saving are done for you, so never write them.

## Pitfalls

- What `no` is elsewhere is `undo` here, and what `show` is, is `display`.
- `port link-type` puts a port back to its defaults first, so read the port's lines before.

## Verification

- `display vlan brief` holds the name and lists the port.

## Reference

Checked against H3C Comware VLAN command reference, fundamentals configuration guide and the look commands of ntc-templates, https://www.h3c.com/en/d_202609/2934302_294551_0.htm, https://www.h3c.com/en/d_202504/2395986_294551_0.htm, https://github.com/networktocode/ntc-templates, 2026-12-26.
