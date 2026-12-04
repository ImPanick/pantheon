# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2411`. Sensitivity labels: the catalog, and what a set of them allows.

A chat can carry several labels (Health and Financial, Confidential and Trade
Secret). What the chat may do is decided once, here, by `effective_policy`:
for every control the strictest label wins (plan decision 12).

    Control                        Combined as
    model locality                 local_only > baa_only > allow
    key mode                       strict if any label is strict
    storage                        air-gapped if any label is
    export, share, external tools  allowed only if every label allows them
    label-private memory           on only if every label has it on
    purge (retention_days)         the shortest window of any label
    minimum hold (hold_min_days)   the longest of any label; it beats the purge
    audit retention                the longest of any label

Every label offers every control (decision 11): the catalog has one row
shape, and the admin route takes any of `CONTROLS` for any label. The seeds
in `core.database.SEED_LABELS` are only where each label starts.

Labels never loosen anything for the chat itself: any label makes the turn
`KEPT_APART` (history kept and sealed, nothing shared outward), and a label
set adds to that, never takes from it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

#: Every control a label has, in the order the admin panel shows them.
CONTROLS = (
    "name", "level", "color_token", "cloud_policy", "key_mode", "kek_ref",
    "isolation", "store_ref", "label_memory", "export_allowed",
    "retention_days", "hold_min_days", "audit_retention_days", "enabled",
)

CLOUD_POLICIES = ("allow", "baa_only", "local_only")
#: Strictest first: the combined policy is the first one any label holds.
_CLOUD_ORDER = ("local_only", "baa_only", "allow")
KEY_MODES = ("simple", "strict")
ISOLATIONS = ("standard", "airgap")

#: How long the audit of a label is kept by default: six years, the
#: documentation-retention window of 45 CFR 164.316(b)(2).
DEFAULT_AUDIT_DAYS = 2190

#: The separator of a canonical label set (`confidential+trade_secret`).
SET_SEP = "+"

_KEY_RE = re.compile(r"[^a-z0-9_]+")


class LabelRefused(ValueError):
    """A label change the catalog's rules refuse; the message says why, in
    words a person can act on."""


def label_key(raw: Any) -> str:
    """A label's key from what a person typed: lowercase, words joined by
    ``_`` (`Trade Secret` -> `trade_secret`)."""
    s = _KEY_RE.sub("_", str(raw or "").strip().lower()).strip("_")
    return s[:40]


def canonical_set(labels: Iterable[Any]) -> Optional[str]:
    """The one key of a label set: sorted, unique, joined with ``+``. None
    for no labels."""
    keys = sorted({label_key(x) for x in (labels or []) if label_key(x)})
    return SET_SEP.join(keys) if keys else None


def parse_set(label_set: Optional[str]) -> List[str]:
    """The labels of a canonical set, in its order."""
    if not label_set:
        return []
    return [k for k in str(label_set).split(SET_SEP) if k]


def parse_requested(raw: Any) -> List[str]:
    """Labels from a form field or a JSON list: ``"health,financial"`` or
    ``["health", "financial"]``."""
    if raw is None:
        return []
    if isinstance(raw, (list, tuple, set)):
        items = list(raw)
    else:
        items = re.split(r"[,+]", str(raw))
    out: List[str] = []
    for item in items:
        k = label_key(item)
        if k and k not in out:
            out.append(k)
    return out


