---
name: see-what-will-run-out
description: Look over every machine and say what runs out first: disk, memory, addresses, ports, power, certificates, and when.
version: 1.0.0
category: operations
tags: [capacity, headroom, forecast, growth, sizing, overcommit, running out, filling up]
requires_toolsets: [infra, host]
status: published
confidence: 0.95
source: pantheon
---

## When to Use

They ask whether something fits, what is getting full, what to buy next, or for a health overview.

## Procedure

1. **Collect:** `infra list`, then for each host `disk`, `inodes`, `memory`, `load`, `pools`. For a hypervisor also `guests` or its API: what is promised to guests against what it has.
2. **How fast:** `telemetry` over 30 days where it is there. Without it say that one look shows a level and not a speed, and `biggest` shows what is large.
3. **For "does it fit":** what is free now, less what the running guests may still grow into, less room for the largest other host's guests if that one fails. Say all three.
4. **The quiet ones:** certificates, addresses left in the DHCP ranges, free switch ports and PoE watts, minutes on the UPS, spare disks, backup space.
5. **Rank by date,** not by percent: 60% that fills in a week comes before 90% that has stood for a year.

## Pitfalls

- A pool over about 80% gets slow long before it is full.
- Memory that a file system uses as cache is free memory. Read what is available, not what is used.
- Thin disks: what was promised can be more than there is.

## Verification

- Each line has the thing, the number now, when it runs out, and what to do.
