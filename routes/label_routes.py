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
    GET  /api/session/{sid}/route?url= whether a labeled chat may send to a
                                       model now: the notice or the refusal
    GET  /api/session/{sid}/disclosures  the providers named to its owner
    POST /api/session/{sid}/disclosures  ``{"url": ...}``: the owner sends
                                       this chat to that provider (`B2416`)
    GET    /api/session/{sid}/labels   its labels, who put each on (`B2421`)
    PATCH  /api/session/{sid}/labels   ``{add, remove, confirm}``: raise, or
                                       lower with the names typed
    GET    /api/session/{sid}/labels/quarantine  what its raise set aside
    DELETE /api/session/{sid}/labels/quarantine  delete that
    GET  /api/admin/labels/{key}/recovery-copy   a strict key's copy (`B2424`)
    POST /api/admin/labels/{key}/recovery-confirm  ``{fingerprint}``
    POST /api/admin/labels/key-health  run the key check now (`B2425`)
    GET  /api/admin/labels/retention   the purge dry run (`B2423`)
    POST /api/admin/labels/retention/run  purge now

Every rule is in `src/label_policy.py` (the catalog and the combined policy),
`src/label_crypto.py` (keys) and `src/events.py` (the audit); these routes
only say who is asking. Labels are put on a chat when it is made
(`POST /api/session` with ``labels``) and changed with ``PATCH``.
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


class DisclosureIn(BaseModel):
    url: str = Field(..., max_length=2048)


class LabelEdit(BaseModel):
    """`B2421`. Labels to add and to take off one chat. Taking one off needs
    ``confirm``: the names of the labels coming off, typed by the person."""
    add: list = Field(default_factory=list, max_length=20)
    remove: list = Field(default_factory=list, max_length=20)
    confirm: str = Field("", max_length=400)


class RecoveryConfirm(BaseModel):
    fingerprint: str = Field(..., max_length=80)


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


def _confirmed(typed: str, rows) -> bool:
    """Whether *typed* names exactly the labels in *rows*, by name or key,
    in any order and case."""
    got = set(label_policy.parse_requested(
        str(typed or "").replace(" and ", ",").replace(";", ",")))
    want = {r.key for r in rows}
    names = {label_policy.label_key(r.name): r.key for r in rows}
    return {names.get(g, g) for g in got} == want