@dataclass(frozen=True)
class EffectivePolicy:
    """What a label set allows, every control combined strictest-first."""
    labels: Tuple[str, ...]
    names: Tuple[str, ...]
    cloud_policy: str = "allow"
    key_mode: str = "simple"
    isolation: str = "standard"
    export_allowed: bool = True
    external_tools: bool = True
    label_memory: bool = False
    retention_days: Optional[int] = None
    hold_min_days: Optional[int] = None
    audit_retention_days: int = DEFAULT_AUDIT_DAYS
    #: True when the shortest purge comes before the longest hold. The hold
    #: wins (nothing is purged early) and the admin panel flags it.
    retention_conflict: bool = False
    color_token: Optional[str] = None
    strict_labels: Tuple[str, ...] = field(default_factory=tuple)

    @property
    def label_set(self) -> Optional[str]:
        return canonical_set(self.labels)

    def summary(self) -> str:
        """The policy in a few words, for the banner and the label menu:
        ``local models only, no export``."""
        parts = []
        parts.append({
            "local_only": "local models only",
            "baa_only": "cloud only where a BAA is on file",
            "allow": "cloud models allowed with notice",
        }[self.cloud_policy])
        parts.append("kept apart from shared memory")
        if not self.export_allowed:
            parts.append("no export")
        if self.isolation == "airgap":
            parts.append("stored separately")
        if self.retention_days:
            hold = self.hold_min_days or 0
            parts.append(f"deleted after {max(self.retention_days, hold)} days")
        return ", ".join(parts)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "labels": list(self.labels), "names": list(self.names),
            "label_set": self.label_set, "cloud_policy": self.cloud_policy,
            "key_mode": self.key_mode, "isolation": self.isolation,
            "export_allowed": self.export_allowed,
            "external_tools": self.external_tools,
            "label_memory": self.label_memory,
            "retention_days": self.retention_days,
            "hold_min_days": self.hold_min_days,
            "audit_retention_days": self.audit_retention_days,
            "retention_conflict": self.retention_conflict,
            "color_token": self.color_token,
            "summary": self.summary(),
        }


def _get(row: Any, name: str, default: Any = None) -> Any:
    if isinstance(row, dict):
        return row.get(name, default)
    return getattr(row, name, default)


def effective_policy(labels: Sequence[Any]) -> EffectivePolicy:
    """The combined policy of *labels* (catalog rows or dicts): the strictest
    setting of each control wins (decision 12)."""
    rows = sorted(labels or [], key=lambda r: str(_get(r, "key") or ""))
    if not rows:
        return EffectivePolicy(labels=(), names=())
    keys = tuple(str(_get(r, "key")) for r in rows)
    names = tuple(str(_get(r, "name") or _get(r, "key")) for r in rows)
    clouds = {str(_get(r, "cloud_policy") or "allow") for r in rows}
    cloud = next((c for c in _CLOUD_ORDER if c in clouds), "local_only")
    strict = tuple(k for r, k in zip(rows, keys) if _get(r, "key_mode") == "strict")
    airgap = any(_get(r, "isolation") == "airgap" for r in rows)
    export = all(bool(_get(r, "export_allowed", True)) for r in rows)
    memory = all(bool(_get(r, "label_memory", False)) for r in rows)
    purges = [int(_get(r, "retention_days")) for r in rows
              if _get(r, "retention_days") not in (None, "")]
    holds = [int(_get(r, "hold_min_days")) for r in rows
             if _get(r, "hold_min_days") not in (None, "")]
    audits = [int(_get(r, "audit_retention_days") or DEFAULT_AUDIT_DAYS) for r in rows]
    retention = min(purges) if purges else None
    hold = max(holds) if holds else None
    # The strongest label's colour: highest level, ties by key order.
    top = max(rows, key=lambda r: int(_get(r, "level") or 0))
    return EffectivePolicy(
        labels=keys, names=names, cloud_policy=cloud,
        key_mode="strict" if strict else "simple",
        isolation="airgap" if airgap else "standard",
        export_allowed=export and not airgap,
        external_tools=not airgap,
        label_memory=memory,
        retention_days=retention, hold_min_days=hold,
        audit_retention_days=max(audits) if audits else DEFAULT_AUDIT_DAYS,
        retention_conflict=bool(retention is not None and hold is not None and retention < hold),
        color_token=_get(top, "color_token"),
        strict_labels=strict,
    )


# ── The catalog ─────────────────────────────────────────────────────────────

def catalog(db) -> list:
    """Every label row, seeded first when the table is empty (a database
    made by ``create_all`` alone, as tests do)."""
    from core.database import SensitivityLabel, SEED_LABELS
    rows = db.query(SensitivityLabel).order_by(SensitivityLabel.level.desc(),
                                               SensitivityLabel.key).all()
    if rows:
        return rows
    for seed in SEED_LABELS:
        db.add(SensitivityLabel(builtin=True, audit_retention_days=DEFAULT_AUDIT_DAYS,
                                label_memory=False, **seed))
    db.commit()
    return db.query(SensitivityLabel).order_by(SensitivityLabel.level.desc(),
                                               SensitivityLabel.key).all()


