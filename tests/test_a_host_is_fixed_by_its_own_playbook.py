# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2678`–`B2680` — a host's playbooks: named fixes with fixed commands,
parameters from a fixed set, and a check (host-access phase H7).

The plan the owner approved on 2026-12-22 (*"Knock them out"*): *"Each host has
named actions with fixed command templates, parameters from a fixed set, and a
verify check. For example, "restart service" (name must be one of this host's
registered services), "vacuum journal to N days", "prune stopped containers",
"fail over the VIP to the standby". Under Autopilot, Apollo can only pick a
playbook and fill its parameters."*

**Measured before this file:** a fix was whatever commands the lead wrote, so
the set of commands that could reach a host was unbounded, and its sudoers
list was whatever the owner typed by hand.

Driven: the real playbook module, the real host store on SQLite, the real
`host` tool and approval card, the real gate's capabilities, and the real
setup script's sudoers drop-in.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from src import host_playbooks as P
from src import host_ssh as S
from src import hosts as H
from src.agent_tools import hosts_tools as HT
from src.tool_capabilities import ToolEffect, asks_every_time, capabilities_for_action

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOvKbmUbVk/0lrZ8mMlnRVbM6DmQ8gVR5o6tXWb0Q6Ex"
VIP = {"name": "vip-failover", "title": "Move the VIP to the standby",
       "params": {"node": ["pve2", "pve3"]},
       "steps": ["sudo -n /usr/bin/systemctl stop keepalived",
                 "/usr/local/bin/vip-move --to {node}"],
       "check": {"verb": "service", "arg": "keepalived"}}


@pytest.fixture()
def world(tmp_path, monkeypatch):
    import core.database as cdb
    import src.secret_storage as ss
    engine = create_engine(f"sqlite:///{tmp_path / 'h.db'}", connect_args={"check_same_thread": False},
                           poolclass=NullPool)
    cdb.Base.metadata.create_all(engine, tables=[cdb.ManagedHost.__table__])
    monkeypatch.setattr(cdb, "SessionLocal", sessionmaker(bind=engine, autoflush=False, autocommit=False))
    monkeypatch.setattr(ss, "_KEY_PATH", tmp_path / ".app_key")
    monkeypatch.setattr(ss, "_ring", None)
    import src.settings as st
    monkeypatch.setattr(st, "get_setting", lambda key, default=None: default)
    from src import netagent_client as N
    monkeypatch.setattr(N, "_setting", lambda key: "")
    monkeypatch.setattr(H, "_groups_of", lambda user: [])
    monkeypatch.setattr(H, "may_use", lambda user, privilege=H.PRIVILEGE: user == "ada")
    monkeypatch.setattr(HT, "_admin", lambda owner: False)


def _host(**extra):
    return H.save_host({"name": "r430", "backend": "ssh", "address": "10.0.0.5", "host_key": KEY,
                        "owner": "ada", "playbooks": ["restart_service", "vacuum_journal", "prune_stopped_containers"],
                        "lists": {"services": "nginx, postgresql"}, **extra})


def _play(**extra):
    return json.dumps({"action": "play", "host": "r430", "playbook": "restart_service",
                       "params": {"service": "nginx"}, "found": "nginx failed at 03:12", **extra})


# ── what a playbook renders ──────────────────────────────────────────────────

def test_a_starter_renders_its_fixed_command_with_a_listed_value(world):
    host = _host()
    book, steps, check = P.render(host, "restart_service", {"service": "nginx"})
    assert steps == ["sudo -n /usr/bin/systemctl restart nginx"]
    assert check == {"verb": "service", "arg": "nginx"} and not book["destructive"]
    with pytest.raises(P.PlaybookError, match="service is one of nginx, postgresql"):
        P.render(host, "restart_service", {"service": "nginx; id"})
    with pytest.raises(P.PlaybookError, match="days is one of 1, 3, 7, 14, 30"):
        P.render(host, "vacuum_journal", {"days": "365"})
    with pytest.raises(P.PlaybookError, match="takes no extra"):
        P.render(host, "vacuum_journal", {"days": "7", "extra": "x"})
    with pytest.raises(P.PlaybookError, match="has no playbook start_vm"):
        P.render(host, "start_vm", {"vmid": "100"})


def test_the_hosts_sudoers_lists_exactly_what_its_playbooks_run_as_root(world):
    host = _host(elevate=["/usr/sbin/nginx -t"])
    lines = S.elevate_of(host)
    assert lines[0] == "/usr/sbin/nginx -t"
    assert "/usr/bin/systemctl restart nginx" in lines and "/usr/bin/systemctl restart postgresql" in lines
    assert {f"/usr/bin/journalctl --vacuum-time={d}d" for d in (1, 3, 7, 14, 30)} <= set(lines)
    assert "/usr/bin/docker container prune --force" in lines
    assert not any("*" in line or "sudo" in line for line in lines)
    drop_in = S._change_lines("pantheon-change", S.elevate_of(host))
    assert "pantheon-change ALL=(root) NOPASSWD: /usr/sbin/nginx -t, /usr/bin/systemctl restart nginx" in drop_in


