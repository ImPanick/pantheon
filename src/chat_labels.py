# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2411`. The labels on a chat: set when the chat is made, read wherever a
chat's title is shown.

`session_labels` is the source of truth; `sessions.label_set` is its cache, a
canonical key written in the same transaction (`financial+health`). A
labeled chat is ``sealed``: its messages are stored as ciphertext
(`src/label_crypto.py`) and its turns run `KEPT_APART`
(`src/nobody_mode.session_policy`).

Labels are set when a chat is made ("New labeled chat"), raised on a chat
that already exists by its owner or by the model, and lowered only by the
owner in their own browser after confirming it (`change_labels`, `B2421`).
"""
from __future__ import annotations

import logging
from typing import Dict, Iterable, List, Optional

from src.label_policy import (
    LabelRefused, canonical_set, effective_policy, parse_set, rows_for, usable_labels,
)

logger = logging.getLogger(__name__)


def apply_at_creation(db, session_row, keys: Iterable[str], *, set_by: str = "user") -> Optional[str]:
    """Put *keys* on a chat being made, in the caller's transaction: the
    label rows, the cache column, the sealed flag and the chat's data key.
    Returns the label set, or None for no labels. Raises `LabelRefused` for a
    label that does not exist, is off, or cannot be on (its key missing)."""
    from core.database import SessionLabel, utcnow_naive
    from src.label_crypto import create_chat_key
    keys = [k for k in keys if k]
    if not keys:
        return None
    rows = usable_labels(db, keys)
    label_set = canonical_set(r.key for r in rows)
    for r in rows:
        db.add(SessionLabel(session_id=session_row.id, label=r.key, set_by=set_by,
                            set_at=utcnow_naive()))
    session_row.label_set = label_set
    session_row.sealed = True
    db.flush()
    create_chat_key(db, session_row.id, session_row.owner, rows)
    return label_set


class LabelChange:
    """What `change_labels` did: the set before and after, what was added
    and removed, and what the raise set aside."""

    def __init__(self, before, after, added, removed, quarantined=0, resealed=0):
        self.before, self.after = before, after
        self.added, self.removed = list(added), list(removed)
        self.quarantined, self.resealed = quarantined, resealed

    @property
    def lowered(self) -> bool:
        return bool(self.removed)

    def as_dict(self) -> Dict:
        return {"before": self.before, "after": self.after, "added": self.added,
                "removed": self.removed, "quarantined": self.quarantined,
                "resealed": self.resealed}


def change_labels(db, session_id: str, *, owner: Optional[str], add: Iterable[str] = (),
                  remove: Iterable[str] = (), set_by: str = "user",
                  may_lower: bool = False, memory_manager=None,
                  memory_vector=None) -> LabelChange:
    """`B2421`. Raise or lower a chat's labels, in one transaction.

    Adding a label is a raise; taking one off, or swapping one for another,
    is a lowering, and only a person in their own browser who typed the
    confirmation may lower (*may_lower*: the route decides). Every message is
    opened with the chat's old key and sealed again with a new key for the
    new set (the old key is overwritten, so it is shredded); a chat whose
    last label comes off is stored plain again. Its tags follow.

    A raise also takes the chat out of everything that may have copied it
    while it was unlabeled: its search rows go (the sealed update drops them),
    its meaning-search vectors go, and the shared memories it produced are
    moved into the chat's quarantine, sealed with its key. A lowering backfills
    nothing: what was kept apart stays apart.

    Raises `LabelRefused` with the sentence the person reads."""
    from core.database import Session as DbSession
    from src.label_crypto import LabelKeyMissing, chat_key_for
    chat = db.query(DbSession).filter(DbSession.id == session_id).first()
    if chat is None or (owner is not None and chat.owner not in (owner, None)):
        raise LabelRefused("There is no such chat.")
    before_keys = labels_of(db, session_id)
    want_add = [k for k in (str(x) for x in add or ()) if k and k not in before_keys]
    want_remove = [k for k in (str(x) for x in remove or ()) if k in before_keys]
    if not want_add and not want_remove:
        return LabelChange(chat.label_set, chat.label_set, [], [])
    if want_add or chat.label_set:
        # `B2562`. A label seals the chat with a key its owner holds; the
        # people in it would lose it mid-conversation (C11). `B2563`: taking
        # one off makes the chat a new key too, which the key wrapped for each
        # of them would not open.
        from src.chat_participants import has_participants
        if has_participants(db, chat):
            raise LabelRefused("Other people are in this chat. Take them out of it first, "
                               "then change its labels.")
    if want_remove and not may_lower:
        raise LabelRefused("Only the chat's owner can take a label off, from their own "
                           "browser and after confirming it.")
    after_keys = sorted((set(before_keys) | set(want_add)) - set(want_remove))
    added_rows = usable_labels(db, want_add) if want_add else []
    kept_rows = rows_for(db, [k for k in after_keys if k not in want_add])
    after_rows = sorted(list(kept_rows) + list(added_rows), key=lambda r: r.key)
    if len(after_rows) != len(after_keys):
        raise LabelRefused("A label on this chat is no longer in the catalog. Ask an admin.")
    before_set, after_set = chat.label_set, canonical_set(after_keys)
    old_key = None
    if before_set:
        try:
            _, old_key = chat_key_for(db, session_id)
        except LabelKeyMissing:
            raise LabelRefused("This chat's key is not available here, so its labels "
                               "cannot change until it is.")
    # `B2427`. A chat in a compartment has its messages there: they are read
    # and resealed on the compartment's connection, whose transaction commits
    # only once the main one has.
    from core import label_stores as _ls
    main_bind = db.get_bind()
    source = getattr(chat, "compartment", None) or None
    cconn = ctrans = None
    if source:
        cconn = _ls.engine_for(source, main_bind).connect()
        ctrans = cconn.begin()
    try:
        return _change_in_place(
            db, chat, session_id, cconn if cconn is not None else db.connection(),
            source=source, cconn=cconn, ctrans=ctrans, main_bind=main_bind,
            owner=owner, set_by=set_by, before_keys=before_keys, want_add=want_add,
            want_remove=want_remove, added_rows=added_rows, after_rows=after_rows,
            before_set=before_set, after_set=after_set, old_key=old_key,
            memory_manager=memory_manager, memory_vector=memory_vector)
    finally:
        if cconn is not None:
            if ctrans is not None and ctrans.is_active:
                ctrans.rollback()
            cconn.close()


def _change_in_place(db, chat, session_id, conn, *, source, cconn, ctrans, main_bind,
                     owner, set_by, before_keys, want_add, want_remove, added_rows,
                     after_rows, before_set, after_set, old_key, memory_manager,
                     memory_vector) -> LabelChange:
    """The body of `change_labels` once the chat's messages are reachable on
    *conn* (the main database, or the chat's compartment)."""
    from sqlalchemy import text
    from core import label_stores as _ls
    from core.database import SessionLabel, utcnow_naive
    from src.label_crypto import (
        create_chat_key, forget_cached_keys, forget_session_memo, message_aad,
        open_columns, seal, shred,
    )
    from src.chat_tags import TagRefused, reseal, seal_for
    rows = conn.execute(text(
        "SELECT id, content, metadata, sealed FROM chat_messages WHERE session_id = :sid"),
        {"sid": session_id}).all()
    plain = []
    for mid, content, meta, sealed in rows:
        if sealed:
            c, m = open_columns(db, session_id, mid, content, meta, True)
            if c is None:
                raise LabelRefused("A message in this chat does not open with its key, so "
                                   "its labels cannot change.")
        else:
            c, m = content, meta
        plain.append((mid, c, m))
    old_seal = seal_for(session_id, before_set, old_key)
    for k in want_remove:
        db.query(SessionLabel).filter(SessionLabel.session_id == session_id,
                                      SessionLabel.label == k).delete(synchronize_session=False)
    for r in added_rows:
        db.add(SessionLabel(session_id=session_id, label=r.key, set_by=set_by,
                            set_at=utcnow_naive()))
    chat.label_set = after_set
    chat.sealed = bool(after_set)
    db.flush()
    new_key = None
    if after_set:
        new_key = create_chat_key(db, session_id, chat.owner, after_rows)
    else:
        shred(db, session_id)
    forget_session_memo(db, session_id)
    for mid, c, m in plain:
        if new_key is not None:
            c2 = seal(c, new_key, message_aad(session_id, mid, after_set, "content"))
            m2 = seal(m, new_key, message_aad(session_id, mid, after_set, "meta_data"))
        else:
            c2, m2 = c, m
        conn.execute(text("UPDATE chat_messages SET content = :c, metadata = :m, sealed = :s "
                          "WHERE id = :id"),
                     {"c": c2, "m": m2, "s": bool(new_key is not None), "id": mid})
    try:
        reseal(db, session_id, old_seal, seal_for(session_id, after_set, new_key))
    except TagRefused as e:
        raise LabelRefused(e.sentence)
    if want_add:
        # `B2561`. A copy of the chat shared before it took a label goes, as
        # its memories are set aside: what it holds is labeled now.
        from src.chat_snapshots import chat_gone
        chat_gone(db, session_id, owner)
    quarantined, finish = 0, None
    if want_add and not before_set:
        quarantined, finish = _quarantine_memories(db, chat, after_set, new_key, memory_manager)
    elif want_add:
        _requarantine(db, session_id, before_set, old_key, after_set, new_key)
    elif not after_set:
        # The last label is off: the quarantine stays the owner's to review,
        # opened back to plain rather than shredded with the key.
        _requarantine(db, session_id, before_set, old_key, None, None)
    else:
        _requarantine(db, session_id, before_set, old_key, after_set, new_key)
    # `B2427`. Where the chat lives follows its labels: into the compartment of
    # its new set when that set is air-gapped, out of its old one when not.
    from src import label_memory as _lm
    target = _ls.target_for(db, after_set)
    moved = 0
    if target != source:
        current = _ls.read_rows(conn, session_id)
        moved = len(current)
        if target is not None:
            _ls.copy_into(main_bind, target, current, session_id=session_id,
                          owner=chat.owner, label_set=after_set, main_db=db)
        else:
            _ls.write_rows(db.connection(), current)
        if source is None:
            _ls.delete_rows(conn, session_id, mirror=False)
        chat.compartment = target
    elif source is not None:
        conn.execute(text("UPDATE sessions SET label_set = :l WHERE id = :sid"),
                     {"l": after_set, "sid": session_id})
    # `B2428`. What the chat kept in label-private memory follows a raise.
    followed = _lm.follow_raise(db, chat.owner, session_id, before_set, after_set) \
        if (want_add and before_set) else 0
    try:
        db.commit()
    except Exception:
        if target != source:
            _ls.undo_copy(main_bind, session_id, target)
        raise
    if cconn is not None:
        if target != source:
            _ls.delete_rows(cconn, session_id, mirror=True)
        ctrans.commit()
    forget_session_memo(db, session_id)
    forget_cached_keys()
    if finish is not None:
        # Only once the quarantine is kept do the memories leave the store.
        finish(memory_vector)
    if want_add:
        try:
            from src.chat_vector import chat_index
            chat_index().forget_session(session_id)
        except Exception:  # noqa: BLE001 — a hit is read back through the database anyway
            pass
    db.expire_all()
    change = LabelChange(before_set, after_set, want_add, want_remove, quarantined, len(plain))
    from src.events import record_label_audit
    record_label_audit("label_lower" if want_remove else "label_raise", owner=chat.owner,
                       session_id=session_id, labels=parse_set(after_set or before_set),
                       actor=set_by, detail={"added": want_add, "removed": want_remove,
                                             "before": parse_set(before_set),
                                             "quarantined": quarantined,
                                             "resealed": len(plain),
                                             "memories_followed": followed})
    if target != source:
        record_label_audit("compartment_move", owner=chat.owner, session_id=session_id,
                           labels=parse_set(after_set or before_set), actor=set_by,
                           detail={"from": source or "main", "to": target or "main",
                                   "messages": moved})
    return change


_QUARANTINE_AAD = "pantheon-quarantine|{sid}|{label_set}|{qid}"


def _quarantine_memories(db, chat, label_set, key, memory_manager):
    """Copy every shared memory *chat* produced into its quarantine, sealed
    with the chat's new key, in the caller's transaction. Returns how many,
    and the step that takes them out of the shared store and drops their
    vectors, to run once the quarantine is committed."""
    import json
    import uuid
    from core.database import LabelQuarantine, utcnow_naive
    from src.label_crypto import seal
    if memory_manager is None:
        return 0, None
    entries = memory_manager.load_all_for_update()
    moved = [e for e in entries if e.get("session_id") == chat.id
             and e.get("owner") in (chat.owner, None)]
    if not moved:
        return 0, None
    for e in moved:
        qid = str(uuid.uuid4())
        db.add(LabelQuarantine(id=qid, session_id=chat.id, owner=chat.owner, label_set=label_set,
                               sealed_entry=seal(json.dumps(e), key, _QUARANTINE_AAD.format(
                                   sid=chat.id, label_set=label_set, qid=qid)),
                               created_at=utcnow_naive()))
    db.flush()
    gone = {e.get("id") for e in moved if e.get("id")}

    def finish(memory_vector) -> None:
        fresh = memory_manager.load_all_for_update()
        fresh[:] = [e for e in fresh if not (e.get("session_id") == chat.id
                                             and e.get("owner") in (chat.owner, None))]
        memory_manager.save(fresh)
        if memory_vector is not None and getattr(memory_vector, "healthy", False):
            for mid in gone:
                try:
                    memory_vector.remove(mid)
                except Exception:  # noqa: BLE001 — the JSON store is the source of truth
                    pass
    return len(moved), finish


def _requarantine(db, session_id, old_set, old_key, new_set, new_key) -> None:
    """Keep a chat's quarantine under its new key and set (or plain JSON when
    the last label came off)."""
    from core.database import LabelQuarantine
    from src.label_crypto import open_sealed, seal
    for q in db.query(LabelQuarantine).filter(LabelQuarantine.session_id == session_id).all():
        raw = open_sealed(q.sealed_entry, old_key,
                          _QUARANTINE_AAD.format(sid=session_id, label_set=old_set, qid=q.id)) \
            if old_key else q.sealed_entry
        if new_key is not None:
            q.sealed_entry = seal(raw, new_key, _QUARANTINE_AAD.format(
                sid=session_id, label_set=new_set, qid=q.id))
            q.label_set = new_set
        else:
            q.sealed_entry = raw
            q.label_set = ""


def quarantine_of(db, session_id: str) -> List[Dict]:
    """The memories a chat's raise set aside, opened for its owner."""
    import json
    from core.database import LabelQuarantine
    from src.label_crypto import LabelKeyMissing, chat_key_for, open_sealed
    rows = (db.query(LabelQuarantine).filter(LabelQuarantine.session_id == session_id)
            .order_by(LabelQuarantine.created_at).all())
    if not rows:
        return []
    try:
        label_set, key = chat_key_for(db, session_id)
    except LabelKeyMissing:
        return [{"id": q.id, "text": None, "sealed": True} for q in rows]
    out = []
    for q in rows:
        try:
            raw = (open_sealed(q.sealed_entry, key, _QUARANTINE_AAD.format(
                sid=session_id, label_set=q.label_set, qid=q.id)) if q.label_set and key
                else q.sealed_entry)
            entry = json.loads(raw)
        except Exception:
            entry = {}
        out.append({"id": q.id, "text": entry.get("text") or entry.get("content"),
                    "category": entry.get("category"),
                    "created_at": q.created_at.isoformat() + "Z" if q.created_at else None})
    return out


def describe(db, label_set: Optional[str]) -> Optional[Dict]:
    """What a title, the banner and the label menu show for a label set:
    each label's name and colour, and the combined policy in a few words."""
    if not label_set:
        return None
    rows = rows_for(db, parse_set(label_set))
    pol = effective_policy(rows)
    by_key = {r.key: r for r in rows}
    labels = []
    for key in parse_set(label_set):
        r = by_key.get(key)
        labels.append({"key": key, "name": r.name if r else key.replace("_", " ").title(),
                       "color_token": r.color_token if r else None,
                       "level": r.level if r else 0})
    labels.sort(key=lambda d: (-int(d["level"] or 0), d["name"]))
    from src.label_key_health import locked_sentence
    return {"label_set": label_set, "labels": labels, "summary": pol.summary(),
            "color_token": pol.color_token, "export_allowed": pol.export_allowed,
            "cloud_policy": pol.cloud_policy,
            "locked": locked_sentence(db, label_set)}   # `B2425`


def describe_many(db, label_sets: Iterable[Optional[str]]) -> Dict[str, Dict]:
    """`describe` once per distinct label set."""
    out: Dict[str, Dict] = {}
    for ls in {x for x in label_sets if x}:
        out[ls] = describe(db, ls)
    return out


def labels_of(db, session_id: str) -> List[str]:
    from core.database import SessionLabel
    return sorted(r.label for r in db.query(SessionLabel)
                  .filter(SessionLabel.session_id == session_id).all())


def audit_labels(label_set: Optional[str]) -> List[str]:
    return parse_set(label_set)


def _names_sentence(names) -> str:
    names = [n for n in names if n]
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def follow_isolation(db, label_key: str, actor: Optional[str]) -> Dict[str, int]:
    """`B2427`. An admin air-gapped *label_key*, or took its air gap off:
    every chat holding it, and every label-private memory whose set holds it,
    moves to where its set's policy now says. Each chat moves in its own
    commit, audited (`core/label_stores.relocate`). Returns the counts."""
    from core import label_stores as _ls
    from core.database import Session as DbSession
    from src import label_memory as _lm
    chats = memories = failed = 0
    sids = [sid for sid, ls_ in db.query(DbSession.id, DbSession.label_set)
            .filter(DbSession.label_set.isnot(None)).all()
            if label_key in parse_set(ls_)]
    for sid in sids:
        try:
            before = _ls.compartment_of(db, sid)
            if _ls.relocate(db, sid, actor=actor or "admin") != before:
                chats += 1
        except Exception as e:  # noqa: BLE001 — one chat that cannot move keeps its place
            db.rollback()
            failed += 1
            logger.warning("a chat could not follow its label's storage: %s", e.__class__.__name__)
    for label_set in _lm.known_sets(db):
        if label_key in parse_set(label_set):
            memories += _lm.relocate_set(db, label_set)
    return {"chats": chats, "memories": memories, "failed": failed}


def export_refusal(db, session_id: str, actor: Optional[str]) -> Optional[str]:
    """`B2427`. Why chat *session_id* may not be exported, or None. A label
    set whose policy says no export (every air-gapped label ships that way)
    refuses, naming its labels; one that allows it records the export in the
    label audit. An unlabeled chat exports as it always has."""
    from core.database import Session as DbSession
    from src.events import record_label_audit
    from src.label_policy import policy_for_set
    row = db.query(DbSession.label_set, DbSession.owner).filter(DbSession.id == session_id).first()
    if not row or not row[0]:
        return None
    labels = parse_set(row[0])
    pol = policy_for_set(db, row[0])
    names = _names_sentence(pol.names) or _names_sentence(
        [k.replace("_", " ").title() for k in labels])
    if not pol.export_allowed or len(pol.labels) != len(labels):
        record_label_audit("export", owner=row[1], session_id=session_id,
                           labels=labels, actor=actor or "user", detail={"refused": True})
        return f"This chat carries {names}, whose labels keep it from being exported."
    record_label_audit("export", owner=row[1], session_id=session_id, labels=labels,
                       actor=actor or "user")
    return None


def route_guard(db, session_id: Optional[str], owner: Optional[str]):
    """`B2416`–`B2418`. The route guard a labeled chat's turn runs under
    (`src/route_locality.py`), or None for an unlabeled chat. Its labels'
    combined model locality decides how far a call may reach:

    * ``local_only``: local models only, every call;
    * ``baa_only``: local models and cloud endpoints an admin marked *BAA on
      file*;
    * ``allow``: any model, but a cloud provider only after the chat's owner
      has read the notice naming it for this chat.

    A label the catalog no longer has counts as local only, so a chat never
    loosens because an admin deleted its label. Reads the database: call it
    off the event loop."""
    from core.database import Session as DbSession
    if not session_id:
        return None
    row = db.query(DbSession.label_set, DbSession.owner).filter(DbSession.id == session_id).first()
    label_set = row[0] if row else None
    if not label_set:
        return None
    return guard_for_set(db, label_set, session_id=session_id,
                         owner=owner or (row[1] if row else None))


def guard_for_set(db, label_set: Optional[str], *, session_id: Optional[str] = None,
                  owner: Optional[str] = None):
    """`B2429`. The route guard for *label_set* itself, whatever chat holds it:
    what `route_guard` gives a labeled chat, and what an Apollo run holds once
    it has read content with those labels (`src/apollo/label_scope.py`). None
    for no labels."""
    from src.label_policy import policy_for_set
    from src.route_locality import RouteGuard
    if not label_set:
        return None
    pol = policy_for_set(db, label_set)
    cloud = pol.cloud_policy if len(pol.labels) == len(parse_set(label_set)) else "local_only"
    names = _names_sentence(pol.names) or _names_sentence(
        [k.replace("_", " ").title() for k in parse_set(label_set)])
    who = owner
    from src.label_key_health import locked_sentence
    locked = locked_sentence(db, label_set) or ""   # `B2425`
    # `B2427`. Outside tools only when every label allows them, and a label
    # the catalog no longer has allows none.
    outside = bool(pol.external_tools) and len(pol.labels) == len(parse_set(label_set))
    if cloud == "local_only":
        return RouteGuard(local_only=True, session_id=session_id, owner=who, label_set=label_set,
                          locked=locked, external_tools=outside, sentence=(f"This chat is labeled {names}, so it keeps to local models "
                                    "and nothing in it leaves this server. Switch to a local "
                                    "model to go on."))
    if cloud == "baa_only":
        return RouteGuard(local_only=False, cloud="baa_only", session_id=session_id, owner=who,
                          label_set=label_set, locked=locked, external_tools=outside,
                          sentence=(f"This chat is labeled {names}, so it keeps to local models "
                                    "and to cloud endpoints with a BAA on file."))
    return RouteGuard(local_only=False, cloud="notice", session_id=session_id, owner=who,
                      label_set=label_set, locked=locked, external_tools=outside,
                      sentence=f"This chat is labeled {names}.")


__all__ = ["LabelChange", "LabelRefused", "apply_at_creation", "change_labels", "describe",
           "describe_many", "labels_of", "audit_labels", "quarantine_of", "route_guard", "guard_for_set",
           "export_refusal"]