def rows_for(db, keys: Iterable[str]) -> list:
    wanted = set(keys or [])
    return [r for r in catalog(db) if r.key in wanted]


def policy_for_set(db, label_set: Optional[str]) -> EffectivePolicy:
    return effective_policy(rows_for(db, parse_set(label_set)))


def row_dict(row: Any) -> Dict[str, Any]:
    out = {"key": row.key, "builtin": bool(row.builtin)}
    for c in CONTROLS:
        out[c] = getattr(row, c)
    out["kek_fingerprint"] = row.kek_fingerprint
    confirmed = getattr(row, "recovery_confirmed_at", None)
    locked = getattr(row, "key_locked_at", None)
    out["recovery_confirmed_at"] = confirmed.isoformat() + "Z" if confirmed else None
    out["key_locked_at"] = locked.isoformat() + "Z" if locked else None
    return out


def public_label(row: Any) -> Dict[str, Any]:
    """What any signed-in person sees of a label: enough to pick it and to
    know what it does, never where its key lives."""
    pol = effective_policy([row])
    return {"key": row.key, "name": row.name, "level": row.level,
            "color_token": row.color_token, "summary": pol.summary()}


#: Why a label cannot be switched on yet, when it cannot.
AIRGAP_PENDING = ("Separate storage for this label arrives with the air-gap "
                  "phase; until then it stays off. Set its storage to standard "
                  "to use it now.")


RECOVERY_PENDING = ("This label uses its own key. Save its recovery copy somewhere safe "
                    "and type the copy's fingerprint back before switching it on: if the "
                    "key is ever lost with no copy, every chat under this label is gone.")


def enable_blocker(row: Any) -> Optional[str]:
    """Why *row* cannot be on now, or None. An air-gapped label waits for
    compartments (`labels-4-airgap`); a strict label waits for its external
    key to be present and readable (decision 5)."""
    if _get(row, "isolation") == "airgap":
        return AIRGAP_PENDING
    if _get(row, "key_mode") == "strict":
        from src.label_crypto import strict_kek_status
        status = strict_kek_status(_get(row, "kek_ref"))
        if not status["present"]:
            return ("This label uses its own key, and that key is not readable: "
                    + status["detail"])
        # `B2424`. A lost strict key with no copy means the label's chats are
        # gone for good, so the label stays off until an admin has saved the
        # recovery copy and typed its fingerprint back, for this very key.
        if not _get(row, "recovery_confirmed_at") or not _get(row, "kek_fingerprint"):
            return RECOVERY_PENDING
        if _get(row, "kek_fingerprint") != status["fingerprint"]:
            return ("This label's key is not the one whose recovery copy was confirmed. "
                    "Save the recovery copy of the key now in place and confirm it.")
    return None


def _int_or_none(value: Any, name: str, *, minimum: int = 0) -> Optional[int]:
    if value in (None, ""):
        return None
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise LabelRefused(f"{name} must be a whole number of days")
    if n < minimum:
        raise LabelRefused(f"{name} cannot be below {minimum}")
    return n


