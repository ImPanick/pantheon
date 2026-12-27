# SPDX-License-Identifier: AGPL-3.0-or-later
"""Everything one person owns, found, erased or exported in one place (`B2450`).

Data in Pantheon is filed under the owner's username: a column on most tables,
an `account` on a few, an `owner` field in the JSON stores and a folder name
for personal uploads. Deleting a person used to remove the account row and
their tokens and leave all of that where it was, so a new account made later
with the same name walked straight into it.

Three things live here:

* `name_has_data` says which stores still hold something under a name, so a
  name with a deleted person's data on it is never handed out again.
* `erase_owner` removes everything filed under one or more owner keys and
  answers what it couldn't remove.
* `export_owner` writes everything one person owns into a zip they can
  download, which is the GDPR Article 15 and 20 copy (`G3`).

The owner key is still the username. Moving every row onto the account's
permanent id is the next phase; until then a deleted person's data is erased
under their name, and the name stays held while anything is left under it.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import tempfile
import time
import zipfile
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger(__name__)

#: How a store that could not be read is named: unknown, not known to hold.
_UNCHECKED = "(could not be checked)"

#: Tables whose person column is `account` rather than `owner`. `ledger_entries`
#: has an `account` too, but that one is a bank account, not a person.
ACCOUNT_TABLES = ("person_networks", "host_long_jobs", "infra_entries", "infra_changes", "infra_plans", "infra_consoles",
                  "infra_command_lines", "infra_config_copies", "infra_rehearsals", "infra_zones", "git_identities", "git_credentials",
                  "design_systems", "vault_keys", "vault_items")

#: Rows that are about the person but kept when they are erased: the
#: hash-chained label audit (`src/events.py`), whose owner is part of each
#: row's hash and whose retention is the label's, not the person's.
KEPT_EVENT_KINDS = ("label_audit",)

#: `B2745`. Rows an erase takes the person out of rather than deletes: the
#: sign-in trail is a hash chain, and a row taken from its middle would read
#: as tampering. What is left has no name and no detail, and a later row says
#: it was erased (`src/audit_chain.erase_person`).
BLANKED_EVENT_KINDS = ("auth",)

#: `B2550`. Columns that name a person on a row filed under someone else: a
#: card, comment or feed entry on another person's board, a note on another
#: person's design, a comment on another person's document. `(table, column, erase, exported)`: an erase writes
#: `FORMER_MEMBER` over a contribution and keeps its words (the owner,
#: 2026-12-11: *"Nothing they commented on or contributed is deleted"*) and
#: clears an assignment; the export carries what the person wrote. A rename
#: moves all of them. Shares are grants filed by account id (`B2554`), so a
#: rename leaves them be and an erase revokes them (`src.access.forget_account`).
PERSON_REFERENCES = (
    ("board_card_comments", "author", "former", True),
    ("board_cards", "created_by", "former", True),
    ("design_notes", "author", "former", True),
    ("document_comments", "author", "former", True),   # `B2557`: a comment on a shared document
    ("board_card_events", "actor", "former", False),
    ("board_cards", "assignee", "clear", False),
    ("host_long_jobs", "stopped_by", "former", False),   # `B3063`: who pressed Stop on a job of another
)

#: What a deleted person's words are shown under. Account names are stored in
#: lower case, so no account can ever be named this.
FORMER_MEMBER = "Former member"

#: Columns never written into an export: hashes, sealed blobs, wrapped keys and
#: credentials. The person gets told each one was left out.
_SECRET_COLUMN = re.compile(
    r"(^|_)(password|passwd|secret|token|hash|sealed|wrapped|api_key|private_key|"
    r"cipher|ciphertext|nonce|embedding|key_material)(_|$)", re.IGNORECASE)


def _keys(owner_keys: Iterable[str]) -> List[str]:
    out: List[str] = []
    for key in owner_keys:
        key = str(key or "").strip().lower()
        if key and key not in out:
            out.append(key)
    return out


def _account_keys(owner_keys: List[str]) -> List[str]:
    """The `account` spellings of these owners (`workstation_access.account_of`)."""
    out = list(owner_keys)
    try:
        from src.workstation_access import account_of
        for key in owner_keys:
            spelled = str(account_of(key) or "").strip().lower()
            if spelled and spelled not in out:
                out.append(spelled)
    except Exception as e:  # noqa: BLE001 — the plain names are still checked
        logger.debug("account spelling unavailable: %s", e)
    return out


def _person_tables():
    """`(table, column)` for every table that files rows under a person."""
    from core.database import Base
    out = []
    for table in Base.metadata.sorted_tables:
        cols = {c.name for c in table.columns}
        if "owner" in cols:
            out.append((table, "owner"))
        if table.name in ACCOUNT_TABLES and "account" in cols:
            out.append((table, "account"))
        if table.name == "email_account_owner_locks" and "owner_key" in cols:
            out.append((table, "owner_key"))
    return out


def _reference_columns():
    """`(table, column)` for each of `PERSON_REFERENCES`."""
    from core.database import Base
    tables = Base.metadata.tables
    return [(tables[t], c) for t, c, _, _ in PERSON_REFERENCES if t in tables]


def rename_references(db, old: str, new: str) -> None:
    """`B2550`. Every column that names *old* on a row filed under someone
    else names *new*, in the caller's transaction: membership, assignment,
    authorship and the feed's actor. `move_owner_rows` calls it beside the
    owner columns, so a rename moves all of them or none. Shares need nothing:
    a grant names the account by id (`B2554`)."""
    from sqlalchemy import func
    old, new = (old or "").strip().lower(), (new or "").strip().lower()
    if not old or not new or old == new:
        return
    for model, column in _reference_models():
        attr = getattr(model, column)
        (db.query(model).filter(func.lower(attr) == old)
         .update({column: new}, synchronize_session=False))
    # And the tables filed under `account` rather than `owner`: a vault, a map
    # of machines, networks, git sign-ins and design systems stay their
    # person's. Each spelling moves to the same spelling of the new name.
    from core.database import Base
    from src.workstation_access import account_of
    spellings = ((old, new), (account_of(old), account_of(new)))
    for mapper in Base.registry.mappers:
        model = mapper.class_
        if getattr(model, "__tablename__", None) not in ACCOUNT_TABLES:
            continue
        for spelled, becomes in spellings:
            (db.query(model).filter(func.lower(model.account) == spelled.lower())
             .update({"account": becomes}, synchronize_session=False))
    from src.zones import renamed
    renamed(db, old, new)


def _reference_models():
    """`(model, column)` for each of `PERSON_REFERENCES`, by table name."""
    from core.database import Base
    by_table = {}
    for mapper in Base.registry.mappers:
        table = getattr(mapper.class_, "__tablename__", None)
        if table:
            by_table[table] = mapper.class_
    return [(by_table[t], c) for t, c, _, _ in PERSON_REFERENCES if t in by_table]


def _match(table, column, keys):
    from sqlalchemy import func
    clause = func.lower(table.c[column]).in_(keys)
    if table.name == "events" and "kind" in table.c:
        clause = clause & ~table.c.kind.in_(KEPT_EVENT_KINDS)
    return clause


# ── what is still there ─────────────────────────────────────────────────────

def name_has_data(username: str, *, app_state: Any = None) -> List[str]:
    """The stores that still hold something filed under *username*. Empty
    when a new account could take the name without inheriting anything."""
    keys = _keys([username])
    if not keys:
        return []
    found: List[str] = []
    try:
        from sqlalchemy import select
        from core.database import SessionLocal
        db = SessionLocal()
        try:
            for table, column in _person_tables():
                ks = _account_keys(keys) if column == "account" else keys
                hit = db.execute(select(table.c[column]).where(_match(table, column, ks)).limit(1)).first()
                if hit is not None:
                    found.append(f"{table.name}")
            for table, column in _reference_columns():
                hit = db.execute(select(table.c[column]).where(_match(table, column, keys)).limit(1)).first()
                if hit is not None and table.name not in found:
                    found.append(table.name)
        finally:
            db.close()
    except Exception as e:  # noqa: BLE001 — unknown is not empty
        logger.warning("Could not check the database for %r's data: %s", username, e)
        found.append("database (could not be checked)")
    found.extend(_file_stores_holding(keys, app_state))
    return found


def _owned_json_rows(path: str, keys: List[str]) -> int:
    try:
        with open(path, encoding="utf-8") as fh:
            rows = json.load(fh)
    except (OSError, ValueError):
        return 0
    if not isinstance(rows, list):
        return 0
    return sum(1 for r in rows if isinstance(r, dict) and str(r.get("owner") or "").strip().lower() in keys)


def _memory_file_ids(keys: List[str]) -> List[str]:
    from src.constants import MEMORY_FILE
    try:
        with open(MEMORY_FILE, encoding="utf-8") as fh:
            rows = json.load(fh)
    except (OSError, ValueError):
        return []
    return [str(r["id"]) for r in rows if isinstance(r, dict) and r.get("id")
            and str(r.get("owner") or "").strip().lower() in keys] if isinstance(rows, list) else []


def _research_files(keys: List[str]) -> List[Path]:
    from src.constants import DEEP_RESEARCH_DIR
    out = []
    root = Path(DEEP_RESEARCH_DIR)
    if root.is_dir():
        for p in root.glob("*.json"):
            try:
                d = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(d, dict) and str(d.get("owner") or "").strip().lower() in keys:
                out.append(p)
    return out


_OWNER_LINE = re.compile(r"(?m)^owner:\s*(.+?)\s*$")


def _skill_dirs(keys: List[str]) -> List[Path]:
    from src.constants import SKILLS_DIR
    out = []
    root = Path(SKILLS_DIR)
    if root.is_dir():
        for p in root.rglob("SKILL.md"):
            try:
                m = _OWNER_LINE.search(p.read_text(encoding="utf-8"))
            except OSError:
                continue
            if m and m.group(1).strip().strip("'\"").lower() in keys:
                out.append(p.parent)
    return out


def _upload_rows(app_state: Any, keys: List[str]) -> Dict[str, Dict[str, Any]]:
    handler = getattr(app_state, "upload_handler", None)
    loader = getattr(handler, "_load_upload_index", None)
    if not callable(loader):
        return {}
    if _upload_index_never_written(handler):
        return {}
    try:
        index = loader(fail_on_error=True)
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"upload index unreadable: {e}") from e
    return {k: v for k, v in index.items()
            if isinstance(v, dict) and str(v.get("owner") or "").strip().lower() in keys}


def _upload_index_never_written(handler: Any) -> bool:
    """True when no upload index exists at all, live or backup: nobody has
    uploaded anything, so there is nothing of anyone's to find. A missing live
    index beside a backup is not this; that one stays unknown."""
    upload_dir = getattr(handler, "upload_dir", None)
    if not upload_dir:
        return False
    live = os.path.join(upload_dir, "uploads.json")
    return not os.path.exists(live) and not os.path.exists(live + ".bak")


def _personal_folders(app_state: Any, keys: List[str]) -> list:
    """Each folder these owners' knowledge uploads are in, with which files
    in it are theirs (`routes.personal_routes.personal_upload_folders`)."""
    from routes.personal_routes import personal_upload_folders
    pdm, rag = _knowledge(app_state)
    return [f for key in keys
            for f in personal_upload_folders(key, personal_docs_manager=pdm, rag_manager=rag)]


def _knowledge(app_state: Any) -> tuple:
    pdm = getattr(app_state, "personal_docs_manager", None)
    return pdm, getattr(pdm, "rag_manager", None)


def _untold_uploads(app_state: Any, keys: List[str]) -> List[str]:
    """What an erase left of the knowledge uploads because it may be somebody
    else's, in words an admin can act on."""
    out = []
    for f in _personal_folders(app_state, keys):
        if f.untold:
            n = len(f.untold)
            out.append(f"{n} personal knowledge upload{'' if n == 1 else 's'} "
                       f"that may be {' or '.join(f.sharers)}'s")
    return out


