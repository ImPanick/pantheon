---
name: docker-host
description: Look at and change a Docker host: containers, logs, Compose projects, safe updates, volumes and space.
version: 1.0.0
category: gear
tags: [docker, docker compose, containers, images, volumes, docker engine]
fits: [docker, docker host, docker engine, docker compose, docker server]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

Docker Engine 28 and 29 with the `docker compose` command (Compose v2 and v5). `shop-web-1` stands for a container, `/opt/shop/compose.yaml` for its Compose file, `web` for its service.

## Procedure

1. **Login:** nothing to link. Pantheon needs host access to the machine Docker runs on, and a change account that may run docker.
2. **Look:** `diagnose containers` (every one and its state), `diagnose container shop-web-1` (restarts, exit code, health), `diagnose container_logs shop-web-1`, `diagnose compose` (projects and the file each came from), `diagnose container_use` (processor and memory), `diagnose container_space` (what images, volumes and build cache take), `diagnose disk`, `diagnose service docker`.
3. **Change,** each a `do` step:
   Restart: `docker restart shop-web-1`.
   Update one Compose service, in three steps. Keep the image it runs now: `docker image tag $(docker inspect --format '{{.Image}}' shop-web-1) nginx:before_change`. Fetch: `docker compose -f /opt/shop/compose.yaml pull web`. Swap: `docker compose -f /opt/shop/compose.yaml up -d --wait --wait-timeout 120 --no-deps web`. Named volumes stay.
   Limits without a restart: `docker update --memory 512m --memory-swap 1g shop-web-1`.
   Copy a volume's data first: `docker run --rm --volumes-from shop-db-1 -v /var/backups:/backup ubuntu tar cf /backup/shop-db.tar /var/lib/postgresql/data`.
4. **Back:** undo of the swap: `docker image tag nginx:before_change nginx:1.29 && docker compose -f /opt/shop/compose.yaml up -d --wait --pull never --no-deps web`. If the file's image line was changed, put the old line back instead.

## Pitfalls

- `docker compose down -v` deletes the project's named volumes, `docker volume prune -a` every volume no container uses, `docker system prune --volumes` the anonymous ones. Nothing brings that data back.
- `docker system prune` also deletes stopped containers and unused networks. To free space start with `docker builder prune -f` and `docker image prune -f`. A prune without `-f` asks and gets no answer here.
- `docker restart` keeps the old image. Only `up` after a `pull` changes it.
- The undo brings back the image, not the data: the newer program may have changed its volume. Stop the container and copy the data first.
- Logs are kept without a limit by default (json-file) and can fill the disk.
- A container made with `docker run` has no file to make it from again. Rename the old one and keep it until the new one works.
- A published port is open to the network even when ufw blocks it. Publish as 127.0.0.1:8080:80 to keep it on the host.

## Verification

- `diagnose container shop-web-1`: running, healthy, no new restarts. Then `diagnose container_logs shop-web-1`.

## Reference

Checked against Docker Engine 29.10 and Compose 5.6, https://docs.docker.com/reference/cli/docker/compose/up/, https://docs.docker.com/reference/cli/docker/system/prune/, https://docs.docker.com/reference/cli/docker/volume/prune/, https://docs.docker.com/engine/storage/volumes/, https://docs.docker.com/engine/network/packet-filtering-firewalls/, https://docs.docker.com/engine/release-notes/29/, 2026-12-26.
