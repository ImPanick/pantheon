# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2411`. A labeled chat's messages are sealed at rest.

The key hierarchy (plan decision 5):

    key-encryption key (KEK), one per label
        simple: derived from the app key (`data/.app_key`) with HKDF; it sits
                beside the data, and the admin panel says so
        strict: derived from a key the admin keeps outside the data folder
                (``kek_ref``: a file path or ``env:NAME``); the label stays
                off until that key is readable
      -> label key, one per (person, label), stored wrapped by its KEK
         (`label_keys`)
        -> data key, one per chat, wrapped by each of the chat's label keys in
           turn, in the label set's order (`chat_data_keys`), so opening a
           Health + Financial chat takes both keys, never just one
          -> AES-256-GCM per message field, with the chat's id, the message's
             id, the label set and the field name as associated data, so a
             sealed row copied to another chat or another label set does not
             open.

Sealing is done in one place: mapper events on `ChatMessage`
(`install_sealing`). Before a row of a labeled chat is written its content and
metadata are sealed; after the write, and whenever a row is loaded, the object
holds plain text again. So every reader that loads messages through the ORM
gets plain text, and a raw read of the database file finds none. A reader that
selects the columns alone sees ciphertext, which fails closed; the few that
must see through it (an upload or image still in use) call `open_columns`.

Deleting a chat's data key (`shred`) is a crypto-shred: every copy of its
messages, backups included, stops opening.

`B2563`. Someone the chat's owner brings into a labeled chat gets their own
copy of its data key, wrapped by each of *their* label keys in turn
(`chat_participant_keys`, `wrap_for_participant`). A read or write made on
their behalf (`reading_as`) opens the chat through that copy alone: no copy,
nothing opens. Taking them out of the chat deletes it (`drop_participant_keys`)
and `shred` deletes every copy with the chat's own key.

Unwrapped keys are cached in this process for a few minutes, keyed by the
wrapped bytes they came from. Keys are never logged and never written to an
event.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import os
import threading
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from src.label_policy import SET_SEP, parse_set

logger = logging.getLogger(__name__)

#: Every sealed value starts with this, so a sealed field is never mistaken
#: for text and a format change can be told apart later.
PREFIX = "pv1:"

#: What a reader sees in place of a message whose key is not available.
SEALED_PLACEHOLDER = "[This message is sealed, and its label's key is not available here.]"

_CACHE_TTL = 600.0
_cache: Dict[str, Tuple[bytes, float]] = {}
_cache_lock = threading.Lock()
_MEMO = "pantheon_label_memo"


class LabelKeyMissing(RuntimeError):
    """A label's key cannot be opened here: a strict label's external key is
    missing, or a wrapped key does not open. Writing to that chat stops."""


# ── Primitives ──────────────────────────────────────────────────────────────

def _hkdf(material: bytes, info: str) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=b"pantheon-labels",
                info=info.encode()).derive(material)


def _encrypt(key: bytes, data: bytes, aad: str) -> bytes:
    nonce = os.urandom(12)
    return nonce + AESGCM(key).encrypt(nonce, data, aad.encode())


def _decrypt(key: bytes, blob: bytes, aad: str) -> bytes:
    return AESGCM(key).decrypt(blob[:12], blob[12:], aad.encode())


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _unb64(text: str) -> bytes:
    return base64.b64decode(text.encode())


def _cached(blob: str, aad: str, opener) -> bytes:
    """Unwrap *blob* once per few minutes. Keyed by the wrapped bytes and the
    associated data, so a cached key can only ever be the one those bytes
    hold."""
    ck = hashlib.sha256((aad + "|" + blob).encode()).hexdigest()
    now = time.monotonic()
    with _cache_lock:
        hit = _cache.get(ck)
        if hit and hit[1] > now:
            return hit[0]
    value = opener()
    with _cache_lock:
        _cache[ck] = (value, now + _CACHE_TTL)
        if len(_cache) > 4096:
            for k in [k for k, (_, exp) in _cache.items() if exp <= now]:
                _cache.pop(k, None)
    return value


def forget_cached_keys() -> None:
    """Drop every unwrapped key this process holds (key rotation, tests)."""
    with _cache_lock:
        _cache.clear()


def seal(text: Optional[str], key: bytes, aad: str) -> Optional[str]:
    if text is None:
        return None
    return PREFIX + _b64(_encrypt(key, str(text).encode("utf-8"), aad))


def open_sealed(value: Optional[str], key: bytes, aad: str) -> Optional[str]:
    if value is None:
        return None
    if not str(value).startswith(PREFIX):
        raise ValueError("not a sealed value")
    return _decrypt(key, _unb64(str(value)[len(PREFIX):]), aad).decode("utf-8")


