---
name: hyper-v
description: Look at and change Hyper-V on Windows Server: VMs, checkpoints, disks, power and moves between hosts.
version: 1.0.0
category: gear
tags: [hyper-v, windows server, hypervisor, virtual machines, checkpoints, vhdx, live migration]
fits: [hyper v, hyperv, windows hypervisor]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

Hyper-V on Windows Server 2022 and 2025. It has no web API: every change is a PowerShell command as a `do` step on the Windows host. `web01` stands for the VM's name.

## Procedure

1. **Login:** no login to link. Pantheon needs host access to the Windows machine itself, and its change account there must be in the local group Hyper-V Administrators.
2. **Look:** `diagnose guests` (every VM, its state, processor, memory, uptime, replication), `diagnose disk` (space where the disks live), `diagnose failed`, `diagnose errors`, `diagnose memory`. What these leave out goes in the plan as a check or a first step that only reads: `Get-VMSnapshot -VMName web01` (its checkpoints), `Get-VHD -VMId (Get-VM -Name web01).VMId` (its disks, their paths and sizes), `Get-VMReplication`.
3. **Change:**
   Checkpoint first: `Checkpoint-VM -Name web01 -SnapshotName before_change`.
   Stop through the guest: `Stop-VM -Name web01 -Force`. Start: `Start-VM -Name web01`.
   Grow a disk: `Resize-VHD -Path D:\VMs\web01.vhdx -SizeBytes 200GB`. The size is the new total.
   Move a VM and its files to another host: `Move-VM -Name web01 -DestinationHost hv2 -IncludeStorage -DestinationStoragePath D:\VMs\web01`. In a failover cluster: `Move-ClusterVirtualMachineRole -Name web01 -Node hv2 -Wait 0`.
4. **Back:** `Restore-VMCheckpoint -Name before_change -VMName web01 -Confirm:$false` throws away all written since, and can't itself be undone. When all is well, drop it: `Remove-VMCheckpoint -VMName web01 -Name before_change`. Move back: the same command run on the other host.

## Pitfalls

- A step can't answer a question: write `-Confirm:$false` on a restore and `-Force` on a stop.
- `Stop-VM -Force` gives open programs five minutes, then shuts down. `-TurnOff` is pulling the plug.
- A disk can't be grown while the VM has a checkpoint. Remove the checkpoints and let them merge first, and have a backup instead.
- A disk on an IDE controller can't be resized while the VM runs; one on SCSI can. Growing has no undo.
- Never delete .avhdx files: they hold everything written since a checkpoint. Removing the checkpoint merges them.
- A checkpoint is no backup, and can harm a domain controller or another VM that replicates.
- Moving needs live migration set up on both hosts. On a domain with Windows Server 2025 only Kerberos with constrained delegation works, since CredSSP is blocked.
- A step is cut off after 5 minutes. Moving large disks takes longer, so say so and leave that to the person.

## Verification

- `diagnose guests` shows the VM and its state. `Get-VMSnapshot -VMName web01` shows the checkpoint is there or gone.

## Reference

Checked against Windows Server 2025 and 2022, https://learn.microsoft.com/en-us/windows-server/virtualization/hyper-v/checkpoints, https://learn.microsoft.com/en-us/powershell/module/hyper-v/resize-vhd?view=windowsserver2025-ps, https://learn.microsoft.com/en-us/powershell/module/hyper-v/stop-vm?view=windowsserver2025-ps, https://learn.microsoft.com/en-us/powershell/module/hyper-v/move-vm?view=windowsserver2025-ps, https://learn.microsoft.com/en-us/powershell/module/failoverclusters/move-clustervirtualmachinerole?view=windowsserver2025-ps, https://learn.microsoft.com/en-us/troubleshoot/windows-server/virtualization/virtual-machine-settings-troubleshooting-guidance, 2026-12-26.
