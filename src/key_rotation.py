# SPDX-License-Identifier: AGPL-3.0-or-later
"""An admin rotates the instance's keys (`B2454`).

Pantheon holds two keys of its own:

* `data/.app_key` seals every saved secret with an `enc:` prefix (model
  endpoint and provider keys, MCP server environments and tokens, mail
  passwords and tokens, git tokens, each person's vault key, signatures, the
  CardDAV and CalDAV passwords, integration and embedding keys, the Hugging
  Face token, each account's two-factor secret and backup codes) and is the root every simple sensitivity label's key is wrapped
  under.
* `data/.key` seals the outbound webhook signing secrets and
  `data/api_keys.json`.

Rotating `.app_key` is done so that a stop part way loses nothing:

1. A new key is written to `.app_key.next`. From then on everything new is
   sealed with it, and `secret_storage` opens with either key.
2. Every saved secret and every simple label key is sealed again under the new
   key. Anything already under it is left alone, so running it again resumes.
3. Every store is read once more. Only when nothing is left under the old key
   is the old key copied to `data/retired/` (`B2453`) and the new one moved
   over `.app_key`. If that check fails the rotation stays open, both keys
   still work, and pressing Rotate again finishes it.

A value no key opens was already lost before the rotation (it reads as empty
today). It is counted and left as it was.

Two things are signed with `.app_key` and are not saved secrets: the
"approve for this chat" grants and the marks that say a person answered a
plan. They are not re-signed. After a rotation the person is asked again,
which is the safe direction. An email or MCP sign-in that is half done when
the key moves fails its callback and is started again.

Session tokens and API tokens are random and signed by nothing, so there is
no key to rotate for them: `revoke_all_sessions` signs everyone out, and each
API token is revoked on its own.

Snapshots and backups taken before a rotation open only with the retired key.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from typing import Any, Dict, Iterator, List, Optional, Tuple

from src import sealing

from core.atomic_io import atomic_write_json
from core.platform_compat import safe_chmod
from core.shared_store import holding

logger = logging.getLogger(__name__)

PREFIX = "enc:"
_LOCK = threading.Lock()

# Plain text columns that callers seal by hand. The `EncryptedText` columns
# are found from the models, so a new one is covered without a line here.
HAND_SEALED_COLUMNS: Tuple[Tuple[str, str], ...] = (
    ("email_accounts", "imap_password"),
    ("email_accounts", "smtp_password"),
    ("email_accounts", "oauth_access_token"),
    ("email_accounts", "oauth_refresh_token"),
    ("git_credentials", "token"),
    ("vault_keys", "wrapped"),
)


class RotationBusy(RuntimeError):
    pass


def json_stores() -> List[str]:
    from src import code_hot_exit, code_term_keep
    from src import constants as c
    # `B2573`: each unsaved file the Code page keeps through a restart;
    # `B2575`: each terminal's tail kept through a workstation restart.
    return ([c.SETTINGS_FILE, c.USER_PREFS_FILE, c.INTEGRATIONS_FILE,
             c.EMBEDDING_ENDPOINT_FILE, c.COOKBOOK_STATE_FILE]
            + code_hot_exit.store_files() + code_term_keep.store_files())


# ── one value ────────────────────────────────────────────────────────────────

def _reseal(value: str, ring: sealing.Ring) -> Tuple[Optional[str], str]:
    """(new value or None, "current" | "resealed" | "unreadable"). Anything
    not AES-256-GCM under the newest key is sealed again: an older key, or
    the Fernet (AES-128) format every value had before `src.sealing`."""
    token = value[len(PREFIX):]
    state = ring.state(token)
    if state != "stale":
        return None, state
    return PREFIX + ring.reseal(token), "resealed"


# ── the database ─────────────────────────────────────────────────────────────

def _sealed_columns() -> List[Tuple[Any, str]]:
    from core.database import Base, EncryptedText
    tables = {t.name: t for t in Base.metadata.sorted_tables}
    out = []
    for table in tables.values():
        for col in table.columns:
            if isinstance(col.type, EncryptedText):
                out.append((table, col.name))
    for tname, cname in HAND_SEALED_COLUMNS:
        t = tables.get(tname)
        if t is not None and cname in t.c:
            out.append((t, cname))
    return out


def _sql_pass(ring: sealing.Ring, *, write: bool) -> Dict[str, Dict[str, int]]:
    """Read every sealed column as stored (no decryption on the way out) and,
    with *write*, seal again whatever is not under the newest key. One
    transaction."""
    from sqlalchemy import text
    from core.database import SessionLocal
    counts: Dict[str, Dict[str, int]] = {}
    db = SessionLocal()
    try:
        for table, col in _sealed_columns():
            pks = [c.name for c in table.primary_key.columns]
            if not pks:
                continue
            sel = ", ".join(f'"{p}"' for p in pks)
            try:
                rows = db.execute(text(
                    f'SELECT {sel}, "{col}" FROM "{table.name}" WHERE "{col}" LIKE :p'),
                    {"p": PREFIX + "%"}).all()
            except Exception as e:  # noqa: BLE001 — a table an old database lacks
                logger.info("Key rotation skipped %s.%s: %s", table.name, col, e)
                continue
            tally = counts.setdefault(f"{table.name}.{col}",
                                      {"current": 0, "resealed": 0, "unreadable": 0})
            for row in rows:
                new, state = _reseal(row[-1], ring)
                tally[state] += 1
                if write and new is not None:
                    # Only while the row still holds what was read: a password
                    # saved meanwhile is already under the new key and stays.
                    where = " AND ".join(f'"{p}" = :k{i}' for i, p in enumerate(pks))
                    params = {f"k{i}": row[i] for i in range(len(pks))}
                    params["v"], params["was"] = new, row[-1]
                    db.execute(text(f'UPDATE "{table.name}" SET "{col}" = :v '
                                    f'WHERE {where} AND "{col}" = :was'), params)
        if write:
            db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()
    return {k: v for k, v in counts.items() if any(v.values())}


# ── the JSON stores ──────────────────────────────────────────────────────────

def _walk(node: Any, ring: sealing.Ring, tally: Dict[str, int]) -> Any:
    if isinstance(node, str) and node.startswith(PREFIX):
        new, state = _reseal(node, ring)
        tally[state] += 1
        return new if new is not None else node
    if isinstance(node, dict):
        return {k: _walk(v, ring, tally) for k, v in node.items()}
    if isinstance(node, list):
        return [_walk(v, ring, tally) for v in node]
    return node


def _json_pass(ring: sealing.Ring, *, write: bool) -> Dict[str, Dict[str, int]]:
    counts: Dict[str, Dict[str, int]] = {}
    for path in json_stores():
        if not os.path.isfile(path):
            continue
        with holding(path):
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)  # an unreadable store stops the rotation, not reads as empty
            tally = {"current": 0, "resealed": 0, "unreadable": 0}
            out = _walk(data, ring, tally)
            if write and tally["resealed"]:
                atomic_write_json(path, out, indent=2, preserve_unreadable=True)
        if any(tally.values()):
            counts[os.path.basename(path)] = tally
    return counts


def _accounts_pass(ring: sealing.Ring, *, write: bool) -> Dict[str, Dict[str, int]]:
    """`B2452`. Each account's two-factor secret and backup codes in
    `auth.json`. Through the live `AuthManager`, never the file: it holds the
    accounts in memory, and its next save would put old values back."""
    from src.auth_manager_access import shared_auth_manager
    tally = shared_auth_manager().reseal_second_factors(ring, write=write)
    return {"auth.json": tally} if any(tally.values()) else {}


def _old_left(*passes: Dict[str, Dict[str, int]]) -> int:
    # In a read-only pass "resealed" counts what would still need it.
    return sum(t["resealed"] for p in passes for t in p.values())


def _vault_pass(db) -> Dict[str, int]:
    """Vault items are sealed under each account's own key, which the data key
    wraps; the key's wrapping is a sealed column (`_sql_pass`), and the items
    still in the Fernet format are sealed again as AES-256-GCM here."""
    from src import vault
    try:
        tally = vault.upgrade_sealed(db)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return tally


# ── the app key ──────────────────────────────────────────────────────────────

def _write_key(path: str, key: bytes) -> None:
    tmp = path + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(key)
    safe_chmod(tmp, 0o600)
    os.replace(tmp, path)
    safe_chmod(path, 0o600)


def rotate_app_key(data_dir: str) -> Dict[str, Any]:
    from src import label_crypto, secret_storage
    from src.retired_stores import retire
    if not _LOCK.acquire(blocking=False):
        raise RotationBusy("A key rotation is already running.")
    try:
        key_path = str(secret_storage._KEY_PATH)
        nxt = str(secret_storage._next_path())
        resumed = os.path.exists(nxt)
        secret_storage._load_or_create_key()  # a fresh install still gets its first key
        if not resumed:
            _write_key(nxt, sealing.new_key())
        secret_storage.reset_cache()
        label_crypto.forget_cached_keys()

        ring_keys = secret_storage.key_ring()
        ring = secret_storage.get_ring()

        from core.database import SessionLocal
        sql = _sql_pass(ring, write=True)
        stores = {**_json_pass(ring, write=True), **_accounts_pass(ring, write=True)}
        db = SessionLocal()
        try:
            labels = label_crypto.rewrap_for_app_key(db)
            vault = _vault_pass(db)
        finally:
            db.close()

        # Anything written under the old key while that ran (a save that read
        # before and wrote after) is sealed again here; then it must be none.
        left = 0
        for _ in range(3):
            left = _old_left(_sql_pass(ring, write=False),
                             _json_pass(ring, write=False),
                             _accounts_pass(ring, write=False))
            db = SessionLocal()
            try:
                labels_done = label_crypto.simple_keys_all_under(db, ring_keys[0])
            finally:
                db.close()
            if not left and labels_done:
                break
            _sql_pass(ring, write=True)
            _json_pass(ring, write=True)
            _accounts_pass(ring, write=True)
            db = SessionLocal()
            try:
                label_crypto.rewrap_for_app_key(db)
            finally:
                db.close()
        else:
            return {"ok": False, "finished": False, "resumed": resumed,
                    "database": sql, "files": stores, "label_keys": labels["rewrapped"],
                    "vault_items": vault["resealed"], "left": left,
                    "detail": "Some secrets are still under the old key. Both keys "
                              "still work; rotate again to finish."}

        retired = None
        if len(ring_keys) > 1 and os.path.exists(key_path):
            retired = retire(data_dir, "app-key-rotation", [key_path],
                             note="The data key before this rotation. Snapshots and "
                                  "backups taken before it open only with this key.")
        os.replace(nxt, key_path)
        safe_chmod(key_path, 0o600)
        secret_storage.reset_cache()
        label_crypto.forget_cached_keys()
        _forget_readiness()
        unreadable = sum(t["unreadable"] for p in (sql, stores) for t in p.values())
        logger.warning("Rotated the app key: %d secrets sealed again, %d label keys "
                       "rewrapped, %d unreadable left as they were, old key retired as %s",
                       sum(t["resealed"] for p in (sql, stores) for t in p.values()),
                       labels["rewrapped"], unreadable, retired)
        return {"ok": True, "finished": True, "resumed": resumed, "database": sql,
                "files": stores, "label_keys": labels["rewrapped"],
                "vault_items": vault["resealed"],
                "unreadable": unreadable, "retired": retired}
    finally:
        _LOCK.release()


def _forget_readiness() -> None:
    try:
        from src import readiness
        readiness._secrets_cache.clear()
    except Exception:  # noqa: BLE001 — the next check reads fresh in a minute anyway
        logger.debug("readiness cache not cleared", exc_info=True)


# ── the webhook key ──────────────────────────────────────────────────────────

def _webhook_values(db) -> Iterator[Tuple[str, str]]:
    from sqlalchemy import text
    for wid, secret in db.execute(text(
            "SELECT id, secret FROM webhooks WHERE secret IS NOT NULL AND secret != ''")).all():
        yield wid, secret


def rotate_webhook_key(data_dir: str) -> Dict[str, Any]:
    """`.key`: seal every webhook secret and `api_keys.json` again under a new
    key. A webhook secret that does not open was saved before secrets were
    sealed and is used as it stands; it is sealed now, which keeps the same
    signing secret."""
    from sqlalchemy import text
    from core.database import SessionLocal
    from src.retired_stores import retire
    key_path = os.path.join(data_dir, ".key")
    nxt = key_path + ".next"
    if not os.path.exists(key_path):
        return {"ok": True, "webhooks": 0, "api_keys": 0, "retired": None}
    if not _LOCK.acquire(blocking=False):
        raise RotationBusy("A key rotation is already running.")
    try:
        from src.api_key_manager import APIKeyManager
        with open(key_path, "rb") as fh:
            old = fh.read()
        if os.path.exists(nxt):
            with open(nxt, "rb") as fh:
                new = fh.read()
        else:
            new = sealing.new_key()
            _write_key(nxt, new)
        ring = sealing.Ring([new, old], APIKeyManager.PURPOSE)

        def seal(value: str) -> Optional[str]:
            if ring.state(value) == "current":
                return None
            try:
                plain = ring.open(value)
            except sealing.Unsealable:
                plain = value.encode()  # used as the secret today; keep it
            return ring.seal(plain)

        hooks = 0
        db = SessionLocal()
        try:
            for wid, secret in list(_webhook_values(db)):
                sealed = seal(secret)
                if sealed is not None:
                    db.execute(text("UPDATE webhooks SET secret = :s WHERE id = :i AND secret = :was"),
                               {"s": sealed, "i": wid, "was": secret})
                    hooks += 1
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

        keys_file = os.path.join(data_dir, "api_keys.json")
        api_keys = 0
        with holding(keys_file):
            if os.path.isfile(keys_file):
                with open(keys_file, encoding="utf-8") as fh:
                    stored = json.load(fh)
                if isinstance(stored, dict):
                    out = {}
                    for provider, value in stored.items():
                        if not isinstance(value, str):
                            out[provider] = value
                            continue
                        try:
                            sealed = ring.reseal(value)
                        except sealing.Unsealable:
                            sealed = None  # dropped on load today; left as it was
                        out[provider] = sealed or value
                        api_keys += 1 if sealed else 0
                    if api_keys:
                        atomic_write_json(keys_file, out, preserve_unreadable=True)

        retired = retire(data_dir, "webhook-key-rotation", [key_path],
                         note="The webhook and api_keys.json key before this rotation.")
        os.replace(nxt, key_path)
        safe_chmod(key_path, 0o600)
        return {"ok": True, "webhooks": hooks, "api_keys": api_keys, "retired": retired}
    finally:
        _LOCK.release()


def _older_format(data_dir: str) -> int:
    """How many saved values are still Fernet (AES-128): sealed columns, the
    JSON stores, vault items, webhook secrets and `api_keys.json`. Read from
    the format alone, so nothing is opened to count it."""
    from sqlalchemy import text
    from core.database import SessionLocal
    n = 0
    db = SessionLocal()
    try:
        for table, col in _sealed_columns():
            try:
                n += db.execute(text(
                    f'SELECT COUNT(*) FROM "{table.name}" WHERE "{col}" LIKE :p AND "{col}" NOT LIKE :v'),
                    {"p": PREFIX + "%", "v": PREFIX + sealing.V2 + "%"}).scalar() or 0
            except Exception:  # noqa: BLE001 — a table an old database lacks
                db.rollback()
        for table, col in (("vault_items", "sealed"), ("webhooks", "secret")):
            try:
                n += db.execute(text(
                    f'SELECT COUNT(*) FROM "{table}" WHERE "{col}" IS NOT NULL AND "{col}" != \'\' '
                    f'AND "{col}" NOT LIKE :v'), {"v": sealing.V2 + "%"}).scalar() or 0
            except Exception:  # noqa: BLE001
                db.rollback()
    finally:
        db.close()

    def walk(node: Any) -> int:
        if isinstance(node, str):
            return int(node.startswith(PREFIX) and not sealing.is_current_format(node[len(PREFIX):]))
        if isinstance(node, dict):
            return sum(walk(v) for v in node.values())
        if isinstance(node, list):
            return sum(walk(v) for v in node)
        return 0

    from src.constants import AUTH_FILE
    for path in json_stores() + [AUTH_FILE]:
        try:
            with open(path, encoding="utf-8") as fh:
                n += walk(json.load(fh))
        except (OSError, ValueError):
            continue
    try:
        with open(os.path.join(data_dir, "api_keys.json"), encoding="utf-8") as fh:
            stored = json.load(fh)
        if isinstance(stored, dict):
            n += sum(1 for v in stored.values() if isinstance(v, str) and v
                     and not sealing.is_current_format(v))
    except (OSError, ValueError):
        # A missing or unreadable api_keys.json holds nothing to count here;
        # `APIKeyManager.load` is what reports an unreadable one.
        pass
    return n


def status(data_dir: str) -> Dict[str, Any]:
    """Whether a rotation was left open, how saved secrets are sealed
    (`older_format` counts values still in Fernet's AES-128, which a rotation
    seals again as AES-256-GCM), and the key exchange this install's TLS
    offers (`src.pq_tls`)."""
    from src import pq_tls, secret_storage
    return {"app_key_rotation_open": secret_storage.rotation_pending(),
            "webhook_key_rotation_open": os.path.exists(os.path.join(data_dir, ".key.next")),
            "at_rest": {"cipher": sealing.CIPHER, "older_cipher": sealing.LEGACY_CIPHER,
                        "older_format": _older_format(data_dir)},
            # `B2628`: and whether this install's connections are post-quantum.
            "key_exchange": pq_tls.report()}
