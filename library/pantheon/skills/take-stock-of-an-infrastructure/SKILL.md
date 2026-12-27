---
name: take-stock-of-an-infrastructure
description: Take stock of what is there and write it down so that somebody else could run it: inventory, network, ways in, what depends on what.
version: 1.0.0
category: operations
tags: [inventory, documentation, runbook, audit, stocktake, handover, diagram]
requires_toolsets: [infra, host]
status: published
confidence: 0.95
source: pantheon
---

## When to Use

They want their setup documented, an inventory, a handover, or to know what they have.

## Procedure

1. **Start from the map:** `infra list`. It is their word for what there is.
2. **Ask each machine:** `os`, `hardware`, `interfaces`, `disks`, `listening`, `containers` or `guests`, `timers`, `backups`. Each answer is a fact with a date.
3. **Find what the map misses:** `neighbours`, `lldp` and `leases` show addresses nobody has named. List them as unknown. Don't guess what they are.
4. **What depends on what:** `connections` and `config` show who talks to whom. DNS, DHCP, time, storage and sign-in are what everything else stands on.
5. **Offer to put it on the map,** a few at a time, in the person's own names.
6. **Write the document** if they want one: what it is for, the network table, each machine with what it runs and how to get in, start and stop order, backups, what expires. Say how each fact was found.

## Pitfalls

- A login, a key or a recovery phrase in the document. Write the name it has in the vault.
- A drawing with everything on it that says nothing. One for the network, one for what depends on what.

## Verification

- Somebody who has never seen it could find a thing, reach it, and know what stops when it stops.
- What was not asked, or did not answer, is listed as not known.
