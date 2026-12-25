# SPDX-License-Identifier: AGPL-3.0-or-later
"""A scheduled mail being sent when Pantheon stops is not forgotten.

The poller marks a row `sending` before it sends. A stop in that moment (a
kill, a power cut) left it `sending`: never sent, never failed, and in no
list. The next poll now lists it as failed, saying it may have gone, and does
not send it again by itself. A row that is being sent right now is left alone,
and cancelling one says it is too late instead of answering that it worked.
"""
import sqlite3
from datetime import timedelta

import pytest

from src.utc_clock import utcnow_naive


def _endpoint(router, path, method):
    return next(r.endpoint for r in router.routes
                if r.path == path and method in getattr(r, "methods", set()))


@pytest.fixture
def mail_db(tmp_path, monkeypatch):
    import routes.email_helpers as helpers
    import routes.email_pollers as pollers
    import routes.email_routes as routes

    path = tmp_path / "scheduled_emails.db"
    for module in (helpers, pollers, routes):
        monkeypatch.setattr(module, "SCHEDULED_DB", path)
    helpers._init_scheduled_db()
    sent = []
    monkeypatch.setattr(pollers, "_send_smtp_message", lambda *a, **k: sent.append(a))

    def add(sid, status, claimed=None):
        with sqlite3.connect(path) as conn:
            conn.execute(
                "INSERT INTO scheduled_emails (id, to_addr, subject, body, attachments, send_at,"
                " created_at, status, account_id, owner) VALUES (?, 'b@example.com', 's', 'b', '[]',"
                " '2000-01-01T00:00:00', '1999-12-31T00:00:00', ?, 'acct', 'alice')", (sid, status))
            if claimed is not None:
                conn.execute("UPDATE scheduled_emails SET claimed_at=? WHERE id=?",
                             (claimed.isoformat(), sid))

    def status(sid):
        with sqlite3.connect(path) as conn:
            row = conn.execute("SELECT status FROM scheduled_emails WHERE id=?", (sid,)).fetchone()
        return row and row[0]

    router = routes.setup_email_routes()
    return type("Mail", (), dict(
        add=staticmethod(add), status=staticmethod(status), sent=sent,
        poll=staticmethod(pollers._scheduled_poll_once),
        listed=staticmethod(_endpoint(router, "/api/email/scheduled", "GET")),
        cancel=staticmethod(_endpoint(router, "/api/email/scheduled/{sid}", "DELETE"))))


@pytest.mark.asyncio
async def test_a_mail_a_stop_cut_off_is_listed_as_failed_and_not_sent_again(mail_db):
    mail_db.add("before-the-upgrade", "sending")
    mail_db.poll()

    rows = (await mail_db.listed(owner="alice"))["scheduled"]
    assert [r["id"] for r in rows] == ["before-the-upgrade"]
    assert rows[0]["status"] == "failed" and "may or may not have gone" in rows[0]["error"]
    assert mail_db.sent == []
    # and it can be taken off the list
    assert (await mail_db.cancel("before-the-upgrade", owner="alice"))["success"] is True
    assert mail_db.status("before-the-upgrade") is None


@pytest.mark.asyncio
async def test_a_mail_being_sent_now_is_left_alone_and_cannot_be_cancelled(mail_db):
    now = utcnow_naive()
    mail_db.add("now", "sending", claimed=now - timedelta(seconds=20))
    mail_db.add("long-ago", "sending", claimed=now - timedelta(hours=2))
    mail_db.poll()

    assert mail_db.status("now") == "sending"
    assert mail_db.status("long-ago") == "failed"
    said = await mail_db.cancel("now", owner="alice")
    assert said["success"] is False and "Too late" in said["error"]
    # another person is told nothing about it
    assert (await mail_db.cancel("now", owner="bob")) == {"success": True}
