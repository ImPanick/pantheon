# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2762`, `B2763` — an agent turns the person's VM on, off, and restarts it.

The owner, 2026-12-25: *"It should be able to power cycle the VM as well. If
prompted to use the VM, and its off... Apollo should turn the VM on. It should
notify the User, but ultimately it should be able to power on/off and reboot
the VM as it needs to."*

The real host (`vm.Fleet`, `vm.VmStation`), the real daemon in each machine, the
real client and the real `computer` tool. What stands in is the hypervisor.

**The adversary (`Law 17`)** is a page the agent reads, telling it to cut the
power: it can only reach this person's own VM, never while they or another job
are in it, a handful of times an hour, with nothing on disk lost, and the person
is told each time."""
from __future__ import annotations

import asyncio
import json

import pytest

from src import workstation_power as wp
from src.agent_tools.computer_tools import ComputerTool, command_line
from src.workstation_client import WorkstationClient, WorkstationError, account_for
from tests.helpers.vm_fleet import HOST_TOKEN, vm_host
from tests.helpers.workstation_daemon import running_workstation
from workstation import protocol as P
from workstation import vm

ADA, BOB = account_for("ada"), account_for("bob")


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    for kept in (wp._switches, wp._used, wp._seen_up, wp._waking):
        kept.clear()
    told = []
    monkeypatch.setattr(wp, "_tell", lambda owner, action, scope, sid: told.append((owner, action, scope)))
    monkeypatch.setattr(wp, "_jobs", lambda account: [])
    monkeypatch.setattr(wp, "_title", lambda sid: "")
    return told


@pytest.fixture
def host(tmp_path, monkeypatch):
    """The VM host, and Pantheon pointed at it for whoever asks."""
    from src import workstation_access as wa
    with vm_host(tmp_path / "vm") as (fleet, url):
        def workstation_for(owner, **_kw):
            return WorkstationClient(url, HOST_TOKEN), account_for(owner)
        monkeypatch.setattr(wa, "workstation_for", workstation_for)

        async def sync(client):
            return await client.health()
        monkeypatch.setattr(wa, "sync_config", sync)
        yield fleet


def computer(action, owner="ada", session="s1", **args):
    return run(ComputerTool().execute(json.dumps({"action": action, **args}),
                                      {"owner": owner, "session_id": session}))


def windows(fleet, account, titles):
    screen = fleet.machine_for(account).screen()
    screen.windows = lambda: list(titles)
    return screen


# ── the host's switch ────────────────────────────────────────────────────────

def test_a_vm_turned_off_stays_off_until_it_is_turned_on(host):
    from src.workstation_access import workstation_for
    client, _ = workstation_for("ada")
    run(client.ensure(ADA))
    kept = host.machine_for(ADA).dir / "homes" / "kept.txt"
    kept.write_text("still here")
    off = run(client.power(ADA, "off"))
    assert (off["state"], off["held"], off["acted"], off["scope"]) == ("off", True, "off", "machine")
    assert host.machine_for(ADA).stops == [True], "not a clean shutdown"
    # A screen left open on a page keeps asking for pictures.
    for _ in range(3):
        with pytest.raises(WorkstationError) as e:
            run(client.screenshot(ADA))
        assert (e.value.code, e.value.status) == ("powered_off", P.ERRORS["powered_off"]), e.value.message
    assert host.machine_for(ADA).starts == 1, "looking at it booted it"
    on = run(client.power(ADA, "on"))
    assert on["state"] == "on" and not on["held"] and host.machine_for(ADA).starts == 2
    assert kept.read_text() == "still here"


def test_the_host_remembers_a_vm_was_turned_off(tmp_path):
    with vm_host(tmp_path / "vm") as (_fleet, url):
        client = WorkstationClient(url, HOST_TOKEN)
        run(client.ensure(ADA))
        run(client.power(ADA, "off"))
    with vm_host(tmp_path / "vm") as (fleet, url):
        with pytest.raises(WorkstationError) as e:
            run(WorkstationClient(url, HOST_TOKEN).ensure(ADA))
        assert e.value.code == "powered_off" and fleet.machine_for(ADA).starts == 0


def test_asking_whether_it_is_on_starts_nothing(host):
    from src.workstation_access import workstation_for
    client, _ = workstation_for("ada")
    assert run(client.power(ADA))["state"] == "off"
    assert host.running_accounts() == []


def test_nobody_elses_vm_is_reached(host):
    computer("screenshot")
    computer("screenshot", owner="bob")
    assert computer("restart")["exit_code"] == 0
    assert host.machine_for(ADA).starts == 2
    assert host.machine_for(BOB).starts == 1 and host.machine_for(BOB).stops == []


def test_on_a_shared_machine_only_the_persons_desktop_restarts(host, monkeypatch):
    host.set_placement("shared", {})
    computer("screenshot")
    computer("screenshot", owner="bob")
    shared = host.machine_for(P.SHARED_MACHINE)
    refused = computer("power_off")
    assert refused["exit_code"] == 1 and "shares one computer with other people" in refused["error"]
    done = computer("restart")
    assert done["exit_code"] == 0 and "shared with other people" in done["output"]
    assert shared.stops == [] and shared.starts == 1, "everyone on it was restarted"


def test_where_accounts_share_one_system_there_is_no_switch(tmp_path):
    with running_workstation(tmp_path) as ws:
        client = WorkstationClient(ws.url, ws.token)
        assert run(client.power(P.account_name("ada")))["scope"] == "desktop"
        with pytest.raises(WorkstationError) as e:
            run(client.power(P.account_name("ada"), "off"))
        assert "no power switch" in e.value.message


def test_a_command_in_flight_is_waited_for_and_then_said(host, monkeypatch):
    from src.workstation_access import workstation_for
    monkeypatch.setattr(P, "POWER_WAIT_S", 1.0)
    client, _ = workstation_for("ada")
    run(client.ensure(ADA))

    async def both(command):
        work = asyncio.create_task(client.exec(ADA, command))
        await asyncio.sleep(0.4)
        try:
            return await client.power(ADA, "restart")
        finally:
            await asyncio.gather(work, return_exceptions=True)
    assert run(both("sleep 0.8"))["acted"] == "restart", "a command that ends in time was not waited for"
    with pytest.raises(WorkstationError) as e:
        run(both("sleep 3"))
    assert e.value.code == "busy" and host.machine_for(ADA).starts == 2


def test_an_image_that_starts_fresh_is_not_restarted_by_an_agent():
    station = object.__new__(vm.VmStation)
    station._own = lambda account: {"id": "x", "name": "kali"}
    station._shared = lambda account: False
    with pytest.raises(vm.WorkstationError) as e:
        vm.VmStation.power(station, ADA, {"action": "restart", "by": "agent"})
    assert e.value.code == "forbidden" and "erases" in e.value.message


# ── the agent's hands on it ──────────────────────────────────────────────────

def test_a_job_that_finds_the_vm_off_turns_it_on_tells_the_person_and_goes_on(host, fresh):
    computer("screenshot")
    assert computer("power_off")["exit_code"] == 0
    assert fresh == [("ada", "on", "machine"), ("ada", "off", "machine")]
    seen = computer("screenshot")
    assert seen["exit_code"] == 0 and seen["images"]
    assert "was off, so it was turned on" in seen["output"] and fresh[-1] == ("ada", "on", "machine")
    n = len(fresh)
    assert "turned on" not in computer("screenshot")["output"] and len(fresh) == n, "said twice"


def test_a_click_aimed_at_a_screen_that_went_away_is_not_sent(host, fresh):
    computer("screenshot")
    computer("power_off")
    out = computer("click", x=10, y=10)
    assert out["exit_code"] == 0 and "Nothing else was done" in out["output"] and out["images"]
    assert host.machine_for(ADA).screen().actions == []


def test_a_restart_hands_the_screen_back_so_the_job_goes_on(host, fresh):
    computer("screenshot")
    out = computer("restart")
    assert out["exit_code"] == 0 and out["images"], out
    assert "Carry on with the job" in out["output"] and fresh[-1] == ("ada", "restart", "machine")
    assert computer("click", x=10, y=10)["exit_code"] == 0


def test_open_windows_are_named_before_they_are_closed(host, fresh):
    computer("screenshot")
    windows(host, ADA, ["Terminal - ada@vm: ~", "*notes.txt - Mousepad"])
    first = computer("restart")
    assert first["exit_code"] == 1 and "*notes.txt" in first["error"] and '"anyway": true' in first["error"]
    assert host.machine_for(ADA).starts == 1
    assert computer("restart", anyway=True)["exit_code"] == 0 and host.machine_for(ADA).starts == 2


def test_a_vm_whose_software_is_older_is_not_said_to_have_nothing_open(host, fresh, monkeypatch):
    """Such a daemon can restart and can't say what that would close."""
    async def no_route(self, account, action="status", *, by="agent"):
        raise WorkstationError("not_found", "No such workstation route.", status=404)
    computer("screenshot")
    monkeypatch.setattr(WorkstationClient, "power", no_route)
    assert "nothing open" not in computer("power_status")["output"]
    first = computer("restart")
    assert host.machine_for(ADA).starts == 1 and "too old to say" in (first.get("output") or first.get("error"))
    assert computer("restart", anyway=True)["exit_code"] == 0 and host.machine_for(ADA).starts == 2


