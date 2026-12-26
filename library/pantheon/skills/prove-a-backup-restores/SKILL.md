---
name: prove-a-backup-restores
description: Show that a backup can be restored: how old it is, what it holds, and a restore beside the original that is tested and cleaned up.
version: 1.0.0
category: operations
tags: [backup, backups, restore, recovery, disaster-recovery, snapshot, rpo, rto]
requires_toolsets: [infra, host]
status: published
confidence: 0.95
source: pantheon
---

## When to Use

They ask whether backups work, to test a restore, or to get something back.

## Procedure

1. **What there is:** `host diagnose backups` and the backup system's own list. For each thing that matters: last good one, how old, how big, where it is kept.
2. **What is missing:** hold that against the map. A machine or a database with no backup is the finding.
3. **Is a copy elsewhere?** One on the same disks or the same machine is lost together with the original.
4. **Restore beside, never over:** a new name, a new id, another folder, and cut from the network so that two of the same machine never meet. Check there is room first.
5. **Test what it is for:** the guest boots, the database starts and a recent row is there, the file opens. Note how long it took.
6. **Clean up** what the test made, and nothing else. Name each thing in the plan.

## Pitfalls

- A job that says it succeeded and wrote almost nothing. Compare the size with the time before.
- Restoring over the original when only a file was wanted.
- A backup whose key or password is only on the machine that was lost.

## Verification

- A sentence for each: restored from when, tested how, took how long, or not proven.
- Nothing of the test is left.