def _prefs_keys(keys: List[str]) -> List[str]:
    try:
        from routes.prefs_routes import _load as load_prefs
        users = (load_prefs() or {}).get("_users")
    except Exception:  # noqa: BLE001
        return []
    if not isinstance(users, dict):
        return []
    return [k for k in users if str(k).strip().lower() in keys]


def _file_stores_holding(keys: List[str], app_state: Any) -> List[str]:
    from src.constants import MEMORY_FILE
    found = []
    if _owned_json_rows(MEMORY_FILE, keys):
        found.append("memory.json")
    if _research_files(keys):
        found.append("deep research reports")
    if _skill_dirs(keys):
        found.append("skills")
    try:
        if _upload_rows(app_state, keys):
            found.append("uploads")
    except RuntimeError:
        found.append("uploads (could not be checked)")
    folders = _personal_folders(app_state, keys)
    if any(f.files for f in folders):
        found.append("personal knowledge uploads")
    elif any(f.untold for f in folders) and not getattr(_knowledge(app_state)[1], "healthy", False):
        found.append("personal knowledge uploads (could not be checked)")
    if _prefs_keys(keys):
        found.append("preferences")
    from src.named_stores import holding
    found.extend(holding(keys))
    return found


# ── erase ───────────────────────────────────────────────────────────────────

