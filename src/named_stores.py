# SPDX-License-Identifier: AGPL-3.0-or-later
"""The stores beside the database that file a person's things under their name.

`src/account_data.py` finds, erases and exports what one person owns, and
`routes/auth_routes.py` moves it when an account is renamed. Both knew the
database, `memory.json`, uploads, skills, research and preferences. These are
the rest, each filed under the username or a folder named from it: service
connections with their keys, the browsers a person's notifications go to, mail
waiting to be sent and what was read from their mail, packages and groups of
skills, servers sent to an admin, their own agents, Apollo's goal leads and
their projects folder.

A store missing from this table stays where it is when its person goes, and is
the next account's of that name. Add a new one here and it is held, erased and
moved with the others.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, NamedTuple, Optional, Tuple

from core.shared_store import holding as hold_file

logger = logging.getLogger(__name__)


class _JsonStore(NamedTuple):
    """A file held with `hold_file` by its own module and here, for a read, a
    change and a write: no thread or other copy of Pantheon writes in between."""
    label: str
    path: str
    lists: Tuple[str, ...]       # the keys whose lists hold the rows; () when the file is one list
    word: Optional[str] = None   # a second field spelled from the name (`_owner_word`)


def _json_stores() -> List[_JsonStore]:
    from services.memory import skill_collections
    from src import integrations, web_push, workstation_mcp
    from src.constants import SKILLS_DIR
    return [
        _JsonStore("service connections", integrations.DATA_FILE, ()),
        _JsonStore("notification devices", web_push.SUBSCRIPTIONS_FILE, ("subscriptions",)),
        _JsonStore("skill groups", os.path.join(SKILLS_DIR, skill_collections.COLLECTIONS_FILENAME),
                   ("packages", "groups", "replaced")),
        _JsonStore("servers sent to an admin", workstation_mcp._sent_path(), (), "owner_word"),
    ]


def _owned_by(row: Any, keys: List[str]) -> bool:
    return isinstance(row, dict) and str(row.get("owner") or "").strip().lower() in keys


def _read(store: _JsonStore) -> Any:
    """The file as it is on disk: a sealed key in it stays sealed."""
    try:
        with open(store.path, encoding="utf-8") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return None


def _lists(store: _JsonStore, data: Any) -> Iterator[list]:
    if not store.lists:
        if isinstance(data, list):
            yield data
        return
    for key in store.lists:
        rows = data.get(key) if isinstance(data, dict) else None
        if isinstance(rows, list):
            yield rows


def _write(store: _JsonStore, data: Any) -> None:
    from core.atomic_io import atomic_write_json
    mode = os.stat(store.path).st_mode & 0o777
    atomic_write_json(store.path, data, indent=2, preserve_unreadable=True)
    try:
        os.chmod(store.path, mode)
    except OSError as e:
        logger.debug("mode of %s kept as written: %s", store.path, e)


def _mail_tables(conn) -> List[str]:
    out = []
    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        if any(c[1] == "owner" for c in conn.execute(f'PRAGMA table_info("{name}")').fetchall()):
            out.append(name)
    return out


def _mail_db():
    """The mail database, or None before anything was ever kept in it."""
    from routes.email_helpers import SCHEDULED_DB
    return sqlite3.connect(str(SCHEDULED_DB), timeout=30) if os.path.isfile(str(SCHEDULED_DB)) else None


def _folders(key: str) -> List[Tuple[str, str]]:
    from src.agents.catalogue import own_root
    from src.apollo.goal_lead import root as goal_leads_root
    from src.tool_execution import projects_root
    return [("agents", own_root(key)), ("goal leads", goal_leads_root(key)),
            ("projects folder", projects_root(key, create=False))]


def _staged_for_mail(key: str) -> List[str]:
    """Where each file this person staged for a mail says whose it is."""
    from routes.email_helpers import COMPOSE_UPLOADS_DIR
    found = []
    for path in COMPOSE_UPLOADS_DIR.glob("*.owner"):
        try:
            if path.read_text(encoding="utf-8").strip().lower() == key:
                found.append(str(path))
        except OSError as e:
            logger.debug("%s could not be read: %s", path, e)
    return found


def _reminders_file(key: str) -> str:
    """What was noted of the reminders sent to this person
    (`src.builtin_actions.action_ping_notes`)."""
    from src.constants import DATA_DIR
    word = "".join(c if (c.isalnum() or c in "-_.@") else "_" for c in key)
    return os.path.join(DATA_DIR, f"note_pings_{word}.json")


def mail_folders(key: str, account_ids: Iterable[str]) -> List[str]:
    """The folders the files of this person's mail are taken out into. Their
    names are digests, so the accounts say which are theirs."""
    from routes.email_helpers import ATTACHMENTS_DIR
    from src.mail_attachment_paths import attachment_scope_dir
    return [str(attachment_scope_dir(ATTACHMENTS_DIR, "-", "-", owner=key, account_id=a).parent)
            for a in ["", *account_ids]]


def move_mail_folders(old: str, new: str, account_ids: Iterable[str]) -> None:
    ids = list(account_ids)
    for was, now in zip(mail_folders(old, ids), mail_folders(new, ids)):
        try:
            if os.path.isdir(was) and not os.path.exists(now):
                os.rename(was, now)
        except OSError as e:
            logger.warning("Failed to move the files of %s's mail to %s: %s", old, new, e)


def _holds_something(folder: str) -> bool:
    return any(files for _r, _d, files in os.walk(folder))


def holding(keys: List[str]) -> List[str]:
    """The labels of the stores that hold something filed under *keys*. One
    that can't be read is named too: unknown is not empty."""
    found: List[str] = []
    for store in _json_stores():
        try:
            data = _read(store)
        except (OSError, ValueError):
            found.append(f"{store.label} (could not be checked)")
            continue
        if any(_owned_by(r, keys) for rows in _lists(store, data) for r in rows):
            found.append(store.label)
    try:
        conn = _mail_db()
        if conn is not None:
            marks = ",".join("?" * len(keys))
            try:
                if any(conn.execute(f'SELECT 1 FROM "{t}" WHERE lower(owner) IN ({marks}) LIMIT 1', keys).fetchone()
                       for t in _mail_tables(conn)):
                    found.append("mail")
            finally:
                conn.close()
    except sqlite3.Error:
        found.append("mail (could not be checked)")
    for key in keys:
        found.extend(label for label, folder in _folders(key)
                     if label not in found and _holds_something(folder))
        if _staged_for_mail(key):
            found.append("files staged for a mail")
        if os.path.exists(_reminders_file(key)):
            found.append("reminders sent")
    return found