def message_aad(session_id: str, message_id: str, label_set: str, field: str) -> str:
    return f"pantheon-msg|{session_id}|{message_id}|{label_set}|{field}"


# ── Key-encryption keys ─────────────────────────────────────────────────────

def _app_key() -> bytes:
    from src.secret_storage import _load_or_create_key
    return _load_or_create_key()


def _app_keys() -> list:
    """Every app key a simple label key may be wrapped under, newest first.
    Two only while an app-key rotation is under way (`B2454`)."""
    from src.secret_storage import key_ring
    newest = _app_key()
    ring = key_ring()
    if not ring or ring[0] != newest:
        return [newest]
    return ring


#: A strict key this long or longer keeps 128 bits against a quantum search.
STRICT_KEY_FULL_BYTES = 32


def _read_strict_material(kek_ref: Optional[str]) -> Tuple[Optional[bytes], str]:
    """The external key a strict label names, and a reason when there is
    none. ``env:NAME`` reads an environment variable; anything else is a file
    path, which must sit outside the data folder (a key beside the data it
    guards protects nothing)."""
    ref = (kek_ref or "").strip()
    if not ref:
        return None, "no key location is set (a file path, or env:NAME)"
    if ref.startswith("env:"):
        value = os.environ.get(ref[4:].strip(), "")
        if len(value.strip()) < 16:
            return None, f"the environment variable {ref[4:].strip()} is not set to a key of at least 16 characters"
        return value.strip().encode(), ""
    path = Path(ref).expanduser()
    try:
        from src.constants import DATA_DIR
        data_dir = Path(DATA_DIR).resolve()
        if path.resolve() == data_dir or data_dir in path.resolve().parents:
            return None, "the key file sits inside the data folder; keep it on another volume"
    except Exception:
        # A path that won't resolve (an unmounted volume) is reported by the read below.
        pass
    try:
        raw = path.read_bytes().strip()
    except OSError as e:
        return None, f"the key file cannot be read ({e.__class__.__name__})"
    if len(raw) < 16:
        return None, "the key file holds fewer than 16 bytes"
    return raw, ""


def strict_kek_status(kek_ref: Optional[str]) -> Dict[str, Any]:
    """Whether a strict label's external key is readable, with its
    fingerprint (never the key) when it is."""
    material, why = _read_strict_material(kek_ref)
    if material is None:
        return {"present": False, "fingerprint": None, "detail": why, "short": False}
    fp = hashlib.sha256(_hkdf(material, "pantheon-kek-fingerprint")).hexdigest()[:16]
    # A key opens with as little as 16 bytes, so no label already on locks.
    # Under 32, a quantum search (Grover) leaves it under 128 bits of work.
    return {"present": True, "fingerprint": fp, "detail": "present",
            "short": len(material) < STRICT_KEY_FULL_BYTES}


def recovery_copy(label_key: str, label_name: str, kek_ref: Optional[str]) -> Optional[str]:
    """`B2424`. The text of a strict label's recovery copy: the external key
    itself (base64), where it is read from, and its fingerprint, which the
    admin types back to confirm they saved it. None when the key is not
    readable. Only the admin route that audits the download calls this."""
    material, _why = _read_strict_material(kek_ref)
    if material is None:
        return None
    fp = strict_kek_status(kek_ref)["fingerprint"]
    return "\n".join([
        "Pantheon sensitivity label: recovery copy of a strict key",
        f"Label: {label_name} ({label_key})",
        f"Read from: {kek_ref}",
        f"Fingerprint: {fp}",
        "Key (base64 of the key's bytes exactly as stored):",
        base64.b64encode(material).decode("ascii"),
        "",
        "Keep this somewhere other than the Pantheon server and its backups.",
        "Anyone holding it can open this label's chats wherever the data is copied.",
        "To restore: write the decoded bytes back to the same file, or set the same",
        "environment variable to them, and restart Pantheon.",
        "",
    ])


def _simple_kek(app_key: bytes, kek_id: str, label: str) -> bytes:
    return _hkdf(app_key, f"pantheon-label-kek|{label}|{kek_id}")


def _kek(kek_id: str, label: str, kek_ref: Optional[str]) -> bytes:
    """The KEK *kek_id* names, for *label*."""
    if kek_id.startswith("simple:g"):
        return _simple_kek(_app_key(), kek_id, label)
    if kek_id.startswith("strict:"):
        material, why = _read_strict_material(kek_ref)
        if material is None:
            raise LabelKeyMissing(f"the {label} label's key is missing: {why}")
        status = strict_kek_status(kek_ref)
        if f"strict:{status['fingerprint']}" != kek_id:
            raise LabelKeyMissing(f"the {label} label's key is not the one its data was sealed with")
        return _hkdf(material, f"pantheon-label-kek|{label}|strict")
    raise LabelKeyMissing(f"unknown key id for {label}")


