---
name: netapp-ontap
description: Look after a NetApp ONTAP cluster: nodes, volumes, snapshots, aggregates, events and SnapMirror, over its REST API.
version: 1.0.0
category: gear
tags: [netapp, ontap, storage, san, nas, volume, aggregate, snapmirror]
fits: [netapp, ontap, netapp ontap, netapp aff, netapp fas, ontap select, ontap system manager]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

NetApp ONTAP 9.12.1 to 9.19.1, at the cluster management address.

## Procedure

1. **Login:** System Manager, Cluster, Settings, Users and Roles: a role with REST path `/api` set to Read-Only (more only if Pantheon is to change things), and a user with that role, login method HTTP and a password. Its name goes in the user name field, its password in the secret field.
2. **Look:** `GET /api/cluster` name and version. `GET /api/cluster/nodes?fields=state,uptime,version.full,ha,controller.failed_fan.count,controller.failed_power_supply.count,controller.over_temperature` node health.
   `GET /api/support/ems/events?message.severity=emergency%7Calert%7Cerror&fields=time,node.name,log_message&max_records=50` what went wrong, newest first.
   `GET /api/storage/aggregates?fields=state,space.block_storage` room on the disks.
   `GET /api/storage/volumes?fields=state,size,svm.name,space.available,space.percent_used&max_records=100` volumes and their `uuid`.
   `GET /api/storage/disks?fields=state,container_type,outage`. `GET /api/snapmirror/relationships?fields=healthy,state,lag_time,unhealthy_reason` asked of the destination cluster.
3. **Change:** first read the volume's uuid (here d0c3359c-5448-4a9b-a077-e3295a7e9057). Snapshot: `POST /api/storage/volumes/d0c3359c-5448-4a9b-a077-e3295a7e9057/snapshots?return_timeout=60 {"name": "before-change"}`. Resize, in bytes: `PATCH /api/storage/volumes/d0c3359c-5448-4a9b-a077-e3295a7e9057?return_timeout=60 {"size": 214748364800}`. New volume: `POST /api/storage/volumes?return_timeout=60 {"name": "vol1", "svm": {"name": "vs1"}, "aggregates": [{"name": "aggr1"}], "size": "100GB"}`.
4. **Back:** resize to the old number. For the snapshot, `GET /api/storage/volumes/d0c3359c-5448-4a9b-a077-e3295a7e9057/snapshots?name=before-change` with save `snap` from `records.0.uuid`, then `DELETE /api/storage/volumes/d0c3359c-5448-4a9b-a077-e3295a7e9057/snapshots/{snap}`.

## Pitfalls

- **A 202 answer means started, not done.** It holds `job.uuid`. Read `GET /api/cluster/jobs/4c1a6f3e-0000-11ee-8000-005056a70000` with that uuid until `state` is `success`; `error` carries the reason.
- A list gives only names and ids until `fields=` asks for more. `fields=**` is slow.
- `PATCH` with `restore_to.snapshot.name` takes the whole volume back and loses what was written since. Only on the person's clear word.
- A deleted volume of type RW or DP waits at least 12 hours in the recovery queue. `force=true`, or deleting its SVM, skips that.
- 403 with code 6 is the role. Code 4 is not found. 429 means slow down.

## Verification

- The job says `success`, then read the volume or snapshot again.

## Reference

Checked against ONTAP 9.19.1 REST reference and 9.12.1 or later field names, https://docs.netapp.com/us-en/ontap-restapi/getting_started_with_the_ontap_rest_api.html, https://docs.netapp.com/us-en/ontap-restapi/storage_volumes_endpoint_overview.html, https://docs.netapp.com/us-en/ontap-restapi/post-storage-volumes-snapshots.html, https://docs.netapp.com/us-en/ontap-restapi/patch-storage-volumes-.html, https://docs.netapp.com/us-en/ontap-restapi/get-snapmirror-relationships.html, https://docs.netapp.com/us-en/ontap-automation/workflows/wf_ems_list_log_events.html, https://docs.netapp.com/us-en/ontap/volumes/protection-accidental-volume-deletion-concept.html, https://github.com/NetApp/harvest, 2026-12-26.
