# SPDX-License-Identifier: AGPL-3.0-or-later
"""`@name` in anything people write to each other, read one way everywhere.

`B2555`. Team collaboration plan, phase 4. A card comment and a design note
each take `@ada`; this module is the one reader of that, so a mention means
the same thing in every box. `static/js/mentions.js` offers names from the
people directory as one is typed, and fills in the username, which is what
is matched here: exactly, as accounts are named (lower case), never a display
name, which two people may share.

A name counts only when it is an account now and that person can already
open the thing it was written on (`can_open`); anyone else named is simply
not told, so a mention never reveals a board or a design to someone it was
not shared with.
"""

from __future__ import annotations

import re
from typing import Callable, List, Optional

from src.owner_ids import account_id_of

#: `@` at the start or after a space or punctuation, not inside a word or an
#: address (`ada@example.com` names nobody).
MENTION = re.compile(r"(?<![\w@.])@([a-z0-9][a-z0-9._-]{0,63})", re.IGNORECASE)
MENTIONS_MAX = 20


def names_in(text: Optional[str]) -> List[str]:
    """Every `@name` in the text, in order, once each, lower case, without a
    sentence's closing full stop."""
    out: List[str] = []
    for m in MENTION.finditer(str(text or "")):
        name = m.group(1).lower().rstrip("._-")
        if name and name not in out:
            out.append(name)
    return out[:MENTIONS_MAX]


def mentioned(text: Optional[str], *, can_open: Callable[[str], bool]) -> List[str]:
    """The account ids of the people named who can open what it was written on."""
    ids: List[str] = []
    for name in names_in(text):
        account_id = account_id_of(name)
        if account_id and account_id not in ids and can_open(name):
            ids.append(account_id)
    return ids