def _simple_generation(rows) -> int:
    gens = [int(k[len("simple:g"):]) for (k,) in rows
            if k and k.startswith("simple:g") and k[len("simple:g"):].isdigit()]
    return max(gens) if gens else 1


def current_kek_id(conn_or_db, label_row: Any) -> str:
    """The KEK a new label key for *label_row* is wrapped with."""
    from sqlalchemy import text
    if getattr(label_row, "key_mode", "simple") == "strict":
        status = strict_kek_status(getattr(label_row, "kek_ref", None))
        if not status["present"]:
            raise LabelKeyMissing(f"the {label_row.name} label's key is missing: {status['detail']}")
        return f"strict:{status['fingerprint']}"
    rows = conn_or_db.execute(text("SELECT DISTINCT kek_id FROM label_keys")).all()
    return f"simple:g{_simple_generation(rows)}"


def _label_key_aad(owner: str, label: str) -> str:
    return f"pantheon-label-key|{owner}|{label}"


# ── Label keys and chat data keys ───────────────────────────────────────────

def ensure_label_key(db, owner: Optional[str], label_row: Any) -> bytes:
    """*owner*'s key for *label_row*, made and stored wrapped the first time."""
    from core.database import LabelKey, utcnow_naive
    who = owner or ""
    row = db.query(LabelKey).filter(LabelKey.owner == who,
                                    LabelKey.label == label_row.key).first()
    if row is not None:
        return _open_label_key(row.wrapped_key, row.kek_id, who, label_row.key,
                               getattr(label_row, "kek_ref", None))
    kek_id = current_kek_id(db, label_row)
    raw = os.urandom(32)
    kek = _kek(kek_id, label_row.key, getattr(label_row, "kek_ref", None))
    db.add(LabelKey(owner=who, label=label_row.key, kek_id=kek_id,
                    wrapped_key=_b64(_encrypt(kek, raw, _label_key_aad(who, label_row.key))),
                    created_at=utcnow_naive()))
    db.flush()
    return raw


def _open_label_key(wrapped: str, kek_id: str, owner: str, label: str,
                    kek_ref: Optional[str]) -> bytes:
    aad = _label_key_aad(owner, label) + "|" + kek_id

    def opener():
        keks = ([_simple_kek(k, kek_id, label) for k in _app_keys()]
                if kek_id.startswith("simple:g") else [_kek(kek_id, label, kek_ref)])
        err = None
        for kek in keks:
            try:
                return _decrypt(kek, _unb64(wrapped), _label_key_aad(owner, label))
            except Exception as e:  # noqa: BLE001 — the next key in the ring may open it
                err = e
        raise LabelKeyMissing(f"the {label} key does not open ({err.__class__.__name__})") from None
    return _cached(wrapped, aad, opener)


def _chat_key_aad(session_id: str, label_set: str, label: str) -> str:
    return f"pantheon-chat-key|{session_id}|{label_set}|{label}"


def create_chat_key(db, session_id: str, owner: Optional[str], label_rows) -> bytes:
    """Make *session_id*'s data key and store it wrapped by each label key in
    the set's order. Returns the data key."""
    from core.database import ChatDataKey, utcnow_naive
    rows = sorted(label_rows, key=lambda r: r.key)
    label_set = SET_SEP.join(r.key for r in rows)
    data_key = os.urandom(32)
    blob = data_key
    for r in rows:
        lk = ensure_label_key(db, owner, r)
        blob = _encrypt(lk, blob, _chat_key_aad(session_id, label_set, r.key))
    db.merge(ChatDataKey(session_id=session_id, owner=owner, label_set=label_set,
                         wrapped_key=_b64(blob), created_at=utcnow_naive()))
    db.flush()
    return data_key


def _unwrap_chat_key(conn, session_id: str, owner: Optional[str], label_set: str) -> bytes:
    """Open *session_id*'s data key with every one of its label keys, last
    layer first. Raises `LabelKeyMissing` if any key is missing."""
    from sqlalchemy import text
    row = conn.execute(text(
        "SELECT wrapped_key, label_set FROM chat_data_keys WHERE session_id = :sid"),
        {"sid": session_id}).first()
    if row is None:
        raise LabelKeyMissing("this chat's key is gone (it was shredded)")
    wrapped, key_set = row[0], row[1]
    if key_set != label_set:
        raise LabelKeyMissing("this chat's key was made for another label set")
    who = owner or ""
    return _cached(wrapped, f"chat|{session_id}|{label_set}|{who}",
                   lambda: _peel(conn, wrapped, label_set, who, "this chat's owner",
                                 lambda label: _chat_key_aad(session_id, label_set, label)))


