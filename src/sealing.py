# SPDX-License-Identifier: AGPL-3.0-or-later
"""How Pantheon seals a value at rest: AES-256-GCM, post-quantum ready.

The owner, 2026-12-20: *"All encryption should incorporate post-quantum btw...
since pantheon will be able to process confidential/HIPAA."*

**Why this and not Fernet.** Fernet is AES-128-CBC with HMAC-SHA256. A quantum
computer running Grover's search halves a symmetric key's strength, so AES-128
falls to about 64 bits, below what NIST's category 1 and NSA's CNSA 2.0 ask for
data that has to stay secret for years. AES-256 keeps about 128 bits, and GCM
authenticates in the same pass. Nothing here uses public-key cryptography, so
Shor's algorithm has nothing to break.

**The keys do not change.** Every key file Pantheon already has (`.app_key`,
`.key`, each vault's key) holds 32 random bytes in Fernet's base64 form. The
AES-256 key is derived from all 32 with HKDF-SHA-384, separately for each
purpose, so a value sealed for one store does not open as another's. A key made
today is still a valid Fernet key, which is what lets a ring open both formats.

**Two formats, one ring.** A value sealed here reads ``v2:`` and base64url of
the 12-byte nonce, the ciphertext and the 16-byte tag. A Fernet token (it
always starts ``gAAAAA``) still opens with the same keys, so nothing saved
before this needs touching to keep working. Rotation (`src.key_rotation`) is
what moves old values over: anything not ``v2:`` under the newest key is
sealed again.
"""
from __future__ import annotations

import base64
import os
from typing import Iterable, Optional, Sequence

from cryptography.exceptions import InvalidTag
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

#: What a value sealed here starts with. Never the start of a Fernet token.
V2 = "v2:"
#: The cipher, for anything that reports it (Admin > Keys).
CIPHER = "AES-256-GCM"
LEGACY_CIPHER = "AES-128-CBC (Fernet)"

_NONCE = 12
_SALT = b"pantheon-seal-v2"


class Unsealable(ValueError):
    """No key in the ring opens this value, or it is not a sealed value."""


def new_key() -> bytes:
    """32 random bytes in the base64url form every key file already uses."""
    return base64.urlsafe_b64encode(os.urandom(32))


def _raw(key: bytes) -> bytes:
    """The 32 bytes a key file holds. Raises ValueError for anything else."""
    key = key.strip() if isinstance(key, bytes) else str(key).strip().encode()
    raw = base64.urlsafe_b64decode(key)
    if len(raw) != 32:
        raise ValueError("a key is 32 bytes of url-safe base64")
    return raw


def _aead_key(key: bytes, purpose: str) -> bytes:
    return HKDF(algorithm=hashes.SHA384(), length=32, salt=_SALT,
                info=f"pantheon-seal|{purpose}".encode()).derive(_raw(key))


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def is_current_format(token: str) -> bool:
    """Whether *token* is in this module's format (not a Fernet token)."""
    return isinstance(token, str) and token.startswith(V2)


class Ring:
    """The keys one store is sealed with, newest first. `seal` uses the
    newest; `open` tries each, in either format."""

    def __init__(self, keys: Sequence[bytes], purpose: str) -> None:
        keys = [k if isinstance(k, bytes) else str(k).encode() for k in keys]
        if not keys:
            raise ValueError("a ring needs a key")
        self.purpose = purpose
        self._aes = [AESGCM(_aead_key(k, purpose)) for k in keys]
        self._fernet = MultiFernet([Fernet(k) for k in keys])
        self._aad = f"pantheon-seal|{purpose}|v2".encode()

    def seal(self, plain: bytes) -> str:
        nonce = os.urandom(_NONCE)
        return V2 + _b64(nonce + self._aes[0].encrypt(nonce, plain, self._aad))

    def seal_text(self, plain: str) -> str:
        return self.seal(plain.encode("utf-8"))

    def _open_v2(self, token: str, aes: Iterable[AESGCM]) -> Optional[bytes]:
        try:
            blob = _unb64(token[len(V2):])
        except (ValueError, TypeError):
            return None
        if len(blob) < _NONCE + 16:
            return None
        for a in aes:
            try:
                return a.decrypt(blob[:_NONCE], blob[_NONCE:], self._aad)
            except InvalidTag:
                continue
        return None

    def open(self, token: str) -> bytes:
        """The plain bytes. Raises `Unsealable` when no key opens it."""
        if not isinstance(token, str) or not token:
            raise Unsealable("nothing to open")
        if token.startswith(V2):
            plain = self._open_v2(token, self._aes)
            if plain is None:
                raise Unsealable("no key in the ring opens this value")
            return plain
        try:
            return self._fernet.decrypt(token.encode("ascii"))
        except (InvalidToken, ValueError, UnicodeEncodeError, TypeError):
            raise Unsealable("no key in the ring opens this value") from None

    def open_text(self, token: str) -> str:
        return self.open(token).decode("utf-8")

    def state(self, token: str) -> str:
        """``current`` (this format, newest key), ``stale`` (opens, but older
        key or Fernet) or ``unreadable``."""
        if token.startswith(V2) and self._open_v2(token, self._aes[:1]) is not None:
            return "current"
        try:
            self.open(token)
        except Unsealable:
            return "unreadable"
        return "stale"

    def reseal(self, token: str) -> Optional[str]:
        """*token* sealed again under the newest key in this format, or None
        when it already is. Raises `Unsealable` when no key opens it."""
        if self.state(token) == "current":
            return None
        return self.seal(self.open(token))

