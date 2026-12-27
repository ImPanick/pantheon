---
name: zfs
description: Look after OpenZFS on a machine: replace a disk, scrub, expand, snapshot, send, and know what can not be taken back.
version: 1.0.0
category: gear
tags: [zfs, openzfs, storage, pool, zpool, raidz, snapshot, scrub]
fits: [zfs, openzfs, zpool, raidz, zfs pool]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

OpenZFS 2.2, 2.3 and 2.4 on Linux or FreeBSD. On TrueNAS or Proxmox VE make changes their way, not with these.

## Procedure

1. **Look:** `diagnose pools` size, health, each disk, scrub and errors. `diagnose datasets` room and quotas. `diagnose snapshots`. `diagnose zfs` only what is unhealthy. `diagnose smart sda` one disk. Each change below is a `do` step; `tank` is the pool, `sdc` the disk as `diagnose pools` names it.
2. **Replace a disk:** same slot, new disk in: `zpool replace tank sdc`. Old disk still there: `zpool replace tank sdc /dev/disk/by-id/ata-NEW_SERIAL`. The new one must not be smaller. To stop reading a dying disk first: `zpool offline tank sdc`, undo `zpool online tank sdc`.
3. **Scrub:** `zpool scrub tank`. Undo: `zpool scrub -s tank`. It can not start while a resilver runs, and a replace cancels it.
4. **Expand:** larger disks: replace every disk of the vdev in turn, then `zpool online -e tank sdc` for each. Second disk to a single or a mirror: `zpool attach tank sdc sdd`. One disk more in a RAID-Z (2.3 or later): `zpool attach tank raidz2-0 sde`. New vdev: look first with `zpool add -n tank mirror sdd sde`, then the same without `-n`.
5. **Snapshot:** `zfs snapshot tank/data@before-change`. Undo: `zfs destroy tank/data@before-change`.
6. **Copy:** `zfs send tank/data@monday | zfs receive backup/data`, later only the difference: `zfs send -i @monday tank/data@tuesday | zfs receive backup/data`. The other side must still hold `@monday`.
7. **Way back for the whole pool:** `zpool checkpoint tank` before a risky change, `zpool checkpoint -d tank` when all is well. Going back means `zpool export tank` and `zpool import --rewind-to-checkpoint tank`, and loses everything written since.

## Pitfalls

- **Can not be taken back** but by a checkpoint made before: `zfs destroy`, `zfs rollback`, `zpool upgrade` (older systems may no longer read the pool), a vdev added to a pool that has RAID-Z. A RAID-Z expansion has no way back at all. Do each only on the person's clear word.
- `zfs destroy` without the `@name` destroys the dataset. Try it with `-nv` first: it says what would go and removes nothing.
- `zpool add` with one disk is not `attach`: it makes a vdev with no spare copy. Never use `-f` to get past its warning.
- `zfs rollback -r` and `-R` also destroy newer snapshots and clones. To get one file back, copy it from `.zfs/snapshot`.
- `zfs receive -F` throws away changes on the other side.
- While a checkpoint exists, `attach`, `detach` and `remove` are refused.
- `zpool clear` only resets counters. Find the cause first.

## Verification

- `diagnose pools` says ONLINE, resilvered or scrubbed with 0 errors, no known data errors.

## Reference

Checked against OpenZFS 2.4.5 manual pages (RAID-Z expansion since 2.3), https://github.com/openzfs/zfs/tree/zfs-2.4.5/man/man8 (zpool-replace, zpool-attach, zpool-add, zpool-offline, zpool-scrub, zpool-checkpoint, zpool-import, zpool-remove, zpool-upgrade, zfs-send, zfs-receive, zfs-rollback, zfs-destroy), 2026-12-26.