def erase_owner(app_state: Any, owner_keys: Iterable[str], *,
                workstation_owner: Optional[str] = None) -> Dict[str, Any]:
    """Erase everything filed under *owner_keys*. Answers
    `{"erased": {store: count}, "left": [store, ...]}`; `left` names each
    store that still holds something, which is what keeps a name held.

    Chats go through the session manager's own delete, so their messages,
    pictures, tags, label keys, compartments and search index go with them.
    *workstation_owner* is the name whose workstation home is reset, when a
    workstation is set up."""
    keys = _keys(owner_keys)
    erased: Dict[str, int] = {}
    left: List[str] = []
    if not keys:
        return {"erased": erased, "left": left}

    picked = None
    if workstation_owner:
        from src.workstation_access import system_choice
        picked = system_choice(workstation_owner)   # read before their preferences go

    # Chats first, through the thorough delete.
    try:
        from core.database import SessionLocal, Session as DbSession
        from sqlalchemy import func
        db = SessionLocal()
        try:
            ids = [r[0] for r in db.query(DbSession.id).filter(func.lower(DbSession.owner).in_(keys)).all()]
        finally:
            db.close()
        sm = getattr(app_state, "session_manager", None)
        done = 0
        if sm is not None and callable(getattr(sm, "delete_session", None)):
            for sid in ids:
                if sm.delete_session(sid):
                    done += 1
        erased["chats"] = done
    except Exception as e:  # noqa: BLE001
        logger.warning("Erasing chats for %s failed: %s", keys, e)

    # Memories leave the vector index before their rows go.
    try:
        from core.database import SessionLocal, Memory
        from sqlalchemy import func
        db = SessionLocal()
        try:
            mids = [r[0] for r in db.query(Memory.id).filter(func.lower(Memory.owner).in_(keys)).all()]
        finally:
            db.close()
        mids += _memory_file_ids(keys)
        if mids:
            from src.memory_vector import get_memory_vector_store
            store = get_memory_vector_store()
            if store is not None:
                for mid in mids:
                    try:
                        store.remove(str(mid))
                    except Exception:  # noqa: BLE001 — the row goes regardless
                        pass
    except Exception as e:  # noqa: BLE001
        logger.info("Memory vector cleanup skipped for %s: %s", keys, e)

    # Gallery files, then every row.
    try:
        from core.database import SessionLocal, GalleryImage
        from sqlalchemy import func
        from src.session_image_cleanup import _generated_image_path_for_cleanup
        db = SessionLocal()
        try:
            names = [r[0] for r in db.query(GalleryImage.filename).filter(func.lower(GalleryImage.owner).in_(keys)).all()]
        finally:
            db.close()
        for name in names:
            path = _generated_image_path_for_cleanup(name) if name else None
            if path and path.exists():
                try:
                    path.unlink()
                except OSError as e:
                    logger.warning("Could not remove gallery file %s: %s", name, e)
    except Exception as e:  # noqa: BLE001
        logger.info("Gallery file cleanup skipped for %s: %s", keys, e)

    # Before the rows that say which mail accounts were theirs.
    n = _erase_files_from_mail(keys)
    if n:
        erased["files from their mail"] = n
    erased.update(_erase_rows(keys))
    erased.update(_erase_files(app_state, keys))

    if workstation_owner:
        _erase_phone(workstation_owner)
        result = _reset_workstation_home(workstation_owner, picked=picked)
        if result is False:
            left.append("workstation home")
        elif result:
            erased["workstation home"] = 1

    invalidator = getattr(app_state, "invalidate_token_cache", None)
    if callable(invalidator):
        try:
            invalidator()
        except Exception:  # noqa: BLE001
            pass

    for key in keys:
        for store in name_has_data(key, app_state=app_state):
            if store not in left:
                left.append(store)
    left.extend(_untold_uploads(app_state, keys))
    return {"erased": {k: v for k, v in erased.items() if v}, "left": left}


