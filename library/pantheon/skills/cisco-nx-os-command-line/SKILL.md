---
name: cisco-nx-os-command-line
description: Read and change a Cisco Nexus switch over its command line: ports, VLANs, neighbors, errors, routing.
version: 1.0.0
category: gear
tags: [cisco, nx-os, nexus, cli, ssh, switch, vlan, bgp, vpc]
fits: [command line cisco nx os]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

A Cisco Nexus switch, reached over SSH, with its command line set up on the Network page.

## Procedure

1. **Look:** `infra read` with “say”, one line or a list of them. `show interface status` every port, up or not, its VLAN; `show vlan` VLANs and their ports; `show mac address-table`, `show lldp neighbors` and `show cdp neighbors` what is on a port; `show interface counters errors` errors a port; `show interface Ethernet1/5`; `show ip bgp summary`, `show ip ospf neighbor`; `show vpc`; `show port-channel summary`; `show running-config interface Ethernet1/5`; `show version`; `show environment`; `show feature`.
2. **Change:** A step of an `infra change` with “type”, only the lines themselves: {"on": "NAME", "type": ["vlan 30", "name cameras", "interface Ethernet1/5", "description AP lobby", "switchport mode access", "switchport access vlan 30"], "undo": ["interface Ethernet1/5", "no description", "no switchport access vlan", "no vlan 30"]}. On a trunk: `switchport trunk allowed vlan add 30` and `switchport trunk allowed vlan remove 30`.
3. **Back:** “undo” is the lines that bring back what the port had, so read its lines before you write it.
4. **Prove:** A check on the same thing: {"on": "NAME", "say": "show vlan", "expect": "cameras"}. Going in, the device's own timer, signing in again and saving are done for you, so never write them.

## Pitfalls

- Nothing puts a change back by itself here, so never change the port or the VLAN Pantheon comes in by.
- `switchport trunk allowed vlan 30` without `add` takes every other VLAN off that trunk.
- In a vPC pair, a VLAN goes on both switches.

## Verification

- `show vlan` holds the name, `show interface status` the VLAN of the port.

## Reference

Checked against Cisco NX-OS 10.4 to 10.6 guides and the look commands of ntc-templates, https://nxos-devops.ciscolive.com/lab/pod2/config-session/overview, https://github.com/networktocode/ntc-templates, 2026-12-26.
