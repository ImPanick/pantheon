---
name: cisco-ios-xe
description: Read and change a Cisco IOS XE switch or router over RESTCONF: ports, VLANs, neighbors, BGP, health, saving the config.
version: 1.0.0
category: gear
tags: [cisco, ios-xe, catalyst, restconf, switch, router, vlan, bgp]
fits: [ios xe, cisco ios xe, iosxe, catalyst 8000, catalyst 9000, catalyst 9200, catalyst 9300, catalyst 9400, catalyst 9500, c9200, c9300, c9500, c8000v, csr1000v]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

A Cisco Catalyst switch or router on IOS XE 17.x with RESTCONF on.

## Procedure

1. **Login:** A user with privilege level 15, name in the user name field, password in the secret field. The box needs `restconf` and `ip http secure-server`. Send header `Accept: application/yang-data+json` with every request, and `Content-Type: application/yang-data+json` with every change.
2. **Look:** `GET /restconf/data/Cisco-IOS-XE-device-hardware-oper:device-hardware-data/device-hardware/device-system-data` version, last reboot; `GET /restconf/data/Cisco-IOS-XE-interfaces-oper:interfaces?fields=interface(name;admin-status;oper-status;speed)` ports; `GET /restconf/data/Cisco-IOS-XE-vlan-oper:vlans`; `GET /restconf/data/Cisco-IOS-XE-lldp-oper:lldp-entries`; `GET /restconf/data/Cisco-IOS-XE-bgp-oper:bgp-state-data/neighbors`; `GET /restconf/data/Cisco-IOS-XE-process-cpu-oper:cpu-usage/cpu-utilization`; `GET /restconf/data/Cisco-IOS-XE-native:native/interface/GigabitEthernet=1%2F0%2F10` config of port 1/0/10.
3. **Change:** Checkpoint first (Back). VLAN: `PATCH /restconf/data/Cisco-IOS-XE-native:native {"Cisco-IOS-XE-native:native":{"vlan":{"Cisco-IOS-XE-vlan:vlan-list":[{"id":30,"name":"cameras"}]}}}`. Port into it: `PATCH /restconf/data/Cisco-IOS-XE-native:native {"Cisco-IOS-XE-native:native":{"interface":{"GigabitEthernet":[{"name":"1/0/10","description":"lobby","switchport-config":{"switchport":{"Cisco-IOS-XE-switch:access":{"vlan":{"vlan":30}}}}}]}}}`. Live at once. Save for the next boot: `POST /restconf/operations/cisco-ia:save-config`.
4. **Back:** `DELETE /restconf/data/Cisco-IOS-XE-native:native/vlan/Cisco-IOS-XE-vlan:vlan-list=30`. A port gets its old values by the same PATCH, so read them first. Whole config: `POST /restconf/operations/cisco-ia:checkpoint` before (needs an `archive` path on the box), its file name from `GET /restconf/data/Cisco-IOS-XE-checkpoint-archive-oper:checkpoint-archives`, then `POST /restconf/operations/cisco-ia:rollback {"cisco-ia:input":{"target-url":"flash:backup-1"}}` with that name.

## Pitfalls

- PATCH adds and merges. PUT replaces everything under its path, so never PUT on `native`.
- The slash in a port name is `%2F` in a path and a plain slash in a body. The port type must match, such as `TenGigabitEthernet`.
- 204 is a good answer to a PATCH.

## Verification

- Read the port's config or the VLAN list again. After the save, `unsaved-config` in the first read.

## Reference

Checked against Cisco IOS XE 17.12 and 17.17 programmability guides and the 17.17.1 YANG models, https://www.cisco.com/c/en/us/td/docs/ios-xml/ios/prog/configuration/1717/b_1717_programmability_cg/m_1717_prog_restconf.html, https://www.cisco.com/c/en/us/td/docs/ios-xml/ios/prog/configuration/1712/b_1712_programmability_cg/m_1712_prog_restconf.html, https://www.cisco.com/c/en/us/support/docs/storage-networking/management/200933-YANG-NETCONF-Configuration-Validation.html, https://github.com/YangModels/yang/tree/main/vendor/cisco/xe/17171, 2026-12-26.
