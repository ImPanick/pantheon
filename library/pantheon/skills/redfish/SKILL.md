---
name: redfish
description: Read a server's own controller (iDRAC, iLO, XCC, Supermicro, OpenBMC): health, power, heat, disks, logs, firmware. Looking only.
version: 1.0.0
category: gear
tags: [redfish, server, bmc, idrac, ilo, xclarity, hardware, out-of-band]
fits: [redfish, idrac, idrac9, idrac10, ilo, ilo5, ilo6, ilo7, xclarity controller, xcc, openbmc, bmc, supermicro bmc, supermicro ipmi]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

Any server controller that speaks DMTF Redfish: Dell iDRAC 9 and 10, HPE iLO 5, 6 and 7, Lenovo XCC, Supermicro, OpenBMC.

## Procedure

1. **Looking only.** This network is among the most privileged a person has. Never write a plan from this sheet that changes power, boot, BIOS, firmware, accounts, network or virtual media, or clears a log. Those are for the person, or for Pantheon's out of band way in.
2. **Login:** a user on the controller with a read only role. Its name goes in the user name field, its password in the secret field.
3. **The way in:** `GET /redfish/v1` needs no login and names every branch. Follow each `@odata.id`, never guess. `GET /redfish/v1/Systems`, `GET /redfish/v1/Chassis` and `GET /redfish/v1/Managers` list what exists.
4. **Names the makers use:** Dell `System.Embedded.1` for system and chassis, `iDRAC.Embedded.1` for the manager. HPE, Lenovo and Supermicro use `1`. OpenBMC uses `system` and `bmc`, and names its chassis freely.
5. **Look** (written for `1`; put the real name in): `GET /redfish/v1/Systems/1` model, serial, power state, processors, memory total, `Status.HealthRollup`. `GET /redfish/v1/Systems/1/Memory` modules. `GET /redfish/v1/Systems/1/Storage` controllers, then their drives. `GET /redfish/v1/UpdateService/FirmwareInventory` every firmware. `GET /redfish/v1/Managers/1` the controller itself.
6. **Heat and power:** `GET /redfish/v1/Chassis/1` says which links exist. Newer: `GET /redfish/v1/Chassis/1/ThermalSubsystem/ThermalMetrics`, `GET /redfish/v1/Chassis/1/ThermalSubsystem/Fans`, `GET /redfish/v1/Chassis/1/PowerSubsystem/PowerSupplies`. Older: `GET /redfish/v1/Chassis/1/Thermal` and `GET /redfish/v1/Chassis/1/Power`, deprecated since 2020.4 and left out of OpenBMC.
7. **Logs:** Dell `GET /redfish/v1/Managers/iDRAC.Embedded.1/LogServices/Sel/Entries` and `GET /redfish/v1/Managers/iDRAC.Embedded.1/LogServices/Lclog/Entries`. HPE `GET /redfish/v1/Systems/1/LogServices/IML/Entries`, and `GET /redfish/v1/Managers/1/LogServices/IEL/Entries` for the iLO itself. Lenovo `GET /redfish/v1/Systems/1/LogServices/PlatformLog/Entries`. Supermicro `GET /redfish/v1/Systems/1/LogServices/Log1/Entries`. OpenBMC `GET /redfish/v1/Systems/system/LogServices/EventLog/Entries`.

## Pitfalls

- A collection holds only links. Read each member.
- Long lists come in pages: follow `Members@odata.nextLink`. Dell gives 50 log entries at a time.
- Read `Status.Health`: `OK`, `Warning` or `Critical`. `State` `Absent` is an empty slot, not a fault.
- A 404 means this maker or firmware lacks that branch. See what the parent links.
- Controllers are slow and allow few sessions. Ask one thing at a time.

## Verification

- What you report names the path it came from and the time in the log entry.

## Reference

Checked against Redfish DSP0266 1.22 and 1.25, Redfish 2020.4 release, iDRAC 9 and 10, iLO 5 to 7, XCC and XCC3, Supermicro guide 1.22, OpenBMC bmcweb of 2026-12, https://www.dmtf.org/sites/default/files/standards/documents/DSP0266_1.25.0.pdf, https://www.dmtf.org/sites/default/files/Redfish_School-Sessions.pdf, https://www.dmtf.org/sites/default/files/Redfish_Release_2020.4_Overview.pdf, https://github.com/dell/iDRAC-Redfish-Scripting, https://servermanagementportal.ext.hpe.com/docs/redfishservices/ilos/supplementdocuments/logservices, https://pubs.lenovo.com/xcc3-restapi/collection_log_entry_get, https://pubs.lenovo.com/xcc-restapi/collection_bmc_logservice_get, https://www.supermicro.com/en/support/manuals/product/software/redfish-user-guide/Content/general-content/log-service.htm, https://github.com/openbmc/bmcweb/blob/master/docs/Redfish.md, 2026-12-26.