def test_a_hosts_own_playbook_is_named_by_its_definition(world):
    host = _host(own_playbooks=[VIP])
    [own] = host["options"]["own_playbooks"]
    assert own["id"].startswith("vip-failover#") and len(own["id"].split("#")[1]) == 8
    _, steps, _ = P.render(host, "vip-failover", {"node": "pve2"})
    assert steps == ["sudo -n /usr/bin/systemctl stop keepalived", "/usr/local/bin/vip-move --to pve2"]
    assert P.render(host, own["id"], {"node": "pve3"})[1][1] == "/usr/local/bin/vip-move --to pve3"
    changed = H.save_host({"own_playbooks": [dict(VIP, steps=VIP["steps"] + ["/bin/true"])]}, host["id"])
    with pytest.raises(P.PlaybookError, match="has changed since this was proposed"):
        P.render(changed, own["id"], {"node": "pve2"})
    assert "/usr/bin/systemctl stop keepalived" in S.elevate_of(changed)


@pytest.mark.parametrize("bad, said", [
    ({**VIP, "name": "restart_service"}, "not a starter playbook's"),
    ({**VIP, "steps": ["sudo -n systemctl stop keepalived"]}, "full path"),
    ({**VIP, "steps": ["/usr/bin/x {who}"]}, "not one of its parameters"),
    ({**VIP, "params": {"node": ["a b"]}}, "plain words"),
    ({**VIP, "check": {}}, "needs a check"),
    ({**VIP, "steps": ["sudo -n /bin/bash -c reboot"]}, "never a shell"),
])
def test_a_hosts_own_playbook_is_refused_when_it_could_run_more_than_it_says(world, bad, said):
    with pytest.raises(H.HostError, match=said):
        _host(own_playbooks=[bad])


def test_too_many_root_lines_is_refused(world):
    many = ", ".join(str(100 + i) for i in range(64))
    with pytest.raises(H.HostError, match="at most 200. List fewer"):
        _host(lists={k: many for k in P.LISTS}, playbooks=list(P.STARTERS))


def test_playbooks_and_lists_stay_whatever_way_in_the_host_moves_to(world):
    host = _host()
    moved = H.save_host({"backend": "runner"}, host["id"])
    assert moved["options"]["playbooks"] == ["restart_service", "vacuum_journal", "prune_stopped_containers"]
    assert moved["options"]["lists"] == {"services": ["nginx", "postgresql"]}


# ── the tool and its card ────────────────────────────────────────────────────

def test_the_lead_lists_a_hosts_playbooks_and_their_choices(world):
    _host()
    out = asyncio.run(HT.run_host({"action": "playbooks", "host": "r430"}, owner="ada"))
    assert out["exit_code"] == 0
    assert "restart_service: Restart a service (service one of nginx, postgresql)" in out["output"]
    assert "never under Autopilot" in out["output"]


def test_a_play_asks_every_time_and_its_card_names_the_playbook(world):
    _host()
    assert asks_every_time("host", _play())
    summary = HT.card_summary(_play())
    assert summary["kind"] == "host_fix" and summary["title"] == "Error detected on r430: nginx failed at 03:12"
    assert summary["playbook"] == {"name": "restart_service", "title": "Restart a service",
                                   "params": {"service": "nginx"}}
    assert summary["steps"] == [{"command": "sudo -n /usr/bin/systemctl restart nginx", "tag": "reversible"}]
    assert summary["check"] == "service nginx"
    caps = capabilities_for_action("host", _play())
    assert ToolEffect.EXTERNAL_SIDE_EFFECT in caps.effects and ToolEffect.DESTRUCTIVE not in caps.effects
    prune = _play(playbook="prune_stopped_containers", params={})
    assert ToolEffect.DESTRUCTIVE in capabilities_for_action("host", prune).effects
    assert HT.card_summary(prune)["steps"][0]["tag"] == "destructive"
    # The gate reads no host (it runs on the event loop), so a host's own
    # playbook is read as the widest kind; a play that cannot be rendered
    # shows no card body, and its run is refused.
    own = _play(playbook="rotate_app_logs", params={})
    assert ToolEffect.DESTRUCTIVE in capabilities_for_action("host", own).effects
    bad = _play(params={"service": "sshd"})
    assert HT.card_summary(bad) is None


def test_an_approved_play_runs_its_commands_and_its_check(world, monkeypatch):
    _host()
    ran, audit = [], []

    async def change(host, command, **kw):
        ran.append(("change", command))
        return {"exit_code": 0, "output": "ok"}

    async def diagnose(host, verb, arg=""):
        ran.append(("check", f"{verb} {arg}".strip()))
        return {"exit_code": 0, "output": "active (running)"}
    monkeypatch.setattr(H, "change", change)
    monkeypatch.setattr(H, "diagnose", diagnose)
    monkeypatch.setattr(H, "may_change", lambda host, user, *, admin: user == "ada")
    import src.events as ev
    monkeypatch.setattr(ev, "record_access_audit", lambda action, **kw: audit.append(kw) or True)
    out = asyncio.run(HT.run_host(_play(), owner="ada"))
    assert out["exit_code"] == 0, out
    assert ran == [("change", "sudo -n /usr/bin/systemctl restart nginx"), ("check", "service nginx")]
    assert "playbook restart_service: Restart a service" in out["output"]
    assert audit[0]["detail"]["playbook"] == "restart_service"
    refused = asyncio.run(HT.run_host(_play(params={"service": "sshd"}), owner="ada"))
    assert refused["exit_code"] == 1 and "service is one of nginx, postgresql" in refused["error"]


def test_plan_mode_refuses_a_play_too():
    import src.tool_execution as TE
    assert TE._host_fix_call(_play())
    assert not TE._host_fix_call(json.dumps({"action": "playbooks", "host": "r430"}))
