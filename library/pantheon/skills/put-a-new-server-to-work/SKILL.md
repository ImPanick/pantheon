---
name: put-a-new-server-to-work
description: Bring a new server, virtual machine or container into service, finished: address, name, time, updates, backup, watch, and on the map.
version: 1.0.0
category: operations
tags: [provision, deploy, commission, new-server, onboard, container, lxc, new vm, virtual machine]
requires_toolsets: [infra, host]
status: published
confidence: 0.95
source: pantheon
---

## When to Use

They want a new machine, container or service set up and running.

## Procedure

1. **What it is for** decides size, network and backup. Ask only what the map and the hosts can't tell.
2. **Where it fits:** free memory, disk and CPU on each host that could hold it.
3. **An address:** `infra addresses` with the network it belongs in. Outside the DHCP range, or as a reservation.
4. **One `infra change`** that makes it, in this order: the guest, its address, its DNS name, the service, the firewall rule for only who needs it. Each with its undo, and `add` with it as it will stand on the map.
5. **Finish it:** time in step (`time`), updates in, a sign-in by key and not by password, starts by itself after a restart, a backup that covers it, a check that watches it.
6. **Prove it** from a machine that will use it, then restart it once and look again.

## Pitfalls

- Left out: the backup and the restart. Both are found missing on the worst day.
- `latest` as a version. Write the one that was installed.
- Publishing it to the internet when the office was meant.

## Verification

- It is up from where it is used, comes back after a restart, is in the backup job, has a name, and is on the map.
