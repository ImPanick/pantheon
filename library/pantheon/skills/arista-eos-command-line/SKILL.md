---
name: arista-eos-command-line
description: Read and change an Arista switch over its command line: ports, VLANs, neighbors, errors, routing.
version: 1.0.0
category: gear
tags: [arista, eos, cli, ssh, switch, vlan, bgp, mlag]
fits: [command line arista eos]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

An Arista switch, reached over SSH, with its command line set up on the Network page.

## Procedure

1. **Look:** `infra read` with “say”, one line or a list of them. `show interfaces status` every port, up or not, its VLAN; `show vlan` VLANs and their ports; `show mac address-table` and `show lldp neighbors` what is on a port; `show interfaces counters errors` CRC and other errors a port; `show interfaces Ethernet5` all about one; `show ip bgp summary`, `show ip ospf neighbor`; `show mlag`; `show port-channel summary`; `show running-config section interface Ethernet5`; `show version`; `show environment temperature`; `show logging last 1 hours`.
2. **Change:** A step of an `infra change` with “type”, only the lines themselves: {"on": "NAME", "type": ["vlan 30", "name cameras", "interface Ethernet5", "description AP lobby", "switchport mode access", "switchport access vlan 30"], "undo": ["interface Ethernet5", "no description", "switchport access vlan 1", "no vlan 30"]}. `shutdown` and `no shutdown` turn a port off and on. On a trunk: `switchport trunk allowed vlan add 30` and `switchport trunk allowed vlan remove 30`.
3. **Back:** “undo” is the lines that bring back what the port had, so read its lines before you write it.
4. **Prove:** A check on the same thing: {"on": "NAME", "say": "show vlan", "expect": "cameras"}. Going in, the device's own timer, signing in again and saving are done for you, so never write them.

## Pitfalls

- `switchport trunk allowed vlan 30` without `add` takes every other VLAN off that trunk.
- In an MLAG pair, a VLAN goes on both switches.

## Verification

- `show vlan` holds the name, `show interfaces status` the VLAN of the port.

## Reference

Checked against Arista EOS 4.36 and 4.37 manual pages and the look commands of ntc-templates, https://www.arista.com/en/um-eos/eos-session-management-commands, https://github.com/networktocode/ntc-templates, 2026-12-26.
