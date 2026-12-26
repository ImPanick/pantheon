---
name: plan-network-addresses
description: Plan subnets, VLANs, DHCP ranges and names that fit what is there and leave room to grow.
version: 1.0.0
category: operations
tags: [subnet, subnets, cidr, addressing, dhcp, ipam, ip-plan, renumber]
requires_toolsets: [infra]
status: published
confidence: 0.95
source: pantheon
---

## When to Use

They want a new network, to split one, sizes for sites or VLANs, a free address, or to move to other addresses.

## Procedure

1. **What is there:** `infra list`, and `infra addresses` with each network: who uses it and what it overlaps.
2. **Do the sum with `infra addresses`:** `parts` for equal networks, `sizes` for one per need. Never in your head.
3. **Room to grow:** ask for about twice what is there today, and a /24 where there is no reason for less. Keep the last pieces whole, not scattered.
4. **One use, one network:** people, servers, things like cameras and printers, guests, storage, management. What talks to what is then a firewall rule and not luck.
5. **In each:** the gateway first, fixed addresses for servers and gear, a DHCP range that does not touch them, the DNS servers, a name.
6. **Give it as a table:** network, VLAN number, usable range, gateway, DHCP range, what it is for.
7. Building it is `infra change`, with the person's yes.

## Pitfalls

- A range their work, a VPN or a provider also uses. It breaks later and far away.
- A free address inside the DHCP range is only free until it is handed out.
- Moving a machine without its DNS name, its firewall rules and what has its old address written down.

## Verification

- No two networks overlap, and each holds what it must with room over.
