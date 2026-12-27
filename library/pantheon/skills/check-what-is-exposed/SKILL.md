---
name: check-what-is-exposed
description: See what can be reached from where and who can get in, by looking only, and rank what to close first.
version: 1.0.0
category: operations
tags: [exposure, exposed, hardening, attack-surface, security review, open ports]
requires_toolsets: [infra, host]
status: published
confidence: 0.95
source: pantheon
---

## When to Use

They ask what is open to the internet, whether a machine is secure, or who has been signing in.

## Procedure

1. **From outside in:** the firewall's rules and port forwards (`infra read`): what lets anywhere in, to what, and whether the thing behind still exists.
2. **On each machine:** `listening` for what hears more than itself, `firewall`, `updates`, `sign_ins` and `failed_sign_ins`, `containers` for published ports, which often go round the machine's own firewall.
3. **What matters most:** a management page, a database, a file share or remote desktop that the internet reaches. Then old software that is reachable. Then passwords where keys could be.
4. **Rank** by who can reach it and what they would get. A sentence each: what, seen where, why it matters, what to do.
5. **Close** only what they say, by `infra change`. Ask who uses it first: a rule with no use you can see may have one.

## Pitfalls

- Scanning or trying logins. This looks at what the person's own machines and gear say.
- Calling an open port a hole. Say what answers there and to whom.
- A long list with no order.

## Verification

- Each finding has where it was seen. What could not be looked at is named.
