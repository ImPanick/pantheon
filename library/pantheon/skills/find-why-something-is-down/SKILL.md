---
name: find-why-something-is-down
description: Find out why a service, a machine or a link is down: from the outside in, with evidence, then the smallest fix and the proof.
version: 1.0.0
category: operations
tags: [outage, incident, is down, are down, went down, been down, offline, unreachable, failed, broken, unresponsive]
requires_toolsets: [infra, host]
status: published
confidence: 0.95
source: pantheon
---

## When to Use

Something of theirs is down, slow, failing or can't be reached, or they ask what happened.

## Procedure

1. **From outside:** `infra check` with its name. Up from here and down for them is the path between, not the thing.
2. **What stands in between:** `infra show` for what it runs in and connects to. Check those too. Several things down together share a cause: a host, a switch, a disk, DNS, power.
3. **On the machine:** `host diagnose` with `failed`, then `service` and `journal` with its name. Then what starves a service: `disk`, `inodes`, `memory`, `load`. Then `kernel` and `errors` with `6h`.
4. **What changed:** `updates`, `boots`, `config` for its file, `certificates`, `time`. A thing that worked yesterday met something new.
5. **Say what you found** in one line with the evidence: the message, the number, the time. If two causes are left, name the question that tells them apart and ask it.
6. **Fix the cause, smallest first:** a named fix (`playbooks`) when one fits, else `host fix`, or `infra change` where it takes several things. Free the disk before starting the service that filled it.
7. **Prove it:** check it again from outside, and the journal once more for the same message.

## Pitfalls

- Restarting first. It destroys the evidence, and the fault comes back.
- Calling it fixed because the command ended without an error.
- A cause you only think likely, told as if it were found.

## Verification

- `infra check` says it is up, and the journal since the fix has no new error.
- The answer names the cause, the evidence, what was changed, and what would stop it coming back.