def mail_accounts_of(name: str) -> List[str]:
    from core.database import EmailAccount, SessionLocal
    from sqlalchemy import func
    db = SessionLocal()
    try:
        return [r[0] for r in db.query(EmailAccount.id).filter(func.lower(EmailAccount.owner) == name).all()]
    finally:
        db.close()


def _erase_files_from_mail(keys: List[str]) -> int:
    from src.named_stores import mail_folders
    n = 0
    for key in keys:
        try:
            for folder in mail_folders(key, mail_accounts_of(key)):
                if os.path.isdir(folder):
                    n += sum(len(files) for _r, _d, files in os.walk(folder))
                    shutil.rmtree(folder)
        except Exception as e:  # noqa: BLE001
            logger.warning("Erasing the files of %s's mail failed: %s", key, e)
    return n


def _erase_rows(keys: List[str]) -> Dict[str, int]:
    """Every person-filed row, children before parents, in one transaction."""
    from sqlalchemy import delete, func, select, update
    from core.database import Base, SessionLocal, CalendarCal, CalendarEvent
    out: Dict[str, int] = {}
    db = SessionLocal()
    try:
        # `B2550`: what they wrote on someone else's board or design stays,
        # under "Former member"; what was theirs to do there is nobody's.
        # Their shares go with their account id (`B2554`, `forget_account`).
        for table, column, how, _ in PERSON_REFERENCES:
            if table not in Base.metadata.tables:
                continue
            t = Base.metadata.tables[table]
            value = FORMER_MEMBER if how == "former" else None
            db.execute(update(t).where(_match(t, column, keys)).values({column: value}))
        db.flush()
        cal_ids = select(CalendarCal.id).where(func.lower(CalendarCal.owner).in_(keys))
        n = db.execute(delete(CalendarEvent).where(CalendarEvent.calendar_id.in_(cal_ids))).rowcount or 0
        if n:
            out["calendar_events"] = n
        # Reverse dependency order, so a child table empties before its parent.
        for table, column in reversed(_person_tables()):
            ks = _account_keys(keys) if column == "account" else keys
            clause = _match(table, column, ks)
            if table.name == "events":
                clause = clause & ~table.c.kind.in_(BLANKED_EVENT_KINDS)
            n = db.execute(delete(table).where(clause)).rowcount or 0
            if n:
                out[table.name] = out.get(table.name, 0) + n
        db.commit()
    except Exception as e:  # noqa: BLE001
        db.rollback()
        logger.error("Erasing database rows for %s failed, nothing removed: %s", keys, e)
        return {}
    finally:
        db.close()
    try:
        from src.audit_chain import erase_person
        n = erase_person(BLANKED_EVENT_KINDS, keys)
        if n:
            out["events"] = out.get("events", 0) + n
    except Exception as e:  # noqa: BLE001 — `name_has_data` still finds them, so the name stays held
        logger.error("Taking %s out of the sign-in trail failed: %s", keys, e)
    return out


