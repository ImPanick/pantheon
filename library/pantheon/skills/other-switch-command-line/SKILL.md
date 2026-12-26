---
name: other-switch-command-line
description: Read and change a switch of another make over its command line: ports, VLANs, neighbors, errors, routing.
version: 1.0.0
category: gear
tags: [switch, cli, ssh, vlan, dell, ruckus, fastiron, netgear, edgeswitch]
fits: [command line]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

A switch whose command line looks like the common one and whose maker Pantheon does not know, such as Dell, Ruckus, Ubiquiti, Netgear or FS, reached over SSH, with its command line set up on the Network page.

## Procedure

1. **Look:** `infra read` with “say”, one line or a list of them. Start with `show version`, to know what it is. Then `show interfaces status`, or `show interfaces brief`, or `show interface brief`; `show vlan`; `show mac address-table`, or `show mac-address`; `show lldp neighbors`; `show running-config`.
2. **Change:** A step of an `infra change` with “type”, only the lines themselves: {"on": "NAME", "type": ["vlan 30", "name cameras"], "undo": ["no vlan 30"]}. How a port is put in a VLAN differs most between makers, so read a port that already has what you want in `show running-config`, and write yours the same way.
3. **Back:** “undo” is the lines that bring back what the port had, so read its lines before you write it.
4. **Prove:** A check on the same thing: {"on": "NAME", "say": "show vlan", "expect": "cameras"}. Going in, the device's own timer, signing in again and saving are done for you, so never write them.

## Pitfalls

- A line that one maker takes another refuses. When one is refused, the plan stops and puts the rest back: look again, don't guess.
- Nothing puts a change back by itself here, so never change the port or the VLAN Pantheon comes in by.

## Verification

- `show vlan` holds the name.

## Reference

Checked against the look commands of ntc-templates for Dell, Ruckus and Brocade FastIron as of December 2026, https://github.com/networktocode/ntc-templates, 2026-12-26.
