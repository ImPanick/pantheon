---
name: vmware-vcenter
description: Look at VMware vCenter: VMs, ESXi hosts, datastores, alarms and tasks; power, memory, snapshots and moves.
version: 1.0.0
category: gear
tags: [vmware, vsphere, vcenter, esxi, virtual machines, snapshots, vmotion]
fits: [vmware vcenter, vcenter, vcenter server, vsphere, vsphere client, vcsa]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

vCenter Server 8.0 U3 and 9.x, given as vCenter's own address, not an ESXi host's. `vm-101`, `host-12` and `snapshot-55` are ids from the lists below.

## Procedure

1. **Login:** a vCenter user and password, user name like apollo@vsphere.local. The role Read-only looks. Virtual Machine Power User may also power and snapshot VMs, and a move needs Resource Pool Administrator.
2. **Look:** `GET /api/vcenter/vm` (id, name, power, CPUs, memory), `GET /api/vcenter/vm/vm-101` (disks, network cards), `GET /api/vcenter/host` (connected or not), `GET /api/vcenter/datastore` (capacity and free_space in bytes), `GET /sdk/vim25/8.0.1.0/Folder/group-d1/triggeredAlarmState` (alarms; group-d1 is the usual root folder, `GET /sdk/vim25/8.0.1.0/ServiceInstance/ServiceInstance/content` names it), `GET /sdk/vim25/8.0.1.0/VirtualMachine/vm-101/snapshot` (its snapshots), `GET /api/appliance/health/system`, `GET /api/appliance/system/version`.
3. **Change:**
   Snapshot: the `/api` paths have none, so use `POST /sdk/vim25/8.0.1.0/VirtualMachine/vm-101/CreateSnapshotEx_Task {"name": "before_change", "memory": false}` with `"save": {"task": "value"}`.
   Clean shutdown: `POST /api/vcenter/vm/vm-101/guest/power?action=shutdown` (needs VMware Tools). Start: `POST /api/vcenter/vm/vm-101/power?action=start`.
   Memory: `PATCH /api/vcenter/vm/vm-101/hardware/memory {"size_mib": 8192}`.
   Move to another host: `POST /api/vcenter/vm/vm-101?action=relocate&vmw-task=true {"placement": {"host": "host-12"}}`.
4. **Back:** `POST /sdk/vim25/8.0.1.0/VirtualMachineSnapshot/snapshot-55/RevertToSnapshot_Task {"suppressPowerOn": false}` throws away all written since. Remove a snapshot that did its job: `POST /sdk/vim25/8.0.1.0/VirtualMachineSnapshot/snapshot-55/RemoveSnapshot_Task {"removeChildren": false}`. Memory and host: the same request with the old value.

## Pitfalls

- A snapshot is not a backup. Keep one 72 hours at most, since it grows until the datastore is full.
- With memory false, going back leaves the VM powered off. Start it.
- Memory changes on a running VM only if hot_add_enabled is true. Read `GET /api/vcenter/vm/vm-101/hardware/memory` first.
- `power?action=stop` pulls the plug. Use the guest shutdown.
- The `/api` paths cannot grow a disk, and a VM with snapshots cannot have one grown at all.
- The VM list stops with an error above 4000 VMs: filter it, `GET /api/vcenter/vm?names=web01`.

## Verification

- `GET /sdk/vim25/8.0.1.0/Task/{task}/info`: state is success, or error with the reason. Then read the VM again.

## Reference

Checked against vSphere 9.1.2 and 8.0 U3, https://github.com/vmware/vcf-api-specs, https://developer.broadcom.com/xapis/vsphere-automation-api/latest/api/vcenter/vm/get/, https://developer.broadcom.com/xapis/virtual-infrastructure-json-api/latest/virtual-infrastructure/virtual-machine-snapshot/, https://knowledge.broadcom.com/external/article/318825, https://blogs.vmware.com/cloud-foundation/2025/11/19/unified-authentication-in-vmware-cloud-foundation-sdk-9-0-seamless-authentication-across-vsphere-and-vsan-apis/, 2026-12-26.