def _erase_files(app_state: Any, keys: List[str]) -> Dict[str, int]:
    from core.atomic_io import atomic_write_json
    from core.shared_store import holding
    from src.constants import MEMORY_FILE, SKILLS_DIR
    out: Dict[str, int] = {}

    try:
        with holding(MEMORY_FILE):
            if os.path.isfile(MEMORY_FILE):
                with open(MEMORY_FILE, encoding="utf-8") as fh:
                    rows = json.load(fh)
                if isinstance(rows, list):
                    kept = [r for r in rows if not (isinstance(r, dict) and str(r.get("owner") or "").strip().lower() in keys)]
                    if len(kept) != len(rows):
                        atomic_write_json(MEMORY_FILE, kept)
                        out["memory.json"] = len(rows) - len(kept)
    except Exception as e:  # noqa: BLE001
        logger.warning("Erasing memory.json entries for %s failed: %s", keys, e)

    n = 0
    for p in _research_files(keys):
        try:
            p.unlink()
            n += 1
        except OSError as e:
            logger.warning("Could not remove research report %s: %s", p.name, e)
    if n:
        out["deep research reports"] = n

    n = 0
    for d in _skill_dirs(keys):
        try:
            shutil.rmtree(d)
            n += 1
        except OSError as e:
            logger.warning("Could not remove skill %s: %s", d, e)
    if n:
        out["skills"] = n
    usage = Path(SKILLS_DIR) / "_usage.json"
    try:
        with holding(usage):
            data = json.loads(usage.read_text(encoding="utf-8")) if usage.is_file() else None
            if isinstance(data, dict):
                kept = {k: v for k, v in data.items() if k.partition("::")[0].lower() not in keys}
                if len(kept) != len(data):
                    atomic_write_json(str(usage), kept)
    except Exception as e:  # noqa: BLE001
        logger.warning("Erasing skill usage for %s failed: %s", keys, e)

    n = _erase_uploads(app_state, keys)
    if n:
        out["uploads"] = n

    n = 0
    pdm, rag = _knowledge(app_state)
    from routes.personal_routes import erase_personal_uploads
    for key in keys:
        try:
            n += erase_personal_uploads(key, personal_docs_manager=pdm, rag_manager=rag)
        except Exception as e:  # noqa: BLE001
            logger.warning("Could not remove the personal uploads of %s: %s", key, e)
    if pdm is not None:
        owners = getattr(pdm, "directory_owners", None)
        if isinstance(owners, dict):
            for d in [d for d, o in owners.items() if str(o or "").strip().lower() in keys]:
                try:
                    pdm.remove_directory(d)
                    owners.pop(d, None)
                    pdm.save_directories()
                except Exception as e:  # noqa: BLE001
                    logger.warning("Could not untrack folder %s: %s", d, e)
    if n:
        out["personal knowledge uploads"] = n

    try:
        from routes.prefs_routes import _load as load_prefs, _save as save_prefs
        prefs = load_prefs()
        users = prefs.get("_users") if isinstance(prefs, dict) else None
        if isinstance(users, dict):
            gone = [k for k in users if str(k).strip().lower() in keys]
            for k in gone:
                users.pop(k, None)
            if gone:
                save_prefs(prefs)
                out["preferences"] = len(gone)
    except Exception as e:  # noqa: BLE001
        logger.warning("Erasing preferences for %s failed: %s", keys, e)

    from src.named_stores import erase as erase_named
    out.update(erase_named(keys))

    sm = getattr(app_state, "session_manager", None)
    if sm is not None:
        for sid, sess in list(getattr(sm, "sessions", {}).items()):
            if str(getattr(sess, "owner", None) or "").strip().lower() in keys:
                sm.sessions.pop(sid, None)
    return out


def _erase_uploads(app_state: Any, keys: List[str]) -> int:
    handler = getattr(app_state, "upload_handler", None)
    if handler is None:
        return 0
    lock = getattr(handler, "_index_lock", None)
    if lock is None:
        return 0
    if _upload_index_never_written(handler):
        return 0
    removed = 0
    with lock:
        try:
            index = handler._load_upload_index(fail_on_error=True)
        except Exception as e:  # noqa: BLE001
            logger.warning("Upload index unreadable, uploads kept: %s", e)
            return 0
        kept = {}
        for key, info in index.items():
            if isinstance(info, dict) and str(info.get("owner") or "").strip().lower() in keys:
                upload_id = info.get("id")
                path = handler._find_upload_path(upload_id, info.get("stored_name")) if upload_id else None
                if path:
                    try:
                        os.remove(path)
                        parent = os.path.dirname(path)
                        if os.path.basename(parent) == upload_id:
                            shutil.rmtree(parent, ignore_errors=True)
                    except OSError as e:
                        logger.warning("Could not remove upload %s: %s", upload_id, e)
                        kept[key] = info
                        continue
                removed += 1
            else:
                kept[key] = info
        if removed:
            handler._atomic_write_json(os.path.join(handler.upload_dir, "uploads.json"), kept, sync_backup=True)
    return removed


def _run_coroutine(coro) -> Any:
    """Wait for *coro* here: from a worker thread of a running app, or none."""
    import asyncio
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def _reset_workstation_home(username: str, *, picked: Optional[str] = None):
    """True when the home was reset, None when there is no workstation, False
    when there is one and the reset failed (the name then stays held, because
    what the person had there is still there). Every system the stack runs keeps
    homes of its own, so each is reset; only the one everybody has and the one
    this person *picked* can hold the name."""
    try:
        from src import workstation_client as wc
        from src.workstation_access import account_of
        from workstation.protocol import DEFAULT_SYSTEM
        if not wc.enabled():
            return None
        clients = {s: wc.from_settings(s) if s != DEFAULT_SYSTEM else wc.from_settings()
                   for s in dict.fromkeys([DEFAULT_SYSTEM, *wc.systems_offered()])}
        if clients[DEFAULT_SYSTEM] is None:
            return None
    except Exception:  # noqa: BLE001
        return None
    done = True
    for system, client in clients.items():
        try:
            if client is not None:
                _run_coroutine(client.reset(account_of(username)))
        except Exception as e:  # noqa: BLE001
            logger.warning("Could not reset the %s workstation home of %r: %s", system, username, e)
            if system in (DEFAULT_SYSTEM, picked):
                done = False
    return done


def _erase_phone(username: str) -> None:
    """The person's own Android, where a service beside the desktops keeps one.
    Nobody is led to it by the name (`core.auth.AuthManager.machine_of`), so a
    service that can't be reached is said in the log and holds nothing."""
    from src import phone_runtime
    from src.workstation_access import account_of
    if not phone_runtime.configured():
        return
    try:
        _run_coroutine(phone_runtime.host_client().reset(account_of(username)))
    except Exception as e:  # noqa: BLE001
        logger.warning("The Android phone of %r was not erased: %s", username, e)


