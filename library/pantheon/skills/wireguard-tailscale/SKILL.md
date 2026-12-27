---
name: wireguard-tailscale
description: Add and remove WireGuard peers without dropping the others, and check and set Tailscale status and subnet routes.
version: 1.0.0
category: gear
tags: [wireguard, tailscale, vpn, peers, subnet routes, tunnel]
fits: [wireguard, wg quick, wg0, tailscale, tailnet, subnet router]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

WireGuard set up with wg-quick on a Linux machine, and Tailscale on one.

## Procedure

1. **Login:** none of its own. Both are worked as `do` steps, as root, on a machine Pantheon has access to. What Tailscale's admin console decides (see 3) the person does there.
2. **Look:** `diagnose vpn` lists every peer, when it was last heard and what it sent, and Tailscale's devices.
   `diagnose service wg-quick@wg0` whether the tunnel starts by itself.
   `diagnose routes` and `diagnose interfaces` what goes through it. `diagnose listening` its UDP port, often 51820.
   `diagnose ping` with a peer's tunnel address whether the way works.
3. **Change:** a WireGuard peer, one step each. The person gives the other side's public key, never a private one.
   `cp -a /etc/wireguard/wg0.conf /etc/wireguard/wg0.conf.before`
   `printf '\n[Peer]\nPublicKey = xTIBA5rboUvnH4htodjb6e697QjLERt1NAB4mZqp8Dg=\nAllowedIPs = 10.0.0.7/32\n' >> /etc/wireguard/wg0.conf`
   `bash -c 'wg syncconf wg0 <(wg-quick strip wg0)'` changes only what differs, and the other peers stay up.
   To remove one, take its `[Peer]` block out of the file and run the same syncconf.
   Tailscale, offer a network to the others: turn on forwarding (`net.ipv4.ip_forward = 1` in `/etc/sysctl.d/99-tailscale.conf`, then `sysctl -p` on that file), then `tailscale set --advertise-routes=192.0.2.0/24`. The route does nothing until the person approves it in the admin console: Machines, the device's menu, Edit subnet routes. Linux machines that should use it need `tailscale set --accept-routes`.
4. **Back:** `cp -a /etc/wireguard/wg0.conf.before /etc/wireguard/wg0.conf && bash -c 'wg syncconf wg0 <(wg-quick strip wg0)'`. For Tailscale, `tailscale set --advertise-routes=` with the list as it was, or empty for none.

## Pitfalls

- Never use `wg-quick down`, `tailscale down` or a restart for a small change, least of all when Pantheon reaches the machine through that tunnel.
- syncconf removes a live peer that is not in the file. If the file says `SaveConfig = true`, the live state is the truth: use `wg set wg0 peer KEY allowed-ips 10.0.0.7/32` and `wg-quick save wg0`.
- syncconf sets no addresses and no routes. A peer with a network beyond the tunnel's own also needs `ip route add 198.51.100.0/24 dev wg0`.
- `--advertise-routes` replaces the whole list. See it first with `tailscale get` (from 1.100, before that `tailscale debug prefs`), and name the old ones too.
- Use `tailscale set`, not `tailscale up`, which wants every setting again.
- Who may reach what, key expiry and removing a device are also the admin console's. An expired key leaves the routes in place but dead.

## Verification

- `diagnose vpn` shows the peer. Ping its tunnel address and look again: the handshake is recent when the tunnel works.

## Reference

Checked against wireguard-tools 1.0 and Tailscale 1.106, https://github.com/WireGuard/wireguard-tools/blob/master/src/man/wg.8, https://github.com/WireGuard/wireguard-tools/blob/master/src/man/wg-quick.8, https://tailscale.com/docs/features/subnet-routers/how-to/setup, https://tailscale.com/docs/features/subnet-routers, https://tailscale.com/docs/reference/tailscale-cli.md, 2026-12-26.
