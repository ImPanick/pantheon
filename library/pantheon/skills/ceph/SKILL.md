---
name: ceph
description: Look after a Ceph cluster: health, OSDs, pools and recovery, with ceph commands on a node and the dashboard's REST API.
version: 1.0.0
category: gear
tags: [ceph, storage, cluster, osd, pool, rbd, cephfs, recovery]
fits: [ceph, ceph dashboard, cephadm, ceph cluster, cephfs]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

Ceph 19 (Squid), 20 (Tentacle) and 21 (Umbrella).

## Procedure

1. **Look on a node:** `diagnose ceph` gives health in detail, status and the OSD tree. Start here. More as `do` steps: `ceph df` room per pool, `ceph osd df` fill per disk, `ceph osd pool ls detail`, `ceph crash ls-new`, `ceph versions`. On a cephadm cluster with no `ceph` on the node, write `cephadm shell -- ceph df`.
2. **Dashboard login:** a dashboard user with the role `read-only`. Its name goes in the user name field, its password in the secret field. Each request carries `Accept: application/vnd.ceph.api.v1.0+json`; without it the answer is 415.
3. **Look over the API:** `GET /api/health/full`, or the shorter `GET /api/health/minimal`. `GET /api/osd?limit=50`. `GET /api/osd/flags`. `GET /api/pool?stats=true`. `GET /api/host`. `GET /api/logs/all`. `GET /api/osd/safe_to_destroy?ids=4`.
4. **Work on a host for a short time (`do`):** `ceph osd ok-to-stop 4 5` for its OSDs, then `ceph osd set-group noout node1`. Undo: `ceph osd unset-group noout node1`.
5. **Dead disk (`do`):** `ceph osd out 4` (undo `ceph osd in 4`), wait until `diagnose ceph` shows every PG active+clean, then `ceph osd safe-to-destroy 4`. Only when that says safe, on cephadm: `ceph orch osd rm 4 --replace`. It drains first; `ceph orch osd rm status` shows how far, `ceph orch osd rm stop 4` calls it off. Then put the new disk in the same host.

## Pitfalls

- **While PGs are degraded, undersized or recovering, take nothing else away.** No second OSD or host down, no `purge`, `destroy`, `--force` or `--zap`. Recovery works alone: wait and watch the count fall.
- Never set `min_size` to 1 to get writes back. It risks losing data.
- `mark_unfound_lost` gives up on objects for good. First bring back every OSD that may hold them.
- Taking an OSD out moves its data to the others. Check `ceph osd df` first: a cluster near full can fill up and stop all writes.
- `noout` left on after the work means a dead disk is never healed. Always unset it.
- Only the active manager serves the dashboard. A standby answers with a redirect: use the address it names.
- On Proxmox VE there is no `ceph orch`. Replace disks there through Proxmox.

## Verification

- `diagnose ceph` shows HEALTH_OK, every PG active+clean and no flag left set.

## Reference

Checked against Ceph 20.2 (Tentacle) documents, API file also of 19.2 and 21.2, https://github.com/ceph/ceph/tree/tentacle/doc (rados/operations/add-or-rm-osds, health-checks, pools, rados/troubleshooting/troubleshooting-osd, troubleshooting-pg, cephadm/services/osd, mgr/ceph_api, mgr/dashboard), https://github.com/ceph/ceph/blob/tentacle/src/pybind/mgr/dashboard/openapi.yaml, 2026-12-26.