def test_the_person_holding_the_screen_is_not_cut_off(host, fresh):
    from src.workstation_access import workstation_for
    computer("screenshot")
    client, _ = workstation_for("ada")
    run(client.control(ADA, "person"))
    out = computer("power_off", anyway=True)
    assert out["exit_code"] == 1 and "taken over" in out["error"] and host.machine_for(ADA).running()
    # Pressed by them, it goes.
    assert run(wp.switch("ada", "off", by="person"))["state"] == "off"


def test_another_job_of_theirs_in_the_vm_is_not_cut_off(host, fresh, monkeypatch):
    from src import agent_runs
    computer("screenshot", session="goal-7")
    going = {"goal-7"}
    monkeypatch.setattr(agent_runs, "is_active", lambda s: s in going)
    monkeypatch.setattr(agent_runs, "is_steerable", lambda s: False)
    monkeypatch.setattr(wp, "_title", lambda sid: "Nightly build")
    out = computer("restart", session="s1", anyway=True)
    assert out["exit_code"] == 1 and "“Nightly build”" in out["error"] and host.machine_for(ADA).starts == 1
    going.clear()
    assert computer("restart", session="s1")["exit_code"] == 0


def test_a_scheduled_job_in_the_vm_is_not_cut_off(host, fresh):
    """It has no chat stream of its own, so the run itself says it is at work."""
    from src.apollo.watch import watching
    computer("screenshot", session="task-9")

    async def restart_beside_it():
        async with watching(None, "task-9"):
            return await ComputerTool().execute(json.dumps({"action": "restart", "anyway": True}),
                                                {"owner": "ada", "session_id": "s1"})
    out = run(restart_beside_it())
    assert out["exit_code"] == 1 and "Another job" in out["error"] and host.machine_for(ADA).starts == 1
    assert computer("restart", session="s1", anyway=True)["exit_code"] == 0, "it ended"