# ── export ──────────────────────────────────────────────────────────────────

def _jsonable(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, bytes):
        return None
    return value


def export_owner(app_state: Any, username: str, *, auth_manager: Any) -> Dict[str, Any]:
    """Write everything *username* owns into a zip in a temporary file. Answers
    `{"path": ..., "filename": ..., "manifest": {...}}`; the caller sends the
    file and removes it."""
    keys = _keys([username])
    if not keys:
        raise ValueError("No account named")
    name = keys[0]
    manifest: Dict[str, Any] = {"username": name, "exported": datetime.now().isoformat(),
                                "counts": {}, "left_out": []}
    fd, path = tempfile.mkstemp(prefix="pantheon-export-", suffix=".zip")
    os.close(fd)
    try:
        with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            _export_account(zf, name, auth_manager, manifest)
            _export_chats(zf, app_state, name, manifest)
            _export_tables(zf, keys, manifest)
            _export_grants(zf, name, auth_manager, manifest)
            _export_notifications(zf, name, auth_manager, manifest)
            _export_board_collab(zf, name, auth_manager, manifest)
            _export_template_numbers(zf, name, auth_manager, manifest)
            _export_chat_snapshots(zf, name, auth_manager, manifest)
            _export_chats_joined(zf, name, auth_manager, manifest)
            _export_code_projects(zf, name, auth_manager, manifest)
            _export_files(zf, app_state, keys, manifest)
            zf.writestr("manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))
            zf.writestr("README.txt", _README)
    except Exception:
        os.remove(path)
        raise
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return {"path": path, "filename": f"pantheon-{name}-{stamp}.zip", "manifest": manifest}


_README = """This is everything Pantheon holds that belongs to you.

account.json   your account: name, permanent id, profile, role, privileges
               and the groups you are or were in
chats/         every chat, one JSON file each, with reasoning and tool calls
database/      every other record filed under you, one JSON file per kind
files/         your uploads, personal knowledge files, skills, research
               reports and profile picture
manifest.json  how many of each, and anything left out and why

Passwords, keys, tokens and sealed vault entries are never exported. Chats
whose label keeps them from leaving are listed in manifest.json instead.
Files in your workstation home are not in here; download them from the
workstation's file panel.
"""


def _export_account(zf, name, auth_manager, manifest):
    row = (getattr(auth_manager, "users", {}) or {}).get(name) or {}
    account = {
        "username": name,
        "id": row.get("id"),
        "created": row.get("created"),
        "is_admin": bool(row.get("is_admin")),
        "role": auth_manager.get_role(name) if hasattr(auth_manager, "get_role") else None,
        "privileges": auth_manager.get_privileges(name) if hasattr(auth_manager, "get_privileges") else {},
        "profile": auth_manager.get_profile(name) if hasattr(auth_manager, "get_profile") else {},
        "two_factor": bool(auth_manager.totp_enabled(name)) if hasattr(auth_manager, "totp_enabled") else False,
    }
    # `B2553`: every group they are or were in, with their role and dates.
    from src.groups import export_for
    account["groups"] = export_for(row.get("id"))
    zf.writestr("account.json", json.dumps(account, indent=2, ensure_ascii=False, default=str))
    manifest["left_out"].append("password hash, two-factor secret and backup codes")


def _export_chats(zf, app_state, name, manifest):
    from sqlalchemy import func
    from core.database import SessionLocal, Session as DbSession
    from routes.session_routes import _transcript_entries
    from src.chat_labels import export_refusal
    sm = getattr(app_state, "session_manager", None)
    db = SessionLocal()
    try:
        rows = db.query(DbSession.id, DbSession.name).filter(func.lower(DbSession.owner) == name).all()
        count = 0
        for sid, chat_name in rows:
            refused = export_refusal(db, sid, name)
            if refused:
                manifest["left_out"].append(f"chat {chat_name!r}: {refused}")
                continue
            if sm is None:
                continue
            cached = sid in getattr(sm, "sessions", {})
            try:
                session = sm.get_session(sid)
            except KeyError:
                continue
            try:
                messages = []
                for entry in _transcript_entries(session):
                    messages.append({k: v for k, v in entry.items() if v not in (None, [], "", False)})
                safe = re.sub(r"[^\w\-]+", "_", chat_name or "chat")[:60]
                zf.writestr(f"chats/{safe}-{sid}.json", json.dumps(
                    {"id": sid, "name": chat_name, "model": getattr(session, "model", None),
                     "messages": messages}, indent=2, ensure_ascii=False, default=str))
                count += 1
            finally:
                if not cached:
                    sm.sessions.pop(sid, None)
        manifest["counts"]["chats"] = count
    finally:
        db.close()


def _export_tables(zf, keys, manifest):
    from sqlalchemy import select
    from core.database import SessionLocal
    db = SessionLocal()
    try:
        for table, column in _person_tables():
            if table.name in ("sessions", "email_account_owner_locks"):
                continue
            ks = _account_keys(keys) if column == "account" else keys
            rows = db.execute(select(table).where(_match(table, column, ks))).mappings().all()
            if not rows:
                continue
            hidden = sorted(c for c in table.c.keys() if _SECRET_COLUMN.search(c))
            out = [{k: _jsonable(v) for k, v in row.items() if k not in hidden} for row in rows]
            suffix = "" if column == "owner" else f"-{column}"
            zf.writestr(f"database/{table.name}{suffix}.json",
                        json.dumps(out, indent=2, ensure_ascii=False, default=str))
            manifest["counts"][f"{table.name}{suffix}"] = len(out)
            if hidden:
                manifest["left_out"].append(f"{table.name}: {', '.join(hidden)}")
        _export_contributions(zf, db, keys, manifest)
    finally:
        db.close()


def _export_contributions(zf, db, keys, manifest):
    """`B2550`. What they wrote on someone else's board or design (their own
    rows are already out under `owner`)."""
    from sqlalchemy import func, select
    from core.database import Base
    for table, column, _, exported in PERSON_REFERENCES:
        if not exported or table not in Base.metadata.tables:
            continue
        t = Base.metadata.tables[table]
        rows = db.execute(select(t).where(_match(t, column, keys))
                          .where(~func.lower(t.c.owner).in_(keys))).mappings().all()
        if not rows:
            continue
        hidden = sorted(c for c in t.c.keys() if _SECRET_COLUMN.search(c))
        out = [{k: _jsonable(v) for k, v in row.items() if k not in hidden} for row in rows]
        zf.writestr(f"database/{table}-{column}.json",
                    json.dumps(out, indent=2, ensure_ascii=False, default=str))
        manifest["counts"][f"{table}-{column}"] = len(out)


def _export_grants(zf, name, auth_manager, manifest):
    """`B2554`. What they share and what is shared with them: every grant,
    live or revoked, by the account's id."""
    from src.access import export_for
    try:
        account_id = auth_manager.account_id(name)
    except Exception:  # noqa: BLE001 — no id, no grants
        return
    out = export_for(account_id)
    if out["given"] or out["received"]:
        zf.writestr("database/grants.json", json.dumps(out, indent=2, ensure_ascii=False, default=str))
        manifest["counts"]["grants"] = len(out["given"]) + len(out["received"])


def _export_notifications(zf, name, auth_manager, manifest):
    """`B2555`. Their inbox and how they chose to hear about it."""
    from src.notifications import export_for
    try:
        account_id = auth_manager.account_id(name)
    except Exception:  # noqa: BLE001 — no id, no inbox
        return
    out = export_for(account_id)
    zf.writestr("database/notifications.json", json.dumps(out, indent=2, ensure_ascii=False, default=str))
    manifest["counts"]["notifications"] = len(out["notifications"])


def _export_board_collab(zf, name, auth_manager, manifest):
    """`B2556`. The cards they watch, and what their groups' boards spent for
    them on paid models."""
    from src.boards.service import watching_export
    from src.group_budget import export_for
    try:
        account_id = auth_manager.account_id(name)
    except Exception:  # noqa: BLE001 — no id, nothing to export
        return
    watching, spent = watching_export(account_id), export_for(account_id)
    zf.writestr("database/board_watching.json", json.dumps(watching, indent=2, ensure_ascii=False, default=str))
    zf.writestr("database/group_spend.json", json.dumps(spent, indent=2, ensure_ascii=False, default=str))
    manifest["counts"]["board_watching"] = len(watching)
    manifest["counts"]["group_spend"] = len(spent)


def _export_template_numbers(zf, name, auth_manager, manifest):
    """`B2560`. Every invoice or other series number they took."""
    from src.template_numbers import export_for
    try:
        account_id = auth_manager.account_id(name)
    except Exception:  # noqa: BLE001 — no id, no numbers
        return
    out = export_for(account_id)
    if out:
        zf.writestr("database/template_numbers.json", json.dumps(out, indent=2, ensure_ascii=False, default=str))
        manifest["counts"]["template_numbers"] = len(out)


def _export_chat_snapshots(zf, name, auth_manager, manifest):
    """`B2561`. The copies of their chats they shared, and with whom."""
    from src.chat_snapshots import export_for
    try:
        account_id = auth_manager.account_id(name)
    except Exception:  # noqa: BLE001 — no id, no copies
        return
    out = export_for(account_id)
    if out:
        zf.writestr("database/chat_snapshots.json", json.dumps(out, indent=2, ensure_ascii=False, default=str))
        manifest["counts"]["chat_snapshots"] = len(out)


def _export_chats_joined(zf, name, auth_manager, manifest):
    """`B2562`. What they wrote in other people's chats, which stays there."""
    from src.chat_participants import export_for
    try:
        account_id = auth_manager.account_id(name)
    except Exception:  # noqa: BLE001 — no id, nothing written elsewhere
        return
    out = export_for(account_id)
    if out:
        zf.writestr("database/chats_joined.json", json.dumps(out, indent=2, ensure_ascii=False, default=str))
        manifest["counts"]["chats_joined"] = len(out)


def _export_code_projects(zf, name, auth_manager, manifest):
    """`B2566`. The Code projects they shared, and every review they asked
    for or were asked; `B2567`, the Apollo goals handed to them; `B2568`,
    what they offered a group's library; `B2570`, their workstation pairs."""
    from src.code_projects import export_for as projects_for
    from src.code_reviews import export_for as reviews_for
    try:
        account_id = auth_manager.account_id(name)
    except Exception:  # noqa: BLE001 — no id, nothing shared
        return
    projects, reviews = projects_for(account_id), reviews_for(account_id)
    from src.group_library import export_for as offered_for   # `B2568`
    offered = offered_for(account_id)
    if offered:
        zf.writestr("database/group_library_offers.json",
                    json.dumps(offered, indent=2, ensure_ascii=False, default=str))
        manifest["counts"]["group_library_offers"] = len(offered)
    from src.workstation_pairs import export_for as pairs_for   # `B2570`
    pairs = pairs_for(account_id)
    if pairs:
        zf.writestr("database/workstation_pairs.json", json.dumps(pairs, indent=2, ensure_ascii=False, default=str))
        manifest["counts"]["workstation_pairs"] = len(pairs)
    from src.apollo.group_spaces import export_for as handed_for   # `B2567`
    handed = handed_for(account_id)
    if handed:
        zf.writestr("database/goals_handed_to_me.json", json.dumps(handed, indent=2, ensure_ascii=False, default=str))
        manifest["counts"]["goals_handed_to_me"] = len(handed)
    if projects:
        zf.writestr("database/shared_code_projects.json",
                    json.dumps(projects, indent=2, ensure_ascii=False, default=str))
        manifest["counts"]["shared_code_projects"] = len(projects)
    if reviews:
        zf.writestr("database/code_reviews.json", json.dumps(reviews, indent=2, ensure_ascii=False, default=str))
        manifest["counts"]["code_reviews"] = len(reviews)


def _export_files(zf, app_state, keys, manifest):
    from src.constants import MEMORY_FILE
    try:
        with open(MEMORY_FILE, encoding="utf-8") as fh:
            rows = json.load(fh)
        mine = [r for r in rows if isinstance(r, dict) and str(r.get("owner") or "").strip().lower() in keys] \
            if isinstance(rows, list) else []
        if mine:
            zf.writestr("files/memory.json", json.dumps(mine, indent=2, ensure_ascii=False))
            manifest["counts"]["memory.json"] = len(mine)
    except (OSError, ValueError):
        # No memory.json, or one that will not parse: the export simply has no
        # memory section. Nothing was changed, so there is nothing to undo.
        pass
    reports = _research_files(keys)
    for p in reports:
        zf.write(p, f"files/research/{p.name}")
    if reports:
        manifest["counts"]["research reports"] = len(reports)
    skills = _skill_dirs(keys)
    for d in skills:
        for f in d.rglob("*"):
            if f.is_file():
                zf.write(f, f"files/skills/{d.name}/{f.relative_to(d)}")
    if skills:
        manifest["counts"]["skills"] = len(skills)
    n = 0
    handler = getattr(app_state, "upload_handler", None)
    try:
        for info in _upload_rows(app_state, keys).values():
            upload_id = info.get("id")
            src = handler._find_upload_path(upload_id, info.get("stored_name")) if upload_id else None
            if src:
                shown = info.get("original_name") or info.get("filename") or os.path.basename(src)
                zf.write(src, f"files/uploads/{upload_id}/{os.path.basename(str(shown))}")
                n += 1
    except RuntimeError as e:
        manifest["left_out"].append(f"uploads: {e}")
    if n:
        manifest["counts"]["uploads"] = n
    n = 0
    packed = set()
    for folder in _personal_folders(app_state, keys):
        for full in folder.files:
            name = os.path.relpath(full, folder.path)
            if name in packed:
                name = os.path.join(os.path.basename(folder.path), name)
            packed.add(name)
            zf.write(full, f"files/knowledge/{name}")
            n += 1
    manifest["left_out"].extend(_untold_uploads(app_state, keys))
    if n:
        manifest["counts"]["personal knowledge uploads"] = n
    for k in _prefs_keys(keys):
        try:
            from routes.prefs_routes import _load as load_prefs
            zf.writestr("files/preferences.json",
                        json.dumps(load_prefs()["_users"][k], indent=2, ensure_ascii=False))
        except Exception:  # noqa: BLE001
            pass
    _export_avatar(zf, app_state, keys[0])


def _export_avatar(zf, app_state, name):
    am = getattr(app_state, "auth_manager", None)
    if am is None or not hasattr(am, "get_profile"):
        return
    avatar = (am.get_profile(name) or {}).get("avatar") or ""
    if not avatar or Path(avatar).name != avatar or avatar.startswith("."):
        return
    path = Path(am.auth_path).resolve().parent / "avatars" / avatar
    if path.is_file():
        zf.write(path, f"files/avatar/{avatar}")


def held_or_owned(username: str, auth_manager: Any, app_state: Any = None, *,
                  for_account: Optional[str] = None) -> Optional[str]:
    """Why a new account can't take *username* now, or None when it can.
    *for_account* is the account being renamed to it, by id. A name found with
    data under it that nobody had held is held from then on, so it is listed
    under *Left behind* with its Erase."""
    name = (username or "").strip().lower()
    held = getattr(auth_manager, "held_names", {}) or {}
    if for_account and (held.get(name) or {}).get("id") == for_account:
        return None     # held for the account that left it, which is taking it back
    if name in held:
        return "That name still has an earlier account's data under it and can't be used yet."
    left = name_has_data(name, app_state=app_state)
    if left:
        if not all(store.endswith(_UNCHECKED) for store in left):
            auth_manager.hold_name(name, account_id=None, left=left)
        return "That name belonged to a deleted account whose data is still here. An admin can erase it first."
    return None


__all__ = ["ACCOUNT_TABLES", "BLANKED_EVENT_KINDS", "KEPT_EVENT_KINDS", "erase_owner", "export_owner",
           "held_or_owned", "name_has_data"]
