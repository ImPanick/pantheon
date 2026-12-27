---
name: cisco-nx-os
description: Read and change a Cisco Nexus switch through NX-API: ports, VLANs, neighbors, BGP, logs, checkpoints and rollback.
version: 1.0.0
category: gear
tags: [cisco, nexus, nx-os, nx-api, switch, vlan, bgp, datacenter]
fits: [nx os, nxos, nx api, cisco nexus, nexus 3000, nexus 9000, nexus 9300, nexus 9500, n9k]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

A Cisco Nexus 9000 or 3000 switch on NX-OS 10.x with NX-API on.

## Procedure

1. **Login:** A switch user, name in the user name field, password in the secret field. Its role decides what it may run. NX-API must be on: `feature nxapi`. Use HTTPS.
2. **Look:** Every question is a POST to one address: `POST /ins {"ins_api":{"version":"1.0","type":"cli_show","chunk":"0","sid":"sid","input":"show version","output_format":"json"}}`. The answer stands under `body`. Other values for `input`: `show interface`; `show interface eth1/22 switchport`; `show vlan brief`; `show lldp neighbors`; `show bgp vrf all all neighbors`; `show system resources`; `show module`. Join up to ten with ` ; `. For plain text make the type `cli_show_ascii`: `show logging nvram`, `show running-config`.
3. **Change:** First a checkpoint: `POST /ins {"ins_api":{"version":"1.0","type":"cli_show_ascii","chunk":"0","sid":"sid","input":"terminal dont-ask ; checkpoint before_vlan30","output_format":"json"}}`. Then the lines: `POST /ins {"ins_api":{"version":"1.0","type":"cli_conf","chunk":"0","sid":"sid","input":"vlan 30 ; name cameras","output_format":"json","rollback":"rollback-on-error"}}`. For a port the input is `interface eth1/22 ; description lobby ; switchport access vlan 30`. Live at once. Save for the next boot: the checkpoint's request with input `copy running-config startup-config`.
4. **Back:** One VLAN: the `cli_conf` request with input `no vlan 30`. The whole config: the checkpoint's request with input `rollback running-config checkpoint before_vlan30 atomic`, which also takes back what others changed since. Look first at what it would do: `show diff rollback-patch checkpoint before_vlan30 running-config`.

## Pitfalls

- Status 200 can hold a failed command. Read `code` and `msg` of each output.
- `cli_show` fails for a command without a structured form. Use `cli_show_ascii`.
- `cli_show_ascii` also runs commands that change the switch, as above. Those are never a look.
- One request holds one type: show commands or config lines, never both.
- A checkpoint name is used once. At most ten exist, and a reload after `write erase` removes them.
- 429 means too many sessions. Wait and ask one at a time.

## Verification

- `show vlan brief` or `show interface eth1/22 switchport` holds the new value. After a rollback, `show rollback status`.

## Reference

Checked against Cisco NX-OS 10.4 and 10.6 programmability guides and the 10.1 rollback guide, https://www.cisco.com/c/en/us/td/docs/dcn/nx-os/nexus9000/106x/programmability/cisco-nexus-9000-series-nx-os-programmability-guide-106x/m-n9k-nx-api-cli-101x.html, https://www.cisco.com/c/en/us/td/docs/dcn/nx-os/nexus9000/104x/programmability/cisco-nexus-9000-series-nx-os-programmability-guide-104x/m-n9k-nx-api-developer-sandbox-101x.html, https://www.cisco.com/c/en/us/td/docs/dcn/nx-os/nexus9000/101x/configuration/system-management/cisco-nexus-9000-series-nx-os-system-management-configuration-guide-101x/m-configuring-rollback.html, https://developer.cisco.com/docs/cisco-nexus-9000-series-nx-api-cli-reference/latest/rollback-commands/, https://nxos-devops.ciscolive.com/lab/pod2/nx-api/nx-api-json, https://github.com/ansible-collections/cisco.nxos, 2026-12-26.
