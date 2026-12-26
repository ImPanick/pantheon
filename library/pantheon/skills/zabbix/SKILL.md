---
name: zabbix
description: See problems, hosts and readings in Zabbix, acknowledge problems, and set maintenance, through its JSON-RPC API.
version: 1.0.0
category: gear
tags: [zabbix, monitoring, problems, triggers, maintenance, alerts]
fits: [zabbix]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

Zabbix 7.0, 7.4 and 8.0. Everything is a POST to `api_jsonrpc.php` in the web page's folder: `/api_jsonrpc.php`, or `/zabbix/api_jsonrpc.php` when the page itself is under `/zabbix`.

## Procedure

1. **Login:** an API token from Users, API tokens, as the secret, with no user name. It is sent as Bearer and can do what its user can. A user of type User is enough to look. Maintenance needs type Admin and write access to the hosts.
2. **Look:** methods that end in `.get` only look.
   `POST /api_jsonrpc.php {"jsonrpc": "2.0", "method": "problem.get", "params": {"output": ["eventid", "objectid", "name", "severity", "clock", "acknowledged"], "sortfield": "eventid", "sortorder": "DESC", "limit": 50}, "id": 1}` open problems. `"recent": true` adds those just solved, `"severities": [4, 5]` only high and disaster.
   `POST /api_jsonrpc.php {"jsonrpc": "2.0", "method": "trigger.get", "params": {"output": ["description", "priority", "lastchange"], "only_true": true, "monitored": true, "expandDescription": true, "selectHosts": ["hostid", "name"]}, "id": 1}` the same with the host of each.
   `POST /api_jsonrpc.php {"jsonrpc": "2.0", "method": "host.get", "params": {"output": ["hostid", "host", "name", "status", "maintenance_status"], "selectInterfaces": ["ip", "port", "available", "error"], "search": {"name": "web"}}, "id": 1}` hosts.
   `POST /api_jsonrpc.php {"jsonrpc": "2.0", "method": "item.get", "params": {"output": ["name", "lastvalue", "units", "error"], "hostids": "10084", "search": {"name": "CPU"}}, "id": 1}` a host's readings.
3. **Change:** maintenance once, for two hours: `POST /api_jsonrpc.php {"jsonrpc": "2.0", "method": "maintenance.create", "params": {"name": "web1 patching", "active_since": 1799179200, "active_till": 1799186400, "hosts": [{"hostid": "10084"}], "timeperiods": [{"timeperiod_type": 0, "start_date": 1799179200, "period": 7200}]}, "id": 1}` with `"save": {"window": "result.maintenanceids.0"}`
   Acknowledge with a message (2 + 4): `POST /api_jsonrpc.php {"jsonrpc": "2.0", "method": "event.acknowledge", "params": {"eventids": "20427", "action": 6, "message": "Working on it"}, "id": 1}`
4. **Back:** `POST /api_jsonrpc.php {"jsonrpc": "2.0", "method": "maintenance.delete", "params": ["{window}"], "id": 1}`. Action 16 takes an acknowledgement back; a message stays.

## Pitfalls

- An error answers HTTP 200 with `error` in place of `result`. Read it.
- Maintenance needs both the outer times and a time period. Times are Unix seconds.
- An `auth` field in the body is refused from 7.2.
- `apiinfo.version` is refused when a login is sent with it.
- A host's `status` 0 means monitored, 1 means not.

## Verification

- `maintenance.get`, or `problem.get` again, shows the change.

## Reference

Checked against Zabbix 7.0, 7.4 and 8.0, https://www.zabbix.com/documentation/7.4/en/manual/api, https://www.zabbix.com/documentation/7.0/en/manual/api, https://www.zabbix.com/documentation/7.4/en/manual/api/reference/problem/get, https://www.zabbix.com/documentation/7.0/en/manual/api/reference/maintenance/create, https://www.zabbix.com/documentation/current/en/manual/api/reference/maintenance/object, https://www.zabbix.com/documentation/current/en/manual/api/reference/event/acknowledge, https://github.com/zabbix/zabbix/tree/release/7.4/ui/include/classes/api/services, 2026-12-26.
