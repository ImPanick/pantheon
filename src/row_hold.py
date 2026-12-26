# SPDX-License-Identifier: AGPL-3.0-or-later
"""Taking a row before deciding on what it says.

A save that asks "is this still what the editor opened?" and then writes has a
gap between the two. Two people whose editors save at the same moment both get
a yes, and the second write takes the first one's words with it. `take` closes
the gap: whoever comes second waits, then reads what the first one wrote.
"""
from __future__ import annotations


def take(db, row, *read: str) -> None:
    """Hold `row` until this session commits, rolls back or closes, and read
    the columns named in `read` again. A row lock where the database has them,
    the file's write lock on SQLite. Nothing in the row changes. A row not
    saved yet, or a stand-in for one, is nobody else's to change."""
    from sqlalchemy import inspect
    state = inspect(row, raiseerr=False)
    if state is None or not getattr(state, "persistent", False):
        return
    table = type(row).__table__
    # `updated_at` named, so its on-update default doesn't move it.
    still = {"updated_at": table.c.updated_at} if "updated_at" in table.c else {"id": table.c.id}
    db.connection().execute(table.update().where(table.c.id == row.id).values(still))
    db.refresh(row, attribute_names=list(read) or None)


__all__ = ["take"]