def _peel(conn, wrapped: str, label_set: str, who: str, whose: str, aad_of) -> bytes:
    """Open a data key wrapped by *who*'s label keys, last layer first."""
    from sqlalchemy import text
    blob = _unb64(wrapped)
    for label in reversed(parse_set(label_set)):
        lrow = conn.execute(text(
            "SELECT wrapped_key, kek_id FROM label_keys WHERE owner = :o AND label = :l"),
            {"o": who, "l": label}).first()
        if lrow is None:
            raise LabelKeyMissing(f"the {label} key for {whose} is missing")
        cat = conn.execute(text(
            "SELECT kek_ref FROM sensitivity_labels WHERE key = :l"), {"l": label}).first()
        lk = _open_label_key(lrow[0], lrow[1], who, label, cat[0] if cat else None)
        try:
            blob = _decrypt(lk, blob, aad_of(label))
        except Exception:
            raise LabelKeyMissing("this chat's key does not open with its label keys") from None
    return blob


def shred(db, session_id: str) -> bool:
    """Destroy *session_id*'s data key. Every sealed copy of the chat, in the
    database or in a backup, stops opening. `B2563`: so does every copy of
    the key wrapped for someone in the chat."""
    from core.database import ChatDataKey
    n = db.query(ChatDataKey).filter(ChatDataKey.session_id == session_id).delete(
        synchronize_session=False)
    drop_participant_keys(db, session_id)
    return bool(n)


# ── The key wrapped for each person in a chat (`B2563`) ─────────────────────

#: The person a read or write is made for, when it is not the chat's owner:
#: their account id. Set with `reading_as`.
_READER: ContextVar[Optional[str]] = ContextVar("pantheon_label_reader", default=None)


def participant_owner(account_id: str) -> str:
    """Whose label keys wrap a person's copy: their permanent account id, so
    a rename leaves the copy opening (`label_keys.owner`)."""
    return f"id:{account_id}"


@contextmanager
def reading_as(account_id: Optional[str]):
    """Open labeled chats, in this block, as *account_id*: through the copy of
    each chat's key wrapped for them, or not at all. Their own chats still
    open with their own keys."""
    token = _READER.set(account_id or None)
    try:
        yield
    finally:
        _READER.reset(token)


def _participant_key_aad(session_id: str, label_set: str, label: str, account_id: str) -> str:
    return f"pantheon-chat-key|{session_id}|{label_set}|{label}|for:{account_id}"


def wrap_for_participant(db, session_id: str, account_id: str) -> bool:
    """Wrap *session_id*'s data key for *account_id*, by each of their label
    keys in the set's order, and store the copy. Answers False for a chat with
    no labels. Raises `LabelKeyMissing` when the chat's key or a label is not
    available here."""
    from core.database import ChatParticipantKey, utcnow_naive
    from src.label_policy import rows_for
    token = _READER.set(None)   # the owner's key opens the one being wrapped
    try:
        label_set, data_key = chat_key_for(db, session_id)
    finally:
        _READER.reset(token)
    if not label_set:
        return False
    keys = parse_set(label_set)
    rows = {r.key: r for r in rows_for(db, keys)}
    if any(k not in rows for k in keys):
        raise LabelKeyMissing("a label of this chat is no longer in the catalog")
    who = participant_owner(account_id)
    blob = data_key
    for k in keys:
        lk = ensure_label_key(db, who, rows[k])
        blob = _encrypt(lk, blob, _participant_key_aad(session_id, label_set, k, account_id))
    db.merge(ChatParticipantKey(session_id=session_id, account_id=account_id, label_set=label_set,
                                wrapped_key=_b64(blob), created_at=utcnow_naive()))
    db.flush()
    return True


def drop_participant_keys(db, session_id: str, account_ids=None) -> int:
    """Delete the copies of *session_id*'s key wrapped for *account_ids* (for
    everyone in it when None). Answers how many went."""
    from core.database import ChatParticipantKey
    q = db.query(ChatParticipantKey).filter(ChatParticipantKey.session_id == session_id)
    if account_ids is not None:
        ids = [a for a in account_ids if a]
        if not ids:
            return 0
        q = q.filter(ChatParticipantKey.account_id.in_(ids))
    n = q.delete(synchronize_session=False)
    forget_session_memo(db, session_id)
    return int(n or 0)


