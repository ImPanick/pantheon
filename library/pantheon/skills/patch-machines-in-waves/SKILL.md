---
name: patch-machines-in-waves
description: Install updates on servers without taking the service down: what waits, a way back, one first, then the rest, restarts last.
version: 1.0.0
category: operations
tags: [patch, patching, patches, security updates, upgrade, upgrades, reboot]
requires_toolsets: [infra, host]
status: published
confidence: 0.95
source: pantheon
---

## When to Use

They ask to update, patch or upgrade machines, or whether anything needs a restart.

## Procedure

1. **What waits:** `host diagnose updates` on each: how many, which are security, whether a restart is already due.
2. **A way back:** `backups`, and for a guest a snapshot on its host just before. No recent backup and no snapshot: say so before anything else.
3. **Room:** `disk`. An update that fills `/boot` or `/var` leaves a machine half done.
4. **Order:** first a machine nobody misses. Then the others, never both halves of a pair one after the other. Hosts of other machines, storage, DNS and the firewall last, in a plan of their own.
5. **One plan for all that are alike:** `infra change` with “each”, their names in that order, one step that installs, and a check of what the machine is there for, not only that it answers. It goes on to the next only when the check passed. {"action": "change", "title": "Security updates", "each": ["TEST BOX", "WEB BOX"], "steps": [{"do": "sudo -n apt-get -y upgrade"}], "check": [{"do": "systemctl is-active nginx"}]}. Machines that are there for different things, or have another package manager, go in plans of their own.
6. **Restarts are a separate question.** Say what goes down with it (`infra show`: what runs inside), for about how long, and ask when.
7. **After:** `updates` again, `failed`, and `infra check` on everything that runs there.

## Pitfalls

- A new major version of a database, a hypervisor or an operating system is a move, not a patch. Read its notes and plan it by itself.
- Taking a kernel update for done before the restart.
- Updating a container by updating inside it. Its image is what is updated.

## Verification

- No updates waiting, no failed service, everything on it up, and the restart done or asked for.
- A list of machine, before, after, and what is left.
