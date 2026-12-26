# Backup & Restore

Pantheon keeps all of your state in the `data/` directory: the SQLite database
(`app.db`), the data key (`data/.app_key`), accounts, the vault, memory, RAG
indexes, personal documents, and uploads. The `scripts/pantheon-backup` tool
seals that directory into one file and restores it later.

Snapshots are safe to take while the app is running: SQLite databases are copied
through SQLite's own `.backup` API rather than a raw file copy, so an in-flight
write can't corrupt the snapshot.

> **Keep the passphrase somewhere that is not this machine.** A backup holds the
> key that opens every secret in it, so it is sealed with a passphrase you
> choose: AES-256-GCM, with the key derived by scrypt, all of it symmetric, so a
> quantum computer does not open it either. Nobody can open it without the
> passphrase, and Pantheon does not keep it. Lose it and the backup is gone.

## Quick start

With Docker, run it in the container. It asks for the passphrase twice and
leaves the backup in `./backups` on the host:

```bash
docker compose exec pantheon python scripts/pantheon-backup snapshot
docker compose exec pantheon python scripts/pantheon-backup list
docker compose exec pantheon python scripts/pantheon-backup verify backups/pantheon-backup-20260101-120000.pbk
```

On a native install, use the app's own Python from the repository root:

```bash
venv/bin/python scripts/pantheon-backup snapshot
venv/bin/python scripts/pantheon-backup verify backups/pantheon-backup-20260101-120000.pbk
```

Sealing needs the `cryptography` package, which the app has. A Python without it
says so and writes nothing.

Every command prints a JSON result. Add `--pretty` for indented output.

## The passphrase

At least 12 characters. The tool takes it from the first of these it finds:

1. `--passphrase-file FILE`: the file's contents, without its last line break.
   `-` reads standard input.
2. `PANTHEON_BACKUP_PASSPHRASE` in the environment.
3. You, typed twice, when it runs in a terminal.

With none of them it writes nothing and says how to give one. It never falls
back to an unsealed file by itself.

## Commands

### `snapshot`

Seals `data/` into `backups/pantheon-backup-<timestamp>.pbk`, readable by its
owner alone. The file only gets that name once it is complete.

| Flag | Effect |
| --- | --- |
| `--out PATH` | Write to a specific path instead of `backups/`. Must be **outside** `data/`. `-` writes the backup to standard output and the JSON result to standard error. |
| `--passphrase-file FILE` | Where the passphrase is (above). |
| `--plain` | Write the old unsealed `tar.gz` instead, with a warning. Whoever has that file has every secret in it. |
| `--include-research` | Include `data/deep_research/` (skipped by default, research runs are large). |
| `--include-attachments` | Include `data/mail-attachments/` (skipped by default, cached mail extractions that can be made again). |

By default the snapshot includes everything under `data/` **except**
`deep_research/`, `mail-attachments/`, and the separate stores of air-gapped and
compartment labels, which are [backed up on their own](hipaa-ready.md). Personal
uploads and documents are included.

### `list`

Lists the files in `backups/`, most recent first, with size, time, and whether
each is sealed.

### `verify PATH`

Opens the backup and reads all of it, writing nothing: every chunk of a sealed
one is authenticated to the last, and every entry is one a restore would accept.
Use it before relying on an old backup or after copying one across machines.

### `restore PATH --yes`

Replaces `data/` with what is in the backup. It opens sealed backups and every
plain `tar.gz` made before backups were sealed.

> **Restore is destructive.** It replaces the current `data/` directory. `--yes`
> is required so a mistyped command can't wipe your live state.

Stop Pantheon first. The whole backup is opened, checked and written beside the
live data before anything is replaced, so a wrong passphrase, a damaged or
shortened file, or a full disk leaves your data as it was. It needs room for a
second copy of `data/` while it runs.

What was there is set aside, not deleted: in `data.before-restore-<timestamp>`
beside `data/`, or, in a container, where `data/` is a mount that can't be
renamed, in `data/.before-restore-<timestamp>/` inside it. Later snapshots leave
that folder out. Delete it once you are sure of the restore: it holds the same
secrets the live folder does.

Archives containing absolute paths, `..` segments, links, or anything outside
`data/` are refused.

With Docker:

```bash
docker compose stop pantheon
docker compose run --rm --no-deps pantheon \
  python scripts/pantheon-backup restore backups/pantheon-backup-20260101-120000.pbk --yes
docker compose start pantheon
```

## Scheduling offsite backups

Keep the passphrase in a file only the scheduling account can read, and hand it
over on standard input. For example, a nightly backup with Docker, copied
offsite by whatever you use for that:

```cron
0 3 * * *  cd /path/to/pantheon && docker compose exec -T pantheon python scripts/pantheon-backup snapshot --passphrase-file - < /root/pantheon-backup.pass && rclone copy backups remote:pantheon
```

In PowerShell, which has no `<`, pipe the file in instead:

```powershell
Get-Content C:\secure\pantheon-backup.pass | docker compose exec -T pantheon python scripts/pantheon-backup snapshot --passphrase-file -
```

On a native install:

```cron
0 3 * * *  cd /path/to/pantheon && venv/bin/python scripts/pantheon-backup snapshot --passphrase-file ~/.pantheon-backup.pass --out "/mnt/nas/pantheon-$(date +\%F).pbk"
```

> **A job you already had stops until you give it a passphrase.** Before backups
> were sealed, `pantheon-backup snapshot` needed nothing. Now it writes nothing
> without a passphrase and exits with an error that says so.

## Kubernetes and Swarm

Nothing needs to be mounted: the backup comes out of the container.

```bash
kubectl -n pantheon exec -i pantheon-0 -- \
  python scripts/pantheon-backup snapshot --out - --passphrase-file - \
  < pantheon-backup.pass > pantheon-$(date +%F).pbk
```

`docker exec -i <container>` does the same on a Swarm node. To restore, copy the
file into the container, run `restore` there with nobody using Pantheon, and
restart the container straight after.

On PostgreSQL the database is not in `data/`, so this does not hold it: back it
up with `pg_dump` at the same time.

## Where the files are

The tool reads `data/` and writes `backups/` beside it. Docker Compose mounts
both from the host: `./data`, and `./backups` (or `APP_BACKUP_DIR` in `.env`).
Recreate the container once after upgrading (`docker compose up -d`) to get the
second mount.

> **ChromaDB caveat (Docker only).** In the Docker setup, ChromaDB stores its
> vectors in a separate Compose-managed volume (declared as `chromadb-data`),
> **not** under `./data`. `pantheon-backup` therefore does not capture the Docker
> ChromaDB store. Back it up separately if you need it. Compose prefixes the
> volume with the project name, so find the real name first
> (`docker volume ls | grep chromadb`), then archive it — for example:
>
> ```bash
> docker run --rm -v <project>_chromadb-data:/data -v "$PWD":/backup \
>   alpine tar czf /backup/chromadb.tar.gz -C /data .
> ```
>
> On native installs ChromaDB lives at `data/chroma/` and is included in the
> snapshot normally.
