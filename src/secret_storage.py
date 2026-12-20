# SPDX-License-Identifier: AGPL-3.0-or-later
"""
secret_storage.py

Symmetric encryption for secrets stored in the database and the JSON
stores. The key lives at `data/.app_key`, mode 0o600, generated on first
call. `data/` is gitignored so the key never ships with the repo.

Sealed with AES-256-GCM (`src.sealing`, post-quantum ready); values sealed
before that are Fernet (AES-128) and still open, until a key rotation seals
them again.

Threat model: protects against SQLite-file exfiltration (stolen
backup, leaked container layer, sibling-tenant read). Does **not**
protect against a process compromise — anyone who can read this
module's memory or the key file has plaintext.

Encrypted values carry an `enc:` prefix so the migration is
idempotent: passing an already-encrypted value to `encrypt()` is a
no-op; passing a plaintext value to `decrypt()` returns it
unchanged. That lets legacy rows coexist with new ones until a
single migration pass rewrites them.
"""

import os
import logging
from pathlib import Path

from src import sealing

from core.platform_compat import safe_chmod
from src.constants import APP_KEY_FILE

logger = logging.getLogger(__name__)

_KEY_PATH = Path(APP_KEY_FILE)
_PREFIX = "enc:"
_ring: "sealing.Ring | None" = None
#: Each store sealed under `.app_key` gets keys of its own from it.
PURPOSE = "app-secret"
# `B2454`: a rotation writes the new key here first. While it is there, new
# secrets are sealed with it and old ones still open with `.app_key`; when
# every secret is under it, it replaces `.app_key` and the old key is retired.
_NEXT_SUFFIX = ".next"


class KeyUnavailable(RuntimeError):
    """`.app_key` is there and this process cannot use it.

    Before this, an unreadable or damaged key surfaced only as "" from every
    `decrypt`, so a provider's API key went out empty and the provider's own
    401 was the first anyone heard of it (Cybertooth, 2026-11-24: LM Studio
    "rejecting the API key" and nothing in Pantheon saying why). Raised here so
    `decrypt` can log the real reason and `src.readiness` can fail the deploy
    check on it. Never cached: once the file is repaired the next call uses it.
    """


def _next_path() -> Path:
    return _KEY_PATH.with_name(_KEY_PATH.name + _NEXT_SUFFIX)


def _read_key(path: Path) -> bytes:
    try:
        key = path.read_bytes()
    except OSError as e:
        raise KeyUnavailable(
            f"{path} exists but this process can't read it "
            f"({e.__class__.__name__}: {e}). The saved secrets are still in "
            "the database: give the app's user read access to that file."
        ) from e
    try:
        sealing._raw(key)
    except (ValueError, TypeError) as e:
        raise KeyUnavailable(
            f"{path} is not a usable key ({e}). Restore it from a backup "
            "of the same data folder; a new key cannot read secrets saved "
            "with the old one."
        ) from e
    return key


def _load_or_create_key() -> bytes:
    """The newest key: `.app_key.next` while a rotation is under way
    (`B2454`), `.app_key` otherwise. Everything that seals or signs uses this
    one; `key_ring` is what opens."""
    nxt = _next_path()
    if nxt.exists():
        return _read_key(nxt)
    if _KEY_PATH.exists():
        return _read_key(_KEY_PATH)
    _KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
    key = sealing.new_key()
    _KEY_PATH.write_bytes(key)
    # POSIX: lock the key to 0o600. Windows: no-op (the user-profile data dir is
    # already ACL-restricted); safe_chmod swallows both cases.
    safe_chmod(_KEY_PATH, 0o600)
    logger.info(f"Generated new app key at {_KEY_PATH}")
    return key


def key_ring() -> list:
    """Every key a saved secret may be sealed with, newest first: the
    rotation's new key and `.app_key` during a rotation, `.app_key` alone
    otherwise."""
    newest = _load_or_create_key()
    if _next_path().exists() and _KEY_PATH.exists():
        current = _read_key(_KEY_PATH)
        if current != newest:
            return [newest, current]
    return [newest]


def rotation_pending() -> bool:
    return _next_path().exists()


def reset_cache() -> None:
    """Forget the loaded keys, so the next call reads the files again."""
    global _ring
    _ring = None


def get_ring() -> "sealing.Ring":
    """The ring every `enc:` value opens with. Raises `KeyUnavailable`."""
    global _ring
    if _ring is None:
        _ring = sealing.Ring(key_ring(), PURPOSE)
    return _ring


def encrypt(plaintext: str) -> str:
    """Encrypt a string. Empty input passes through. Already-encrypted
    values pass through unchanged so re-encrypting is a no-op."""
    if not plaintext:
        return plaintext or ""
    if plaintext.startswith(_PREFIX):
        return plaintext
    return _PREFIX + get_ring().seal_text(plaintext)


def decrypt(value: str) -> str:
    """Decrypt an `enc:`-prefixed value. Plaintext (legacy) passes
    through unchanged. Returns "" on decryption failure so a corrupt
    or rotated-key row degrades to "unconfigured" rather than 500."""
    if not value:
        return value or ""
    if not value.startswith(_PREFIX):
        return value
    try:
        return get_ring().open_text(value[len(_PREFIX):])
    except sealing.Unsealable:
        logger.error(
            "A saved secret can't be decrypted with %s: that key file is not the "
            "one it was saved with (replaced, regenerated, or this database came "
            "from another data folder). It reads as empty until the original key "
            "is restored or the secret is entered again. /api/ready names them.",
            _KEY_PATH,
        )
        return ""
    except KeyUnavailable as e:
        logger.error("A saved secret can't be read: %s", e)
        return ""
    except Exception as e:
        logger.error(f"Decrypt failure: {e}")
        return ""


def is_encrypted(value: str) -> bool:
    return bool(value) and value.startswith(_PREFIX)
