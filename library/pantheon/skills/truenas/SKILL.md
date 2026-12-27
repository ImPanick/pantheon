---
name: truenas
description: Look after a TrueNAS box: pools, datasets, snapshots, shares, alerts and replication, over REST before 27 and midclt on every version.
version: 1.0.0
category: gear
tags: [truenas, storage, nas, zfs, pool, dataset, share, snapshot]
fits: [truenas, truenas scale, truenas community edition, truenas enterprise]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

TrueNAS 25.04, 25.10 and 27 (its betas were named 26). Not TrueNAS CORE.

## Procedure

1. **Which way in:** `GET /api/versions` answers without a login. **27 has no REST API**: every `/api/v2.0` path is gone and its replacement is a WebSocket, which `read` can not speak. On 27 use `midclt call` on the box as `do` steps, as root, and `diagnose pools`, `diagnose datasets`, `diagnose snapshots`. On 25.04 and 25.10 the REST paths below work but are deprecated.
2. **Login (25.x):** an API key from Credentials, Users, the user, API Keys. The key goes in the secret field, its user in the name field. It has that user's rights.
3. **Look (25.x):** `GET /api/v2.0/system/info` version and uptime. `GET /api/v2.0/alert/list` what is wrong. `GET /api/v2.0/pool` health, disks, last scrub, ids. `GET /api/v2.0/pool/dataset?limit=50`. `GET /api/v2.0/pool/snapshot?limit=50` (25.04: `/api/v2.0/zfs/snapshot`). `GET /api/v2.0/sharing/nfs` and `GET /api/v2.0/sharing/smb`. `GET /api/v2.0/replication` each task and its state. `GET /api/v2.0/core/get_jobs?state=FAILED&limit=20` what failed.
4. **Look (any version, `do`):** `midclt call alert.list`, `midclt call pool.query`, `midclt call replication.query`, `midclt call sharing.smb.query`.
5. **Change (25.x):** snapshot: `POST /api/v2.0/pool/snapshot {"dataset": "tank/data", "name": "before-change"}`. Dataset: `POST /api/v2.0/pool/dataset {"name": "tank/projects"}`. NFS share: `POST /api/v2.0/sharing/nfs {"path": "/mnt/tank/projects", "networks": ["10.0.0.0/24"]}`, save `id`.
6. **Change (any version, `do`):** `midclt call pool.snapshot.create '{"dataset": "tank/data", "name": "before-change"}'`. Failed disk: `midclt call -j pool.replace 1 '{"label": "GUID_OF_OLD_DISK", "disk": "sdf"}'` (1 is the pool id).
7. **Back:** `DELETE /api/v2.0/sharing/nfs/id/{id}`. `DELETE /api/v2.0/pool/snapshot/id/tank%2Fdata@before-change`. `midclt call pool.snapshot.delete tank/data@before-change`. Deleting a dataset destroys all that was written to it.

## Pitfalls

- An API key sent over plain http is revoked at once. The map must say https.
- 25.10 raises an alert each day that REST was used. That is expected, and says to move before 27.
- A slash inside an id is written `%2F`.
- `networks` and `hosts` left empty share with everyone.
- `pool.snapshot.rollback` loses everything written since. Ask first, and take a new snapshot before it.
- Make changes through TrueNAS (UI, API or `midclt`) only. Its maker does not support changing it with `zpool`, `zfs` or edited files.

## Verification

- Read the pool, share or snapshot again, then the alerts. A replacement is done when `diagnose pools` shows no resilver running.

## Reference

Checked against TrueNAS 25.04, 25.10 and 27, https://www.truenas.com/docs/scale/27/gettingstarted/deprecations/, https://www.truenas.com/docs/scale/25.10/api/, https://api.truenas.com/v25.10/search.html, https://github.com/truenas/middleware (stable/goldeye, stable/27), https://github.com/truenas/api_client, 2026-12-26.
