# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2922`. *What changed before it stopped working?* is answered from what is written down
already, and one plan can be saved as a page: what, why, on whose yes, what proved it."""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

from src import hosts as H
from src import infra as I
from src import infra_plan as P
from src import infra_record as K
from src.agent_tools import hosts_tools as HT
from src.utc_clock import utcnow_naive
from test_a_person_maps_their_infrastructure import _run, _tool, world  # noqa: F401


@pytest.fixture()
def past(world, monkeypatch):  # noqa: F811
    from core.database import InfraPlan
    db = world()
    for name in ("Loom", "Kiln"):
        I.add(db, "ada", {"name": name})
    now = utcnow_naive()

    def plan(title, state, days, steps, results, **card):
        db.add(InfraPlan(id=title.lower(), account=I.account("ada"), title=title, plan="{}", state=state, said=f"{title} said.", results=json.dumps(results),
                         card=json.dumps({"steps": steps, "checks": ["Loom is up"], "adds": [], **card}), created_at=now - timedelta(days=days), updated_at=now))
    step = {"on": "Loom", "why": "Room", "command": "journalctl --vacuum-time=7d", "undo": "", "where": "as root"}
    plan("Room", "done", 1, [step], [{"step": 1, "on": "Loom", "what": step["command"], "ok": True, "state": "done", "said": "freed 4G\nfine"},
                                     {"check": "Loom", "what": "is it up", "ok": True, "state": "done", "said": "It answers."}])
    plan("Kiln fire", "put_back", 3, [{"on": "Kiln", "command": "x", "undo": "y"}], [{"step": 1, "on": "Kiln", "what": "x", "ok": False, "state": "failed", "said": "no", "back": "done"}])
    plan("Long ago", "done", 40, [step], [])
    db.commit()
    monkeypatch.setattr(HT, "_admin", lambda owner: False)
    monkeypatch.setattr(H, "may_use", lambda owner: True)
    monkeypatch.setattr(H, "list_hosts", lambda *a, **k: [{"id": "h1", "name": "box-7"}])
    rows = [{"at": (now - timedelta(days=2)).isoformat() + "Z", "command": "systemctl restart weave", "exit_code": 0, "approved_by": "ada", "actor": "ada", "refused": False, "plan": ""},
            {"at": (now - timedelta(days=1)).isoformat() + "Z", "command": step["command"], "exit_code": 0, "approved_by": "ada", "actor": "ada", "refused": False, "plan": "room"}]
    monkeypatch.setattr(H, "history", lambda host, limit=100: rows)
    yield db
    db.close()


def test_what_changed_is_told_newest_first_and_once(past):
    said = K.history("ada").splitlines()
    assert "last 14 days" in said[0] and len(said) == 4, said
    assert "Room, on Loom: done. Room said." in said[1] and "`systemctl restart weave` on “box-7”: exit 0. Approved by ada" in said[2]
    assert "Kiln fire, on Kiln: put back" in said[3]
    assert "Long ago" in K.history("ada", days=60)
    only = K.history("ada", "kiln")
    assert "Kiln fire" in only and "Room" not in only and "weave" not in only
    assert "changed nothing" in K.history("ada", "Kiln", days=1) and "changed_since" in K.history("ada", "Kiln", days=1)
    assert "changed nothing" in K.history("bob") or "weave" in K.history("bob")     # another person's plans are never here
    assert "Room" not in K.history("bob")
    with pytest.raises(I.InfraRefused, match="not the name"):
        K.history("ada", "Lathe")


def test_what_somebody_else_ran_is_told_to_who_may_and_without_what_it_kept(past, monkeypatch):
    at = (utcnow_naive() - timedelta(hours=1)).isoformat() + "Z"

    def ran(command, plan=""):
        return {"at": at, "command": command, "exit_code": 0, "approved_by": "bob", "actor": "bob", "refused": False, "plan": plan}
    rows = [ran("journalctl --vacuum-time=7d"), ran("uptime", "a plan of bob's"), ran("mysqldump -u root --password=Hunter2xyz x"), ran("curl -u admin:" + "Hunter2xyz http://10.0.0.1/"),
            ran("mysql -u root -pHunter2xyz -e x")]
    monkeypatch.setattr(H, "history", lambda host, limit=100: rows)
    said = K.history("ada")
    assert "journalctl" in said and "uptime" in said, "the same words as a step of ada's plan, and another person's plan: both happened"
    assert "Hunter2" not in said and "admin:••••" in said and "Approved by bob" in said
    monkeypatch.setattr(H, "may_use", lambda owner: False)
    assert "bob" not in K.history("ada") and "Room, on Loom" in K.history("ada")


def test_one_plan_is_a_page_that_says_who_what_and_how_it_was_proved(past):
    page = K.one(past, "ada", "room")
    assert page["name"].endswith(" Room.md") and page["text"].startswith("# Room\n")
    for has in ("**State:** done", "approved by:** ada", "1. **Loom**: Room", "Do: `journalctl --vacuum-time=7d` (as root)", "Way back: none was given",
                "What became of it: done. freed 4G fine", "- Loom, is it up: good. It answers."):
        assert has in page["text"], has
    gone = K.one(past, "ada", "kiln fire")["text"]
    assert "**State:** put back" in gone and "Put back: done" in gone and "did not get as far as its checks: Loom is up" in gone
    with pytest.raises(I.InfraRefused, match="not there"):
        K.one(past, "bob", "room")


def test_apollo_asks_it_by_the_words_people_use(past):
    from src.tool_capabilities import capabilities_for_action
    from src.agent_tools.infra_tools import parse_args
    for word in ("history", "changes", "recent"):
        assert parse_args({"action": word})[0]["action"] == "history"
    from src.tool_capabilities import ToolEffect
    assert capabilities_for_action("infra", {"action": "history"}).effects == {ToolEffect.READ_PRIVATE}
    assert P.STATES and set(K.STATE) == set(P.STATES)
