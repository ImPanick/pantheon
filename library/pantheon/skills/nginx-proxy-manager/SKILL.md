---
name: nginx-proxy-manager
description: Read and change proxy hosts and certificates in Nginx Proxy Manager through the API behind its web page.
version: 1.0.0
category: gear
tags: [nginx proxy manager, npm, reverse proxy, proxy hosts, certificates]
fits: [nginx proxy manager, nginxproxymanager, npm proxy]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

Nginx Proxy Manager 2.12 and later, admin page on port 81. Its maker describes the API in a schema file and has no written guide. Each server hands out its own at `GET /api/schema`: that one is right for its version.

## Procedure

1. **Login:** an NPM user's email address as the user name and its password as the secret. There are no API keys. Under Users, make one with only the permissions it needs. It must have no two-factor sign-in, which exists from 2.14. Pantheon trades the login for a token that lasts a day.
2. **Look:** `GET /api/` health and version.
   `GET /api/nginx/proxy-hosts?expand=certificate` every site: names, where it forwards to, its certificate, on or off, and `meta.nginx_err` when nginx refused it.
   `GET /api/nginx/proxy-hosts/12` one site.
   `GET /api/nginx/certificates` certificates with `expires_on`.
   `GET /api/nginx/streams` forwarded TCP and UDP ports.
   `GET /api/audit-log` who changed what, for an admin.
   `GET /api/logs/tail?type=host&host_type=proxy&host_id=12&channel=error&lines=100` a site's log, from 2.16.
3. **Change:** a new site: `POST /api/nginx/proxy-hosts {"domain_names": ["app.example.com"], "forward_scheme": "http", "forward_host": "192.0.2.10", "forward_port": 8080, "certificate_id": 5, "ssl_forced": true, "block_exploits": true, "allow_websocket_upgrade": true}` with `"save": {"site": "id"}`. Certificate 5 is one from the list. 0 means none.
   Point a site elsewhere: `PUT /api/nginx/proxy-hosts/12 {"forward_host": "192.0.2.11", "forward_port": 8080}`. Send only the fields to change.
   Renew a Let's Encrypt certificate: `POST /api/nginx/certificates/5/renew`
4. **Back:** `DELETE /api/nginx/proxy-hosts/{site}` for a new site, the PUT with the old values for a changed one. `POST /api/nginx/proxy-hosts/12/disable` takes a site down and `POST /api/nginx/proxy-hosts/12/enable` brings it back.

## Pitfalls

- A change is live at once. There is no apply step and no undo of its own, so read the site first.
- An unknown field is refused with 400. Do not send back a whole object that was read: `id`, `created_on` and others are not allowed.
- When nginx refuses a site's settings, NPM saves them, takes that site's configuration away and writes why in `meta.nginx_err`. The site is down until it is fixed.
- A new Let's Encrypt certificate means agreeing to its terms and needs the name to reach this server. Leave the first one to the person on the web page.

## Verification

- Read the site again: `enabled` is true, `meta.nginx_online` is true and `meta.nginx_err` is empty. Then ask a machine `diagnose certificate` for the site's name and port 443.

## Reference

Checked against Nginx Proxy Manager 2.12.0 to 2.17.1, https://github.com/NginxProxyManager/nginx-proxy-manager/blob/develop/backend/schema/swagger.json, https://github.com/NginxProxyManager/nginx-proxy-manager/tree/develop/backend/schema/paths, https://github.com/NginxProxyManager/nginx-proxy-manager/blob/develop/backend/internal/nginx.js, 2026-12-26.
