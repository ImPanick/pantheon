---
name: reverse-proxies
description: Check, change and reload nginx, Caddy, Traefik and HAProxy without dropping connections, and see their certificates.
version: 1.0.0
category: gear
tags: [reverse proxy, nginx, caddy, traefik, haproxy, certificates]
fits: [nginx, caddy, traefik, haproxy, ha proxy, data plane api]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

nginx, Caddy 2, Traefik 3 and HAProxy 3 run from files on a machine, and the web APIs of the last two.

## Procedure

1. **Login:** nginx and Caddy need the machine's own access only. Traefik's API takes the name and password of whatever the person put in front of it, HAProxy's data plane API (port 5555 in its examples) a user from its own set-up. Both are HTTP Basic.
2. **Look:** on the machine `diagnose config nginx` (or caddy, haproxy) says whether the files would load, `diagnose certificates` what runs out when, `diagnose service nginx` its state, `diagnose certificate` with app.example.com:443 what visitors get.
   Traefik, look only, GET only: `GET /api/http/routers` every rule with its status, `GET /api/http/services` where it forwards to, `GET /api/rawdata` everything with its errors, `GET /api/overview` counts, `GET /api/version`.
   HAProxy: `GET /v3/services/haproxy/runtime/backends/app/servers` each server's state now, `GET /v3/services/haproxy/stats/native` traffic, `GET /v3/services/haproxy/configuration/version` the number a change must name.
3. **Change:** ask `diagnose config nginx` before the first step: if it fails already, fix that first. Then, as `do` steps:
   copy the file: `cp -a /etc/nginx/conf.d/app.conf /var/backups/app.conf.before`
   write the change to the file, one step
   test and reload in one: `nginx -t && systemctl reload nginx`
   HAProxy: `haproxy -c -f /etc/haproxy/haproxy.cfg && systemctl reload haproxy`
   Caddy: `caddy validate --config /etc/caddy/Caddyfile && systemctl reload caddy`
   Traefik reads its dynamic files again by itself: write the file whole and check the routers.
   HAProxy, take one server out by API: `PUT /v3/services/haproxy/runtime/backends/app/servers/web1 {"admin_state": "drain"}`
4. **Back:** `cp -a /var/backups/app.conf.before /etc/nginx/conf.d/app.conf && nginx -t && systemctl reload nginx`. For the drained server: `PUT /v3/services/haproxy/runtime/backends/app/servers/web1 {"admin_state": "ready"}`

## Pitfalls

- Reload, never restart or stop: a reload lets open connections finish, a restart cuts them.
- Keep the copy outside the folder nginx includes, or it may be loaded too.
- Caddy's own API listens on localhost:2019 only. What is changed there is lost when a service run from a Caddyfile reloads, so edit the file.
- A runtime change in HAProxy is gone after a reload. A change that stays goes in the file.
- Traefik's start-up file (`traefik.yml`) is not read again until it restarts.

## Verification

- `diagnose service nginx` shows no error, `diagnose certificate` and `diagnose connects` answer for the site.

## Reference

Checked against nginx 1.31, Caddy 2.11, Traefik 3.8, HAProxy 3.x with Data Plane API 3.5, https://github.com/nginx/nginx.org/blob/main/xml/en/docs/control.xml, https://github.com/caddyserver/website/blob/master/src/docs/markdown/api.md, https://github.com/caddyserver/website/blob/master/src/docs/markdown/running.md, https://github.com/traefik/traefik/blob/v3.8/docs/content/reference/install-configuration/api-dashboard.md, https://github.com/haproxytech/client-native/blob/master/specification/build/haproxy_spec.yaml, https://github.com/haproxy/haproxy/blob/master/doc/management.txt, 2026-12-26.
