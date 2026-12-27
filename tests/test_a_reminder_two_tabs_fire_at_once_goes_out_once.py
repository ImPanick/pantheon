# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every open tab fires a reminder when it comes due, and so does the
background scanner. However many ask at once, one mail goes out; and two
reminders sent side by side each keep the receipt that says so.
"""
import asyncio

import core.database as cdb
from routes.note import note_routes
from src.builtin_actions import TaskNoop
from tests.test_note_ping_delivery_retry import reminders  # noqa: F401


def _slow_mail(monkeypatch, r):
    """The mail server takes a moment, and says when it has been reached."""
    reached, go_on = asyncio.Event(), asyncio.Event()

    async def config(func, *a, **kw):
        reached.set()
        await go_on.wait()
        return func(*a, **kw)
    monkeypatch.setattr(note_routes.asyncio, "to_thread", config)
    r.settings["reminder_channel"] = "email"
    return reached, go_on


async def test_two_tabs_and_the_scanner_send_one_mail(reminders, monkeypatch):  # noqa: F811
    r = reminders
    reached, go_on = _slow_mail(monkeypatch, r)

    def fire():
        return note_routes.dispatch_reminder(title="Call the plumber", note_body="", note_id="note-1",
                                             owner="alice", queue_browser=False)
    asks = [asyncio.create_task(fire()), asyncio.create_task(fire()), asyncio.create_task(r.scan())]
    await asyncio.wait_for(reached.wait(), 5)
    await asyncio.sleep(0.05)
    go_on.set()
    first, second, scan = await asyncio.gather(*asks, return_exceptions=True)

    assert r.mail == [["alice@home.test"]], "each of them sent the mail"
    assert [bool(x.get("email_sent")) for x in (first, second)].count(True) + (
        0 if isinstance(scan, TaskNoop) else 1) == 1
    assert note_routes._dispatching == {}


async def test_two_reminders_sent_side_by_side_keep_both_receipts(reminders, monkeypatch):  # noqa: F811
    r = reminders
    r.path.write_text("{\"other\": {\"at\": \"2026-01-01T00:00:00+00:00\", \"channel\": \"email\"}}")
    reached, go_on = _slow_mail(monkeypatch, r)
    with r.factory() as db:
        db.add(cdb.Note(id="note-2", owner="alice", title="Water the plants",
                        due_date=r.now.isoformat()))
        db.commit()
    asks = [asyncio.create_task(note_routes.dispatch_reminder(
        title=n, note_body="", note_id=n, owner="alice")) for n in ("note-1", "note-2")]
    await asyncio.wait_for(reached.wait(), 5)
    await asyncio.sleep(0.05)
    go_on.set()
    await asyncio.gather(*asks)
    assert {"note-1", "note-2"} <= set(r.receipts())