def apply_changes(row: Any, changes: Dict[str, Any]) -> List[str]:
    """Apply an admin's *changes* to a catalog *row*, checking each one.
    Returns the names of the controls that changed. Raises `LabelRefused`
    with the reason when a value is out of range or the label cannot be on.
    Every control is accepted for every label."""
    changed: List[str] = []
    for name, value in (changes or {}).items():
        if name not in CONTROLS:
            raise LabelRefused(f"{name} is not a label control")
        if name == "name":
            value = str(value or "").strip()[:40]
            if not value:
                raise LabelRefused("A label needs a name")
        elif name == "level":
            value = _int_or_none(value, "Level", minimum=0) or 0
        elif name == "cloud_policy":
            if value not in CLOUD_POLICIES:
                raise LabelRefused("Model locality is allow, baa_only or local_only")
        elif name == "key_mode":
            if value not in KEY_MODES:
                raise LabelRefused("Key mode is simple or strict")
        elif name == "isolation":
            if value not in ISOLATIONS:
                raise LabelRefused("Storage is standard or airgap")
        elif name in ("kek_ref", "store_ref", "color_token"):
            value = (str(value).strip() or None) if value is not None else None
        elif name in ("label_memory", "export_allowed", "enabled"):
            if not isinstance(value, bool):
                raise LabelRefused(f"{name.replace('_', ' ').capitalize()} is true or false")
        elif name in ("retention_days", "hold_min_days"):
            value = _int_or_none(value, "Days", minimum=1)
        elif name == "audit_retention_days":
            value = _int_or_none(value, "Audit retention", minimum=1) or DEFAULT_AUDIT_DAYS
        if getattr(row, name) != value:
            setattr(row, name, value)
            changed.append(name)
    # `B2424`. Only the recovery confirmation pins a strict key's fingerprint
    # (`confirm_recovery`); pointing the label at another key, or changing its
    # mode, unpins it, so the new key needs its own recovery copy first.
    if "kek_ref" in changed or "key_mode" in changed:
        row.kek_fingerprint = None
        row.recovery_confirmed_at = None
        shared = _shared_kek(row)
        if shared:
            raise LabelRefused(shared)
    if row.enabled:
        why = enable_blocker(row)
        if why:
            raise LabelRefused(why)
    return changed


def _shared_kek(row: Any) -> Optional[str]:
    """Decision 5: one external key per strict label, so one label's key
    never opens another's. The sentence refusing *row* when another strict
    label already points at the same key (the same reference, or a
    different reference that reads the same key), else None."""
    if _get(row, "key_mode") != "strict" or not _get(row, "kek_ref"):
        return None
    try:
        from sqlalchemy.orm import object_session
        db = object_session(row)
    except Exception:  # noqa: BLE001 — a plain object (a test row) has no siblings
        db = None
    if db is None:
        return None
    from core.database import SensitivityLabel
    from src.label_crypto import strict_kek_status
    mine = strict_kek_status(_get(row, "kek_ref"))
    for other in (db.query(SensitivityLabel)
                  .filter(SensitivityLabel.key != _get(row, "key"),
                          SensitivityLabel.key_mode == "strict").all()):
        if not other.kek_ref:
            continue
        same = other.kek_ref.strip() == str(_get(row, "kek_ref")).strip()
        if not same and mine["present"]:
            theirs = strict_kek_status(other.kek_ref)
            same = theirs["present"] and theirs["fingerprint"] == mine["fingerprint"]
        if same:
            return (f"{other.name} already uses this key. Each label with its own key needs "
                    "a different one, so one label's key never opens another's chats")
    return None


def confirm_recovery(row: Any, fingerprint: str) -> str:
    """`B2424`. An admin says they hold the recovery copy of a strict
    label's key by typing back its fingerprint. Pins that fingerprint and the
    time; raises `LabelRefused` when the label is not strict, its key is not
    readable, or the fingerprint is not this key's. Returns the fingerprint."""
    from core.database import utcnow_naive
    from src.label_crypto import strict_kek_status
    if _get(row, "key_mode") != "strict":
        raise LabelRefused("Only a label with its own key has a recovery copy")
    status = strict_kek_status(_get(row, "kek_ref"))
    if not status["present"]:
        raise LabelRefused("This label's key is not readable: " + status["detail"])
    typed = re.sub(r"[^0-9a-f]", "", str(fingerprint or "").lower())
    if typed != status["fingerprint"]:
        raise LabelRefused("That is not this key's fingerprint. Check the recovery copy you saved")
    shared = _shared_kek(row)
    if shared:
        raise LabelRefused(shared)
    row.kek_fingerprint = status["fingerprint"]
    row.recovery_confirmed_at = utcnow_naive()
    return status["fingerprint"]


def usable_labels(db, keys: Sequence[str]) -> list:
    """The catalog rows for *keys* when every one exists and is on; raises
    `LabelRefused` naming the first that is not."""
    rows = {r.key: r for r in catalog(db)}
    out = []
    for k in keys:
        row = rows.get(k)
        if row is None:
            raise LabelRefused(f"There is no label called {k}")
        if not row.enabled:
            raise LabelRefused(f"The {row.name} label is switched off")
        why = enable_blocker(row)
        if why:
            raise LabelRefused(f"{row.name}: {why}")
        out.append(row)
    return out