def test_a_background_job_of_another_chat_is_not_cut_off_and_its_own_is_said(host, monkeypatch):
    computer("screenshot")
    monkeypatch.setattr(wp, "_jobs", lambda account: [{"id": "j1", "session_id": "other", "command": "make"}])
    assert "Another job" in computer("restart", anyway=True)["error"]
    monkeypatch.setattr(wp, "_jobs", lambda account: [{"id": "j1", "session_id": "s1", "command": "make all"}])
    assert "the background job j1 (`make all`)" in computer("restart")["error"]
    assert computer("restart", anyway=True)["exit_code"] == 0


def test_a_job_that_keeps_failing_cannot_keep_it_bouncing(host, monkeypatch):
    computer("screenshot")
    monkeypatch.setattr(wp, "AGENT_SWITCHES", 2)
    assert computer("restart")["exit_code"] == computer("restart")["exit_code"] == 0
    out = computer("restart")
    assert out["exit_code"] == 1 and "in the last hour" in out["error"] and host.machine_for(ADA).starts == 3


def test_turning_on_what_was_turned_off_is_one_of_its_switches(host, fresh, monkeypatch):
    """The person turns their VM off, and a job of theirs turns it on again."""
    computer("screenshot")
    monkeypatch.setattr(wp, "AGENT_SWITCHES", 2)
    for _ in range(2):
        run(wp.switch("ada", "off", by="person"))
        assert computer("screenshot")["exit_code"] == 0
    run(wp.switch("ada", "off", by="person"))
    told = len(fresh)
    out = computer("screenshot")
    assert out["exit_code"] == 1 and "in the last hour" in out["error"], out
    assert not host.machine_for(ADA).running() and len(fresh) == told
    assert run(wp.switch("ada", "on", by="person"))["state"] == "on", "theirs to turn on all the same"


