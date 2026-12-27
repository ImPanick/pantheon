---
name: restic-borg
description: Look after restic, BorgBackup or Kopia on a machine: did it run, is it sound, and does a restore into an empty folder work.
version: 1.0.0
category: gear
tags: [restic, borg, kopia, backup, restore, snapshot, repository]
fits: [restic, borg, borgbackup, borgmatic, kopia, restic repository, borg repository]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

restic 0.18 to 0.20, BorgBackup 1.4 or Kopia 0.2x on a Linux machine Pantheon has access to.

## Procedure

1. **Did it run:** `diagnose backups` the last run of each backup unit, `diagnose timers` when it runs next, then `diagnose service restic-backup` for its last lines. Use the unit's own name. Jobs started by cron or a script do not show there: ask the person.
2. **Password:** it stays where the job already has it. Find that place: `systemctl show restic-backup.service -p EnvironmentFiles,ExecStart`. Then run each command below as a `do` step with the same file, which also names the repository: `systemd-run --pipe --wait -p EnvironmentFile=/etc/restic/backup.env restic snapshots --latest 3`. Never write a password in a step, and never print that file.
3. **What is there:** restic `snapshots --latest 3`, `stats`. Borg `borg list --last 5`, `borg info`. Kopia keeps its own sign-in once connected: `kopia repository status`, `kopia snapshot list --all`.
4. **Is it sound:** restic `check`, better `check --read-data-subset=5%`, which also reads part of the data. Borg `borg check`, or `borg check --verify-data`, which is slow. Kopia `kopia snapshot verify --verify-files-percent=1`.
5. **Restore test, the only real proof:** `mkdir -m 700 /var/tmp/restore-test`, then one known folder into it. restic: `restore latest --target /var/tmp/restore-test --include /srv/documents`. Borg writes where it stands, so add `--working-directory=/var/tmp/restore-test` to systemd-run, then `borg extract ::web1-2026-12-25 srv/documents`. Kopia: `kopia restore kffbb7c28ea6c34d6cbe555d1cf80faa9/documents /var/tmp/restore-test`, with the id from the list. Compare: `diff -r /srv/documents /var/tmp/restore-test/srv/documents`.
6. **Back:** a test changes nothing in the repository. Undo it with `rm -r /var/tmp/restore-test`.

## Pitfalls

- **Never restore over live files.** restic and Kopia overwrite by default. Only ever into a new, empty folder, with enough room.
- Not without the person's clear word: `forget`, `prune`, `delete`, `compact`, `repair`, `borg check --repair`. They remove data for good.
- `unlock` and `borg break-lock` only when no backup runs on any machine that uses the repository.
- restic ends with 3 when some files could not be read: there is a snapshot, but it has holes. 11 is a lock, 12 a wrong password. Borg: 1 is a warning, 2 an error.
- Reading all data (`--read-data`, `--verify-data`) costs time, and traffic where the repository is in a cloud.
- Backups without a second copy of the password are lost with the machine. Ask where it is kept, never what it is.

## Verification

- `diagnose backups` shows a fresh run that ended well, the newest snapshot is from that day, and the restored files are the same.

## Reference

Checked against restic 0.20.0, BorgBackup 1.4.5 and Kopia 0.23.1, https://github.com/restic/restic/tree/v0.20.0/doc (030, 045, 050, 075), https://github.com/borgbackup/borg/tree/1.4.5/docs/usage (check, extract, list, environment, return-codes), https://github.com/kopia/kopia/tree/v0.23.1/site/content/docs/Advanced/Consistency, https://github.com/kopia/kopia/blob/v0.23.1/cli/command_restore.go, https://github.com/systemd/systemd/blob/main/docs/TRANSIENT-SETTINGS.md, 2026-12-26.