def participant_key_holders(db, session_id: str) -> list:
    """Who holds a copy of *session_id*'s key."""
    from core.database import ChatParticipantKey
    return [a for (a,) in db.query(ChatParticipantKey.account_id)
            .filter(ChatParticipantKey.session_id == session_id).all()]


def forget_participant(db, account_id: Optional[str]) -> int:
    """An erased account: every copy of a chat's key wrapped for it, and the
    label keys that wrapped them, go. Answers how many copies."""
    from core.database import ChatParticipantKey, LabelKey
    if not account_id:
        return 0
    n = db.query(ChatParticipantKey).filter(ChatParticipantKey.account_id == account_id).delete(
        synchronize_session=False)
    db.query(LabelKey).filter(LabelKey.owner == participant_owner(account_id)).delete(
        synchronize_session=False)
    return int(n or 0)


def _unwrap_participant_key(conn, session_id: str, account_id: str, label_set: str) -> bytes:
    """Open *session_id*'s data key through the copy wrapped for
    *account_id*. Raises `LabelKeyMissing` when there is none."""
    from sqlalchemy import text
    row = conn.execute(text(
        "SELECT wrapped_key, label_set FROM chat_participant_keys "
        "WHERE session_id = :sid AND account_id = :a"), {"sid": session_id, "a": account_id}).first()
    if row is None:
        raise LabelKeyMissing("this chat's key was not shared with you")
    wrapped, key_set = row[0], row[1]
    if key_set != label_set:
        raise LabelKeyMissing("this chat's key was shared with you for another label set")
    who = participant_owner(account_id)
    return _cached(wrapped, f"chat|{session_id}|{label_set}|for:{account_id}",
                   lambda: _peel(conn, wrapped, label_set, who, "you",
                                 lambda label: _participant_key_aad(session_id, label_set, label,
                                                                    account_id)))


def rewrap_for_app_key(db) -> Dict[str, int]:
    """`B2454`. Rewrap every simple label key under the newest app key,
    keeping its key id. Rows already under it are left alone, so a rotation
    that stopped part way finishes here. The label keys themselves, and so
    every chat key and message, stay as they are."""
    from core.database import LabelKey, utcnow_naive
    newest = _app_key()
    done = 0
    for row in db.query(LabelKey).filter(LabelKey.kek_id.like("simple:%")).all():
        aad = _label_key_aad(row.owner, row.label)
        try:
            _decrypt(_simple_kek(newest, row.kek_id, row.label), _unb64(row.wrapped_key), aad)
            continue
        except Exception:  # noqa: BLE001 — not yet under the new key
            pass
        raw = _open_label_key(row.wrapped_key, row.kek_id, row.owner, row.label, None)
        row.wrapped_key = _b64(_encrypt(_simple_kek(newest, row.kek_id, row.label), raw, aad))
        row.rotated_at = utcnow_naive()
        done += 1
    db.commit()
    forget_cached_keys()
    return {"rewrapped": done}


def simple_keys_all_under(db, app_key: bytes) -> bool:
    """Whether every simple label key opens with *app_key* alone."""
    from core.database import LabelKey
    for row in db.query(LabelKey).filter(LabelKey.kek_id.like("simple:%")).all():
        try:
            _decrypt(_simple_kek(app_key, row.kek_id, row.label), _unb64(row.wrapped_key),
                     _label_key_aad(row.owner, row.label))
        except Exception:  # noqa: BLE001
            return False
    return True


def rewrap_all(db) -> Dict[str, int]:
    """Rotate the simple KEK: rewrap every label key wrapped by a simple KEK
    under the next generation. The label keys themselves, and so every chat
    key and message, stay as they are. Strict labels keep their own keys."""
    from sqlalchemy import text
    from core.database import LabelKey, SensitivityLabel, utcnow_naive
    gen = _simple_generation(db.execute(text("SELECT DISTINCT kek_id FROM label_keys")).all()) + 1
    new_id = f"simple:g{gen}"
    refs = {r.key: r.kek_ref for r in db.query(SensitivityLabel).all()}
    done = 0
    for row in db.query(LabelKey).filter(LabelKey.kek_id.like("simple:%")).all():
        raw = _open_label_key(row.wrapped_key, row.kek_id, row.owner, row.label, refs.get(row.label))
        kek = _kek(new_id, row.label, None)
        row.wrapped_key = _b64(_encrypt(kek, raw, _label_key_aad(row.owner, row.label)))
        row.kek_id = new_id
        row.rotated_at = utcnow_naive()
        done += 1
    db.commit()
    forget_cached_keys()
    return {"rewrapped": done, "generation": gen}


