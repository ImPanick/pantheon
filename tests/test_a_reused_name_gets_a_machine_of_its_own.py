# SPDX-License-Identifier: AGPL-3.0-or-later
"""A person's workstation account, machine, phone and folders are one person's:
the next account of the same name is given others, and no two accounts share a
digest. Everybody else keeps what they have."""
import json

import pytest

from src.workstation_access import account_of
from tests.helpers.signed_in import PASSWORD, signed_in
from workstation import protocol as P


@pytest.fixture
def people(monkeypatch, tmp_path):
    return signed_in(monkeypatch, tmp_path, members=("amara", "bo"))


def _folders(name):
    from src.agents.catalogue import own_root
    from src.apollo.goal_lead import root
    from src.tool_execution import projects_root
    return {own_root(name), root(name), projects_root(name, create=False)}


def test_a_first_account_is_named_as_it_always_was(people):
    for name in ("ada", "amara", "bo"):
        assert account_of(name) == P.account_name(name)
        assert "machine" not in people.users[name]


def test_the_next_account_of_a_name_shares_nothing_with_the_one_before(people):
    seen, folders = {account_of("amara")}, _folders("amara")
    for _ in range(3):
        assert people.delete_user("amara", "ada")
        assert account_of("amara") in seen, "what is left is still found by the name, to erase"
        assert people.create_user("amara", PASSWORD)
        assert account_of("amara") not in seen
        assert P.ACCOUNT_RE.match(account_of("amara"))
        assert not _folders("amara") & folders
        seen.add(account_of("amara"))
        folders |= _folders("amara")
    assert account_of("bo") == P.account_name("bo")


def test_it_is_kept_across_a_restart_and_goes_along_on_a_rename(people):
    from core.auth import AuthManager
    assert people.delete_user("amara", "ada") and people.create_user("amara", PASSWORD)
    mine = people.machine_of("amara")
    assert people.rename_user("amara", "amy", "ada")
    assert people.machine_of("amy") == mine
    assert AuthManager(auth_path=people.auth_path).machine_of("amy") == mine
    assert people.create_user("amara", PASSWORD)
    assert people.machine_of("amara") not in (mine, "amara")


def test_a_renamed_person_who_takes_their_name_back_has_their_machine_again(people):
    was = account_of("amara")
    assert people.rename_user("amara", "amy", "ada") and account_of("amy") != was
    assert people.rename_user("bo", "beau", "ada")
    assert people.rename_user("beau", "amara", "ada")
    theirs = account_of("amara")
    assert theirs != was, "somebody else took the name, not the machine"
    assert people.rename_user("amara", "bo", "ada") and account_of("bo") == P.account_name("bo")
    assert people.rename_user("amy", "amara", "ada") and account_of("amara") == was


def test_a_rename_taken_back_leads_to_the_machine_they_had(people):
    """Through a name somebody else had before, and any number of times."""
    was = account_of("amara")
    assert people.delete_user("bo", "ada")
    assert people.rename_user("amara", "bo", "ada")
    between = account_of("bo")
    assert between not in (was, P.account_name("bo"))
    for _ in range(2):
        assert people.rename_user("bo", "amara", "ada") and account_of("amara") == was
        assert "machine" not in people.users["amara"]
        assert account_of("bo") == between, "what they had there is still found, to erase"
        assert people.rename_user("amara", "bo", "ada") and account_of("bo") == between
    assert people.rename_user("bo", "amara", "ada") and people.rename_user("amara", "zed", "ada")
    assert account_of("zed") not in (was, between) and account_of("amara") == was


