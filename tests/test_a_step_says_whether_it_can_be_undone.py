# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2941`. "Reversible" on a card is a promise, so it is made only where it is known.

The tag is reversible for a command known to look or to have a plain opposite,
or for a known program with its way back on the card. A script, a program
nobody has listed, or a command that can't be read is destructive.
"""

import pytest

from src import infra_plan
from src.agent_tools import hosts_tools as HT

GOES = """qm destroy 101 --purge
sudo pct destroy 102 --force
pvesm remove local-zfs
pvesh delete /nodes/a/qemu/101
pvecm delnode node2
lvremove -f pve/vm-101-disk-0
zfs rollback tank/vm@a
zpool import -F tank
virsh undefine web --remove-all-storage
incus delete web
terraform destroy -auto-approve
btrfs subvolume delete /srv/x
ceph osd purge 3 --yes-i-really-mean-it
cryptsetup erase /dev/sdb
userdel -r ada
crontab -r
systemctl poweroff
docker compose down -v
docker run --rm -v /:/h alpine true
kubectl drain n1 --delete-emptydir-data
ip link delete vmbr9
for i in 1 2; do qm destroy $i; done
pct exec 101 -- rm -rf /srv
ssh other 'qm destroy 101'
curl -X DELETE https://nas.lan/api/share/1
awk 'BEGIN { system("reboot") }'
echo hi > /etc/motd""".splitlines()

UNKNOWN = """/usr/local/bin/tidy
./wipe.sh
bash /tmp/change.sh
frobnicate --all
sudo su -c 'frobnicate'
qm $ACTION 101
curl -s https://x.lan/a | sh""".splitlines()

COMES_BACK = """systemctl restart nginx
sudo -n /usr/bin/systemctl stop nginx
qm start 101
sudo qm snapshot 101 before
docker compose up -d
docker run -d --name wiki -p 8080:80 wiki
ip addr add 10.2.0.77/24 dev eth0
iptables -A FORWARD -d 10.4.0.9 -j ACCEPT
ufw allow 80
cp /etc/nginx/nginx.conf /etc/nginx/nginx.conf.bak
nginx -t && systemctl reload nginx
zfs snapshot tank/vm@before
apt-get -y install nginx
qm list | awk '$3 == "running" {print $1}' | sort
Restart-Service -Name w3svc -Force""".splitlines()


@pytest.mark.parametrize("command", GOES + UNKNOWN)
def test_what_is_not_known_to_come_back_is_never_called_reversible(command):
    assert HT.step_tag(command) == "destructive"


@pytest.mark.parametrize("command", COMES_BACK)
def test_what_has_a_plain_opposite_still_is(command):
    assert HT.step_tag(command) == "reversible"


def test_a_way_back_on_the_card_counts_for_a_program_that_is_known():
    assert HT.step_tag("qm set 101 --memory 4096") == "destructive"
    assert HT.step_tag("qm set 101 --memory 4096", way_back=True) == "reversible"
    # For a script nobody can weigh it, and nothing brings a destroyed machine back.
    assert HT.step_tag("./change.sh", way_back=True) == "destructive"
    assert HT.step_tag("qm destroy 101", way_back=True) == "destructive"


@pytest.mark.parametrize("act, said", [
    ({"on": "pve", "do": "qm destroy 101"}, "destructive"),
    ({"on": "pve", "do": "qm set 101 --memory 4096", "undo": "qm set 101 --memory 2048"}, "reversible"),
    ({"on": "pve", "do": "frobnicate --all", "undo": "frobnicate --none"}, "destructive"),
    ({"on": "nas", "request": {"method": "DELETE", "path": "/api/share/1"}}, "destructive"),
    ({"on": "nas", "request": {"method": "POST", "path": "/api/share/1/destroy"}, "undo": "x"}, "destructive"),
    ({"on": "nas", "request": {"method": "POST", "path": "/api/share"}}, "destructive"),
    ({"on": "nas", "request": {"method": "POST", "path": "/api/share"}, "undo": "x"}, "reversible"),
    ({"on": "nas", "request": {"method": "GET", "path": "/api/share"}}, "reversible"),
])
def test_a_plans_step_is_read_the_same_way(act, said):
    assert infra_plan.tag(act) == said


@pytest.mark.parametrize("command", GOES[:7])
def test_the_approval_gate_knows_these_destroy(command):
    assert HT.destroys(command)
