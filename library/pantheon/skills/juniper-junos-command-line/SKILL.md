---
name: juniper-junos-command-line
description: Read and change a Juniper switch over its command line: ports, VLANs, neighbors, errors, routing.
version: 1.0.0
category: gear
tags: [juniper, junos, ex, qfx, srx, mx, cli, ssh, switch, router, vlan, bgp]
fits: [command line juniper junos]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

A Juniper switch, router or firewall, reached over SSH, with its command line set up on the Network page.

## Procedure

1. **Look:** `infra read` with “say”, one line or a list of them. `show interfaces terse` every port, up or not; `show vlans` VLANs and their ports; `show ethernet-switching table` and `show lldp neighbors` what is on a port; `show interfaces ge-0/0/14 extensive | match error` its errors; `show bgp summary`, `show ospf neighbor`; `show route summary`; `show configuration interfaces ge-0/0/14 | display set` one port as lines; `show version`; `show chassis hardware`; `show chassis alarms`; `show log messages | last 50`.
2. **Change:** A step of an `infra change` with “type”, only the lines themselves: {"on": "NAME", "type": ["set vlans cameras vlan-id 30", "set interfaces ge-0/0/14 description AP-lobby", "set interfaces ge-0/0/14 unit 0 family ethernet-switching interface-mode access", "delete interfaces ge-0/0/14 unit 0 family ethernet-switching vlan members office", "set interfaces ge-0/0/14 unit 0 family ethernet-switching vlan members cameras"], "undo": ["delete interfaces ge-0/0/14 unit 0 family ethernet-switching vlan members cameras", "set interfaces ge-0/0/14 unit 0 family ethernet-switching vlan members office", "delete interfaces ge-0/0/14 description", "delete vlans cameras"]}. Every line is whole, from the top, and starts with `set` or `delete`. `set interfaces ge-0/0/14 disable` turns a port off, `delete interfaces ge-0/0/14 disable` on again.
3. **Back:** “undo” is the lines that bring back what the port had, so read its lines before you write it.
4. **Prove:** A check on the same thing: {"on": "NAME", "say": "show vlans", "expect": "cameras"}. Going in, the device's own timer, signing in again and saving are done for you, so never write them.

## Pitfalls

- An access port has one VLAN, so its old member is deleted in the same change.
- A VLAN goes by its name, not its number.
- Older EX models write `port-mode` where these write `interface-mode`: read the port's lines first and write yours the same way.

## Verification

- `show vlans cameras` lists the port.

## Reference

Checked against Junos CLI user guide, bridging and VLANs guide and the look commands of ntc-templates, https://www.juniper.net/documentation/us/en/software/junos/multicast-l2/topics/topic-map/bridging-and-vlans.html, https://www.juniper.net/documentation/us/en/software/junos/cli/topics/topic-map/junos-configuration-commit.html, https://github.com/networktocode/ntc-templates, 2026-12-26.