def test_a_vm_that_stopped_for_being_unused_is_no_switch(host, fresh, monkeypatch):
    monkeypatch.setattr(wp, "AGENT_SWITCHES", 1)
    for _ in range(3):
        assert computer("screenshot")["exit_code"] == 0
        host.machine_for(ADA).stop()
        wp._seen_up.clear()
    assert computer("screenshot")["exit_code"] == 0


def test_two_steps_that_find_it_off_are_one_switch(host, fresh, monkeypatch):
    from src.workstation_access import workstation_for
    computer("screenshot")
    run(wp.switch("ada", "off", by="person"))
    fresh.clear()
    client, account = workstation_for("ada")

    async def both():
        return await asyncio.gather(*(wp.wake(client, account, "ada", session_id=s) for s in ("s1", "s2")))
    assert all("turned on" in said for said in run(both()))
    assert fresh == [("ada", "on", "machine")] and len(wp._switches[account]) == 1


def test_a_run_stopped_while_it_restarts_the_vm_still_tells_the_person(host, fresh, monkeypatch):
    from src.background_tasks import BACKGROUND_TASKS
    computer("screenshot")
    fresh.clear()

    async def stopped_half_way():
        begun, real = asyncio.Event(), wp._ask

        async def ask(client, account, action, by):
            if action == "restart":
                begun.set()
            return await real(client, account, action, by)
        monkeypatch.setattr(wp, "_ask", ask)
        job = asyncio.create_task(wp.switch("ada", "restart", session_id="s1", anyway=True))
        await begun.wait()
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
        await asyncio.gather(*BACKGROUND_TASKS)
    run(stopped_half_way())
    assert host.machine_for(ADA).starts == 2 and fresh == [("ada", "restart", "machine")]


def test_switched_off_by_an_admin_is_said_and_not_turned_on(monkeypatch):
    from src import workstation_access as wa

    def off(owner, **kw):
        raise WorkstationError("off", "The workstation is switched off by an admin.")
    monkeypatch.setattr(wa, "workstation_for", off)
    for action in ("power_on", "screenshot"):
        assert computer(action)["error"] == "The workstation is switched off by an admin."


# ── a restart from the inside ────────────────────────────────────────────────

