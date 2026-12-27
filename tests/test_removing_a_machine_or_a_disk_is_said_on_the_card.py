# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2924`. The card of a fix said “reversible” beside `qm destroy 101 --purge`: the reader knew
what deletes a file and not what deletes a virtual machine, a container, a volume or a pool. A
mode that asks only for what can't be undone went by the same answer. Nothing here is run."""
import json

import pytest

from src import infra_plan as P
from src.agent_tools import hosts_tools as HT
from src.tool_capabilities import ToolEffect, capabilities_for_action

GONE = """qm destroy 101 --purge|sudo -n qm destroy 101|pct destroy 102 --force|qm rollback 101 before|pct delsnapshot 102 before|pvesm remove tank
pvesm free local:101/vm-101-disk-0.qcow2|pvesh delete /nodes/a/qemu/101|pvecm delnode b|ceph osd purge 3 --yes-i-really-mean-it|ceph osd pool delete a a
ceph-volume lvm zap /dev/sdb --destroy|rbd rm pool/img|virsh undefine a|virsh destroy a|virsh vol-delete a|incus delete a|btrfs subvolume delete /srv/a
zfs destroy tank/a|zfs rollback tank/a@b|zpool destroy tank|zpool labelclear -f /dev/sdb|zpool create -f tank /dev/sdb|mdadm --zero-superblock /dev/sdb
cryptsetup luksFormat /dev/sdb|nvme format /dev/nvme0n1|restic forget --prune|borg delete r::a|userdel -r bob|terraform destroy"""
STAYS = """qm list|qm start 101|qm snapshot 101 before|qm resize 101 scsi0 +20G|pct start 3|pvesm status|pvesh get /nodes|ceph osd tree|ceph osd out 3|rbd ls|virsh start a
zfs snapshot tank/a@b|zfs list|zpool status|zpool scrub tank|mdadm --detail /dev/md0|btrfs subvolume list /|cryptsetup status a|nvme list|restic snapshots|borg list r
systemctl restart nginx|apt-get -y upgrade|terraform plan"""


def _each(lines):
    return [c for row in lines.splitlines() for c in row.split("|")]


@pytest.mark.parametrize("command", _each(GONE))
def test_what_takes_a_machine_or_a_disk_away_is_destructive(command):
    assert HT.step_tag(command) == P.tag({"do": command}) == "destructive"
    assert ToolEffect.DESTRUCTIVE in capabilities_for_action("bash", command).effects


@pytest.mark.parametrize("command", _each(STAYS))
def test_what_only_looks_or_adds_is_not(command):
    assert HT.step_tag(command) == P.tag({"do": command}) == "reversible"


def test_the_card_of_a_fix_says_so():
    card = HT.card_summary(json.dumps({"action": "fix", "host": "slate", "found": "101 is not used", "steps": ["qm stop 101", "qm destroy 101 --purge"],
                                       "check": {"verb": "guests"}}))
    assert [s["tag"] for s in card["steps"]] == ["reversible", "destructive"]
