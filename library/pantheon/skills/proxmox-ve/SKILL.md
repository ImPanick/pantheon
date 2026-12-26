---
name: proxmox-ve
description: Look at and change a Proxmox VE node or cluster: guests, storage, backups, snapshots, disks, firewall rules.
version: 1.0.0
category: gear
tags: [proxmox, hypervisor, virtual machines, containers, lxc, kvm, cluster]
fits: [proxmox, proxmox ve, proxmox virtual environment, pve]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

Proxmox VE 8.x and 9.x, web API on port 8006. `pve1` is a node, 101 a VM, 200 a container, `local` a storage.

## Procedure

1. **Login:** an API token from Datacenter, Permissions, API Tokens. User name: the whole token ID, like root@pam!apollo. Secret: its value, shown once. With Privilege Separation on, the token needs its own role under Permissions: PVEAuditor on / to look, PVEVMAdmin on /vms and PVEDatastoreUser on /storage to change.
2. **Look:** `GET /api2/json/cluster/resources` (every node, guest and storage with its use), `GET /api2/json/cluster/status` (quorum, nodes online), `GET /api2/json/cluster/ha/status/current`, `GET /api2/json/nodes/pve1/tasks?limit=20` (what ran and how it ended), `GET /api2/json/nodes/pve1/qemu/101/config` (lxc in place of qemu for a container), `GET /api2/json/nodes/pve1/storage/local/content?content=backup`, `GET /api2/json/cluster/backup-info/not-backed-up` (guests no job covers). On the node itself: `diagnose proxmox`, `diagnose guests`, `diagnose cluster`, `diagnose backups`.
3. **Change:**
   Snapshot first: `POST /api2/json/nodes/pve1/qemu/101/snapshot {"snapname": "before_change"}`.
   Back up: `POST /api2/json/nodes/pve1/vzdump {"vmid": "101", "storage": "local", "mode": "snapshot", "compress": "zstd"}`.
   Grow a disk: `PUT /api2/json/nodes/pve1/qemu/101/resize {"disk": "scsi0", "size": "+10G"}` (lxc: disk rootfs).
   Stop or start: `POST /api2/json/nodes/pve1/qemu/101/status/shutdown`, `POST /api2/json/nodes/pve1/qemu/101/status/start`.
   Guest firewall: `POST /api2/json/nodes/pve1/qemu/101/firewall/rules {"type": "in", "action": "ACCEPT", "proto": "tcp", "dport": "443", "source": "10.0.0.0/24", "enable": 1}`.
   As `do` on the node: `qm snapshot 101 before_change`, `qm resize 101 scsi0 +10G`, `pct resize 200 rootfs +10G`.
4. **Back:** `POST /api2/json/nodes/pve1/qemu/101/snapshot/before_change/rollback` throws away all written since. Drop a snapshot: `DELETE /api2/json/nodes/pve1/qemu/101/snapshot/before_change`. A new rule lands at position 0: `DELETE /api2/json/nodes/pve1/qemu/101/firewall/rules/0`.

## Pitfalls

- An answer that starts with UPID means the job began, not that it worked. Read the task.
- Disks only grow; a resize has no undo. Destroying a guest deletes its disks.
- A rule without enable 1 is saved switched off. It works only when the firewall is on for the datacenter, the guest and its network card. Switching on the datacenter firewall blocks traffic to every node except a short list.
- On ZFS only the newest snapshot can be rolled back.
- A `do` step is cut off after 5 minutes: start backups through the API.

## Verification

- `GET /api2/json/nodes/pve1/tasks?vmid=101&limit=5`: status is OK for the job just started.

## Reference

Checked against Proxmox VE 9.3 and 8.4, https://pve.proxmox.com/pve-docs/api-viewer/index.html, https://pve.proxmox.com/pve-docs/pve-admin-guide.html, https://pve.proxmox.com/pve-docs/chapter-pve-firewall.html, https://pve.proxmox.com/wiki/Proxmox_VE_API, 2026-12-26.