def test_another_process_names_the_same_machine_as_the_app(people, monkeypatch):
    """An MCP server's relay runs beside the app and reaches a person's machine."""
    from core import auth
    assert people.delete_user("amara", "ada") and people.create_user("amara", PASSWORD)
    in_app = {n: account_of(n) for n in ("ada", "amara", "bo")}
    assert in_app["amara"] != P.account_name("amara")
    monkeypatch.setattr(auth, "_SHARED_AUTH_MANAGER", None)
    monkeypatch.setattr(auth, "DEFAULT_AUTH_PATH", people.auth_path)
    assert {n: account_of(n) for n in in_app} == in_app
    assert people.delete_user("bo", "ada") and people.create_user("bo", PASSWORD)
    assert account_of("bo") == P.account_name(people.machine_of("bo")) != in_app["bo"]


def test_names_deleted_before_machines_were_named_are_not_handed_theirs(people):
    people.record_deleted_account("cleo", "an-old-id", erased=True, left=[])
    assert people.create_user("cleo", PASSWORD)
    assert account_of("cleo") != P.account_name("cleo")


def test_two_names_never_share_a_digest(people, monkeypatch):
    real = P.account_name

    def short(owner):       # every plain four-letter name collides
        return "pw-same-00000000" if len(owner or "") == 4 else real(owner)
    monkeypatch.setattr(P, "account_name", short)
    monkeypatch.setattr("src.workstation_client.account_for", short)
    assert people.create_user("mina", PASSWORD) and people.create_user("nils", PASSWORD)
    assert account_of("mina") == "pw-same-00000000"
    assert account_of("nils") not in ("pw-same-00000000", real("nils"))
    assert json.load(open(people.auth_path))["users"]["nils"]["machine"].startswith("nils-")


# ── and what the earlier person had is erased where it is kept ──────────────

def test_every_system_and_the_phone_are_reset_with_the_account(people, monkeypatch):
    from src import account_data, phone_runtime, workstation_client as wc
    asked, down = [], set()

    class _Client:
        def __init__(self, where):
            self.where = where

        async def reset(self, account):
            asked.append((self.where, account))
            if self.where in down:
                raise wc.WorkstationError("unavailable", "It is not running.")
    monkeypatch.setattr(wc, "enabled", lambda: True)
    monkeypatch.setattr(wc, "systems_offered", lambda: ["ubuntu", "fedora"])
    monkeypatch.setattr(wc, "from_settings", lambda system="ubuntu": _Client(system))
    monkeypatch.setattr(phone_runtime, "configured", lambda: True)
    monkeypatch.setattr(phone_runtime, "host_client", lambda: _Client("phone"))
    account_data._erase_phone("bo")
    assert account_data._reset_workstation_home("bo") is True
    assert asked == [(w, account_of("bo")) for w in ("phone", "ubuntu", "fedora")]

    down.update({"fedora", "phone"})
    account_data._erase_phone("bo")
    assert account_data._reset_workstation_home("bo") is True
    assert account_data._reset_workstation_home("bo", picked="fedora") is False


def test_a_reset_phone_keeps_nothing_and_leaves_the_others(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from workstation.native_android import host as H, server as S
    host = H.Host.__new__(H.Host)
    host.root, host.phones, host.lock = tmp_path, {}, S.threading.RLock()
    own = tmp_path / "registered"
    host.config = {"profiles": {"pw-op-00000000": {"home": str(own)}}}
    said = []
    accounts = ("pw-amara-00000001", "pw-bo-00000002", "pw-op-00000000")
    for account in accounts:
        host.home(account).mkdir(parents=True)
        (host.home(account) / "userdata.img").write_text(account)
        host.phones[account] = SimpleNamespace(retire=lambda a=account: said.append(("retired", a)),
                                               stop=lambda a=account: said.append(("stopped", a)))
    station = S.Station(host, "t" * 40)
    station._holders[accounts[0]] = {"holder": "person"}
    station.reset(accounts[0])
    assert said == [("retired", accounts[0]), ("stopped", accounts[0])]
    assert not host.home(accounts[0]).parent.exists() and accounts[0] not in host.phones
    assert accounts[0] not in station._holders
    station.reset(accounts[2])
    assert (own / "userdata.img").exists(), "an operator's own profile stays theirs"
    assert (host.home(accounts[1]) / "userdata.img").read_text() == accounts[1]