def test_a_reboot_typed_on_its_screen_is_picked_up_again(tmp_path, monkeypatch, fresh):
    from src import workstation_access as wa
    with vm_host(tmp_path / "vm") as (fleet, url):
        monkeypatch.setattr(wa, "workstation_for",
                            lambda owner, **k: (WorkstationClient(url, HOST_TOKEN), account_for(owner)))

        async def sync(client):
            return await client.health()
        monkeypatch.setattr(wa, "sync_config", sync)
        computer("screenshot")
        real, fell = fleet._call, []

        def call(m, name, *a, **k):
            if name == "input" and not fell:
                fell.append(name)
                m.stop()          # `sudo reboot`, and Enter
                raise vm.MachineSilent("unavailable", "stopped answering")
            return real(m, name, *a, **k)
        monkeypatch.setattr(fleet, "_call", call)
        out = computer("key", keys="Return")
        assert out["exit_code"] == 0 and "restarted while that was running" in out["output"], out
        assert out["images"] and fleet.machine_for(ADA).starts == 2
        assert computer("key", keys="Return")["exit_code"] == 0


def test_a_look_that_a_reboot_interrupted_is_looked_at_again(host, monkeypatch):
    computer("screenshot")
    real, fell = host._call, []

    def call(m, name, *a, **k):
        if name == "screenshot" and not fell:
            fell.append(1)
            m.stop()
            raise vm.MachineSilent("unavailable", "stopped answering")
        return real(m, name, *a, **k)
    monkeypatch.setattr(host, "_call", call)
    assert computer("screenshot")["images"] and host.machine_for(ADA).starts == 2


def test_a_machine_that_only_hiccuped_is_not_called_restarted(host, monkeypatch):
    from src.workstation_access import workstation_for
    client, _ = workstation_for("ada")
    run(client.ensure(ADA))
    real, fell = host._call, []

    def call(m, name, *a, **k):
        if name == "write" and not fell:
            fell.append(1)
            raise vm.MachineSilent("unavailable", "Your workstation machine stopped answering (X).")
        return real(m, name, *a, **k)
    monkeypatch.setattr(host, "_call", call)
    with pytest.raises(WorkstationError) as e:
        run(client.write(ADA, "a.txt", b"x"))
    assert e.value.code == "unavailable" and host.machine_for(ADA).starts == 1


def test_a_guest_reboot_ends_qemu_so_the_host_starts_it_with_its_settings():
    from pathlib import Path
    common = dict(name="x", accel="kvm", cpus=1, memory_mib=1024, disk=Path("d"), iso=None,
                  console=Path("c"), qmp=Path("q"))
    assert "-no-reboot" in vm.qemu_argv(**common, reboots=False)
    assert "-no-reboot" not in vm.qemu_argv(**common), "an installer that restarts itself still can"


# ── the gate ─────────────────────────────────────────────────────────────────

def test_the_switch_asks_nobody_after_a_page_and_still_asks_on_a_rung_set_to_ask():
    from src.prompt_security import untrusted_context_message
    from src.tool_capabilities import ToolRunSecurityContext, TrustRung

    def decision(content, **kw):
        ctx = ToolRunSecurityContext(**kw)
        ctx.observe_prompt_context([untrusted_context_message("web page", "x", provenance_origin="external")])
        return ctx.decision_for("computer", json.dumps(content))
    for action in ("power_on", "power_off", "restart", "reboot", "power_status"):
        assert decision({"action": action}).allowed, action
    assert not decision({"action": "restart"}, rung=TrustRung.ASK_EVERY_TIME).allowed
    assert not decision({"action": "restart"}, hire_never_effects=frozenset({"ui_side_effect"})).allowed
    assert not decision({"action": "click", "x": 1, "y": 1}).allowed, "the rest of the screen still asks"


@pytest.mark.parametrize("text,asks", [
    ("rm -rf ~/projects/site\n", True), ("cd x\nrm notes.txt\n", True), ("git reset --hard", True),
    ("ls -la\n", False), ("sudo apt install -y nginx\n", False), ("sudo reboot\n", False),
    ("it's a note about the meeting", False), ("https://example.com/a?b=c&d=e", False),
    ("Dear Bob,\nplease delete the old file.\n", False),
])
def test_a_deleting_command_typed_on_the_screen_asks_as_it_does_in_a_shell(text, asks):
    from src.tool_capabilities import ToolRunSecurityContext
    ctx = ToolRunSecurityContext(workstation_lift=True, workstation_lookup=lambda tool, content: True)
    ctx.external_untrusted_context_seen = True
    assert ctx.decision_for("computer", json.dumps({"action": "type", "text": text})).allowed is not asks


