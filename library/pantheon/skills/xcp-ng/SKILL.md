---
name: xcp-ng
description: Look at and change XCP-ng pools through Xen Orchestra: VMs, hosts, storage, alarms, snapshots, disks, moves.
version: 1.0.0
category: gear
tags: [xcp-ng, xen orchestra, xen, hypervisor, virtual machines, xoa, vates]
fits: [xcp ng, xcpng, xen orchestra, xoa, vates vms]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

XCP-ng 8.3 pools managed by Xen Orchestra 6.7 or later. The requests go to Xen Orchestra, not to an XCP-ng host. f07ab729-c0e8-721c-45ec-f11276377030 stands for a VM's id; every id comes from the lists.

## Procedure

1. **Login:** in Xen Orchestra, an authentication token made on the user's own page. Leave the user name empty, put the token in the secret field. An administrator's token sees all; another user's only what a role under RBAC grants. A user name and password work too.
2. **Look:** `GET /rest/v0/vms?fields=id,name_label,power_state,mainIpAddress` (add `&filter=name_label:web01`), `GET /rest/v0/hosts?fields=id,name_label,power_state,version`, `GET /rest/v0/srs?fields=id,name_label,size,physical_usage` (storage), `GET /rest/v0/alarms?fields=time,body,object`, `GET /rest/v0/tasks?filter=status:failure&fields=id,status,properties&limit=20`, `GET /rest/v0/backup-logs?fields=jobName,status&limit=20`, `GET /rest/v0/vms/f07ab729-c0e8-721c-45ec-f11276377030/vdis?fields=id,name_label,size` (its disks). On a host: `diagnose guests`.
3. **Change:**
   Snapshot: `POST /rest/v0/vms/f07ab729-c0e8-721c-45ec-f11276377030/actions/snapshot?sync=true {"name_label": "before_change"}` with `"save": {"snap": "id"}`.
   Stop or start: `POST /rest/v0/vms/f07ab729-c0e8-721c-45ec-f11276377030/actions/clean_shutdown`, `POST /rest/v0/vms/f07ab729-c0e8-721c-45ec-f11276377030/actions/start`.
   Grow a disk, in bytes: `PATCH /rest/v0/vdis/c77f9955-c1d2-4b39-aa1c-73cdb2dacb7e {"size": 53687091200}`.
   Move: `POST /rest/v0/vms/f07ab729-c0e8-721c-45ec-f11276377030/actions/migrate {"hostId": "b61a5c92-700e-4966-a13b-00633f03eea8"}`.
   As `do` on a host: `xe vm-snapshot vm=web01 new-name-label=before_change`.
4. **Back:** `POST /rest/v0/vms/f07ab729-c0e8-721c-45ec-f11276377030/actions/revert_snapshot {"snapshotId": "{snap}"}` throws away all written since. Drop a snapshot: `DELETE /rest/v0/vm-snapshots/{snap}`. Migrate back with the old hostId.

## Pitfalls

- Without `sync=true` an action answers with a taskId at once: it began, it did not finish.
- A list without `fields` gives only links.
- Disks only grow. On XCP-ng 8.3 the VM must be off for it.
- After a revert the VM is halted: start it.
- Deleting a snapshot gives its space back later, and on LVM, iSCSI or HBA storage one can take the disk's full size.
- DELETE on a VM destroys it.

## Verification

- `GET /rest/v0/tasks/{task}?wait=true` after `"save": {"task": "taskId"}`: status is success. Then read the VM.

## Reference

Checked against Xen Orchestra 6.12 and XCP-ng 8.3 LTS, https://docs.xen-orchestra.com/automation/restapi, https://github.com/vatesfr/xen-orchestra/blob/master/docs/docs/automation/restapi.md, https://github.com/vatesfr/xen-orchestra/tree/master/@xen-orchestra/rest-api, https://docs.xcp-ng.org/vms/snapshots, 2026-12-26.
