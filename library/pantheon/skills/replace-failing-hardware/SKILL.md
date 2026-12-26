---
name: replace-failing-hardware
description: Find the exact part that is failing, a disk, a fan, a power supply or memory, and swap it without losing anything.
version: 1.0.0
category: operations
tags: [disk-failure, smart, raid, degraded, resilver, rma, fan, psu, amber, failed disk]
requires_toolsets: [infra, host]
status: published
confidence: 0.95
source: pantheon
---

## When to Use

An amber light, a degraded pool or array, SMART or memory errors, heat, or a part to replace.

## Procedure

1. **What the machine says:** `pools`, `raid`, `smart` with the disk, `disks`, `memory_errors`, `sensors`, `hardware`. Its management controller, if it is on the map: health of every part and its event log (`infra read`).
2. **Name the part so that nobody pulls the wrong one:** serial number, slot, model, size. Match the serial between what the system says and what the label will say.
3. **What still protects the data:** how many more may fail, how old the last good backup is. With nothing left over, the backup comes first.
4. **The right spare:** the same size or larger, the same kind of connection. Say the model and what to look for.
5. **The swap:** the storage's own way, from its sheet: take offline, blink the slot where it can, the person swaps it, bring it in. Can it be done running? Say so.
6. **Stay with it:** a rebuild takes hours and works the other disks hard. Say what is still open and how to look.

## Pitfalls

- Pulling a healthy disk of a degraded array loses all of it. Read the serial twice.
- A disk with pending sectors that "passed" SMART. Trust the counters over the word.
- Clearing the error to make the light go out.

## Verification

- The pool or array is healthy, rebuilt with no errors, and the light is off by itself.
