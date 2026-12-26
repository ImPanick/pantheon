---
name: change-a-network-safely
description: Change a firewall, a switch, a route, DNS or an address without locking anyone out: baseline, blast radius, undo, order, proof.
version: 1.0.0
category: operations
tags: [firewall, vlan, vlans, routing, switchport, nat, port-forward, cutover, maintenance]
requires_toolsets: [infra, host]
status: published
confidence: 0.95
source: pantheon
---

## When to Use

Any change to a firewall, switch, router, wireless, DNS, DHCP or an address that others depend on.

## Procedure

1. **Baseline:** read the setting as it is now (`infra read`, the thing's sheet has the path) and keep the exact values. They are the undo.
2. **Who it reaches:** `infra show` for what is connected and inside. For a port, what is learned on it. For an address, who uses it: DNS names, rules, leases.
3. **Is it already so?** Look for a rule or entry that does it. A second one is a trap for later.
4. **Your own way in:** if the change is on the path Pantheon or the person comes in by, build the new way first, test it, and only then close the old one.
5. **Narrow:** one source, one destination, one port. Never any to any to see if it helps. Describe the rule with what it is for.
6. **One `infra change`:** each step with its `undo`, applied and saved the maker's way. Where the gear can put itself back (commit confirmed, a session timer, a safe mode, a savepoint), use it.
7. **Prove both sides:** what should work now does (`host diagnose connects` from the machine that needs it), and what should be shut still is.

## Pitfalls

- Rule order: a rule under a block does nothing.
- A change that is running and not saved is gone at the next restart, and one that is saved and not applied never happened.
- A trunk port changed as if it were one machine's port takes down everything behind it.
- The edge of a zone the person drew is only ever changed by a plan they approve.

## Verification

- Read the setting back from the gear, and test from a machine on each side.
- The answer says what changed, from what to what, and how to put it back.
