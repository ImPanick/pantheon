---
name: synology
description: Look at a Synology NAS and work its File Station and Virtual Machine Manager through the DSM Web API.
version: 1.0.0
category: gear
tags: [synology, storage, nas, dsm, diskstation, file station, vmm]
fits: [synology, diskstation, rackstation, synology dsm, synology nas]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

Synology DSM 7.0 to 7.4 with File Station, and Virtual Machine Manager 2.3.4 or later.

## Procedure

1. **Login:** a DSM user made for this (Control Panel, User & Group) with rights to only the apps and folders it needs. Its name goes in the user name field, its password in the secret field. Pantheon opens the session.
2. **Look, documented by Synology:** all go to one path.
   `GET /webapi/entry.cgi?api=SYNO.API.Info&version=1&method=query&query=all` which APIs and versions this NAS has.
   `GET /webapi/entry.cgi?api=SYNO.FileStation.List&version=2&method=list_share&additional=%5B%22volume_status%22%5D` shared folders and free space.
   `GET /webapi/entry.cgi?api=SYNO.FileStation.List&version=2&method=list&folder_path=%22%2Fvideo%22` one folder.
   `GET /webapi/entry.cgi?api=SYNO.Virtualization.API.Guest&version=1&method=list` virtual machines and status. `Host`, `Storage` and `Network` in place of `Guest` list those.
3. **Look, not documented:** Synology's own CSI driver sends these; an update may change them.
   `GET /webapi/entry.cgi?api=SYNO.Core.System&version=1&method=info` model and DSM version.
   `GET /webapi/entry.cgi?api=SYNO.Core.Storage.Volume&version=1&method=list&offset=0&limit=-1&location=all` volumes, status, size.
4. **Change:** always a POST with `"form": true`. New folder: `POST /webapi/entry.cgi {"api": "SYNO.FileStation.CreateFolder", "version": 2, "method": "create", "folder_path": "[\"/video\"]", "name": "[\"test\"]"}`. Shut a guest down: `POST /webapi/entry.cgi {"api": "SYNO.Virtualization.API.Guest.Action", "version": 1, "method": "shutdown", "guest_name": "web1"}`.
5. **Back:** the same request with method `poweron` for the guest. The folder and all in it: `POST /webapi/entry.cgi {"api": "SYNO.FileStation.Delete", "version": 2, "method": "start", "path": "\"/video/test\""}`. Then read the list again.

## Pitfalls

- **DSM also obeys a change sent as a GET.** Never put `create`, `set`, `delete`, `start`, `shutdown`, `poweron` or `poweroff` in a `read`.
- An error comes back as HTTP 200 with `"success":false` and a code: 105 no permission, 106 session ended, 119 bad session, 403 at login means the account has two factor sign in, 407 this address is blocked.
- `poweroff` cuts the guest's power. Use `shutdown`.
- Delete works through whole folders by itself.
- There is no documented API for disk health, backups, packages, users or updates. Say so, and leave those to DSM. With SSH on, `diagnose disk` answers on the NAS.

## Verification

- `"success":true`, then list the folder or guests again.

## Reference

Checked against Synology DSM 7.0 to 7.4 with VMM API 2.3.4 and later, https://global.download.synology.com/download/Document/Software/DeveloperGuide/Os/DSM/All/enu/DSM_Login_Web_API_Guide_enu.pdf, https://global.download.synology.com/download/Document/Software/DeveloperGuide/Package/FileStation/All/enu/Synology_File_Station_API_Guide.pdf, https://global.download.synology.com/download/Document/Software/DeveloperGuide/Package/Virtualization/All/enu/Synology_Virtual_Machine_Manager_API_Guide.pdf, https://www.synology.com/en-us/support/developer, https://github.com/SynologyOpenSource/synology-csi, 2026-12-26.
