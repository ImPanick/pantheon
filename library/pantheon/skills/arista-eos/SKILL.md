---
name: arista-eos
description: Read and change an Arista EOS switch through eAPI: ports, VLANs, BGP, MLAG, logs and timed configuration sessions.
version: 1.0.0
category: gear
tags: [arista, switch, eos, eapi, vlan, bgp, mlag, datacenter]
fits: [arista, arista eos, arista eapi, eapi, veos, ceos]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

An Arista switch or vEOS with EOS 4.3x and eAPI on.

## Procedure

1. **Login:** A switch user. Name in the user name field, password in the secret field. eAPI must be on: `management api http-commands`, then `no shutdown`. Use HTTPS. Changing needs a user who may enter `enable`.
2. **Look:** Every question is a POST to one address with commands in `cmds`: `POST /command-api {"jsonrpc":"2.0","method":"runCmds","params":{"version":1,"cmds":["show version"],"format":"json"},"id":1}`. The answers stand in `result`, one per command, in order. Put any of these in `cmds`: `show version`; `show interfaces description` ports up or down; `show interfaces counters errors`; `show vlan`; `show lldp neighbors`; `show bgp summary vrf all`; `show mlag`; `show ip route vrf all`; `show system environment temperature`. With `"format":"text"`: `show logging`, and `enable` then `show running-config`.
3. **Change:** Always in a named session with a timer. Prepare: `POST /command-api {"jsonrpc":"2.0","method":"runCmds","params":{"version":1,"cmds":["enable","configure session vlan30","vlan 30","name cameras"],"format":"json"},"id":1}`. For a port, the lines are `interface Ethernet5`, `description AP lobby`, `switchport access vlan 30`. The next steps are the same POST with other `cmds`. See the difference, format text: `["enable","show session-config named vlan30 diffs"]`. Go live for ten minutes: `["enable","configure session vlan30 commit timer 00:10:00"]`. Check, then keep it: `["enable","configure session vlan30 commit"]`. Save for the next boot: `["enable","write"]`.
4. **Back:** Before the second commit: `["enable","configure session vlan30 abort"]`, or wait, since the timer takes it back by itself. After it: a new session with the opposite lines, such as `no vlan 30`.

## Pitfalls

- Without the second commit the change is gone when the timer ends. Without `write` it is gone after a reboot.
- A commit overwrites what others changed in the running config since the session began, so read the diffs first.
- A failed command answers with `error` in place of `result`, still as a normal web answer. The commands before it have run.
- Some commands have no JSON form. Ask those with format text.
- At most five sessions may wait uncommitted.

## Verification

- `show vlan` or `show interfaces description` holds the new name, and `show running-config diffs` (after `enable`, format text) is empty once saved.

## Reference

Checked against Arista EOS 4.36 and 4.37 manual pages and Arista's ANTA library (December 2026), https://www.arista.com/en/um-eos/eos-session-management-commands, https://www.arista.com/assets/data/pdf/Whitepapers/Arista_eAPI_FINAL.pdf, https://labguides.testdrive.arista.com/2024.3/automation/eapi/, https://github.com/aristanetworks/anta, https://github.com/arista-eosplus/pyeapi, 2026-12-26.