def erase(keys: List[str]) -> Dict[str, int]:
    """Remove everything these stores file under *keys*: `{label: count}`.
    One that fails is logged and still named by `holding`."""
    out: Dict[str, int] = {}
    for store in _json_stores():
        try:
            with hold_file(store.path):
                data, n = _read(store), 0
                for rows in _lists(store, data):
                    kept = [r for r in rows if not _owned_by(r, keys)]
                    n += len(rows) - len(kept)
                    rows[:] = kept
                if n:
                    _write(store, data)
                    out[store.label] = n
        except Exception as e:  # noqa: BLE001
            logger.warning("Erasing %s for %s failed: %s", store.label, keys, e)
    try:
        conn = _mail_db()
        if conn is not None:
            marks = ",".join("?" * len(keys))
            try:
                with conn:
                    n = sum(conn.execute(f'DELETE FROM "{t}" WHERE lower(owner) IN ({marks})', keys).rowcount
                            for t in _mail_tables(conn))
            finally:
                conn.close()
            if n:
                out["mail"] = n
    except sqlite3.Error as e:
        logger.warning("Erasing mail for %s failed: %s", keys, e)
    for key in keys:
        from routes.email_helpers import drop_compose_upload, staged_beside
        for marker in _staged_for_mail(key):
            try:
                drop_compose_upload(staged_beside(marker))
                out["files staged for a mail"] = out.get("files staged for a mail", 0) + 1
            except OSError as e:
                logger.warning("Could not remove a file %s staged for a mail: %s", key, e)
        try:
            os.remove(_reminders_file(key))
        except FileNotFoundError:
            pass    # none was ever sent
        except OSError as e:
            logger.warning("Could not remove what was noted of %s's reminders: %s", key, e)
        for label, folder in _folders(key):
            if not os.path.isdir(folder):
                continue
            n = sum(len(files) for _r, _d, files in os.walk(folder))
            try:
                shutil.rmtree(folder)
            except OSError as e:
                logger.warning("Could not remove the %s of %s: %s", label, key, e)
                continue
            if n:
                out[label] = out.get(label, 0) + n
    return out


def rename(old: str, new: str) -> None:
    """Everything these stores file under *old* is *new*'s, best effort: a
    store that fails is logged, still holds the old name, and the rest move."""
    from src.workstation_client import enabled as workstation_enabled
    from src.workstation_mcp import _owner_word
    for store in _json_stores():
        try:
            with hold_file(store.path):
                data, moved = _read(store), 0
                for rows in _lists(store, data):
                    for row in rows:
                        if _owned_by(row, [old]):
                            row["owner"] = new
                            if store.word and store.word in row:
                                row[store.word] = _owner_word(new)
                            moved += 1
                if moved:
                    _write(store, data)
        except Exception as e:  # noqa: BLE001
            logger.warning("Failed to move %s from %s to %s: %s", store.label, old, new, e)
    try:
        conn = _mail_db()
        if conn is not None:
            try:
                with conn:
                    for t in _mail_tables(conn):
                        conn.execute(f'UPDATE OR REPLACE "{t}" SET owner = ? WHERE lower(owner) = ?', (new, old))
            finally:
                conn.close()
    except sqlite3.Error as e:
        logger.warning("Failed to move mail from %s to %s: %s", old, new, e)
    try:
        for marker in _staged_for_mail(old):
            Path(marker).write_text(new, encoding="utf-8")
        if os.path.exists(_reminders_file(old)):
            os.replace(_reminders_file(old), _reminders_file(new))
    except OSError as e:
        logger.warning("Failed to move the files %s staged for mail, or their reminders, to %s: %s", old, new, e)
    for (label, was), (_, now) in zip(_folders(old), _folders(new)):
        if label == "projects folder" and workstation_enabled():
            continue    # it belongs to the old workstation account, as the home does
        try:
            if os.path.isdir(was) and not _holds_something(now):
                shutil.rmtree(now, ignore_errors=True)
                os.makedirs(os.path.dirname(now), exist_ok=True)
                os.rename(was, now)
        except OSError as e:
            logger.warning("Failed to move the %s of %s to %s: %s", label, old, new, e)


__all__ = ["erase", "holding", "mail_folders", "move_mail_folders", "rename"]
