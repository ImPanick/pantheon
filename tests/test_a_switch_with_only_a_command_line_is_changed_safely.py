# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2910`, `B2911`. A switch with no web API: Pantheon signs in over SSH, sees what it
is, reads it, changes it with the maker's own timer behind it, proves it can still get
in, and saves it last. Against stand-ins behind a real `sshd`; no real gear was asked."""
import json

import pytest

from src import cli_dialects as D
from src import command_lines as L
from src import consoles as C
from src import infra as I
from src import infra_plan as P
from switch_bench import AT, rack, run, world  # noqa: F401

LINES = {"junos": (["set vlans cameras vlan-id 30"], ["delete vlans cameras"], "show configuration", None),
         "comware": (["vlan 30", "name cameras"], ["undo vlan 30"], "display vlan brief", None)}
TIMED = ("eos", "ios", "aoscx", "junos", "comware")
ALL = (*TIMED, "nxos", "plain")


def plan(kind="eos", expect="cameras", **over):
    lines, undo, look, _ = LINES.get(kind, (["vlan 30", "name cameras"], ["no vlan 30"], "show vlan brief", None))
    look = "show configuration | display set" if kind == "junos" else look
    return {"title": "A camera network", "steps": [{"on": "Core switch", "type": lines, "undo": undo}],
            "check": [{"on": "Core switch", "say": look, "expect": expect}], **over}


@pytest.mark.parametrize("kind", ALL)
def test_it_sees_what_it_is_without_asking_the_person(rack, kind):  # noqa: F811
    said = rack.be(kind).tried()
    cli = rack.entry()["cli"]
    assert cli["facts"]["os"] == kind and cli["family"] == ("display" if kind == "comware" else "show")
    assert (cli["timer"] == 3) == (kind in TIMED), said
    assert cli["facts"].get("version") and cli["changes"]
    assert ("puts itself back after 3 minutes" in said["done"]) == (kind in TIMED)


@pytest.mark.parametrize("kind", ALL)
def test_a_change_is_made_kept_checked_and_saved(rack, kind):  # noqa: F811
    rack.be(kind).tried()
    card = rack.card(plan(kind))
    assert card["console"]["touches"] == ["Camera", "Storage"] and "Core switch" in card["console"]["lead"]
    assert ("puts itself back" in card["steps"][0]["note"]) == (kind in TIMED)
    got = rack.go(plan(kind))
    assert got["ok"], got["text"]
    now = rack.now
    assert "cameras" in json.dumps([now["config"], now["flat"]]) and now["pending"] is None
    assert "saved on “Core switch”" in got["text"]
    if kind != "junos":         # there a commit is that
        assert now["saved"] == [now["config"], now["flat"]]
    assert "Now different" in got["text"]


@pytest.mark.parametrize("kind", ALL)
def test_a_check_that_fails_takes_it_back_and_saves_nothing(rack, kind):  # noqa: F811
    rack.be(kind).tried()
    before = rack.now
    got = rack.go(plan(kind, expect="doorbells"))
    now = rack.now
    assert not got["ok"] and "What was done was put back" in got["text"], got["text"]
    assert (now["config"], now["flat"], now["saved"]) == (before["config"], before["flat"], before["saved"])
    assert now["pending"] is None


@pytest.mark.parametrize("kind", TIMED)
def test_a_change_that_cuts_pantheon_off_puts_itself_back(rack, kind):  # noqa: F811
    rack.be(kind, cuts=r"Ethernet1[^!#]*\n\s+shutdown|Ethernet1 disable").tried()
    before = rack.now
    lines = {"junos": (["set interfaces Ethernet1 disable"], ["delete interfaces Ethernet1 disable"])}.get(
        kind, (["interface Ethernet1", "shutdown"], ["interface Ethernet1", "undo shutdown" if kind == "comware" else "no shutdown"]))
    got = rack.go(plan(kind, steps=[{"on": "Core switch", "type": lines[0], "undo": lines[1]}]))
    assert not got["ok"] and "The device put itself back" in got["text"], got["text"]
    assert (rack.now["config"], rack.now["saved"]) == (before["config"], before["saved"])


def test_without_a_timer_it_says_so_before_and_after(rack):  # noqa: F811
    rack.be("plain", cuts=r"Ethernet1\n   description uplink\n   shutdown").tried()
    port = [{"on": "Core switch", "type": ["interface Ethernet1", "shutdown"], "undo": ["interface Ethernet1", "no shutdown"]}]
    assert "stays that way until it restarts" in rack.card(plan(steps=port))["steps"][0]["note"]
    got = rack.go(plan(steps=port))
    assert not got["ok"] and "a restart brings its old configuration back" in got["text"], got["text"]
    assert rack.now["saved"][0]["Ethernet1"] == ["description uplink"]


def test_an_archive_that_is_off_is_said_with_what_turns_it_on(rack):  # noqa: F811
    said = rack.be("ios", archive=False).tried()
    assert rack.entry()["cli"]["timer"] == 0 and "archive" in said["done"]
    assert "archive" in rack.card(plan())["steps"][0]["note"]
    assert rack.go(plan())["ok"] and "configure terminal" in rack.entered


@pytest.mark.parametrize("kind", ALL)
def test_a_line_that_is_not_taken_leaves_nothing_behind(rack, kind):  # noqa: F811
    rack.be(kind, refuse=r"\bname\b|vlan-id").tried()
    before = rack.now
    got = rack.go(plan(kind))
    assert not got["ok"] and "did not take" in got["text"], got["text"]
    assert (rack.now["config"], rack.now["flat"], rack.now["saved"]) == (before["config"], before["flat"], before["saved"])


def test_somebody_elses_unsaved_work_is_not_saved_with_it(rack):  # noqa: F811
    rack.be("eos").tried()
    rack.set(flat=["hostname core", "ntp server 192.0.2.9"])
    got = rack.go(plan())
    assert got["ok"] and "It is not saved" in got["text"], got["text"]
    assert "ntp server 192.0.2.9" not in rack.now["saved"][1] and "write memory" not in rack.entered


def test_put_it_back_takes_it_back_and_saves_that(rack):  # noqa: F811
    rack.be("eos").tried()
    got = rack.go(plan())
    assert run(P.put_back("ada", got["plan"])).startswith("What was done was put back")
    now = rack.now
    assert "vlan 30" not in now["config"] and "vlan 30" not in now["saved"][0]


def test_put_it_back_later_leaves_what_others_did_since(rack):  # noqa: F811
    rack.be("nxos").tried()
    got = rack.go(plan())
    config = rack.now["config"]
    config["Ethernet6"] = ["description printer"]
    rack.set(config=config)
    run(P.put_back("ada", got["plan"]))
    assert "vlan 30" not in rack.now["config"] and rack.now["config"]["Ethernet6"] == ["description printer"]
    assert rack.now["saved"][0]["Ethernet6"] == ["shutdown"]     # theirs to save


def test_what_was_so_already_is_not_undone(rack):  # noqa: F811
    config = {"Ethernet1": ["description uplink"], "vlan 30": ["name cameras"]}
    rack.be("eos", config=config).tried()
    got = rack.go(plan())
    assert got["ok"] and "already so" in got["text"]
    run(P.put_back("ada", got["plan"]))
    assert rack.now["config"] == config


def test_what_a_model_writes_around_its_lines_is_taken_off(rack):  # noqa: F811
    rack.be("eos").tried()
    wordy = plan(steps=[{"on": "Core switch", "type": "enable\nconfigure terminal\nvlan 30\n name cameras\nexit\nend\nwrite memory",
                         "undo": ["configure terminal", "no vlan 30", "end"]}])
    card = rack.card(wordy)
    assert card["steps"][0]["command"] == "vlan 30\nname cameras" and card["steps"][0]["undo"] == "no vlan 30"
    assert rack.go(wordy)["ok"]


def test_one_plan_crosses_a_switch_and_anything_else(rack):  # noqa: F811
    """Beside a console nothing else may stand; here a VLAN goes on the switch and on
    what hangs on it in one plan with one yes."""
    rack.be("eos").tried()
    I.update(rack.db, "ada", "Storage", {"address": "127.20.0.20", "port": 8080})
    card = rack.card(plan(steps=[*plan()["steps"], {"on": "Storage", "request": "POST /api/networks", "undo": "DELETE /api/networks/30"}]))
    assert [s["where"] for s in card["steps"]] == ["on its command line, over SSH", "to http://127.20.0.20:8080"]


def test_half_a_change_is_taken_back_when_it_is_stopped(rack, monkeypatch):  # noqa: F811
    import asyncio
    rack.be("plain").tried()
    card = rack.card(plan())

    async def go():
        task = asyncio.create_task(P.carry_out(P.parse(plan()), owner="ada", seen=card["targets"], session_id="s1", paths=P.edges(card)))
        while "vlan 30" not in rack.entered:
            await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    run(go())
    assert "vlan 30" not in rack.now["config"]


# ── what holds it ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("line, why", [
    ("username bob privilege 15", "who may sign in"), ("reload", "restarts"), ("no ip ssh", "way in"), ("erase startup-config", "remove what"),
    ("copy running-config tftp://x", "storage"), ("snmp-server community hunter2 ro", "secret"), ("interface Management1", "out-of-band|managed"),
    ("bash", "runs something"), ("wr", "short for"), ("ssh 10.0.0.1", "somewhere else")])
def test_some_lines_are_only_a_persons(rack, line, why):  # noqa: F811
    rack.be("eos").tried()
    with pytest.raises(P.PlanRefused, match=why):
        rack.card(plan(steps=[{"on": "Core switch", "type": ["vlan 30", line, "vlan 31"], "undo": ["no vlan 30"]}]))


@pytest.mark.parametrize("line, why", [
    ("set system login user bob class super-user", "way in"), ("set system services ssh", "way in"), ("delete interfaces", "everything under"),
    ("set chassis alarm", "hardware"), ("set interfaces me0 disable", "managed by"), ("request system reboot", "starts with"),
    ("set snmp community x", "secret"), ("load override x", "starts with")])
def test_some_set_lines_are_only_a_persons(line, why):
    with pytest.raises(L.CW.LineRefused, match=why):
        D.clean_lines(D.BY_NAME["junos"], ["set vlans a vlan-id 3", line, "set vlans b vlan-id 4"], "Step 1")


@pytest.mark.parametrize("line", ["set system ntp server 192.0.2.1", "set interfaces ge-0/0/5 description AP", "delete vlans cameras",
                                  "set interfaces ge-0/0/5 unit 0 family ethernet-switching vlan members cameras",
                                  "set security policies from-zone a to-zone b policy c then permit"])
def test_ordinary_set_lines_are_taken(line):
    assert D.clean_lines(D.BY_NAME["junos"], [line], "Step 1") == [line]


@pytest.mark.parametrize("line", ["local-user bob", "undo local-user bob", "startup saved-configuration x", "boot-loader file x", "irf member 1 renumber 2",
                                  "user-interface vty 0 4"])
def test_some_display_lines_are_only_a_persons(line):
    with pytest.raises(L.CW.LineRefused, match="left to a person"):
        D.clean_lines(D.BY_NAME["comware"], ["vlan 30", line, "vlan 31"], "Step 1")


def test_it_only_looks_until_the_person_says_more(rack):  # noqa: F811
    rack.be("eos").tried(apollo="look")
    assert "cameras" not in rack.look("show running-config") and "description uplink" in rack.look("show running-config")
    with pytest.raises(P.PlanRefused, match="may look"):
        rack.card(plan())


def test_a_look_that_is_none_is_not_typed(rack):  # noqa: F811
    rack.be("eos").tried()
    for line in ("reload", "configure terminal", "show running-config | redirect flash:x", "show version ; reload"):
        with pytest.raises(I.InfraRefused, match="only looks"):
            rack.look(line)
    assert not [ln for ln in rack.entered if ln != "terminal length 0"]


def test_several_looks_go_in_one_session_and_a_long_answer_is_cut(rack):  # noqa: F811
    ports = "Port  Name  Status  Errors\n" + "\n".join(f"Et{n}  p{n}  connected  {n * 7}" for n in range(1, 900))
    rack.be("eos", answers={"interfaces status": ports}).tried()
    said = rack.look(["show version", "show interfaces status"], find="Et77 ")
    assert "Et77  p77  connected  539" in said and "Et78" not in said and "Port  Name" in said
    assert rack.entered.count("terminal length 0") == 1
    said = rack.look("show interfaces status")
    assert len(said) < 10_000 and "more lines" in said


def test_secrets_in_a_configuration_are_not_shown(rack):  # noqa: F811
    rack.be("eos", flat=["hostname core", "snmp-server community hunter2 ro", "username ops secret sha512 $6$abc$zzz"]).tried()
    said = rack.look("show running-config")
    assert "hunter2" not in said and "$6$" not in said and "[hidden]" in said


def test_another_device_or_another_address_is_not_changed(rack):  # noqa: F811
    rack.be("eos").tried()
    rack.set(name="other")
    got = rack.go(plan())
    assert not got["ok"] and "not as it was when its command line was tried" in got["text"]
    I.update(rack.db, "ada", "Core switch", {"address": "127.20.0.11"})
    rack.db.commit()
    with pytest.raises(I.InfraRefused, match="another address"):
        rack.look("show version")


def test_another_key_is_another_device(rack):  # noqa: F811
    import subprocess
    rack.be("eos").tried()
    for f in ("host", "host.pub"):
        (rack.tmp / f).unlink()
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(rack.tmp / "host")], check=True)
    rack.start()
    with pytest.raises(I.InfraRefused, match="another host key"):
        rack.look("show version")


def test_it_is_never_a_way_onto_a_closed_network(rack):  # noqa: F811
    rack.be("eos").tried()
    for net, why in (({"name": "consoles", "cidrs": ["127.20.0.0/24"], "trust": "out-of-band"}, "its console"),
                     ({"name": "guests", "cidrs": ["127.20.0.0/24"], "trust": "untrusted"}, "untrusted"),
                     ({"name": "dmz", "cidrs": ["127.20.0.0/24"], "apart": True}, "not let in")):
        rack.settings.update(networks=[net])
        with pytest.raises(I.InfraRefused, match=why):
            rack.look("show version")
    rack.settings.update(networks=[{"name": "dmz", "cidrs": ["127.20.0.0/24"], "apart": True, "apollo": True}])
    assert "Arista" in rack.look("show version")


def test_only_an_admin_and_no_key_exchange_of_yesterday_unasked(rack):  # noqa: F811
    with pytest.raises(C.ConsoleRefused, match="Compare the SSH key"):
        L.save("ada", rack.id, {"port": rack.port})
    with pytest.raises(C.ConsoleRefused, match="not post-quantum is off"):
        L.save("ada", rack.id, {"port": rack.port, "host_key": rack.host_key, "classical": True})
    assert "Only an admin" in L.may("bob")
    rack.be("eos").tried()
    (rack.tmp / "extra").write_text("KexAlgorithms curve25519-sha256\n")
    rack.start()
    with pytest.raises(I.InfraRefused, match="no post-quantum key exchange"):
        rack.look("show version")
    rack.settings["consoles_old_gear"] = "ssh"
    L.save("ada", rack.id, {"port": rack.port, "apollo": "look", "classical": True})
    assert "Arista" in rack.look("show version")


def test_a_command_line_nobody_knows_is_said_and_left(rack):  # noqa: F811
    with pytest.raises(C.ConsoleRefused, match="does not know its command line"):
        rack.be("dark").tried()
    with pytest.raises(P.PlanRefused, match="not tried yet"):
        rack.card(plan())


def test_enable_is_answered_with_its_own_login_or_not_at_all(rack):  # noqa: F811
    rack.be("ios", level=">", enable="another").tried()
    got = rack.go(plan())
    assert not got["ok"] and "may look and not change" in got["text"]


def test_everything_typed_is_in_the_audit_with_who_said_yes(rack):  # noqa: F811
    rack.be("eos").tried()
    rack.go(plan())
    change = next(kw for a, kw in rack.audit if a == "line_change")
    assert change["detail"]["lines"] == ["vlan 30", "name cameras"] and change["detail"]["approved_by"] == "ada"
    assert {"line_set_up", "line_tried"} <= {a for a, _ in rack.audit}


def test_each_dialect_says_where_it_was_read(rack):  # noqa: F811
    for d in D.DIALECTS:
        assert d.source and not (d.timer and not d.timer.keep)
    assert AT


# ── over HTTP (`B2912`) ──────────────────────────────────────────────────────

def test_a_command_line_is_set_up_by_an_admin_at_a_screen(rack, monkeypatch):  # noqa: F811
    from fastapi import FastAPI, Request
    from fastapi.testclient import TestClient
    from routes import infra_routes as R
    from sqlalchemy.orm import sessionmaker
    monkeypatch.setattr(R, "SessionLocal", sessionmaker(bind=rack.db.get_bind()))

    class Auth:
        is_configured, users = True, {"ada": {"is_admin": True}, "bob": {}}

        def is_admin(self, u):
            return u == "ada"
    app = FastAPI()
    app.state.auth_manager = Auth()

    @app.middleware("http")
    async def who(request: Request, call_next):
        request.state.current_user = request.headers.get("x-user")
        request.state.api_token = request.headers.get("x-token") == "1"
        return await call_next(request)
    app.include_router(R.setup_infra_routes())
    at, ada = f"/api/infrastructure/{rack.id}/line", {"x-user": "ada"}
    with TestClient(app) as web:
        # Neither somebody else nor a program that holds an admin's token.
        for other in ({"x-user": "bob"}, {"x-user": "ada", "x-token": "1"}):
            assert web.put(at, json={"apollo": "change"}, headers=other).status_code == 403
            assert web.delete(at, headers=other).status_code == 403
            for act in ("keys", "try", "copies"):
                assert web.post(f"{at}/{act}", json={}, headers=other).status_code == 403, act
        keys = web.post(f"{at}/keys", json={"port": rack.port}, headers=ada).json()["keys"]
        assert rack.host_key in [k["key"] for k in keys] and all("SHA256:" in k["fingerprint"] for k in keys)
        kept = web.put(at, json={"port": rack.port, "host_key": rack.host_key, "apollo": "look"}, headers=ada)
        assert kept.status_code == 200, kept.text
        tried = web.post(f"{at}/try", json={}, headers=ada).json()
        cli = next(e for e in tried["entries"] if e["name"] == "Core switch")["cli"]
        assert cli["tested_at"] and cli["apollo"] == "look" and cli["timer"] == 3 and "Arista" in cli["maker"]
        assert "PRIVATE" not in json.dumps(tried)
        copies = web.post(f"{at}/copies", json={"now": True}, headers=ada).json()["copies"]
        assert len(copies) == 1 and set(copies[0]) == {"id", "at", "seen", "why", "lines"}
        whole = web.post(f"{at}/copies", json={"id": copies[0]["id"]}, headers=ada).json()
        assert "hostname core" in whole["text"] and whole["name"].startswith("Core switch 2")
        assert web.post(f"{at}/copies", json={"id": "nope"}, headers=ada).status_code == 404
        gone = web.delete(at, headers=ada).json()
        assert "cli" not in next(e for e in gone["entries"] if e["name"] == "Core switch")


# ── kept copies of a configuration (`B2916`) ─────────────────────────────────

def test_what_changed_on_it_is_told_from_a_copy_and_holds_no_secret(rack):  # noqa: F811
    from src import config_copies as K
    rack.be("ios").tried()
    ask = lambda since="last": run(P.read_one("ada", "Core switch", {"changed_since": since}, session_id="s1"))  # noqa: E731
    assert "no copy" in ask() and "line by line" in ask()
    rack.set(config={**rack.now["config"], "Vlan77": ["description lab"]}, flat=[*rack.now["flat"], "snmp-server community Wr1teAll RW"])
    said = ask()
    assert "+ interface Vlan77" in said and "+ interface Vlan77: description lab" in said and "Wr1teAll" not in said
    kept = K.listing("ada", rack.id)
    assert len(kept) == 2 and kept[0]["why"] == "asked for" and "text" not in kept[0]
    whole, _ = K.text("ada", rack.id, kept[0]["id"])
    assert "Wr1teAll" in whole and "Wr1teAll" not in K.text("ada", rack.id, kept[1]["id"])[0]
    # At rest nothing of it can be read, and nobody else's account finds it.
    from sqlalchemy import text
    stored = "".join(r[0] for r in rack.db.execute(text("select sealed from infra_config_copies")))
    assert "Vlan77" not in stored and "Wr1teAll" not in stored
    for bad in ("soon", "7 days ago", "show run"):
        with pytest.raises(I.InfraRefused, match="is a time back like 7d"):
            ask(bad)


def test_a_change_keeps_how_it_was_and_how_it_is(rack):  # noqa: F811
    from src import config_copies as K
    rack.be("eos").tried()
    assert rack.go(plan("eos"))["ok"]
    kept = K.listing("ada", rack.id)
    assert [k["why"] for k in kept] == ["after a change of Apollo’s", "before a change of Apollo’s"]
    assert "cameras" in K.text("ada", rack.id, kept[0]["id"])[0] and "cameras" not in K.text("ada", rack.id, kept[1]["id"])[0]


def test_a_copy_is_taken_each_night_where_a_person_left_that_on(rack):  # noqa: F811
    from datetime import timedelta
    from src import config_copies as K
    from src.utc_clock import utcnow_naive
    rack.be("eos").tried()
    assert run(K.night()) == 1 and run(K.night()) == 0
    later = utcnow_naive() + timedelta(days=1)
    assert run(K.night(later)) == 1 and len(K.listing("ada", rack.id)) == 1     # nothing changed: the same copy, seen again
    assert rack.entered and all(ln.split()[0] in ("terminal", "enable", "show", "exit") for ln in rack.entered), rack.entered
    rack.tried(copies=False)
    assert run(K.night(later + timedelta(days=9))) == 0
    L.forget("ada", rack.id)
    assert K.listing("ada", rack.id) == []


def test_only_the_newest_copies_stay(rack, monkeypatch):  # noqa: F811
    from src import config_copies as K
    monkeypatch.setattr(K, "KEPT", 3)
    for n in range(5):
        assert K.keep("ada", rack.id, ["hostname x", f"vlan {n}"], "asked") is True
    assert not K.keep("ada", rack.id, ["hostname x", "vlan 4"], "night")
    kept = K.listing("ada", rack.id)
    assert len(kept) == 3 and "vlan 4" in K.text("ada", rack.id, kept[0]["id"])[0]


# ── `B2911`, 2026-12-26: an undo that takes away what was there before the change

THERE = {"Ethernet1": ["description uplink"], "Ethernet5": ["description old"], "vlan 30": ["name storage"]}


@pytest.mark.parametrize("kind", ("eos", "ios", "nxos", "plain", "aoscx", "comware"))
def test_an_undo_that_would_remove_what_was_there_is_not_begun(rack, kind):  # noqa: F811
    """VLAN 30 is in use. The change renames it, and its undo would remove it whole."""
    rack.be(kind, config=THERE).tried()
    got = rack.go(plan(kind, expect="doorbells"))
    assert not got["ok"] and "was there before" in got["text"] and "name storage" in got["text"], got["text"]
    assert rack.now["config"] == THERE and rack.now["pending"] is None
    assert not [ln for ln in rack.entered if "cameras" in ln]


def test_nor_with_set_lines(rack):  # noqa: F811
    flat = ["set vlans cameras vlan-id 20", "set vlans cameras description doors"]
    rack.be("junos", flat=flat).tried()
    got = rack.go(plan("junos", expect="doorbells"))
    assert not got["ok"] and "was there before" in got["text"], got["text"]
    assert rack.now["flat"] == flat


@pytest.mark.parametrize("kind", ("eos", "nxos"))
def test_what_a_change_replaced_is_put_back_though_its_undo_forgot_it(rack, kind):  # noqa: F811
    rack.be(kind, config=THERE).tried()
    port = [{"on": "Core switch", "type": ["interface Ethernet5", "description camera"], "undo": ["interface Ethernet5", "no description camera"]}]
    got = rack.go(plan(kind, steps=port, expect="doorbells"))
    assert not got["ok"] and rack.now["config"] == THERE, (got["text"], rack.now["config"])
    assert "What was done was put back" in got["text"]


@pytest.mark.parametrize("undo, says", [
    (["no vlan 30"], "vlan 30"), (["no vlan 20,30-31"], "vlan 30"), (["default interface Eth5"], "description old"),
    (["interface Ethernet 5", "no description"], "description old"), (["interface range Ethernet4-6", "no description"], "description old"),
    (["no ntp server 192.0.2.9"], "ntp server"), (["no int Ethernet5"], "interface Ethernet5")])
def test_an_undo_is_read_against_how_it_was(undo, says):
    was = ["hostname core", "ntp server 192.0.2.9", "interface Ethernet1", "   description uplink", "interface Ethernet5", "   description old",
           "   switchport access vlan 3", "vlan 30", "   name storage"]
    assert says in (D.takes_away(D.BY_NAME["eos"], undo, was) or "")


@pytest.mark.parametrize("undo", [
    ["no vlan 3"], ["no vlan 300"], ["interface Ethernet5", "no switchport trunk allowed vlan"], ["interface Ethernet6", "no description"],
    ["interface Ethernet5", "no description", "description old"], ["interface Ethernet5", "description old"], ["no ntp server 192.0.2.90"],
    ["no vlan 30", "vlan 30", "name storage"], ["interface Ethernet50", "no description"], ["no description"]])
def test_an_undo_that_keeps_what_was_there_is_taken(undo):
    was = ["hostname core", "ntp server 192.0.2.9", "interface Ethernet5", "   description old", "   switchport access vlan 3", "vlan 30", "   name storage"]
    assert D.takes_away(D.BY_NAME["eos"], undo, was) is None
