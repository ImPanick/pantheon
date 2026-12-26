---
name: palo-alto
description: Read and change a Palo Alto firewall through the PAN-OS XML and REST APIs: rules, objects, logs, locks, commit and revert.
version: 1.0.0
category: gear
tags: [palo alto, pan-os, firewall, security rules, commit, logs]
fits: [palo alto, paloalto, pan os, panos]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

A Palo Alto Networks firewall on PAN-OS 11.x. `v11.1` in a path is the version it runs.

## Procedure

1. **Login:** An administrator of its own, with a role from Device > Admin Roles that allows what it needs on the REST API and XML API tabs. Its name and password go in the two fields, or its API key in the secret field.
2. **Look:** State comes from the XML API, sent as a form: `POST /api/ {"type": "op", "cmd": "<show><system><info></info></system></show>"}` version, uptime. Other `cmd`: `<show><interface>all</interface></show>`, `<show><high-availability><state></state></high-availability></show>`, `<show><jobs><all></all></jobs></show>`, `<show><commit-locks/></show>`. Rules: `GET /restapi/v11.1/Policies/SecurityRules?location=vsys&vsys=vsys1`; addresses the same way under `Objects/Addresses`. Logs take two reads: `GET /api/?type=log&log-type=traffic&nlogs=50` gives a job number, `GET /api/?type=log&action=get&job-id=18` its lines.
3. **Change:** Edits wait in a draft until the commit. Rule: `POST /restapi/v11.1/Policies/SecurityRules?location=vsys&vsys=vsys1&name=web-to-nas {"entry": [{"@name": "web-to-nas", "@location": "vsys", "@vsys": "vsys1", "from": {"member": ["trust"]}, "to": {"member": ["dmz"]}, "source": {"member": ["any"]}, "destination": {"member": ["10.0.0.20"]}, "source-user": {"member": ["any"]}, "category": {"member": ["any"]}, "application": {"member": ["ssl"]}, "service": {"member": ["application-default"]}, "source-hip": {"member": ["any"]}, "destination-hip": {"member": ["any"]}, "action": "allow"}]}`. Place it: `POST /restapi/v11.1/Policies/SecurityRules:move?location=vsys&vsys=vsys1&name=web-to-nas&where=before&dst=block-all`. Commit only this login's edits, as a form, `pantheon` being its name: `POST /api/ {"type": "commit", "action": "partial", "cmd": "<commit><partial><admin><member>pantheon</member></admin></partial></commit>"}`.
4. **Back:** Before the commit, drop this login's edits, as a form: `POST /api/ {"type": "op", "cmd": "<revert><config><partial><admin><member>pantheon</member></admin></partial></config></revert>"}`. After it: `DELETE /restapi/v11.1/Policies/SecurityRules?location=vsys&vsys=vsys1&name=web-to-nas`, then commit again. No timer undoes a commit.

## Pitfalls

- A plain `<commit></commit>` also commits what other administrators left in the draft.
- Someone's commit lock holds your commit in the queue. Look first, and ask its owner. To hold others off, send the `cmd` `<request><commit-lock><add></add></commit-lock></request>` first. Your commit releases it.
- Commit answers with a job number, not a result. Rules pushed by Panorama (`location=panorama-pushed`) can't be changed here.

## Verification

- The job reads `FIN` and `OK`: `POST /api/ {"type": "op", "cmd": "<show><jobs><id>4</id></jobs></show>"}`. Then read the traffic log.

## Reference

Checked against PAN-OS 11.1, https://docs.paloaltonetworks.com/pan-os/11-1/pan-os-panorama-api/about-the-pan-os-xml-api/structure-of-a-pan-os-xml-api-request, https://docs.paloaltonetworks.com/pan-os/11-1/pan-os-panorama-api/about-the-pan-os-xml-api/structure-of-a-pan-os-xml-api-request/api-authentication-and-security, https://docs.paloaltonetworks.com/pan-os/11-1/pan-os-panorama-api/get-started-with-the-pan-os-rest-api/methods-supported-rest-api, https://docs.paloaltonetworks.com/ngfw/api/pan-os-rest-api-use-cases/create-security-policy-rule-rest-api, https://docs.paloaltonetworks.com/ngfw/api/pan-os-xml-api-request-types-and-actions/commit, https://docs.paloaltonetworks.com/ngfw/api/pan-os-xml-api-request-types-and-actions/run-operational-mode-commands-api, https://docs.paloaltonetworks.com/ngfw/api/pan-os-xml-api-request-types-and-actions/retrieve-logs, https://docs.paloaltonetworks.com/ngfw/pan-os-cli-quick-start/cli-command-hierarchy/pan-os-11-1-cli-ops-command-hierarchy, https://docs.paloaltonetworks.com/pan-os/11-1/pan-os-admin/firewall-administration/manage-firewall-administrators/configure-an-admin-role-profile, https://docs.paloaltonetworks.com/pan-os/10-2/pan-os-web-interface-help/web-interface-basics/lock-configurations, https://github.com/PaloAltoNetworks/pan-os-python, 2026-12-26.