def kek_status(db) -> Dict[str, Any]:
    """Where the keys stand, for the admin panel: the simple KEK's generation
    and its warning, and each strict label's key presence."""
    from sqlalchemy import text
    from src.label_policy import catalog
    gen = _simple_generation(db.execute(text("SELECT DISTINCT kek_id FROM label_keys")).all())
    labels = []
    for r in catalog(db):
        if r.key_mode == "strict":
            st = strict_kek_status(r.kek_ref)
            labels.append({"key": r.key, "name": r.name, "mode": "strict",
                           "present": st["present"], "detail": st["detail"],
                           "fingerprint": st["fingerprint"], "short": st["short"],
                           "fingerprint_matches": (not r.kek_fingerprint
                                                   or r.kek_fingerprint == st["fingerprint"]),
                           # `B2424` / `B2425`
                           "recovery_confirmed": bool(getattr(r, "recovery_confirmed_at", None)),
                           "locked": bool(getattr(r, "key_locked_at", None))})
        else:
            labels.append({"key": r.key, "name": r.name, "mode": "simple", "present": True,
                           "detail": "derived from the app key, which sits beside the data"})
    return {"simple_generation": gen,
            "simple_warning": ("Simple keys are derived from data/.app_key, which sits "
                               "beside the data it protects. Anyone with a copy of the "
                               "data folder can open simple-key labels; use strict mode "
                               "for a key kept elsewhere."),
            "labels": labels}


# ── Sealing on the mapper ───────────────────────────────────────────────────

def _memo(orm_session) -> dict:
    if orm_session is None:
        return {}
    return orm_session.info.setdefault(_MEMO, {})


def forget_session_memo(orm_session, session_id: Optional[str] = None) -> None:
    """Forget what this ORM session knows of a chat's labels (after they
    change)."""
    if orm_session is None:
        return
    memo = orm_session.info.get(_MEMO)
    if memo is None:
        return
    if session_id is None:
        memo.clear()
    else:
        memo.pop(session_id, None)
        for key in [k for k in memo if isinstance(k, tuple) and k[0] == session_id]:
            memo.pop(key, None)   # `B2563`: what it knew as each reader


def _chat_state(conn, orm_session, session_id: str):
    """``(label_set, data_key, error)`` for *session_id*: label_set None for an
    unlabeled chat, error set when its key cannot be opened."""
    memo = _memo(orm_session)
    reader = _READER.get()   # `B2563`
    memo_key = (session_id, reader) if reader else session_id
    if memo_key in memo:
        return memo[memo_key]
    from sqlalchemy import text
    # `B2427`. A message row written in a compartment arrives on the
    # compartment's connection; the chat's row and its keys are in the main
    # database, read in the same transaction so a key made a moment ago is seen.
    from core.label_stores import main_connection
    conn = main_connection(conn, orm_session)
    row = conn.execute(text("SELECT owner, label_set, owner_id FROM sessions WHERE id = :sid"),
                       {"sid": session_id}).first()
    if row is None or not row[1]:
        state = (None, None, None)
    else:
        try:
            if reader and not _is_owner(row[0], row[2], reader):
                key = _unwrap_participant_key(conn, session_id, reader, row[1])
            else:
                key = _unwrap_chat_key(conn, session_id, row[0], row[1])
            state = (row[1], key, None)
        except LabelKeyMissing as e:
            state = (row[1], None, str(e))
    if orm_session is not None:
        memo[memo_key] = state
    return state


def _is_owner(owner: Optional[str], owner_id: Optional[str], account_id: str) -> bool:
    if owner_id:
        return owner_id == account_id
    from src.owner_ids import account_id_of
    return bool(owner) and account_id_of(owner) == account_id


class _SealSpec:
    """How one model's rows are sealed: which fields, which chat's key, and
    the id its associated data names."""

    def __init__(self, fields, sid_of=None, ident_of=None):
        self.fields = tuple(fields)
        self.sid_of = sid_of
        self.ident_of = ident_of


#: `ChatMessage` by default; `install_sealing` adds the rest (`B2429`).
_SPECS: dict = {}
_DEFAULT_SPEC = _SealSpec(("content", "meta_data"))


def _spec(target) -> "_SealSpec":
    return _SPECS.get(type(target), _DEFAULT_SPEC)


def _sid(spec, conn, orm_session, target) -> Optional[str]:
    if spec.sid_of is None:
        return target.__dict__.get("session_id") or getattr(target, "session_id", None)
    return spec.sid_of(conn, orm_session, target)


def _ident(spec, target, *, assign: bool) -> Optional[str]:
    if spec.ident_of is not None:
        return spec.ident_of(target)
    if assign and not getattr(target, "id", None):
        target.id = str(uuid.uuid4())
    return target.__dict__.get("id") or getattr(target, "id", None)


