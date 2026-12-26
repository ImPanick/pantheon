# SPDX-License-Identifier: AGPL-3.0-or-later
"""Autopilot's limits hold when two alerts, or an alert and a person, meet.

One fix at a time on a host, and so many an hour: two runs that ask at the
same moment do not both get the slot. And a host a person turns off while a
fix on another host of the window is ending stays off.
"""
import json
import threading

from sqlalchemy import event

import core.database as cdb
from src import host_autopilot as AP
from tests.test_autopilot_runs_a_hosts_playbooks_while_you_are_away import (  # noqa: F401
    _on, _play, world,
)


def test_two_alerts_at_once_get_one_fix_on_a_host(world):  # noqa: F811
    _on(world)
    got, main = {}, threading.get_ident()

    @event.listens_for(cdb.SessionLocal.kw["bind"], "before_cursor_execute")
    def _another_asks(conn, cursor, statement, *_):
        if (statement.startswith("INSERT INTO host_autopilot_actions")
                and threading.get_ident() == main and "other" not in got):
            got["other"] = threading.Thread(
                target=lambda: got.__setitem__("second", AP.claim("ada", _play(), run_key="alert-2")))
            got["other"].start()
            got["other"].join(0.5)

    first = AP.claim("ada", _play(), run_key="alert-1")
    got["other"].join(10)
    assert first is not None and got["second"] is None, "two fixes run on one host at once"


def test_a_host_turned_off_while_a_fix_elsewhere_ends_stays_off(world, monkeypatch):  # noqa: F811
    view = _on(world, hosts=[world.host["id"], world.other["id"]])
    held = AP.claim("ada", _play(), run_key="alert-1")
    real, done, main = AP._json, [], threading.get_ident()

    def _json(raw, default):
        value = real(raw, default)
        if default == {} and threading.get_ident() == main and not done:
            done.append(True)               # `finish` has read what the window keeps
            other = threading.Thread(target=AP.set_host, args=(
                view["id"], world.other["id"], False, "ada"), kwargs={"admin": False})
            other.start()
            other.join(10)
        return value
    monkeypatch.setattr(AP, "_json", _json)
    AP.finish(held, outcome="unverified")

    assert done
    with cdb.SessionLocal() as db:
        state = json.loads(db.get(cdb.HostAutopilotWindow, view["id"]).state)
    assert state[world.other["id"]]["halted"] == "turned off by ada"
    assert state[world.host["id"]]["halted"] == "its check did not pass"
    assert AP.claim("ada", _play(host="nas", params={"service": "smbd"}), run_key="alert-2") is None
