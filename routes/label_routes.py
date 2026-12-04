# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2411`-`B2415`: sensitivity labels.

    GET  /api/labels                   the labels a person can put on a new chat
    GET  /api/labels/policy?labels=    what a label set allows, in a few words
    GET  /api/admin/labels             the catalog, every control, key status
    POST /api/admin/labels             add a label
    PUT  /api/admin/labels/{key}       change any of a label's controls
    POST /api/admin/labels/rotate-key  rotate the simple key-encryption key
    GET  /api/admin/labels/audit       the label audit: filters, chain check,
                                       ``?format=csv`` for a download

Every rule is in `src/label_policy.py` (the catalog and the combined policy),
`src/label_crypto.py` (keys) and `src/events.py` (the audit); these routes
only say who is asking. Labels are put on a chat when it is made
(`POST /api/session` with ``labels``).
"""
from __future__ import annotations

import csv
import io
import json
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from core.database import SessionLocal, SensitivityLabel
from core.middleware import require_admin
from src import label_policy
from src.auth_helpers import require_user
from src.events import label_audit_rows, record_label_audit, verify_label_audit


class LabelChanges(BaseModel):
    changes: Dict[str, Any] = Field(default_factory=dict)


class NewLabel(BaseModel):
    name: str = Field(..., max_length=40)
    changes: Dict[str, Any] = Field(default_factory=dict)


def _conflicts(rows) -> list:
    """Labels whose own purge comes before their own hold. A set that mixes
    labels is checked when it is made; this is the per-label check the panel
    shows."""
    out = []
    for r in rows:
        pol = label_policy.effective_policy([r])
        if pol.retention_conflict:
            out.append({"key": r.key, "name": r.name,
                        "sentence": (f"{r.name} purges after {pol.retention_days} days but holds "
                                     f"for {pol.hold_min_days}; the hold wins until one is changed.")})
    return out


def setup_label_routes() -> APIRouter:
    router = APIRouter(prefix="/api", tags=["labels"])

    @router.get("/labels")
    def list_labels(user: str = Depends(require_user)):
        db = SessionLocal()
        try:
            rows = [r for r in label_policy.catalog(db)
                    if r.enabled and not label_policy.enable_blocker(r)]
            return {"labels": [label_policy.public_label(r) for r in rows]}
        finally:
            db.close()

    @router.get("/labels/policy")
    def label_set_policy(labels: str = "", user: str = Depends(require_user)):
        keys = label_policy.parse_requested(labels)
        db = SessionLocal()
        try:
            pol = label_policy.effective_policy(label_policy.rows_for(db, keys))
            return pol.to_dict()
        finally:
            db.close()

    @router.get("/admin/labels")
    def admin_catalog(request: Request):
        require_admin(request)
        from src.label_crypto import kek_status
        db = SessionLocal()
        try:
            rows = label_policy.catalog(db)
            out = []
            for r in rows:
                d = label_policy.row_dict(r)
                d["blocker"] = label_policy.enable_blocker(r)
                d["summary"] = label_policy.effective_policy([r]).summary()
                out.append(d)
            return {"labels": out, "controls": list(label_policy.CONTROLS),
                    "keys": kek_status(db), "conflicts": _conflicts(rows),
                    "chain": verify_label_audit()}
        finally:
            db.close()

    @router.post("/admin/labels")
    def admin_add(request: Request, body: NewLabel):
        require_admin(request)
        actor = _who(request)
        key = label_policy.label_key(body.name)
        if not key:
            raise HTTPException(400, "A label needs a name with a letter or a digit.")
        db = SessionLocal()
        try:
            if db.query(SensitivityLabel).filter(SensitivityLabel.key == key).first():
                raise HTTPException(409, "There is already a label with that name.")
            label_policy.catalog(db)   # seeds a fresh catalog first
            row = SensitivityLabel(key=key, name=body.name.strip()[:40], level=2,
                                   color_token="--label-custom", cloud_policy="allow",
                                   key_mode="simple", isolation="standard",
                                   label_memory=False, export_allowed=True,
                                   audit_retention_days=label_policy.DEFAULT_AUDIT_DAYS,
                                   enabled=False, builtin=False)
            db.add(row)
            try:
                label_policy.apply_changes(row, body.changes)
            except label_policy.LabelRefused as e:
                db.rollback()
                raise HTTPException(400, str(e))
            db.commit()
            record_label_audit("catalog_change", labels=[key], actor=_actor(actor),
                               detail={"added": True})
            return label_policy.row_dict(row)
        finally:
            db.close()

    @router.put("/admin/labels/{key}")
    def admin_change(key: str, request: Request, body: LabelChanges):
        require_admin(request)
        actor = _who(request)
        db = SessionLocal()
        try:
            label_policy.catalog(db)
            row = db.query(SensitivityLabel).filter(SensitivityLabel.key == key).first()
            if row is None:
                raise HTTPException(404, "There is no such label.")
            try:
                changed = label_policy.apply_changes(row, body.changes)
            except label_policy.LabelRefused as e:
                db.rollback()
                raise HTTPException(400, str(e))
            db.commit()
            if changed:
                record_label_audit("catalog_change", labels=[key], actor=_actor(actor),
                                   detail={"controls": changed})
            d = label_policy.row_dict(row)
            d["blocker"] = label_policy.enable_blocker(row)
            d["summary"] = label_policy.effective_policy([row]).summary()
            return d
        finally:
            db.close()

    @router.post("/admin/labels/rotate-key")
    def admin_rotate(request: Request):
        require_admin(request)
        actor = _who(request)
        from src.label_crypto import rewrap_all
        db = SessionLocal()
        try:
            done = rewrap_all(db)
        finally:
            db.close()
        record_label_audit("key_rotate", actor=_actor(actor),
                           detail={"rewrapped": done["rewrapped"], "generation": done["generation"]})
        return done

    @router.get("/admin/labels/audit")
    def admin_audit(request: Request, owner: Optional[str] = None, action: Optional[str] = None,
                    label: Optional[str] = None, session_id: Optional[str] = None,
                    limit: int = 200, format: str = "json"):
        require_admin(request)
        actor = _who(request)
        rows = label_audit_rows(limit=limit, owner=owner, action=action, label=label,
                                session_id=session_id)
        if format == "csv":
            record_label_audit("audit_export", actor=_actor(actor), detail={"rows": len(rows)})
            buf = io.StringIO()
            w = csv.writer(buf)
            w.writerow(["id", "ts", "owner", "session_id", "action", "labels", "actor",
                        "detail", "retain_days", "prev_hash", "row_hash"])
            for r in rows:
                w.writerow([r["id"], r["ts"], r["owner"] or "", r["session_id"] or "",
                            r["action"], "+".join(r["labels"]), r["actor"] or "",
                            json.dumps(r["detail"], sort_keys=True), r["retain_days"],
                            r["prev_hash"], r["row_hash"]])
            return Response(buf.getvalue(), media_type="text/csv",
                            headers={"Content-Disposition": 'attachment; filename="label-audit.csv"'})
        return {"rows": rows, "chain": verify_label_audit()}

    return router


def _who(request: Request) -> Optional[str]:
    try:
        from src.auth_helpers import effective_user
        return effective_user(request)
    except Exception:
        return None


def _actor(who) -> str:
    """The admin's name for the audit, or "admin" for Pantheon's own
    loopback."""
    return str(who) if who else "admin"