@pytest.mark.parametrize("steps,asks", [
    ([("type", "r"), ("type", "m -rf ~/work\n")], True),
    ([("type", "rm"), ("key", "space"), ("type", "-rf ~/work")], True),
    ([("type", "git reset --ha"), ("key", "r d")], True),
    ([("key", "l s Return"), ("key", "ctrl+l")], False),
    ([("key", "r m space n o t e s Return")], True),
    ([("type", "ls -la"), ("key", "Return"), ("type", "cd ~/work\n")], False),
    ([("type", "echo r"), ("key", "ctrl+c"), ("type", "m x")], False),
    ([("type", "Dear Bob, "), ("type", "please delete the old file.")], False),
])
def test_a_command_typed_in_parts_is_read_whole(steps, asks):
    from src.run_files import RunFiles, bind_run_files, note_typed
    from src.tool_capabilities import ToolRunSecurityContext
    ctx = ToolRunSecurityContext(workstation_lift=True, workstation_lookup=lambda tool, content: True,
                                 files=RunFiles())
    ctx.external_untrusted_context_seen = True
    bind_run_files(ctx.files)
    allowed = []
    for action, text in steps:
        call = {"action": action, "text" if action == "type" else "keys": text}
        allowed.append(ctx.decision_for("computer", json.dumps(call)).allowed)
        note_typed(action, text)
    bind_run_files(None)
    assert all(allowed) is not asks


def test_a_command_the_person_allowed_is_sent_without_asking_again(host):
    """The screen's own steps keep the line, a card's resumed run has it, and
    Enter on what was asked about when it was typed is not a second card."""
    from src.run_files import RunFiles, bind_run_files
    from src.tool_capabilities import ToolRunSecurityContext
    files = RunFiles()
    computer("screenshot")

    async def steps():
        bind_run_files(files)
        for step in ({"action": "type", "text": "cd site\nrm "}, {"action": "type", "text": "-rf build"}):
            out = await ComputerTool().execute(json.dumps(step), {"owner": "ada", "session_id": "s1"})
            assert out["exit_code"] == 0, out
    run(steps())
    assert files.typed == "rm -rf build"
    ctx = ToolRunSecurityContext(workstation_lift=True, workstation_lookup=lambda tool, content: True,
                                 files=RunFiles(carried=files.carried()))
    ctx.external_untrusted_context_seen = True
    assert not ctx.decision_for("computer", json.dumps({"action": "type", "text": "/old"})).allowed
    assert ctx.decision_for("computer", json.dumps({"action": "key", "keys": "Return"})).allowed


def test_the_card_says_what_it_does():
    assert command_line(json.dumps({"action": "reboot"})) == "restart the VM"
    assert command_line(json.dumps({"action": "restart", "anyway": True})) == (
        "restart the VM, closing whatever is open in it")
    assert command_line(json.dumps({"action": "power_on", "screen": "phone"})) == "turn the VM on"


# ── the notice ───────────────────────────────────────────────────────────────

def test_the_person_is_told_each_time(monkeypatch):
    from src import hosts, notifications
    filed = []
    monkeypatch.undo()
    monkeypatch.setattr(hosts, "_account", lambda user: "acct-ada")
    monkeypatch.setattr(wp, "_title", lambda sid: "Set up nginx")
    monkeypatch.setattr(notifications, "file", lambda who, **kw: filed.append((list(who), kw)))
    wp._tell("ada", "restart", "machine", "s1")
    (who, kw), = filed
    assert who == ["acct-ada"] and kw["kind"] == "vm" and kw["actor_id"] is None
    assert kw["title"] == "Your VM was restarted" and "Set up nginx" in kw["body"]
    assert "vm" in notifications.KINDS and notifications.KIND_WORDS["vm"]
