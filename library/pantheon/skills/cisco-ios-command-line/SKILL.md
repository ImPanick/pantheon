---
name: cisco-ios-command-line
description: Read and change a Cisco IOS or IOS XE switch or router over its command line: ports, VLANs, neighbors, errors, routing.
version: 1.0.0
category: gear
tags: [cisco, ios, ios-xe, catalyst, cli, ssh, switch, router, vlan, bgp]
fits: [command line cisco ios]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

A Cisco IOS or IOS XE switch or router, reached over SSH, with its command line set up on the Network page.

## Procedure

1. **Look:** `infra read` with “say”, one line or a list of them. `show interfaces status` every port, up or not, its VLAN; `show vlan brief` VLANs and their access ports; `show mac address-table` and `show lldp neighbors` or `show cdp neighbors` what is on a port; `show interfaces counters errors` or `show interfaces GigabitEthernet1/0/14` CRC and input errors; `show ip bgp summary`, `show ip ospf neighbor` routing neighbors; `show ip interface brief`; `show running-config interface GigabitEthernet1/0/14` one port's configuration; `show version`; `show environment power all`; `show logging | include UPDOWN`.
2. **Change:** A step of an `infra change` with “type”, only the lines themselves: {"on": "NAME", "type": ["vlan 30", "name cameras", "interface GigabitEthernet1/0/14", "description AP lobby", "switchport mode access", "switchport access vlan 30"], "undo": ["interface GigabitEthernet1/0/14", "no description", "switchport access vlan 1", "no vlan 30"]}. `shutdown` turns a port off and `no shutdown` on. A VLAN goes on a trunk with `switchport trunk allowed vlan add 30`, and off it with `switchport trunk allowed vlan remove 30`.
3. **Back:** “undo” is the lines that bring back what the port had, so read its lines before you write it.
4. **Prove:** A check on the same thing: {"on": "NAME", "say": "show vlan", "expect": "cameras"}. Going in, the device's own timer, signing in again and saving are done for you, so never write them.

## Pitfalls

- `switchport trunk allowed vlan 30` without `add` takes every other VLAN off that trunk.
- A port that is a member of a port channel is changed on the port channel, such as `interface Port-channel1`.
- A look may be cut short: `| include`, `| section` and `| begin` narrow it.

## Verification

- `show interfaces status | include Gi1/0/14` holds the VLAN number, `show vlan brief` the name.

## Reference

Checked against Cisco IOS XE 17.12 configuration guides and the look commands of ntc-templates, https://www.cisco.com/c/en/us/td/docs/ios-xml/ios/prog/configuration/1717/b_1717_programmability_cg/m_1717_prog_restconf.html, https://www.ciscozine.com/reload-in-x-why-dont-you-rollback-or-replace-the-configuration/, https://github.com/networktocode/ntc-templates, 2026-12-26.
