---
name: veeam
description: Look after Veeam Backup & Replication: which jobs failed and why, sessions, repositories, and starting a job, over its REST API.
version: 1.0.0
category: gear
tags: [veeam, backup, restore, repository, job, vbr]
fits: [veeam, vbr, veeam backup, veeam backup and replication, veeam server]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

Veeam Backup & Replication 12.3 and 13, on the backup server's port 9419, https only. Not Enterprise Manager, Veeam ONE or Veeam for Microsoft 365: their APIs differ.

## Procedure

1. **Login:** a Veeam user (Users and Roles) with the role Backup Viewer to look, Backup Operator to start and stop jobs too, Backup Administrator to disable and enable them. If the server asks for two factor codes, mark the user as a service account. Its name goes in the user name field, its password in the secret field. Pantheon trades them for a token that lasts 15 minutes.
2. **Version header:** every request carries `x-api-version`. Any 13 takes `1.3-rev0`; 12.3.1 and later take `1.2-rev1`. Newer ones: `1.3-rev1` from 13.0.1, `1.3-rev2` from 13.1, `1.3-rev3` from 13.2.
3. **Look:** `GET /api/v1/jobs/states?limit=100` every job: `status`, `lastResult`, `lastRun`, `nextRun`, `sessionId`, `repositoryName`. Start here. Only the bad ones: `GET /api/v1/jobs/states?lastResultFilter=Failed`, then the same with `Warning`.
   `GET /api/v1/sessions/6f1c3a52-0b7e-4d5e-9f0a-2c8d1e5b7a90/logs` why, with the job's `sessionId`.
   `GET /api/v1/sessions?limit=50&orderColumn=CreationTime&orderAsc=false` what ran lately.
   `GET /api/v1/backupInfrastructure/repositories/states` `capacityGB`, `freeGB`, `isOnline`.
   `GET /api/v1/restorePoints?limit=50&nameFilter=web1` what can be restored. `GET /api/v1/serverInfo` the build. Administrator only: `GET /api/v1/license`, and `GET /api/v1/configBackup` whether Veeam backs up its own settings.
4. **Change:** put the job's `id` in the path. Start: `POST /api/v1/jobs/3d2f9c14-5a6b-4e7f-8a91-b0c2d4e6f801/start {"performActiveFull": false}`. Stop, keeping what is done: `POST /api/v1/jobs/3d2f9c14-5a6b-4e7f-8a91-b0c2d4e6f801/stop {"gracefulStop": true}`. Off while you work: `POST /api/v1/jobs/3d2f9c14-5a6b-4e7f-8a91-b0c2d4e6f801/disable`.
5. **Back:** start is undone by stop, disable by `POST /api/v1/jobs/3d2f9c14-5a6b-4e7f-8a91-b0c2d4e6f801/enable`.

## Pitfalls

- `performActiveFull` true writes a whole new full backup. Check `freeGB` first, and send false unless it was asked for.
- 403 is the role. 201 means started, not finished. Read the session until `state` is `Stopped`, then its `result`.
- `Warning` still made a restore point; read the log before calling it fine.
- A job left disabled makes no backups and raises no error. Always enable it again.
- Never delete a job, a backup or a repository from here. Restores belong in Veeam's console, with the person.
- Lists come in pages: `limit` and `skip`. Filter names are case sensitive.

## Verification

- `GET /api/v1/jobs/states?limit=100` shows the job's new `lastRun` with `lastResult` `Success`.

## Reference

Checked against Veeam Backup & Replication 12.3 (REST 1.2-rev1) and 13.0 to 13.2 (REST 1.3-rev0 to 1.3-rev3), https://helpcenter.veeam.com/references/vbr/13/rest/1.3-rev3/tag/SectionOverview, https://helpcenter.veeam.com/archive/backup/120/vbr_rest/versioning.html, https://helpcenter.veeam.com/archive/backup/120/vbr_rest/requesting_authorization.html, https://helpcenter.veeam.com/archive/backup/120/vbr_rest/filter.html, Veeam's own API files as kept at https://github.com/Cenvora/veeam-br/tree/main/specs, 2026-12-26.