def _seal_target(conn, orm_session, target, *, insert: bool) -> None:
    from sqlalchemy import inspect as sa_inspect
    spec = _spec(target)
    sid = _sid(spec, conn, orm_session, target)
    if not sid:
        if insert:
            target.sealed = False
        return
    label_set, key, err = _chat_state(conn, orm_session, sid)
    if not label_set:
        if insert:
            target.sealed = False
        return
    if not insert:
        if spec is not _DEFAULT_SPEC and not getattr(target, "sealed", False):
            # A goal record written plain (its goal was not labeled) stays
            # plain: half a row sealed would open as neither.
            return
        state = sa_inspect(target)
        changed = [f for f in spec.fields
                   if state.attrs[f].history.has_changes()]
        if not changed:
            return
    else:
        changed = list(spec.fields)
    if key is None:
        raise LabelKeyMissing(err or "this chat's key is not available")
    ident = _ident(spec, target, assign=True)
    plain = {}
    for f in changed:
        value = getattr(target, f)
        plain[f] = value
        setattr(target, f, seal(value, key, message_aad(sid, ident, label_set, f)))
    if insert:
        # Unchanged fields of an update are already sealed in the row.
        target.sealed = True
    target.__dict__["_pv_plain"] = plain


def _before_insert(mapper, connection, target):
    from sqlalchemy.orm import object_session
    _seal_target(connection, object_session(target), target, insert=True)


def _before_update(mapper, connection, target):
    from sqlalchemy.orm import object_session
    _seal_target(connection, object_session(target), target, insert=False)


def _after_write(mapper, connection, target):
    from sqlalchemy.orm.attributes import set_committed_value
    plain = target.__dict__.pop("_pv_plain", None)
    if plain:
        for f, value in plain.items():
            set_committed_value(target, f, value)


def _open_target(target, orm_session, attrs=None) -> None:
    from sqlalchemy.orm.attributes import set_committed_value
    if not target.__dict__.get("sealed"):
        return
    spec = _spec(target)
    fields = [f for f in spec.fields
              if f in target.__dict__ and (attrs is None or f in attrs)]
    if not fields:
        return
    try:
        conn = orm_session.connection()
        sid = _sid(spec, conn, orm_session, target)
        label_set, key, err = _chat_state(conn, orm_session, sid)
        if key is None:
            raise LabelKeyMissing(err or "no key")
        ident = _ident(spec, target, assign=False)
        for f in fields:
            set_committed_value(target, f, open_sealed(
                target.__dict__[f], key, message_aad(sid, ident, label_set, f)))
    except Exception as e:
        logger.warning("sealed row %s did not open: %s", type(target).__name__,
                       e.__class__.__name__)
        for f in fields:
            set_committed_value(target, f, None if f == "meta_data" else SEALED_PLACEHOLDER)
        target.__dict__["_pv_unopened"] = True


def _on_load(target, context):
    _open_target(target, context.session)


def _on_refresh(target, context, attrs):
    _open_target(target, context.session, attrs)


_installed = set()


def install_sealing(model, fields=None, *, sid_of=None, ident_of=None) -> None:
    """Seal and open *model*'s rows in its mapper events. Called once, where
    the model is defined. `ChatMessage` seals ``content`` and ``meta_data``
    with its own chat's key; `B2429` adds the Apollo goal records, whose
    *fields* are sealed with their goal's labeled chat's key (*sid_of*:
    ``(connection, orm session, row) -> chat id or None``), named in the
    associated data by *ident_of* (``row -> id``). Each model needs a
    ``sealed`` column."""
    from sqlalchemy import event
    if model in _installed:
        return
    if fields is not None:
        _SPECS[model] = _SealSpec(fields, sid_of, ident_of)
    event.listen(model, "before_insert", _before_insert)
    event.listen(model, "before_update", _before_update)
    event.listen(model, "after_insert", _after_write)
    event.listen(model, "after_update", _after_write)
    event.listen(model, "load", _on_load)
    event.listen(model, "refresh", _on_refresh)
    _installed.add(model)


def chat_key_for(db, session_id: str) -> Tuple[Optional[str], Optional[bytes]]:
    """``(label_set, data_key)`` of a chat; ``(None, None)`` for an unlabeled
    one. Raises `LabelKeyMissing` when the chat is labeled and its key does
    not open."""
    label_set, key, err = _chat_state(db.connection(), db, session_id)
    if label_set and key is None:
        raise LabelKeyMissing(err or "this chat's key is not available")
    return label_set, key


