# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who owns a shareable thing, by the account's permanent id (`B2551`).

Team collaboration plan, phase 0 (the owner, 2026-12-11: *"This is good.
Let's pass back and execute."*). Every row is filed under its owner's
username, and a username can change, be erased and, once nothing is left under
it, be taken by someone else. Sharing between people (grants, groups, the
resolver of phase 3) needs a key that never moves, so each table that can be
shared now carries `owner_id` beside `owner`: the account's UUID
(`core.auth.AuthManager.account_id`, `B2450`). A share carries `invitee_id`
beside `invitee` the same way.

Three parts:

* **the columns** are added at start by `core.database._migrate_add_owner_ids`,
  on SQLite and Postgres alike, after a copy of the SQLite file is retired
  (`B2453`), and stamped on every new row by a before-flush hook there; with
  no copy they are added empty and nothing is filled that start;
* **the backfill** (`backfill`) fills each empty id from the name it sits
  beside, once the app's accounts are loaded, and leaves a row whose name has
  no account empty: a held name (`B2450`) has no account, so nothing is given
  to anyone;
* **the check** (`owns`, `owned`) reads the id first. A row with an id belongs
  to that account whatever its name says; a row with none yet is checked by
  name, as before.

`clear` undoes the backfill (every id back to empty), and the code then reads
names exactly as it did before this phase; the columns are nullable, so code
from before it reads the tables as it always did.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Iterable, Optional

logger = logging.getLogger(__name__)

#: The tables that can be shared, each with `owner_id` beside `owner`.
SHAREABLE = ("sessions", "documents", "document_templates", "notes", "workflows",
             "boards", "apollo_spaces", "design_shares", "design_notes")

#: `(table, name column, id column)` for every id this phase fills.
ID_COLUMNS = tuple((t, "owner", "owner_id") for t in SHAREABLE) + (
    ("design_shares", "invitee", "invitee_id"),
)


def _manager():
    """The app's accounts, or None where no app registered them (a script, a
    test without accounts): ids are then neither stamped nor read, and names
    decide, as before this phase."""
    try:
        from core import auth
        return getattr(auth, "_SHARED_AUTH_MANAGER", None)
    except Exception:  # noqa: BLE001
        return None


def account_id_of(username: Optional[str]) -> Optional[str]:
    """The permanent id of the account named exactly *username* now, or None."""
    manager = _manager()
    if manager is None or not username or username not in (manager.users or {}):
        return None
    try:
        return manager.account_id(username)
    except Exception:  # noqa: BLE001
        return None


class RunsFor:
    """The account a piece of work started for. The work carries the name it
    began with; an account that has since been closed or renamed is not the one
    that name leads to now, even when somebody else has it."""

    def __init__(self, username: Optional[str]) -> None:
        self.username = username
        self.account_id = account_id_of(username)

    def ended(self) -> Optional[str]:
        """Why the work stops here, in a sentence, or None while the account it
        started for is still the one of that name."""
        if self.account_id is None or account_id_of(self.username) == self.account_id:
            return None
        manager = _manager()
        if any(manager.account_id(name) == self.account_id for name in list(manager.users or {})):
            return ("Your account's name changed while this was running, so it stopped here. "
                    "Ask again and it carries on under your new name.")
        return "The account this was running for is closed, so it stopped here."


def owns(row: Any, username: Optional[str], *, name_column: str = "owner",
         id_column: str = "owner_id") -> bool:
    """Whether *username* is the person this row is filed under: by its id
    when it has one, else by name."""
    if row is None or not username:
        return False
    rid = getattr(row, id_column, None)
    if rid and _manager() is not None:
        return rid == account_id_of(username)
    return getattr(row, name_column, None) == username


def owned(model: Any, username: Optional[str], *, name_column: str = "owner",
          id_column: str = "owner_id"):
    """The SQL condition for rows of *model* filed under *username*: its id
    where a row has one, its name where it has none yet."""
    from sqlalchemy import and_, false, or_
    if not username:
        return false()
    by_name = getattr(model, name_column) == username
    if _manager() is None:
        return by_name                  # no accounts: no id is read, as `_manager` says
    id_col = getattr(model, id_column)
    aid = account_id_of(username)
    unstamped = and_(id_col.is_(None), by_name)
    return or_(id_col == aid, unstamped) if aid else unstamped


def stamp(session: Any) -> None:
    """Before a flush: every new row of a shareable table gets the id of the
    account its name belongs to, when it has none (`core.database`'s hook)."""
    if _manager() is None:
        return
    for obj in list(getattr(session, "new", ()) or ()):
        table = getattr(type(obj), "__tablename__", None)
        if table not in SHAREABLE:
            continue
        for t, name_col, id_col in ID_COLUMNS:
            if t != table or getattr(obj, id_col, None):
                continue
            aid = account_id_of(getattr(obj, name_col, None))
            if aid:
                setattr(obj, id_col, aid)


def _untouched(table) -> Dict[str, Any]:
    """Every column that changes itself on an update (`updated_at`,
    `last_accessed`) set to what it is: filing a row under an id is not an
    edit, and must not move it up a list sorted by when it last changed."""
    return {c.name: c for c in table.c if c.onupdate is not None or c.server_onupdate is not None}


def _tables(bind) -> Dict[str, Any]:
    from sqlalchemy import inspect
    from core.database import Base
    present = set(inspect(bind).get_table_names())
    return {t: Base.metadata.tables[t] for t in SHAREABLE
            if t in present and t in Base.metadata.tables}


def backfill(bind=None, manager: Any = None) -> Dict[str, int]:
    """Fill every empty id from the name beside it, where that name is an
    account now. Answers `{"table.column": rows filled}`. Idempotent: a row with
    an id keeps it, so a second run fills only what was written without one."""
    from sqlalchemy import select, update
    from core.database import engine
    bind = bind or engine
    manager = manager or _manager()
    if manager is None:
        return {}
    filled: Dict[str, int] = {}
    tables = _tables(bind)
    with bind.begin() as conn:
        for table_name, name_col, id_col in ID_COLUMNS:
            table = tables.get(table_name)
            if table is None or id_col not in table.c:
                continue
            names = conn.execute(select(table.c[name_col]).distinct()
                                 .where(table.c[id_col].is_(None))
                                 .where(table.c[name_col].isnot(None))).scalars().all()
            for name in names:
                # The name exactly as an account has it: a row filed under
                # "Bob" was never bob's, and is not made his here.
                aid = manager.account_id(name) if name in (manager.users or {}) else None
                if not aid:
                    continue
                n = conn.execute(update(table)
                                 .where(table.c[id_col].is_(None))
                                 .where(table.c[name_col] == name)
                                 .values({**_untouched(table), id_col: aid})).rowcount or 0
                if n:
                    key = f"{table_name}.{id_col}"
                    filled[key] = filled.get(key, 0) + n
    if filled:
        logger.info("Filed shareable rows under account ids: %s",
                    ", ".join(f"{k} {v}" for k, v in sorted(filled.items())))
    return filled


def clear(bind=None) -> Dict[str, int]:
    """The rollback: every id this phase filled goes back to empty, so names
    decide again. Answers `{"table.column": rows cleared}`."""
    from sqlalchemy import update
    from core.database import engine
    bind = bind or engine
    cleared: Dict[str, int] = {}
    tables = _tables(bind)
    with bind.begin() as conn:
        for table_name, _, id_col in ID_COLUMNS:
            table = tables.get(table_name)
            if table is None or id_col not in table.c:
                continue
            n = conn.execute(update(table).where(table.c[id_col].isnot(None))
                             .values({**_untouched(table), id_col: None})).rowcount or 0
            if n:
                cleared[f"{table_name}.{id_col}"] = n
    return cleared


#: Why this start fills no ids, when the database copy that must come first
#: could not be made (`core.database._migrate_add_owner_ids`); else None.
BACKFILL_HELD: Optional[str] = None


def backfill_at_start(manager: Any) -> None:
    """The app's start: fill what is empty, and say so if it can't. A failure
    leaves the ids empty, which is how names decided before, so it is logged
    and the start goes on. With no copy of the database this start, nothing
    is filled."""
    if BACKFILL_HELD:
        logger.error("Shareable rows are checked by name this start: no copy of the "
                     "database could be retired first (%s).", BACKFILL_HELD)
        return
    try:
        backfill(manager=manager)
    except Exception as e:  # noqa: BLE001 — names still decide
        logger.error("Could not file shareable rows under account ids this start; "
                     "they are checked by name until the next one: %s", e)


def main(argv: Optional[Iterable[str]] = None) -> int:
    """`python -m src.owner_ids --clear` empties every id (the rollback);
    `--backfill` fills them from `data/auth.json` now."""
    import argparse
    parser = argparse.ArgumentParser(prog="python -m src.owner_ids")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--clear", action="store_true", help="empty every owner and invitee id")
    group.add_argument("--backfill", action="store_true", help="fill empty ids from the accounts")
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.clear:
        print(clear())
        return 0
    from core.auth import AuthManager
    print(backfill(manager=AuthManager()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
