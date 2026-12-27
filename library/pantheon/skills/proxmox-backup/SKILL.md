---
name: proxmox-backup
description: Look at a Proxmox Backup Server: datastores, snapshots, jobs and tasks; verify, protect, prune and collect garbage.
version: 1.0.0
category: gear
tags: [proxmox backup server, backup, pbs, datastore, restore points, deduplication, garbage collection]
fits: [proxmox backup server, proxmox backup, pbs]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

Proxmox Backup Server 3.2 and later, and 4.x, web API on port 8007. `store1` is a datastore, vm 101 a guest.

## Procedure

1. **Login:** an API token from Configuration, Access Control, API Token. User name: the whole token ID, like apollo@pbs!pantheon. Secret: its value, shown once. The token needs its own permission, and its user the same one or more: role Audit on / to look, DatastoreAdmin on /datastore/store1 to change.
2. **Look:** `GET /api2/json/status/datastore-usage` (space per datastore and when it will be full), `GET /api2/json/admin/datastore/store1/groups` (each guest, its newest backup and how many), `GET /api2/json/admin/datastore/store1/snapshots?backup-type=vm&backup-id=101` (size, protected, verification state), `GET /api2/json/nodes/localhost/tasks?limit=20` (add `&errors=true` for failures only), `GET /api2/json/admin/verify`, `GET /api2/json/admin/prune`, `GET /api2/json/admin/gc` and `GET /api2/json/admin/sync` (jobs, last result, next run), `GET /api2/json/version`.
3. **Change:**
   Check backups can be read: `POST /api2/json/admin/datastore/store1/verify {"backup-type": "vm", "backup-id": "101", "ignore-verified": false}`, or {} for all not yet verified.
   Keep one for good: `PUT /api2/json/admin/datastore/store1/protected {"backup-type": "vm", "backup-id": "101", "backup-time": 1798243200, "protected": true}`. Take backup-time from the snapshot list.
   Try a prune, which deletes nothing: `POST /api2/json/admin/datastore/store1/prune-datastore {"keep-last": 3, "keep-daily": 7, "keep-weekly": 4, "dry-run": true}`. The same with dry-run false deletes.
   Free the space: `POST /api2/json/admin/datastore/store1/gc`.
4. **Back:** only protection can be put back, by the same request with "protected": false. A pruned or deleted snapshot is gone, so protect what must stay first.

## Pitfalls

- An answer with a UPID means the job began. Read the task list for how it ended.
- Prune alone frees no space; garbage collection does, and it leaves chunks used in the last 24 hours and 5 minutes for a later run.
- A datastore with namespaces shows only the root one unless `ns` is given: `GET /api2/json/admin/datastore/store1/snapshots?ns=site1`.
- Verify and prune-datastore also go through every namespace below; `"max-depth": 0` keeps to one.
- With too few rights the datastore and task lists come back shorter, with no error.
- Protection is not copied by sync jobs.

## Verification

- `GET /api2/json/nodes/localhost/tasks?store=store1&limit=5`: status is OK for the job just started.
- `GET /api2/json/admin/datastore/store1/status` shows the space after garbage collection.

## Reference

Checked against Proxmox Backup Server 4.2.16 and the source of 3.2.4, https://pbs.proxmox.com/docs/user-management.html, https://pbs.proxmox.com/docs/maintenance.html, https://pbs.proxmox.com/docs/backup-client.html, https://pbs.proxmox.com/docs/api-viewer/index.html, https://git.proxmox.com/?p=proxmox-backup.git, 2026-12-26.
