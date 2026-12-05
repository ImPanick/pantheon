# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2416`. The cloud notice of a labeled chat, and its record.

A labeled chat whose labels allow the cloud may use a cloud model, but the
first time a turn would reach a given provider its owner is told first: the
provider's name, that what they send will be kept on that company's servers
under its own retention policy, and whether an admin has a BAA with it on
file. Until the owner sends to it from that notice, the route guard
(`src/route_locality`) stops the call before anything leaves and the
composer shows the notice; their message stays in the composer.

The answer is kept per chat and provider (`chat_disclosures`), so every later
turn to that provider goes straight through, and is audited
(`disclosure_ack`), as every send past it is (`cloud_send`).
"""
from __future__ import annotations

from typing import Dict, List, Optional

#: What the notice says about where the words go, after the provider's name.
STORAGE_SENTENCE = ("Messages you send here will be stored on {provider}'s servers "
                    "under its own retention policy.")


def acknowledged(session_id: Optional[str], provider: Optional[str]) -> bool:
    """Whether the chat's owner has read the notice naming *provider* for
    *session_id*. Reads the database: call it off the event loop."""
    if not session_id or not provider:
        return False
    from core.database import ChatDisclosure, SessionLocal
    db = SessionLocal()
    try:
        return db.query(ChatDisclosure.provider).filter(
            ChatDisclosure.session_id == session_id,
            ChatDisclosure.provider == provider).first() is not None
    finally:
        db.close()


def acknowledge(db, *, session_id: str, owner: Optional[str], url: str,
                label_set: Optional[str]) -> Dict:
    """Record that *owner* chose to send this chat to the provider of *url*,
    in the caller's transaction (it commits nothing). Returns the record as
    the client shows it, with ``created`` true when it is new: the caller
    audits it with `audit_ack` once it has committed. Asking again changes
    nothing."""
    from core.database import ChatDisclosure, utcnow_naive
    from src.model_context import endpoint_baa_on_file, endpoint_id_for
    from src.route_locality import provider_label, provider_of
    provider = provider_of(url)
    if not provider:
        raise ValueError("That model has no provider to name.")
    row = db.query(ChatDisclosure).filter(
        ChatDisclosure.session_id == session_id,
        ChatDisclosure.provider == provider).first()
    if row is None:
        row = ChatDisclosure(session_id=session_id, provider=provider, owner=owner,
                             provider_label=provider_label(url),
                             endpoint_id=endpoint_id_for(url),
                             baa_on_file=bool(endpoint_baa_on_file(url)),
                             acknowledged_at=utcnow_naive())
        db.add(row)
        db.flush()
        return {**as_dict(row), "created": True, "endpoint_id": row.endpoint_id}
    return {**as_dict(row), "created": False, "endpoint_id": row.endpoint_id}


def audit_ack(record: Dict, *, session_id: str, owner: Optional[str],
              label_set: Optional[str]) -> None:
    """`disclosure_ack` in the label audit, for a record `acknowledge` made:
    where the chat may now go, never a word of it."""
    if not record.get("created"):
        return
    from src.events import record_label_audit
    from src.label_policy import parse_set
    record_label_audit("disclosure_ack", owner=owner, session_id=session_id,
                       labels=parse_set(label_set), actor=owner,
                       detail={"provider": record.get("provider"),
                               "baa_on_file": bool(record.get("baa_on_file")),
                               "endpoint_id": record.get("endpoint_id")})


def as_dict(row) -> Dict:
    return {"provider": row.provider, "provider_label": row.provider_label,
            "baa_on_file": bool(row.baa_on_file),
            "acknowledged_at": row.acknowledged_at.isoformat() + "Z" if row.acknowledged_at else None}


def for_session(db, session_id: str) -> List[Dict]:
    """The providers this chat's owner has been told about, oldest first."""
    from core.database import ChatDisclosure
    rows = (db.query(ChatDisclosure).filter(ChatDisclosure.session_id == session_id)
            .order_by(ChatDisclosure.acknowledged_at.asc()).all())
    return [as_dict(r) for r in rows]


def notice_sentence(notice: Dict) -> str:
    """The notice in one paragraph, as the composer's card shows it."""
    name = notice.get("provider_label") or "This provider"
    baa = ("An admin has a BAA with it on file." if notice.get("baa_on_file")
           else "No BAA with it is on file.")
    return f"{STORAGE_SENTENCE.format(provider=name)} {baa}"


__all__ = ["acknowledged", "acknowledge", "audit_ack", "as_dict", "for_session", "notice_sentence",
           "STORAGE_SENTENCE"]
