---
name: look-after-certificates
description: Find every certificate that will run out, renew it where it is served, and see that the new one is really the one served.
version: 1.0.0
category: operations
tags: [certificate, certificates, cert, certs, tls, ssl, expiry, expired, acme, renew]
requires_toolsets: [infra, host]
status: published
confidence: 0.95
source: pantheon
---

## When to Use

A certificate ran out or will, a browser warns, or they ask what expires when.

## Procedure

1. **All of them:** `host diagnose certificates` on each machine for those kept there, and `certificate` with `address:port` for what is served. They can differ: a renewed file is not served until its service reads it again.
2. **Sort by day.** Under 14 days is now, under 30 is this week. Say which name each covers and who signed it.
3. **What renews it:** `timers` for certbot, acme.sh or lego, or the reverse proxy itself. `journal` of that service for why it stopped: port 80 shut, a DNS key gone, a limit reached.
4. **Repair the renewal,** not only the certificate, or it is back in 90 days. Try it dry first where the tool can.
5. **Load it:** reload the service that serves it, not restart, where it can.

## Pitfalls

- Asking a public issuer again and again: they limit how often. Use its staging side to test.
- A new certificate without its chain works in one browser and fails elsewhere.
- A key is never read out, sent or copied to look at it.

## Verification

- `certificate` with the address and port shows the new end date.
- The renewal's next run is in `timers`.
