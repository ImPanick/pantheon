# SPDX-License-Identifier: AGPL-3.0-or-later
"""Remove the messages we flagged `\\Deleted`, and no others.

A bare IMAP `EXPUNGE` removes every message in the folder that carries
`\\Deleted` (RFC 3501 6.4.3), which includes the ones another mail program
marked and left there for the person to change their mind about. Every place
that deletes or moves mail comes here instead of calling `conn.expunge()`.

`UID EXPUNGE` (UIDPLUS, RFC 4315) names the messages. A server without it is
asked which others are marked; those are unmarked for the length of the one
`EXPUNGE` and marked again after it.
"""
from __future__ import annotations

import imaplib
import logging
from typing import Iterable, Union

logger = logging.getLogger(__name__)

DELETED = "\\Deleted"


def _text(uid: Union[str, bytes, int]) -> str:
    return uid.decode() if isinstance(uid, bytes) else str(uid)


def expunge_only(conn, uids: Iterable[Union[str, bytes, int]]) -> bool:
    """Expunge `uids` from the selected folder. They are already flagged
    `\\Deleted`. False when the server would not, or when the messages somebody
    else marked could not be kept out of it: ours then stay marked, and nothing
    is removed that was not asked for."""
    ours = [_text(u) for u in uids]
    if not ours:
        return True
    named = ",".join(ours).encode()
    try:
        status, _ = conn.uid("EXPUNGE", named)
        if status == "OK":
            return True
    except imaplib.IMAP4.abort:
        raise                              # the connection is gone, not the command
    except imaplib.IMAP4.error:
        pass                               # BAD: this server has no UIDPLUS
    status, data = conn.uid("SEARCH", None, "DELETED")
    if status != "OK":
        logger.warning("Could not ask which messages are marked deleted; none were expunged")
        return False
    marked = {_text(u) for u in ((data[0] or b"").split() if data else ())}
    others = ",".join(sorted(marked - set(ours), key=int)).encode()
    if others:
        status, _ = conn.uid("STORE", others, "-FLAGS", DELETED)
        if status != "OK":
            logger.warning("Could not set aside messages marked deleted elsewhere; none were expunged")
            return False
    try:
        status, _ = conn.expunge()
    finally:
        if others:
            conn.uid("STORE", others, "+FLAGS", DELETED)
    return status == "OK"
