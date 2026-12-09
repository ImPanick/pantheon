# SPDX-License-Identifier: AGPL-3.0-or-later
import os
import json
import logging
from typing import Dict
from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from core.platform_compat import safe_chmod

from core.atomic_io import atomic_write_json

logger = logging.getLogger(__name__)

class APIKeyManager:
    def __init__(self, data_dir: str):
        self.data_dir = data_dir
        self.api_keys_file = os.path.join(data_dir, "api_keys.json")
        self.key_file = os.path.join(data_dir, ".key")
        
    def get_or_create_key(self) -> bytes:
        """Get or create encryption key for API keys"""
        if os.path.exists(self.key_file):
            # Older versions wrote .key with the process umask (often 0o644,
            # i.e. group/world-readable). Re-restrict on read so existing
            # installs heal without needing the key to be regenerated.
            safe_chmod(self.key_file, 0o600)
            with open(self.key_file, 'rb') as f:
                return f.read()
        else:
            key = Fernet.generate_key()
            with open(self.key_file, 'wb') as f:
                f.write(key)
            # This key decrypts every stored provider credential, so restrict it
            # to the owner (0o600) — it must not be group/world-readable. No-op
            # on Windows (files there are ACL-restricted to the user already).
            safe_chmod(self.key_file, 0o600)
            return key
    
    def _fernet(self):
        """The key, or while a rotation of it is open (`B2454`, `.key.next`)
        the new key to seal with and both to open with."""
        current = Fernet(self.get_or_create_key())
        nxt = self.key_file + ".next"
        if os.path.exists(nxt):
            try:
                with open(nxt, "rb") as f:
                    return MultiFernet([Fernet(f.read()), current])
            except (OSError, ValueError) as e:
                logger.warning("Ignoring an unusable %s: %s", nxt, e)
        return current

    def encrypt_api_key(self, api_key: str) -> str:
        """Encrypt an API key"""
        if not api_key:
            return ""
        return self._fernet().encrypt(api_key.encode()).decode()

    def decrypt_api_key(self, encrypted_key: str) -> str:
        """Decrypt an API key"""
        if not encrypted_key:
            return ""
        return self._fernet().decrypt(encrypted_key.encode()).decode()
    
    def _load_raw(self) -> Dict[str, str]:
        """Load the raw, still-encrypted keys dict from disk.

        Tolerates a missing/corrupt/wrong-shaped file by returning {} — the
        same robustness load() relies on at startup.
        """
        if not os.path.exists(self.api_keys_file):
            return {}
        try:
            with open(self.api_keys_file, 'r', encoding="utf-8") as f:
                encrypted_keys = json.load(f)
        except (json.JSONDecodeError, OSError) as e:
            # A corrupt/truncated api_keys.json must not crash load() (called on
            # startup via app_initializer) — treat it as no stored keys.
            logger.warning("Failed to read API keys file: %s", e)
            return {}
        if not isinstance(encrypted_keys, dict):
            # Legacy/wrong shape (e.g. a list) — .items() would raise. Ignore it.
            logger.warning("API keys file has unexpected shape (%s); ignoring", type(encrypted_keys).__name__)
            return {}

        return {
            str(provider): key
            for provider, key in encrypted_keys.items()
            if isinstance(key, str)
        }

    def save(self, provider: str, api_key: str):
        """Save encrypted API key to file.

        Operates on the raw (still-encrypted) on-disk dict so other providers'
        keys stay encrypted. Loading via load() first would decrypt them and
        write them back as plaintext, which then fails to decrypt on the next
        load() and silently drops those providers.

        `P3-16`, and this file is the one the row is named after: PandaOS
        permanently lost user API keys to a silent read failure followed by a
        destructive save, and the two halves of that were both here. `_load_raw`
        answers a corrupt or unreadable `api_keys.json` with `{}` — correct for
        `load()`, which is called at startup and must not crash the app — and
        this method then wrote `{provider: key}` over the whole store. One
        truncated file plus one key saved in the admin panel, and every other
        provider's key was gone with no error anywhere.

        `preserve_unreadable` refuses that write. It also replaces a hand-rolled
        atomic write whose temp file had a **fixed** name, so two concurrent
        saves raced for the same path — the exact hazard `core/atomic_io`'s
        docstring describes and solves with a random suffix.
        """
        keys = self._load_raw()
        keys[provider] = self.encrypt_api_key(api_key)
        atomic_write_json(self.api_keys_file, keys, preserve_unreadable=True)

    def load(self) -> Dict[str, str]:
        """Load and decrypt API keys"""
        encrypted_keys = self._load_raw()
        decrypted = {}
        for provider, key in encrypted_keys.items():
            try:
                decrypted[provider] = self.decrypt_api_key(key)
            except (InvalidToken, ValueError) as e:
                logger.warning("Failed to decrypt API key for %s: %s", provider, e)
        return decrypted
