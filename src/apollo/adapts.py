# SPDX-License-Identifier: AGPL-3.0-or-later
"""The two things Apollo changes on its own, and the person's switch for each.

Apollo adapts in two ways without being told to (`voice.py`, `trust.py`): it
nudges its voice one step from the person's reactions, and after a run of clean
approvals for one kind of work it offers to "just do it". Both were built on
and stayed open questions in the owner's brief (2026-11-25: "don't build either
way without asking"). His answer (2026-11-26): "Keep both, add an off switch".

- `voice_nudges` off: Apollo is no longer told to nudge, a nudge it tries
  anyway is refused, and the dials stay where the person set them. Nudges it
  already made stay listed with their Undo.
- `just_do_it` off: Apollo asks every time. It makes no new offer, an offer
  still open is withdrawn, and a kind the person already granted is asked
  about again while the switch is off (the grant itself is kept, and applies
  again when the switch goes back on; "Ask me again" still removes one).

Per person, on until they turn one off; no row reads as both on.
"""
from __future__ import annotations

from typing import Any, Dict

from src.apollo.errors import ApolloRefused
from src.utc_clock import utcnow_naive  # `B2173`: the one clock

SWITCHES = ("voice_nudges", "just_do_it")


def _row(db, owner: str, *, make: bool = False):
    from core.database import ApolloAdapt
    r = db.query(ApolloAdapt).filter(ApolloAdapt.owner == owner).first()
    if r is None and make:
        r = ApolloAdapt(owner=owner, voice_nudges=True, just_do_it=True)
        db.add(r)
        db.flush()
    return r


def on(db, owner: str, switch: str) -> bool:
    """Whether `switch` is on for this person. On unless they turned it off."""
    if switch not in SWITCHES:
        raise ValueError(f"no such switch: {switch}")
    r = _row(db, owner)
    return True if r is None else bool(getattr(r, switch))


def read(db, owner: str) -> Dict[str, bool]:
    r = _row(db, owner)
    return {s: True if r is None else bool(getattr(r, s)) for s in SWITCHES}


def save(db, owner: str, switch: str, value: Any) -> bool:
    """Turn one switch on or off. Answers whether it changed."""
    if switch not in SWITCHES:
        raise ApolloRefused("That isn't one of Apollo's switches.")
    if not isinstance(value, bool):
        raise ApolloRefused("A switch is on or off.")
    r = _row(db, owner, make=True)
    if bool(getattr(r, switch)) == value:
        return False
    setattr(r, switch, value)
    r.updated_at = utcnow_naive()
    db.flush()
    return True
