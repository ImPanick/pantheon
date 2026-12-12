# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2560` — numbered series for templates: `{{seq:invoice}}`.

Team collaboration plan, phase 6b, part 3: *"{{seq:invoice}}: a counter per
scope that never repeats or goes back, each number logged."* A series
belongs to the scope of the template that uses it, so every invoice template
of a group draws from the group's one invoice series:

  * a person's own template (and one they share) counts in
    `person:<account id>`;
  * a group's in `group:<group id>`;
  * one for everyone in `install`.

A number is taken when a document is made from the template, in the same
transaction that counts the use: the counter goes up by one in one `UPDATE`,
which locks its row (SQLite locks the file), so two people making invoices
at once get two numbers. A number taken is never given again, even when the
document made with it is never saved; each is a `template_numbers` row with
who took it, from which template and version, and when. A preview shows the
next number without taking it.

Erasing an account takes its own series with it (they were its templates');
the numbers it took in a group's or the install's series stay, read as
"Former member", as a ledger keeps its lines.
"""
from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError

from src.utc_clock import utcnow_naive


def scope_of(auth: Any, template: Any) -> str:
    """The scope a template's series count in."""
    scope = getattr(template, "scope", None) or "personal"
    if scope == "group" and template.group_id:
        return f"group:{template.group_id}"
    if scope == "everyone":
        return "install"
    owner_id = getattr(template, "owner_id", None)
    if not owner_id and template.owner and auth is not None:
        try:
            owner_id = auth.account_id(template.owner)
        except Exception:  # noqa: BLE001 — an owner with no id counts by name
            owner_id = None
    return f"person:{owner_id or ('name:' + str(template.owner or ''))}"[:64]


def peek(db: Any, scope_key: str, series: str) -> int:
    """The number the series gives next, without giving it."""
    from core.database import TemplateCounter
    row = db.query(TemplateCounter).filter(TemplateCounter.scope_key == scope_key,
                                           TemplateCounter.series == series).first()
    return (row.last if row else 0) + 1


def take(db: Any, scope_key: str, series: str) -> int:
    """Give the series' next number: one more than the last, never again."""
    from core.database import TemplateCounter
    for _ in range(3):
        moved = db.execute(update(TemplateCounter)
                           .where(TemplateCounter.scope_key == scope_key, TemplateCounter.series == series)
                           .values(last=TemplateCounter.last + 1, updated_at=utcnow_naive()))
        if moved.rowcount:
            db.flush()
            return int(db.query(TemplateCounter.last).filter(TemplateCounter.scope_key == scope_key,
                                                             TemplateCounter.series == series).scalar())
        try:
            with db.begin_nested():
                db.add(TemplateCounter(scope_key=scope_key, series=series, last=1, updated_at=utcnow_naive()))
            return 1
        except IntegrityError:
            continue          # someone started the series first: count on from theirs
    raise RuntimeError("could not take a number")


def log(db: Any, scope_key: str, series: str, number: int, text: str, *,
        template: Any, account_id: Optional[str]) -> None:
    """Write down a number given."""
    from core.database import TemplateNumber
    db.add(TemplateNumber(id=uuid.uuid4().hex, scope_key=scope_key, series=series, number=number,
                          text=str(text)[:120], template_id=getattr(template, "id", None),
                          template_version=getattr(template, "version", None) or 1,
                          taken_by_id=account_id, taken_at=utcnow_naive()))


def given(db: Any, auth: Any, scope_key: str, series: List[str], *, limit: int = 10) -> List[Dict[str, Any]]:
    """Each series' last number and the most recent ones given, for the
    people who may change the template."""
    from core.database import TemplateNumber
    out: List[Dict[str, Any]] = []
    for name in series:
        rows = (db.query(TemplateNumber).filter(TemplateNumber.scope_key == scope_key,
                                                TemplateNumber.series == name)
                .order_by(TemplateNumber.number.desc()).limit(limit).all())
        out.append({"series": name, "next": peek(db, scope_key, name),
                    "recent": [{"number": r.number, "text": r.text, "by": _name(auth, r.taken_by_id),
                                "at": r.taken_at.isoformat() if r.taken_at else None,
                                "version": r.template_version} for r in rows]})
    return out


def _name(auth: Any, account_id: Optional[str]) -> str:
    if not account_id:
        return ""
    try:
        name = auth.username_for_id(account_id)
    except Exception:  # noqa: BLE001
        name = None
    return name or "Former member"


def forget_account(account_id: Optional[str]) -> int:
    """An erased account's own series and the numbers they gave."""
    from core.database import SessionLocal, TemplateCounter, TemplateNumber
    if not account_id:
        return 0
    key = f"person:{account_id}"[:64]
    db = SessionLocal()
    try:
        gone = db.query(TemplateNumber).filter(TemplateNumber.scope_key == key).delete(synchronize_session=False)
        db.query(TemplateCounter).filter(TemplateCounter.scope_key == key).delete(synchronize_session=False)
        db.commit()
        return int(gone or 0)
    finally:
        db.close()


def export_for(account_id: Optional[str]) -> List[Dict[str, Any]]:
    """Every number this account took, for its data export."""
    from core.database import SessionLocal, TemplateNumber
    if not account_id:
        return []
    db = SessionLocal()
    try:
        return [{"series": r.series, "number": r.number, "text": r.text, "template_id": r.template_id,
                 "template_version": r.template_version,
                 "at": r.taken_at.isoformat() if r.taken_at else None}
                for r in db.query(TemplateNumber).filter(TemplateNumber.taken_by_id == account_id)
                .order_by(TemplateNumber.taken_at).all()]
    finally:
        db.close()