def keyed_hash(key: bytes, text: str) -> str:
    """A stable stand-in for a word in a labeled chat (a tag's slug): the
    same word gives the same hash in that chat, and nothing else."""
    import hmac
    return "s:" + hmac.new(key, text.encode("utf-8"), hashlib.sha256).hexdigest()[:24]


def open_columns(db, session_id: str, message_id: str, content: Optional[str],
                 meta: Optional[str], sealed: bool) -> Tuple[Optional[str], Optional[str]]:
    """For a reader that selected the columns alone and must see through a
    sealed row (an upload or picture a labeled chat still uses): the plain
    values, or ``(None, None)`` when the key is not available."""
    if not sealed:
        return content, meta
    try:
        conn = db.connection()
        label_set, key, _err = _chat_state(conn, db, session_id)
        if key is None:
            return None, None
        return (open_sealed(content, key, message_aad(session_id, message_id, label_set, "content")),
                open_sealed(meta, key, message_aad(session_id, message_id, label_set, "meta_data")))
    except Exception:
        return None, None


def iter_sealed_rows(db, *, session_id: Optional[str] = None,
                     exclude_session: Optional[str] = None, owners=None):
    """Every sealed message the columns-only readers must still see through,
    opened: ``(session_id, owner, content, metadata)``. For checks that keep
    something alive (an upload or picture a labeled chat still uses), which
    must count a labeled chat's references or they would delete what it
    shows. A row whose key is missing yields ``(sid, owner, None, None)``."""
    from core.database import ChatMessage, Session as DbSession
    q = (db.query(ChatMessage.id, ChatMessage.session_id, DbSession.owner,
                  ChatMessage.content, ChatMessage.meta_data)
         .join(DbSession, DbSession.id == ChatMessage.session_id)
         .filter(ChatMessage.sealed.is_(True)))
    if session_id is not None:
        q = q.filter(ChatMessage.session_id == session_id)
    if exclude_session is not None:
        q = q.filter(ChatMessage.session_id != exclude_session)
    if owners is not None:
        owners = list(owners)
        if None in owners:
            q = q.filter((DbSession.owner.in_([o for o in owners if o is not None]))
                         | DbSession.owner.is_(None))
        else:
            q = q.filter(DbSession.owner.in_(owners))
    for mid, sid, owner, content, meta in q.yield_per(500):
        c, m = open_columns(db, sid, mid, content, meta, True)
        yield sid, owner, c, m
    # `B2427`. And every compartment's: its rows are not in this database,
    # and a check that keeps an upload alive must still count them.
    from core.label_stores import iter_compartment_messages
    wanted = None if owners is None else set(owners)
    for mid, sid, owner, content, meta in iter_compartment_messages(
            db.get_bind(), session_id=session_id, exclude_session=exclude_session):
        if wanted is not None and owner not in wanted:
            continue
        c, m = open_columns(db, sid, mid, content, meta, True)
        yield sid, owner, c, m


def open_backup_message(keys: Dict[str, Any], session_id: str, owner: Optional[str],
                        label_set: str, message_id: str, content: Optional[str],
                        main_bind) -> Optional[str]:
    """`B2427`. Open one message of a compartment backup with the wrapped keys
    the backup carries (``keys.json``), unwrapped by today's key-encryption
    keys: what a restore would need. Raises `LabelKeyMissing` when it does
    not open."""
    from sqlalchemy import text
    who = owner or ""
    dk = next((k for k in keys.get("data_keys", []) if k.get("session_id") == session_id), None)
    if dk is None or dk.get("label_set") != label_set:
        raise LabelKeyMissing("the backup has no key for this chat")
    blob = _unb64(dk["wrapped_key"])
    with main_bind.connect() as conn:
        for label in reversed(parse_set(label_set)):
            lk = next((k for k in keys.get("label_keys", [])
                       if k.get("owner") == who and k.get("label") == label), None)
            if lk is None:
                raise LabelKeyMissing(f"the backup has no {label} key for this chat's owner")
            cat = conn.execute(text("SELECT kek_ref FROM sensitivity_labels WHERE key = :l"),
                               {"l": label}).first()
            label_key = _open_label_key(lk["wrapped_key"], lk["kek_id"], who, label,
                                        cat[0] if cat else None)
            try:
                blob = _decrypt(label_key, blob, _chat_key_aad(session_id, label_set, label))
            except Exception:
                raise LabelKeyMissing("this chat's key does not open with its label keys") from None
    try:
        return open_sealed(content, blob, message_aad(session_id, message_id, label_set, "content"))
    except Exception:
        raise LabelKeyMissing("the message does not open with its chat's key") from None

