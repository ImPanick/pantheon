---
name: kea-dhcp
description: Read leases and reservations from an ISC Kea DHCP server, and add, test and save changes with its JSON commands.
version: 1.0.0
category: gear
tags: [kea, dhcp, leases, reservations, subnets, isc]
fits: [kea, kea dhcp, isc kea, kea dhcp4]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

ISC Kea 2.6 and later. Every command is a `POST /` with JSON.

## Procedure

1. **Login:** the user name and password under `authentication`, `clients` in Kea's own configuration, sent as HTTP Basic. The address is the server's `control-sockets` entry of type http or https (from 3.0, port 8000 unless set), or the Control Agent in 2.6 and 3.0. The Control Agent is gone from 3.2 on.
2. **Look:** these only look, though they are POST. `dhcp4` is the service, `dhcp6` the other.
   `POST / {"command": "status-get", "service": ["dhcp4"]}` uptime, last reload, high availability.
   `POST / {"command": "config-get", "service": ["dhcp4"]}` the whole configuration: subnets, pools, options.
   `POST / {"command": "lease4-get-all", "service": ["dhcp4"], "arguments": {"subnets": [1]}}` leases of a subnet.
   `POST / {"command": "lease4-get-by-hw-address", "service": ["dhcp4"], "arguments": {"hw-address": "08:00:2b:02:3f:4e"}}` one device.
   `POST / {"command": "reservation-get-all", "service": ["dhcp4"], "arguments": {"subnet-id": 1}}` reservations.
   `POST / {"command": "list-commands", "service": ["dhcp4"]}` what this server can do.
3. **Change:** a reservation: `POST / {"command": "reservation-add", "service": ["dhcp4"], "arguments": {"reservation": {"subnet-id": 1, "hw-address": "08:00:2b:02:3f:4e", "ip-address": "192.0.2.202"}, "operation-target": "memory"}}` and then `POST / {"command": "config-write", "service": ["dhcp4"]}` to keep it. With a hosts database use `"operation-target": "database"` and no config-write.
   Subnets, pools and options: as `do` steps on the machine, copy `/etc/kea/kea-dhcp4.conf`, edit it, ask `diagnose config kea`, then `POST / {"command": "config-reload", "service": ["dhcp4"]}`.
4. **Back:** `POST / {"command": "reservation-del", "service": ["dhcp4"], "arguments": {"subnet-id": 1, "ip-address": "192.0.2.202", "operation-target": "memory"}}` and config-write. For the file, copy the old one back and reload.

## Pitfalls

- HTTP is 200 even on failure. Read `result`: 0 done, 1 failed, 2 not a command here, 3 nothing found, 4 conflict. The answer is a list.
- Result 2 means the hook is not loaded: leases need `lease_cmds`, reservations `host_cmds`. In 2.6 `host_cmds` was paid. From 3.0 it is free, as are the subnet, class and statistics commands. Role access and the configuration backend commands stay paid.
- Never send back what config-get showed with `config-set`: it replaces everything, and Pantheon hid the passwords in it.
- config-reload drops what was changed in memory and not written. config-write drops the file's comments.

## Verification

- `reservation-get-all` shows it. The device takes the address when it next asks for a lease.

## Reference

Checked against ISC Kea 2.6.3, 3.0.2 and the 3.3 development branch, https://github.com/isc-projects/kea/blob/Kea-3.0.2/doc/sphinx/arm/ctrl-channel.rst, https://github.com/isc-projects/kea/blob/Kea-3.0.2/doc/sphinx/arm/hooks-host-cmds.rst, https://github.com/isc-projects/kea/blob/Kea-3.0.2/doc/sphinx/arm/hooks-lease-cmds.rst, https://github.com/isc-projects/kea/blob/Kea-3.0.2/doc/sphinx/arm/hooks.rst, https://github.com/isc-projects/kea/blob/master/ChangeLog, 2026-12-26.
