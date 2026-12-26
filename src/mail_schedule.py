# SPDX-License-Identifier: AGPL-3.0-or-later
"""When a mail goes: one reading of `send_at` for every door that takes one.

The Email window's *Schedule*, and the assistant's `send_email` and
`reply_to_email`, all write `scheduled_emails.send_at`, which the poller
compares as text with a naive UTC timestamp.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from src.utc_clock import utcnow_naive

#: A draft with no time chosen: held for the person, and sent when they approve.
WHEN_APPROVED = "9999-12-31T00:00:00"


def stored_send_time(send_at: Any, *, offset_required: bool = False) -> str:
    """*send_at* as it is stored, or `ValueError` with the sentence saying what
    is wrong with it. *offset_required* is for a caller whose clock is not
    known: a time with no offset would be read as UTC and go at another hour."""
    try:
        at = datetime.fromisoformat(str(send_at).strip().replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("send_at must be ISO8601") from None
    if at.tzinfo:
        at = at.astimezone(timezone.utc).replace(tzinfo=None)
    elif offset_required:
        raise ValueError("send_at needs the person's UTC offset, as in 2030-01-31T09:00:00-05:00")
    if at < utcnow_naive():
        raise ValueError("send_at must be in the future")
    return at.isoformat()


__all__ = ["WHEN_APPROVED", "stored_send_time"]