def setup_label_routes(session_manager=None, memory_manager=None, memory_vector=None) -> APIRouter:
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

    # ── A labeled chat and the cloud (`B2416`–`B2419`) ──────────────────────

    def _own_chat(db, sid: str, user: str):
        from core.database import Session as DbSession
        row = (db.query(DbSession.id, DbSession.owner, DbSession.label_set, DbSession.endpoint_url,
                        DbSession.name, DbSession.owner_id, DbSession.sealed, DbSession.compartment)
               .filter(DbSession.id == sid).first())
        if row is None or (row.owner and row.owner != user):
            raise HTTPException(404, "No such chat.")
        return row

    @router.get("/session/{sid}/route")
    def chat_route(sid: str, url: str = "", user: str = Depends(require_user)):
        """What the chat's next turn meets at its model, asked before the
        message leaves the composer: ``ok``, or the notice naming a cloud
        provider (`B2419`), or the sentence a label refuses it with
        (`B2418`). The model's own call asks the same guard again."""
        from src import route_locality
        from src.chat_labels import route_guard
        db = SessionLocal()
        try:
            row = _own_chat(db, sid, user)
            target = (url or row.endpoint_url or "").strip()
            guard = route_guard(db, sid, user) if row.label_set else None
        finally:
            db.close()
        locality = route_locality.locality(target)
        if guard is None:
            return {"ok": True, "locality": locality}
        sentence, notice = route_locality._verdict(guard, target)
        if notice is not None:
            return {"ok": False, "locality": locality, "sentence": sentence, "notice": notice}
        if sentence:
            return {"ok": False, "locality": locality, "sentence": sentence}
        return {"ok": True, "locality": locality}

    @router.get("/session/{sid}/disclosures")
    def chat_disclosures(sid: str, user: str = Depends(require_user)):
        from src import chat_disclosures as _disclosures
        db = SessionLocal()
        try:
            _own_chat(db, sid, user)
            return {"disclosures": _disclosures.for_session(db, sid)}
        finally:
            db.close()

    def _chat_for_notice(db, sid: str, user: str):
        """The chat, and the account id of someone in it who is not its owner
        (`B2563`), or None for its owner. Anyone else: *not found*."""
        try:
            return _own_chat(db, sid, user), None
        except HTTPException:
            from src import chat_participants as cp
            from src.design_access import AccessRefused
            try:
                chat, _ = cp.chat_access(db, user, sid, send=True)
            except AccessRefused as e:
                raise HTTPException(e.status, e.sentence)
            return chat, cp.account_id_of(user)

    @router.post("/session/{sid}/disclosures")
    def acknowledge_disclosure(sid: str, body: DisclosureIn, user: str = Depends(require_user)):
        """The owner chose "Send to <provider>" on the notice: kept for this
        chat and provider, and audited. Only a labeled chat's owner can, and
        only for a cloud model its labels let it reach. `B2563`: someone the
        owner let send to it can too, for themselves alone."""
        from src import chat_disclosures as _disclosures
        from src import route_locality
        from src.chat_labels import route_guard
        url = body.url.strip()
        if route_locality.locality(url) != route_locality.CLOUD:
            raise HTTPException(400, "That model runs on this server; there is nothing to name.")
        db = SessionLocal()
        try:
            row, participant = _chat_for_notice(db, sid, user)
            if not row.label_set:
                raise HTTPException(400, "This chat has no labels, so it needs no notice.")
            guard = route_guard(db, sid, user)
            if guard is None or guard.reach != "notice":
                sentence = route_locality._verdict(guard, url)[0] if guard is not None else None
                raise HTTPException(409, sentence or "This chat's labels keep it from that model.")
            try:
                out = _disclosures.acknowledge(db, session_id=sid, owner=user, url=url,
                                               label_set=row.label_set, participant=participant)
            except ValueError as exc:
                raise HTTPException(400, str(exc))
            db.commit()
            _disclosures.audit_ack(out, session_id=sid, owner=row.owner if participant else user,
                                   label_set=row.label_set, actor=user)
            return {"ok": True, "disclosure": {k: out[k] for k in
                                               ("provider", "provider_label", "baa_on_file",
                                                "acknowledged_at")}}
        finally:
            db.close()

    # ── Raising and lowering a chat's labels (`B2421`) ─────────────────────

    def _chat_owner(request: Request) -> str:
        from src.auth_helpers import effective_user, require_chat_api_token_scope
        require_chat_api_token_scope(request)   # a token's owner is answered only to a chat token
        who = effective_user(request)
        if not who:
            raise HTTPException(401, "Sign in first.")
        return who

    def _recovery_account(request, user, row, labels):
        """Only the original human owner's ordinary chats can recover queued drafts."""
        from src import nobody_mode, owner_ids
        from src.auth_helpers import get_current_user, request_is_a_person
        from src.owner_identity import effective_storage_owner

        if (labels or row.label_set or row.sealed or row.compartment or not row.owner_id
                or row.owner != user or get_current_user(request) != user
                or not request_is_a_person(request) or effective_storage_owner(user) != user):
            return None
        try:
            policy = nobody_mode.policy_of().stricter(nobody_mode.session_policy(row))
            if policy == nobody_mode.OPEN and owner_ids.account_id_of(user) == row.owner_id:
                return row.owner_id
        except Exception:
            # Recovery is optional. An unavailable policy cannot grant it.
            return None
        return None

    @router.get("/session/{sid}/labels")
    def chat_labels(sid: str, request: Request, response: Response):
        """The chat's labels, who put each on (the person or the model), the
        combined policy and how many memories its raise set aside."""
        from core.database import LabelQuarantine, SessionLabel
        from src import chat_labels as _cl
        user = _chat_owner(request)
        db = SessionLocal()
        try:
            row = _own_chat(db, sid, user)
            labels = [{"key": r.label, "set_by": r.set_by,
                       "set_at": r.set_at.isoformat() + "Z" if r.set_at else None}
                      for r in db.query(SessionLabel).filter(SessionLabel.session_id == sid)
                      .order_by(SessionLabel.label).all()]
            info = _cl.describe(db, row.label_set)
            held = (db.query(LabelQuarantine).filter(LabelQuarantine.session_id == sid).count())
            account = _recovery_account(request, user, row, labels)
            response.headers["Cache-Control"] = "private, no-store"
            return {"label_set": row.label_set, "labels": labels, "info": info,
                    "quarantined": held, "queue_recovery": {
                        "allowed": bool(account), "session_id": row.id, "account_id": account,
                    }}
        finally:
            db.close()

    @router.patch("/session/{sid}/labels")
    def edit_chat_labels(sid: str, body: LabelEdit, request: Request):
        """Add labels to a chat (its owner, from any of their clients), or take
        labels off (its owner only, in their own browser, with the labels'
        names typed as ``confirm``). An API token or an agent can never take
        a label off."""
        from src import chat_labels as _cl
        from src.auth_helpers import _is_api_token_request
        user = _chat_owner(request)
        add = label_policy.parse_requested(body.add)
        remove = label_policy.parse_requested(body.remove)
        if not add and not remove:
            raise HTTPException(400, "Name a label to add or to take off.")
        db = SessionLocal()
        try:
            row = _own_chat(db, sid, user)
            may_lower = False
            if remove:
                if _is_api_token_request(request):
                    raise HTTPException(403, "A label can only be taken off by the chat's owner "
                                             "in their own browser, never with an API token.")
                current = set(label_policy.parse_set(row.label_set))
                off = label_policy.rows_for(db, [k for k in remove if k in current])
                if not off:
                    raise HTTPException(400, "This chat does not carry that label.")
                if not _confirmed(body.confirm, off):
                    names = ", ".join(r.name for r in off)
                    raise HTTPException(428, f"Type the label names to confirm taking them off: {names}.")
                may_lower = True
            try:
                change = _cl.change_labels(db, sid, owner=user, add=add, remove=remove,
                                           set_by="user", may_lower=may_lower,
                                           memory_manager=memory_manager,
                                           memory_vector=memory_vector)
            except label_policy.LabelRefused as e:
                db.rollback()
                raise HTTPException(409, str(e))
            if session_manager is not None:
                cached = getattr(session_manager, "sessions", {}).get(sid)
                if cached is not None:
                    cached.label_set = change.after
            return {"ok": True, **change.as_dict(), "info": _cl.describe(db, change.after)}
        finally:
            db.close()

    @router.get("/session/{sid}/labels/quarantine")
    def chat_quarantine(sid: str, request: Request):
        """The memories this chat's raise set aside, for its owner to read."""
        from src.chat_labels import quarantine_of
        user = _chat_owner(request)
        db = SessionLocal()
        try:
            _own_chat(db, sid, user)
            return {"memories": quarantine_of(db, sid)}
        finally:
            db.close()

    @router.delete("/session/{sid}/labels/quarantine")
    def clear_quarantine(sid: str, request: Request):
        """Delete what this chat's raise set aside. Nothing puts it back into
        shared memory."""
        from core.database import LabelQuarantine
        user = _chat_owner(request)
        db = SessionLocal()
        try:
            row = _own_chat(db, sid, user)
            owner, label_set = row.owner, row.label_set
            n = (db.query(LabelQuarantine).filter(LabelQuarantine.session_id == sid)
                 .delete(synchronize_session=False))
            db.commit()
        finally:
            db.close()
        if n:
            record_label_audit("quarantine_delete", owner=owner, session_id=sid,
                               labels=label_policy.parse_set(label_set), actor=user,
                               detail={"memories": n})
        return {"ok": True, "deleted": n}

    # ── Strict keys, key health and retention (`B2423`–`B2425`) ────────────

    @router.get("/admin/labels/{key}/recovery-copy")
    def admin_recovery_copy(key: str, request: Request):
        """The recovery copy of a strict label's key, as a text file. Audited."""
        require_admin(request)
        actor = _who(request)
        from src.label_crypto import recovery_copy
        db = SessionLocal()
        try:
            row = db.query(SensitivityLabel).filter(SensitivityLabel.key == key).first()
            if row is None:
                raise HTTPException(404, "There is no such label.")
            if row.key_mode != "strict":
                raise HTTPException(400, "Only a label with its own key has a recovery copy.")
            text_ = recovery_copy(row.key, row.name, row.kek_ref)
        finally:
            db.close()
        if text_ is None:
            raise HTTPException(409, "This label's key is not readable, so there is nothing to copy.")
        record_label_audit("recovery_copy", labels=[key], actor=_actor(actor))
        return Response(text_, media_type="text/plain; charset=utf-8",
                        headers={"Content-Disposition":
                                 f'attachment; filename="pantheon-{key}-key-recovery.txt"',
                                 "Cache-Control": "no-store"})

    @router.post("/admin/labels/{key}/recovery-confirm")
    def admin_recovery_confirm(key: str, body: RecoveryConfirm, request: Request):
        """The admin types back the fingerprint on the recovery copy they
        saved: the label may then be switched on."""
        require_admin(request)
        actor = _who(request)
        db = SessionLocal()
        try:
            row = db.query(SensitivityLabel).filter(SensitivityLabel.key == key).first()
            if row is None:
                raise HTTPException(404, "There is no such label.")
            try:
                fp = label_policy.confirm_recovery(row, body.fingerprint)
            except label_policy.LabelRefused as e:
                db.rollback()
                raise HTTPException(400, str(e))
            db.commit()
            d = label_policy.row_dict(row)
            d["blocker"] = label_policy.enable_blocker(row)
        finally:
            db.close()
        record_label_audit("recovery_confirm", labels=[key], actor=_actor(actor),
                           detail={"fingerprint": fp})
        return d

    @router.post("/admin/labels/key-health")
    def admin_key_health(request: Request):
        """Run the key health check now."""
        require_admin(request)
        from src import label_key_health
        return label_key_health.check()

    @router.get("/admin/labels/retention")
    def admin_retention_preview(request: Request):
        """The retention dry run: what a purge would delete now."""
        require_admin(request)
        from src import label_retention
        db = SessionLocal()
        try:
            return label_retention.preview(db)
        finally:
            db.close()

    @router.post("/admin/labels/retention/run")
    def admin_retention_run(request: Request):
        """Run the retention purge now, as the nightly run would."""
        require_admin(request)
        actor = _who(request)
        from src import label_retention
        return label_retention.run(session_manager, actor=_actor(actor))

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
            from core.label_stores import health
            return {"labels": out, "controls": list(label_policy.CONTROLS),
                    "keys": kek_status(db), "conflicts": _conflicts(rows),
                    "chain": verify_label_audit(),
                    "compartments": health(db.get_bind())}   # `B2427`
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
            moved = None
            if "isolation" in changed:
                # `B2427`. The label's chats and label-private memories follow
                # its storage into or out of their compartments.
                from src.chat_labels import follow_isolation
                moved = follow_isolation(db, key, _actor(actor))
            d = label_policy.row_dict(row)
            if moved is not None:
                d["moved"] = moved
            d["blocker"] = label_policy.enable_blocker(row)
            d["summary"] = label_policy.effective_policy([row]).summary()
            return d
        finally:
            db.close()

    @router.post("/admin/labels/compartments/{label_set}/backup")
    def admin_compartment_backup(label_set: str, request: Request):
        """`B2427`. Back up one compartment now: its database, its chats'
        wrapped keys and a checksum file, in the label backup folder. The
        nightly run does the same for every compartment."""
        require_admin(request)
        actor = _who(request)
        from core import label_stores as ls
        db = SessionLocal()
        try:
            try:
                out = ls.backup(label_set, db.get_bind(), actor=_actor(actor))
            except ls.CompartmentError as e:
                raise HTTPException(400, str(e))
            return {"ok": True, "chats": out["chats"], "data_keys": out["data_keys"],
                    "label_keys": out["label_keys"]}
        finally:
            db.close()

    @router.post("/admin/labels/compartments/{label_set}/restore-check")
    def admin_compartment_restore_check(label_set: str, request: Request):
        """`B2427`. Restore the compartment's newest backup into a scratch
        folder and prove it opens: checksums, a sample of messages opened
        with the backup's own keys, and the audit chain."""
        require_admin(request)
        actor = _who(request)
        from core import label_stores as ls
        db = SessionLocal()
        try:
            try:
                return ls.restore_check(label_set, db.get_bind(), actor=_actor(actor))
            except ls.CompartmentError as e:
                raise HTTPException(400, str(e))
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
