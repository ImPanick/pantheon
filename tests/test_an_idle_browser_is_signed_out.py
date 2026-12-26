# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2740`: a session nobody is at ends.

A session lasted seven days whatever happened at the keyboard, so a browser
left open in a shared room was signed in all week. An admin sets how long one
may sit untouched (a day until they do, 15 minutes and up from the menu, 0 for
never). Only the person counts: a tab left open keeps asking for the chat list
and its polls keep nothing alive. The seven days are still the most.
"""
import json
import time

import pytest

from tests.helpers.gated_app import gated_app_probe
from tests.helpers.signed_in import ADMIN, MEMBER, people

DAY = 24 * 60


class Clock:
    def __init__(self, monkeypatch):
        import core.auth
        self.now = time.time()
        real = time

        class T:
            def __getattr__(self, name):
                return getattr(real, name)
        fake = T()
        fake.time = lambda: self.now
        monkeypatch.setattr(core.auth, "time", fake)

    def pass_minutes(self, n):
        self.now += n * 60


@pytest.fixture
def clock(monkeypatch):
    return Clock(monkeypatch)


def _again(tmp_path):
    from core.auth import AuthManager
    return AuthManager(auth_path=str(tmp_path / "auth.json"))


def test_a_day_untouched_ends_a_session_on_a_new_install(tmp_path, clock):
    auth = people(tmp_path)
    assert auth.session_idle_minutes == DAY and auth.policy()["session_idle_minutes"] == DAY
    token = auth.tokens[ADMIN]
    clock.pass_minutes(DAY - 1)
    assert auth.get_username_for_token(token) == ADMIN
    clock.pass_minutes(2)
    assert auth.get_username_for_token(token) is None
    assert auth.touch_session(token) is None   # over is over: a press does not bring it back
    assert auth.revoke_token(token) is None


def test_asking_for_things_keeps_nothing_alive_and_a_person_does(tmp_path, clock):
    auth = people(tmp_path)
    auth.session_idle_minutes = 15
    polling, working = auth.tokens[ADMIN], auth.tokens[MEMBER]
    for _ in range(20):
        clock.pass_minutes(1)
        auth.get_username_for_token(polling), auth.validate_token(polling)   # a tab left open
        assert auth.touch_session(working) == 15 * 60
    assert auth.get_username_for_token(polling) is None
    assert auth.get_username_for_token(working) == MEMBER


def test_seven_days_is_still_the_most(tmp_path, clock):
    auth = people(tmp_path)
    auth.session_idle_minutes = 0
    token = auth.tokens[ADMIN]
    for _ in range(6 * 24):
        clock.pass_minutes(60)
        assert auth.touch_session(token) == 0
    clock.pass_minutes(25 * 60)
    assert auth.touch_session(token) is None and auth.get_username_for_token(token) is None


def test_a_session_from_before_this_starts_its_clock_at_the_upgrade(tmp_path, clock):
    auth = people(tmp_path)
    token = auth.tokens[ADMIN]
    held = json.loads((tmp_path / "sessions.json").read_text())
    for row in held.values():
        row.pop("last_active")
    (tmp_path / "sessions.json").write_text(json.dumps(held))
    clock.pass_minutes(3 * DAY)     # last used three days ago, before the upgrade
    after = _again(tmp_path)
    assert after.get_username_for_token(token) == ADMIN
    # And a restart is not a person: the clock it started is the one it keeps.
    clock.pass_minutes(DAY - 5)
    after = _again(tmp_path)
    clock.pass_minutes(10)
    assert after.get_username_for_token(token) is None


def test_a_press_is_not_a_write_every_time(tmp_path, clock, monkeypatch):
    auth = people(tmp_path)
    auth.session_idle_minutes = 60
    token = auth.tokens[ADMIN]
    writes = []
    save = auth._save_sessions
    monkeypatch.setattr(auth, "_save_sessions", lambda *a, **k: (writes.append(1), save(*a, **k)))
    for _ in range(60):
        clock.pass_minutes(1)
        auth.touch_session(token)
    assert len(writes) <= 11
    # What was written is recent enough that a restart signs nobody out who was here.
    assert _again(tmp_path).get_username_for_token(token) == ADMIN


def test_a_shorter_limit_signs_out_nobody_by_being_set(tmp_path, clock):
    auth = people(tmp_path)
    clock.pass_minutes(120)
    auth.session_idle_minutes = 15
    assert auth.get_username_for_token(auth.tokens[MEMBER]) == MEMBER
    clock.pass_minutes(16)
    assert auth.get_username_for_token(auth.tokens[MEMBER]) is None


@pytest.mark.parametrize("bad", [1, 4, -1, 7 * DAY + 1, True, 1.5, "60", None])
def test_only_a_sensible_limit_is_kept(tmp_path, bad):
    auth = people(tmp_path)
    with pytest.raises(ValueError):
        auth.session_idle_minutes = bad
    assert auth.session_idle_minutes == DAY


def test_the_real_app_asks_the_admin_and_answers_the_page(tmp_path):
    """The switch needs an admin, a person and their password; the page's own
    beat needs a session; a poll is not a beat; a token has no idle limit."""
    out = gated_app_probe(tmp_path, '''
        from tests.helpers.signed_in import PASSWORD
        ask = lambda who, **body: client(who).put("/api/auth/session-idle", json=body)
        RESULT["stranger"] = ask(None, minutes=15, password=PASSWORD).status_code
        RESULT["member"] = ask(MEMBER, minutes=15, password=PASSWORD).status_code
        RESULT["wrong_password"] = ask(ADMIN, minutes=15, password="nope").status_code
        RESULT["silly"] = ask(ADMIN, minutes=2, password=PASSWORD).status_code
        RESULT["before"] = client(ADMIN).get("/api/auth/policy").json()["session_idle_minutes"]
        RESULT["set"] = ask(ADMIN, minutes=15, password=PASSWORD).json()
        RESULT["status"] = client(MEMBER).get("/api/auth/status").json()["session_idle_minutes"]
        RESULT["beat"] = client(MEMBER).post("/api/auth/activity").json()
        RESULT["no_beat"] = client(None).post("/api/auth/activity").status_code
        tok = client(ADMIN).post("/api/tokens", data={"name": "script", "scopes": "chat"}).json()["token"]
        import core.auth, time as real
        class T:
            def __getattr__(self, n): return getattr(real, n)
        later = T(); later.time = lambda: real.time() + 16 * 60
        core.auth.time = later
        RESULT["after_page"] = client(MEMBER).get("/api/sessions").status_code
        RESULT["after_beat"] = client(MEMBER).post("/api/auth/activity").status_code
        RESULT["after_token"] = client(None).get("/api/companion/ping",
            headers={"Authorization": "Bearer " + tok}).status_code
    ''')
    assert (out["stranger"], out["member"], out["wrong_password"], out["silly"]) == (401, 403, 403, 400)
    assert out["before"] == DAY and out["set"] == {"ok": True, "minutes": 15} and out["status"] == 15
    assert out["beat"] == {"ok": True, "idle_seconds": 900} and out["no_beat"] == 401
    assert out["after_page"] == 401 and out["after_beat"] == 401 and out["after_token"] == 200
