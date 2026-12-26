# SPDX-License-Identifier: AGPL-3.0-or-later
"""`send_email` and `reply_to_email` take a time to send at.

Mail the assistant writes waits for the person while `agent_email_confirm` is
on. One written for later keeps its time on the card, and approving it puts it
in the scheduled queue for that time; with the setting off it is scheduled as
the person's own is. Driven through the server's own `call_tool`, the routes
the card presses, and the poller.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import mcp_servers.email_server as es
from src.mail_schedule import WHEN_APPROVED
from src.utc_clock import utcnow_naive


@pytest.fixture
def mail(tmp_path, monkeypatch):
    import routes.email_helpers as helpers
    import routes.email_pollers as pollers
    import routes.email_routes as email_routes
    import src.constants as constants
    db = tmp_path / "scheduled_emails.db"
    for module in (helpers, email_routes, pollers):
        monkeypatch.setattr(module, "SCHEDULED_DB", db)
    monkeypatch.setattr(constants, "SCHEDULED_EMAILS_DB", str(db))
    monkeypatch.setattr(es, "APP_DB", str(tmp_path / "missing-app.db"))
    monkeypatch.setattr(es, "_read_agent_email_confirm_setting", lambda: Mail.asks)
    helpers._init_scheduled_db()
    routes = {(r.path, m): r.endpoint for r in email_routes.setup_email_routes().routes
              for m in (getattr(r, "methods", None) or ())}

    class Mail:
        asks = True

        @staticmethod
        async def tool(name="send_email", **args):
            out = await es.call_tool(name, {"to": "x@example.test", "subject": "Report", "body": "Here it is.",
                                            "_pantheon_owner": "alice", **args})
            return out[0].text

        @staticmethod
        async def pending():
            return (await routes["/api/email/pending", "GET"](owner="alice"))["pending"]

        @staticmethod
        async def approve(sid):
            assert (await routes["/api/email/pending/{sid}/approve", "POST"](sid=sid, owner="alice"))["success"]

        @staticmethod
        def row():
            conn = sqlite3.connect(db)
            try:
                return conn.execute("SELECT status, send_at, owner FROM scheduled_emails").fetchone()
            finally:
                conn.close()

        @staticmethod
        def due(monkeypatch, at):
            """What the poller sends when the clock reads *at*."""
            sent = []
            monkeypatch.setattr(pollers, "utcnow_naive", lambda: at)
            monkeypatch.setattr(pollers, "_get_email_config", lambda *a, **k: {"from_address": "alice@example.test"})
            monkeypatch.setattr(pollers, "_send_smtp_message", lambda cfg, frm, to, raw: sent.extend(to))
            pollers._scheduled_poll_once()
            return sent
    return Mail


def _tomorrow():
    return datetime.now(timezone(timedelta(hours=-9))).replace(microsecond=0) + timedelta(days=1)


@pytest.mark.asyncio
async def test_a_held_mail_keeps_its_time_and_goes_then_once_approved(mail, monkeypatch):
    at = _tomorrow()
    utc = at.astimezone(timezone.utc).replace(tzinfo=None)
    said = await mail.tool(send_at=at.isoformat())
    assert said.startswith("Draft staged for approval") and f"goes at {utc.isoformat()}Z" in said
    assert mail.due(monkeypatch, utc + timedelta(days=1)) == [], "never before the person approves"
    [card] = await mail.pending()
    assert card["send_at"] == utc.isoformat()
    await mail.approve(card["id"])
    assert mail.row() == ("pending", utc.isoformat(), "alice")
    assert mail.due(monkeypatch, utc - timedelta(minutes=1)) == []
    assert mail.due(monkeypatch, utc + timedelta(minutes=1)) == ["x@example.test"]


@pytest.mark.asyncio
async def test_one_with_no_time_goes_when_it_is_approved(mail):
    said = await mail.tool()
    assert "goes at" not in said
    [card] = await mail.pending()
    assert card["send_at"] is None and mail.row()[1] == WHEN_APPROVED
    await mail.approve(card["id"])
    assert mail.row()[1] <= utcnow_naive().isoformat()


@pytest.mark.asyncio
async def test_one_approved_after_its_time_goes_then(mail, monkeypatch):
    import routes.email_routes as email_routes
    await mail.tool(send_at=_tomorrow().isoformat())
    late = utcnow_naive() + timedelta(days=3)
    monkeypatch.setattr(email_routes, "utcnow_naive", lambda: late)
    [card] = await mail.pending()
    await mail.approve(card["id"])
    assert mail.row()[:2] == ("pending", late.isoformat())


@pytest.mark.asyncio
async def test_with_the_check_off_it_is_scheduled(mail):
    mail.asks = False
    said = await mail.tool(send_at=_tomorrow().isoformat())
    assert said.startswith("Scheduled the email to x@example.test") and "Email window" in said
    assert mail.row()[0] == "pending" and await mail.pending() == []


@pytest.mark.asyncio
@pytest.mark.parametrize("when,why", [
    ("2999-01-31T09:00:00", "UTC offset"), ("2020-01-31T09:00:00-05:00", "in the future"),
    ("tomorrow at 9", "ISO8601")])
async def test_a_time_that_cannot_be_kept_is_refused_and_nothing_is_written(mail, when, why):
    said = await mail.tool(send_at=when)
    assert said.startswith("Error:") and why in said
    assert mail.row() is None


@pytest.mark.asyncio
async def test_a_reply_takes_a_time_too_and_says_it_waits(mail, monkeypatch):
    class Imap:
        def select(self, *a, **k):
            return "OK", []

        def uid(self, *a):
            return "OK", [(b"1", b"From: Bo <bo@example.test>\r\nSubject: Hello\r\nMessage-ID: <m@x>\r\n\r\nHi")]

        def logout(self):
            pass
    monkeypatch.setattr(es, "_imap_connect", lambda account=None: Imap())
    monkeypatch.setattr(es, "_set_flag", lambda *a, **k: None)
    at = _tomorrow()
    said = await mail.tool("reply_to_email", uid="7", send_at=at.isoformat())
    assert said.startswith("Draft staged for approval") and "goes at" in said
    [card] = await mail.pending()
    assert card["to_addr"] == "bo@example.test" and card["send_at"]
