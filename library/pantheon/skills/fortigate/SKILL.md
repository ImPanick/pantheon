---
name: fortigate
description: Read and change a FortiGate firewall through the FortiOS REST API: policies, addresses, interfaces, routes, leases, logs.
version: 1.0.0
category: gear
tags: [fortigate, fortinet, fortios, firewall, policy, vdom]
fits: [fortigate, fortios, fortinet firewall]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

A FortiGate running FortiOS 7.4 or 7.6.

## Procedure

1. **Login:** An API token: System > Administrators > Create New > REST API Admin, made by a super_admin. Give it a profile with only the rights it needs (`super_admin_readonly` to look) and put Pantheon's address in Trusted Hosts. The token shows once and goes in the secret field, the admin's name in the user name field. FortiOS takes only tokens for its API, no user passwords.
2. **Look:** `/monitor/` is what is happening, `/cmdb/` is the configuration. `GET /api/v2/monitor/system/status` version, model, serial; `GET /api/v2/monitor/system/resource/usage` CPU, memory, sessions; `GET /api/v2/monitor/system/interface?include_vlan=true` ports and traffic; `GET /api/v2/monitor/router/ipv4` routes in use; `GET /api/v2/monitor/system/dhcp` leases; `GET /api/v2/cmdb/firewall/policy?format=policyid|name|srcintf|dstintf|action|status` policies; `GET /api/v2/monitor/firewall/policy` their hits; `GET /api/v2/log/memory/traffic/forward?rows=50` traffic log, or `/log/disk/` on models that log to disk.
3. **Change:** Host: `POST /api/v2/cmdb/firewall/address {"name": "nas", "type": "ipmask", "subnet": "10.0.0.20 255.255.255.255"}`. Policy, with a free number: `POST /api/v2/cmdb/firewall/policy {"policyid": 120, "name": "web to nas", "srcintf": [{"name": "port1"}], "dstintf": [{"name": "port2"}], "srcaddr": [{"name": "all"}], "dstaddr": [{"name": "nas"}], "service": [{"name": "HTTPS"}], "action": "accept", "schedule": "always", "logtraffic": "all"}`. Put it above the policy that blocks: `PUT /api/v2/cmdb/firewall/policy/120?action=move&before=7`. Turn one off: `PUT /api/v2/cmdb/firewall/policy/120 {"status": "disable"}`.
4. **Back:** Before anything, keep a copy on the box: `POST /api/v2/monitor/system/config-revision/save {"comments": "before pantheon"}`. Then `DELETE /api/v2/cmdb/firewall/policy/120` first and `DELETE /api/v2/cmdb/firewall/address/nas` after it, since an address in use can't go. For a policy you edited, PUT the old values you read before.

## Pitfalls

- A change is live at once, with no commit. If the box's Configuration save mode is not automatic, a reboot loses it unless `POST /api/v2/monitor/system/config/save {}` follows.
- Policies match from the top and the first match wins.
- With VDOMs, add `?vdom=root` (or the right one) to every path. 403 there means the token's admin is not in that VDOM.
- Interfaces, addresses and services are lists of `{"name": ...}`, and each name must exist already. Error -5 is a name or number already taken, -3 one not found, -651 a value it does not accept.
- A token that is refused is often expired, or used from an address outside Trusted Hosts.

## Verification

- `GET /api/v2/cmdb/firewall/policy/120` shows it, and its hits in `/monitor/firewall/policy` go up when traffic passes.

## Reference

Checked against FortiOS 7.4 and 7.6, https://docs.fortinet.com/document/fortigate/7.6.6/administration-guide/940602/using-apis, https://docs.fortinet.com/document/fortigate/7.4.3/administration-guide/940602/using-apis, https://docs.fortinet.com/document/fortigate/7.6.6/administration-guide/399023/rest-api-administrator, https://docs.fortinet.com/document/fortigate/8.0.2/administration-guide/551453/example-making-an-api-call-to-retrieve-information-from-fortigate, https://docs.fortinet.com/document/fortigate/7.6.0/best-practices/862226/policies, https://docs.fortinet.com/document/fortigate/7.6.6/administration-guide/228450/using-configuration-save-mode, https://community.fortinet.com/t5/FortiGate/Troubleshooting-Tip-Rest-API-response-error-codes/ta-p/202126, https://community.fortinet.com/t5/FortiGate/Technical-Tip-API-error-403-about-the-refused-request-in-multi/ta-p/344460, https://github.com/fortinet-ansible-dev/ansible-galaxy-fortios-collection, https://github.com/fortinetdev/terraform-provider-fortios, 2026-12-26.
