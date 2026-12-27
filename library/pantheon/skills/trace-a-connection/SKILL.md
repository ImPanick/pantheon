---
name: trace-a-connection
description: Find the exact place where the way from one machine to another breaks: name, route, port, firewall, or the far side.
version: 1.0.0
category: operations
tags: [connection, connectivity, unreachable, timeout, refused, latency, packet-loss, ping, traceroute, can't reach]
requires_toolsets: [infra, host]
status: published
confidence: 0.95
source: pantheon
---

## When to Use

"This can't reach that", slow links, drops, or a port that should be open.

## Procedure

1. **From the machine that has the trouble,** not from here: `host diagnose` on it, all the way.
2. **The name:** `lookup` with the name. A wrong or old address ends the search.
3. **The port:** `connects` with `address:port`. Open: the network is fine, look at the service. Refused: the far machine answers and nothing listens there. No answer: something on the way drops it, or the machine is off.
4. **The far side:** `listening` there. On 127.0.0.1 only, it hears nobody else. Then its own `firewall`.
5. **The way:** `routes` on both, since the answer must find its way back. `trace` for where it stops. `neighbours` when both are in one network: no entry means it is off, in another VLAN, or has another address.
6. **The gear between:** rules and logs of the firewall, the VLAN and errors of both switch ports (`infra read`).
7. **Loss or slowness:** `ping`, `nic_errors` at both ends, speed and duplex of the link, then the switch port's counters twice, a minute apart. Old errors are history, rising ones are the fault.

## Pitfalls

- No answer to ping proves nothing: many machines are told not to.
- Opening the firewall wide to see whether it helps.
- Large packets that vanish while small ones pass: MTU, often in a tunnel.

## Verification

- `connects` from the machine that had the trouble says open.
- The answer names the one place it broke, with what was seen there.
