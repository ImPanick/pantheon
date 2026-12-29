# SPDX-License-Identifier: AGPL-3.0-or-later
"""`P27-03` · Each person's private vault: logins the agent uses by reference.

The owner (2026-10-24): *"a per-user private vault for logins to be stored. So
the user can map a URL on a local domain even, and configure a local account on
that service (assign rbac etc) and then store the login details for the agent
to login and automate (using shell or even the browser)."*

**Whose.** One vault per account (`workstation_access.account_of`, the spelling
git and the workstation use). No function here takes a second account: every
read and write is the caller's own, and another person's item is *not found*,
never *forbidden* — its existence is not theirs to learn.

**How it is kept.** Each account has its own key (`VaultKey`), 32 random bytes
wrapped by the server's (`secret_storage`), and items are sealed under it with
AES-256-GCM (`src.sealing`). An item's label and addresses are
in the clear — they are how it is named and how a page's origin is checked —
and everything else (user name, password, one-time-code secret, notes, a key)
is one sealed JSON blob under the person's key.

**How it is used.** By reference. `public()` is what any screen is told: no
password, no secret, only that one is set. `for_use()` is the one reader of a
sealed blob for the agent, and its callers hand the values straight to the
daemon (`agent_browser login`) or a command's environment — never to the model,
a transcript, a log or an error message. `reveal()` is the person's own look,
after their password, and is logged.

**Locking.** A person may set an idle time; the vault then locks that long
after it was last unlocked or used by them, and a locked vault refuses the
agent with a sentence telling the person where to unlock it. `0` (the default)
keeps it unlocked: it is still encrypted at rest. The unlock is in memory, so a
restart locks every vault that has an idle time.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import threading
import time
import uuid
from contextvars import ContextVar
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qsl, urlsplit
from src.local_hosts import PLAIN_HTTP_SUFFIXES
from src.utc_clock import utcnow_naive  # `B2196`: not the deprecated datetime.utcnow()

logger = logging.getLogger(__name__)

KINDS = ("login", "key", "note")
USES = ("ask", "chat", "allowed")
ITEMS_MAX = 500
ADDRESSES_MAX = 8
LABEL_MAX = 80
USERNAME_MAX = 256
SECRET_MAX = 4096
NOTES_MAX = 8000
IDLE_MAX_MINUTES = 24 * 60

LOCKED_SENTENCE = ("Your vault is locked. Unlock it in Settings → Vault, then ask again. "
                   "Nothing was filled.")


class VaultRefused(ValueError):
    def __init__(self, sentence: str, status: int = 400):
        super().__init__(sentence)
        self.sentence = sentence
        self.status = status


def account(owner: Optional[str]) -> str:
    from src.workstation_access import account_of
    return account_of(owner)


# ── addresses ───────────────────────────────────────────────────────────────

_LOCAL_SUFFIXES = PLAIN_HTTP_SUFFIXES


def _is_local_host(host: str) -> bool:
    h = host.strip("[]").lower()
    if h == "localhost" or "." not in h or h.endswith(_LOCAL_SUFFIXES):
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local


def origin_of(raw: Any) -> str:
    """`https://grafana.lan:3000/login` → `https://grafana.lan:3000`. A bare
    name is https unless it is a name or address only a local network knows,
    which is http (`browserWindow.addressOf`'s rule). Default ports dropped."""
    text = str(raw or "").strip()
    if not text:
        raise VaultRefused("An address is empty.")
    if len(text) > 2048 or any(c.isspace() for c in text):
        raise VaultRefused(f"“{text[:60]}” is not an address.")
    if "://" not in text:
        host_part = text.split("/")[0]
        bare = host_part.rsplit(":", 1)[0] if host_part.count(":") == 1 else host_part
        text = ("http://" if _is_local_host(bare) else "https://") + text
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        raise VaultRefused(f"“{str(raw)[:60]}” is not an address.") from None
    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise VaultRefused(f"“{str(raw)[:60]}”: a login is for an http or https address.")
    host = (parts.hostname or "").lower()
    if not host or not re.fullmatch(r"[a-z0-9._\-:\[\]]+", host):
        raise VaultRefused(f"“{str(raw)[:60]}” has no host name.")
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if port is None or (scheme, port) in (("http", 80), ("https", 443)):
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def _clean_addresses(raw: Any) -> List[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [a for a in re.split(r"[\s,]+", raw) if a]
    if not isinstance(raw, list):
        raise VaultRefused("“addresses” is a list of addresses.")
    out: List[str] = []
    for a in raw:
        o = origin_of(a)
        if o not in out:
            out.append(o)
    if len(out) > ADDRESSES_MAX:
        raise VaultRefused(f"At most {ADDRESSES_MAX} addresses on one login.")
    return out


# ── keys ────────────────────────────────────────────────────────────────────

#: What a vault's items are sealed for (`src.sealing`).
PURPOSE = "vault-item"


def _vault_ring(db, acct: str, *, create: bool):
    """*acct*'s vault ring (`src.sealing`, AES-256-GCM), or None when it has no
    key and *create* is off. The key itself is 32 random bytes in Fernet's
    form, so items sealed before the move to AES-256 still open with it."""
    from core.database import VaultKey
    from src import sealing
    from src.secret_storage import decrypt, encrypt
    row = db.query(VaultKey).filter(VaultKey.account == acct).first()
    if row is None:
        if not create:
            return None
        key = sealing.new_key().decode()
        row = VaultKey(account=acct, wrapped=encrypt(key), idle_minutes=0)
        db.add(row)
        db.flush()
        return sealing.Ring([key.encode()], PURPOSE)
    return sealing.Ring([decrypt(row.wrapped).encode()], PURPOSE)


def _seal(f, data: Dict[str, Any]) -> str:
    return f.seal(json.dumps(data, separators=(",", ":")).encode())


def _open(f, sealed: str) -> Dict[str, Any]:
    try:
        return json.loads(f.open(sealed).decode())
    except Exception:  # noqa: BLE001 — a blob this key cannot open is no item at all
        raise VaultRefused("That item could not be opened with your vault's key.", 500) from None


def upgrade_sealed(db) -> Dict[str, int]:
    """Seal every vault item still in the older format (Fernet, AES-128) again
    as AES-256-GCM under its own account's key. Run by a key rotation; the
    caller commits. Items no key opens are counted and left as they were."""
    from core.database import VaultItem
    tally = {"current": 0, "resealed": 0, "unreadable": 0}
    rings: Dict[str, Any] = {}
    for item in db.query(VaultItem).all():
        if item.account not in rings:
            try:
                rings[item.account] = _vault_ring(db, item.account, create=False)
            except Exception:  # noqa: BLE001 — a vault key the data key cannot open
                rings[item.account] = None
        ring = rings[item.account]
        if ring is None or not item.sealed:
            tally["unreadable"] += 1
            continue
        state = ring.state(item.sealed)
        if state == "stale":
            item.sealed = ring.reseal(item.sealed)
        tally["resealed" if state == "stale" else state] += 1
    db.flush()
    return tally


# ── lock ────────────────────────────────────────────────────────────────────

_lock = threading.Lock()
_unlocked_until: Dict[str, float] = {}


def _idle_minutes(db, acct: str) -> int:
    from core.database import VaultKey
    row = db.query(VaultKey).filter(VaultKey.account == acct).first()
    return int(row.idle_minutes or 0) if row else 0


def is_locked(db, owner: Optional[str]) -> bool:
    acct = account(owner)
    idle = _idle_minutes(db, acct)
    if idle <= 0:
        return False
    with _lock:
        return time.time() >= _unlocked_until.get(acct, 0.0)


def touch(db, owner: Optional[str]) -> None:
    """The person did something with their vault: an unlocked one stays so."""
    acct = account(owner)
    idle = _idle_minutes(db, acct)
    with _lock:
        if idle > 0 and time.time() < _unlocked_until.get(acct, 0.0):
            _unlocked_until[acct] = time.time() + idle * 60


def unlock(db, owner: Optional[str]) -> None:
    """After the caller checked the person's password."""
    acct = account(owner)
    idle = _idle_minutes(db, acct)
    with _lock:
        _unlocked_until[acct] = time.time() + max(idle, 1) * 60


def lock_now(owner: Optional[str]) -> None:
    with _lock:
        _unlocked_until.pop(account(owner), None)


def set_idle(db, owner: Optional[str], minutes: Any) -> None:
    from core.database import VaultKey
    if isinstance(minutes, bool) or not isinstance(minutes, int) or not 0 <= minutes <= IDLE_MAX_MINUTES:
        raise VaultRefused(f"“idle_minutes” is a whole number from 0 (never lock) to {IDLE_MAX_MINUTES}.")
    acct = account(owner)
    if is_locked(db, owner):
        # Setting this ends in `unlock`, so it is for a vault that is open.
        raise VaultRefused("Your vault is locked. Unlock it with your password first, then change when it locks.", 423)
    _vault_ring(db, acct, create=True)
    row = db.query(VaultKey).filter(VaultKey.account == acct).first()
    row.idle_minutes = minutes
    db.commit()
    if minutes > 0:
        unlock(db, owner)   # setting a lock does not lock you out mid-sentence


# ── reading ─────────────────────────────────────────────────────────────────

def _iso(dt) -> Optional[str]:
    return dt.isoformat() + "Z" if dt else None


def public(row, sealed: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """What a screen is told about an item: never a password, a key or a
    one-time-code secret — only that one is set."""
    s = sealed or {}
    return {"id": row.id, "kind": row.kind, "label": row.label,
            "addresses": json.loads(row.addresses or "[]"),
            "username": s.get("username") or "",
            "has_secret": bool(s.get("secret")), "has_totp": bool(s.get("totp")),
            "has_notes": bool(s.get("notes")), "agent_account": bool(row.agent_account),
            "use": row.use if row.use in USES else "ask", "agents": granted(row),
            "mapped": mapped(row),
            "pins": {o: {"sha256": p.get("sha256"), "subject": p.get("subject")}
                     for o, p in pinned(row).items()},
            "last_used_at": _iso(row.last_used_at), "last_used_by": row.last_used_by or None,
            "updated_at": _iso(row.updated_at)}


# ── `P27-04`: a name only the person's network knows ───────────────────────

def mapped(row) -> Dict[str, str]:
    try:
        got = json.loads(getattr(row, "mapped", None) or "{}")
    except ValueError:
        return {}
    return {str(k): str(v) for k, v in got.items()} if isinstance(got, dict) else {}


def pinned(row) -> Dict[str, Dict[str, str]]:
    try:
        got = json.loads(getattr(row, "pins", None) or "{}")
    except ValueError:
        return {}
    return {str(k): v for k, v in got.items() if isinstance(v, dict)} if isinstance(got, dict) else {}


def _hosts_of(origins: List[str]) -> List[str]:
    out = []
    for o in origins:
        host = urlsplit(o).hostname or ""
        if host and host not in out:
            out.append(host)
    return out


def _clean_mapped(raw: Any, origins: List[str]) -> Dict[str, str]:
    """`{name: address}` for this login's own names only. A private address
    is mapped only while the workstation may reach private addresses (its
    network mode is *Full*): the mode stays the one boundary
    (`D-2026-10-24-03` §2)."""
    if raw in (None, "", {}):
        return {}
    if not isinstance(raw, dict) or len(raw) > ADDRESSES_MAX:
        raise VaultRefused("“mapped” is {name: address} for this login's own names.")
    hosts = _hosts_of(origins)
    out: Dict[str, str] = {}
    for name, addr in raw.items():
        n = str(name).strip().lower().rstrip(".")
        if n not in hosts:
            raise VaultRefused(f"“{n[:60]}” is not one of this login's addresses ({', '.join(hosts) or 'none'}).")
        try:
            ip = ipaddress.ip_address(str(addr).strip())
        except ValueError:
            raise VaultRefused(f"“{str(addr)[:60]}” is not an address, such as 10.0.0.5.") from None
        try:
            ipaddress.ip_address(n)
            raise VaultRefused(f"{n} is an address already; there is nothing to map.")
        except ValueError:
            pass   # a name, which is what is mapped
        # Loopback is the workstation itself — a service the person runs there.
        if ip.is_unspecified or ip.is_multicast:
            raise VaultRefused(f"{ip} is not an address a service is reached at.")
        # The network rules' own test (`netrules.excluded`), so what may be
        # mapped and what the gate lets through cannot disagree (`Law 7`).
        from src.workstation_access import network_setting
        from workstation.netrules import excluded
        mode = network_setting()
        if mode == "none" or (mode == "internet" and excluded(str(ip))):
            reach = "nothing" if mode == "none" else "the internet only, not private networks"
            raise VaultRefused(f"{ip} is not reachable: the workstation's network is set to “{mode}”, which "
                               f"reaches {reach}. An admin sets it in Settings → Workstation; mapping a name "
                               "never widens it.")
        out[n] = str(ip)
    return out


# ── `P27-09`: which agents may use an item ──────────────────────────────────

CHAT_AGENT = "chat"
AGENTS_MAX = 40


def granted(row) -> List[str]:
    """The agent ids an item is granted to; `[]` is every one of them."""
    try:
        got = json.loads(getattr(row, "agents", None) or "[]")
    except ValueError:
        return []
    return [str(a) for a in got if isinstance(a, str)] if isinstance(got, list) else []


#: `B3043`. The items a person let the plan that runs now sign in with, on its card
#: (`src/access_asks.py`): set around that one run and gone with it.
lent: ContextVar[frozenset] = ContextVar("vault_items_lent", default=frozenset())


def may_use(row, agent: Optional[str]) -> bool:
    """Whether `agent` (a summoned or hired agent's id; None is the plain
    chat) may use this item. An item not granted is invisible to it."""
    allowed = granted(row)
    return not allowed or (agent or CHAT_AGENT) in allowed or row.id in lent.get()


def _clean_agents(raw: Any) -> List[str]:
    if raw in (None, "", []):
        return []
    if isinstance(raw, str):
        raw = [a for a in re.split(r"[\s,]+", raw) if a]
    if not isinstance(raw, list) or len(raw) > AGENTS_MAX:
        raise VaultRefused(f"“agents” is a list of at most {AGENTS_MAX} agent ids, or empty for every agent.")
    out: List[str] = []
    for a in raw:
        if not isinstance(a, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", a.strip().lower()):
            raise VaultRefused(f"“{str(a)[:40]}” is not an agent id.")
        if a.strip().lower() not in out:
            out.append(a.strip().lower())
    return out


def _rows(db, acct: str):
    from core.database import VaultItem
    return (db.query(VaultItem).filter(VaultItem.account == acct)
            .order_by(VaultItem.label).all())


def listing(db, owner: Optional[str]) -> Dict[str, Any]:
    acct = account(owner)
    locked = is_locked(db, owner)
    f = None if locked else _vault_ring(db, acct, create=False)
    items = []
    for r in _rows(db, acct):
        items.append(public(r, _open(f, r.sealed) if f else None))
    return {"items": items, "locked": locked, "idle_minutes": _idle_minutes(db, acct),
            "kinds": list(KINDS), "uses": list(USES)}


def labels(db, owner: Optional[str], agent: Optional[str] = None) -> List[str]:
    """The names this agent may ask for. Names only."""
    return [r.label for r in _rows(db, account(owner)) if may_use(r, agent)]


def _find(db, acct: str, ref: Any):
    from core.database import VaultItem
    ref = str(ref or "").strip()
    if not ref:
        return None
    q = db.query(VaultItem).filter(VaultItem.account == acct)
    row = q.filter(VaultItem.id == ref).first()
    if row is None:
        low = ref.lower()
        row = next((r for r in q.all() if r.label.lower() == low), None)
    return row


# ── writing ─────────────────────────────────────────────────────────────────

def _clean_label(raw: Any) -> str:
    label = re.sub(r"\s+", " ", str(raw or "")).strip()
    if not label:
        raise VaultRefused("Give the item a name, such as “Grafana (agent)”.")
    if len(label) > LABEL_MAX:
        raise VaultRefused(f"A name is at most {LABEL_MAX} characters.")
    return label


def _clean_totp(raw: Any) -> str:
    text = re.sub(r"\s+", "", str(raw or "")).upper()
    if text.startswith("OTPAUTH://"):
        # Read the secret out of the link by hand: `pyotp.parse_uri` builds a
        # TOTP, and pyotp 2.12 refuses a secret under 112 bits there, which
        # would refuse the 16-character secrets most services issue.
        try:
            parts = urlsplit(str(raw).strip())
            found = [v for k, v in parse_qsl(parts.query) if k.lower() == "secret"]
            scheme = parts.scheme.lower()
        except ValueError:
            found, scheme = [], ""
        if scheme != "otpauth" or len(found) != 1:
            raise VaultRefused("That one-time-code link could not be read.")
        text = re.sub(r"\s+", "", found[0]).upper()
    if not re.fullmatch(r"[A-Z2-7]{16,128}=*", text):
        raise VaultRefused("A one-time-code secret is the base32 text (or otpauth:// link) the service showed.")
    return text


def _code_now(secret: str) -> str:
    """The current one-time code for a secret a service issued.

    The service chose the secret and the vault only reads it, so the vault's
    own floor (16 base32 characters, 80 bits, `_clean_totp`) is the one that
    applies. pyotp 2.12 refuses anything under 112 bits by default, which would
    turn every common 16-character secret into a crash at use (`B2190`)."""
    import pyotp

    class _ServiceTOTP(pyotp.TOTP):
        min_secret_length_bits = 80

    return _ServiceTOTP(secret).now()


def _apply(sealed: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(sealed)
    for key, limit in (("username", USERNAME_MAX), ("secret", SECRET_MAX), ("notes", NOTES_MAX)):
        if key not in body:
            continue
        v = body.get(key)
        if v is None or v == "":
            out.pop(key, None)
            continue
        if not isinstance(v, str):
            raise VaultRefused(f"“{key}” is text.")
        if len(v) > limit:
            raise VaultRefused(f"“{key}” is at most {limit} characters.")
        if key == "username":
            v = v.strip()
        out[key] = v
    if "totp" in body:
        v = body.get("totp")
        if v in (None, ""):
            out.pop("totp", None)
        else:
            out["totp"] = _clean_totp(v)
    return out


def create(db, owner: Optional[str], body: Dict[str, Any]) -> Dict[str, Any]:
    from core.database import VaultItem
    acct = account(owner)
    if is_locked(db, owner):
        raise VaultRefused(LOCKED_SENTENCE.replace(" Nothing was filled.", ""), 423)
    kind = body.get("kind") or "login"
    if kind not in KINDS:
        raise VaultRefused(f"“kind” is one of {', '.join(KINDS)}.")
    label = _clean_label(body.get("label"))
    addresses = _clean_addresses(body.get("addresses"))
    if kind == "login" and not addresses:
        raise VaultRefused("A login needs the address it is for, such as grafana.lan or https://example.org.")
    use = body.get("use") or "ask"
    if use not in USES:
        raise VaultRefused(f"“use” is one of {', '.join(USES)}.")
    rows = _rows(db, acct)
    if len(rows) >= ITEMS_MAX:
        raise VaultRefused(f"A vault holds at most {ITEMS_MAX} items.")
    if any(r.label.lower() == label.lower() for r in rows):
        raise VaultRefused(f"You already have an item named “{label}”.", 409)
    sealed = _apply({}, body)
    if kind == "login" and not sealed.get("secret"):
        raise VaultRefused("A login needs its password.")
    f = _vault_ring(db, acct, create=True)
    row = VaultItem(id=uuid.uuid4().hex, account=acct, kind=kind, label=label,
                    addresses=json.dumps(addresses), sealed=_seal(f, sealed),
                    agent_account=bool(body.get("agent_account")), use=use,
                    agents=json.dumps(_clean_agents(body.get("agents"))),
                    mapped=json.dumps(_clean_mapped(body.get("mapped"), addresses)), pins="{}")
    db.add(row)
    db.commit()
    touch(db, owner)
    return public(row, sealed)


def update(db, owner: Optional[str], item_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    acct = account(owner)
    if is_locked(db, owner):
        raise VaultRefused(LOCKED_SENTENCE.replace(" Nothing was filled.", ""), 423)
    row = _find(db, acct, item_id)
    if row is None or row.id != item_id:
        raise VaultRefused("There is no such item in your vault.", 404)
    f = _vault_ring(db, acct, create=True)
    sealed = _apply(_open(f, row.sealed), body)
    if "label" in body:
        label = _clean_label(body.get("label"))
        if any(r.id != row.id and r.label.lower() == label.lower() for r in _rows(db, acct)):
            raise VaultRefused(f"You already have an item named “{label}”.", 409)
        row.label = label
    if "addresses" in body:
        addresses = _clean_addresses(body.get("addresses"))
        if row.kind == "login" and not addresses:
            raise VaultRefused("A login needs the address it is for.")
        row.addresses = json.dumps(addresses)
    if "use" in body:
        if body.get("use") not in USES:
            raise VaultRefused(f"“use” is one of {', '.join(USES)}.")
        row.use = body["use"]
    if "agent_account" in body:
        row.agent_account = bool(body.get("agent_account"))
    if "agents" in body:
        row.agents = json.dumps(_clean_agents(body.get("agents")))
    if "mapped" in body:
        row.mapped = json.dumps(_clean_mapped(body.get("mapped"), json.loads(row.addresses or "[]")))
    if "addresses" in body:
        # A name no longer among the addresses is no longer mapped or pinned.
        hosts = _hosts_of(json.loads(row.addresses or "[]"))
        row.mapped = json.dumps({k: v for k, v in mapped(row).items() if k in hosts})
        row.pins = json.dumps({o: p for o, p in pinned(row).items() if o in json.loads(row.addresses or "[]")})
    if row.kind == "login" and not sealed.get("secret"):
        raise VaultRefused("A login needs its password.")
    row.sealed = _seal(f, sealed)
    db.commit()
    touch(db, owner)
    return public(row, sealed)


def remove(db, owner: Optional[str], item_id: str) -> None:
    row = _find(db, account(owner), item_id)
    if row is None or row.id != item_id:
        raise VaultRefused("There is no such item in your vault.", 404)
    db.delete(row)
    db.commit()
    touch(db, owner)


def reveal(db, owner: Optional[str], item_id: str) -> Dict[str, Any]:
    """The person's own look at an item, after the caller checked their
    password. Logged (who and which, never what)."""
    acct = account(owner)
    row = _find(db, acct, item_id)
    if row is None or row.id != item_id:
        raise VaultRefused("There is no such item in your vault.", 404)
    sealed = _open(_vault_ring(db, acct, create=True), row.sealed)
    logger.info("vault: %s revealed item %s", acct, row.id)
    touch(db, owner)
    return {"username": sealed.get("username") or "", "secret": sealed.get("secret") or "",
            "totp": sealed.get("totp") or "", "notes": sealed.get("notes") or ""}


# ── using ───────────────────────────────────────────────────────────────────

def for_use(db, owner: Optional[str], ref: Any, *, by: str = "agent",
            agent: Optional[str] = None) -> Dict[str, Any]:
    """The values, for the daemon or a command's environment — the one place
    the agent's side opens a sealed blob. Raises a sentence that names
    nothing secret: the item it could not find, the labels it could. An item
    not granted to `agent` is one it cannot find (`P27-09`)."""
    acct = account(owner)
    row = _find(db, acct, ref)
    if row is not None and not may_use(row, agent):
        row = None
    if row is None:
        names = labels(db, owner, agent)
        have = ("Your vault has: " + ", ".join(f"“{n}”" for n in names[:30]) + ".") if names \
            else "Your vault is empty; the person adds logins in Settings → Vault."
        raise VaultRefused(f"There is no item “{str(ref)[:80]}” in the vault. {have}", 404)
    if is_locked(db, owner):
        raise VaultRefused(LOCKED_SENTENCE, 423)
    sealed = _open(_vault_ring(db, acct, create=True), row.sealed)
    otp = ""
    if sealed.get("totp"):
        otp = _code_now(sealed["totp"])
    row.last_used_at = utcnow_naive()
    row.last_used_by = str(by or "agent")[:80]
    db.commit()
    logger.info("vault: %s item %s used by %s", acct, row.id, row.last_used_by)
    return {"id": row.id, "label": row.label, "kind": row.kind,
            "origins": json.loads(row.addresses or "[]"),
            "username": sealed.get("username") or "", "secret": sealed.get("secret") or "",
            "otp": otp, "use": row.use if row.use in USES else "ask", "mapped": mapped(row)}


def scrub(text: str, values: List[str]) -> str:
    """`text` with every value of an item replaced — for a command's output
    (`P27-07`) and any error a page or a tool echoes back."""
    out = str(text or "")
    for v in sorted({v for v in values if v and len(v) >= 3}, key=len, reverse=True):
        out = out.replace(v, "••••")
    return out


# ── a token for a git host (`B-vault-git`) ──────────────────────────────────
#
# The owner (2026-11-01): *"The agent can see the github token I put in the
# vault but can't access/use it."* A token kept in the vault is used the way
# a login is — by name, in a command's environment — and a token for a git
# host is also the one `git` and `gh` reach that host with. Which host an item
# is for: an address it carries, or — for a key kept with no address, which is
# how a token is usually added — a forge its name or user name names.

#: forge host → the words that name it, and the user name its tokens sign in
#: with when the item carries none (any non-empty name works with a token on
#: these, so the conventional one is used).
FORGES = {
    "github.com": (("github", "gh_token", "gh token"), "x-access-token"),
    "gitlab.com": (("gitlab",), "oauth2"),
    "codeberg.org": (("codeberg",), ""),
    "bitbucket.org": (("bitbucket",), "x-token-auth"),
}


def git_host_of(kind: Any, label: Any, origins: List[str], username: Any = "") -> Optional[str]:
    """The git host (`host[:port]`, as git names it) an item is a token for,
    or None: a forge among its https addresses; a key's own https address; or
    — for an item kept with no address — a forge its name or user name names."""
    netlocs = [o.split("://", 1)[1] for o in (origins or []) if str(o).startswith("https://")]
    for n in netlocs:
        if n in FORGES:
            return n
    if origins:
        return netlocs[0] if kind == "key" and netlocs else None
    text = f"{label or ''} {username or ''}".lower()
    for host, (words, _) in FORGES.items():
        if any(w in text for w in words):
            return host
    return None


def git_username(host: Optional[str], username: Any) -> str:
    u = str(username or "").strip()
    if u:
        return u
    return (FORGES.get(host or "", ((), ""))[1]) or "git"


def for_git_host(db, owner: Optional[str], host: str, agent: Optional[str] = None):
    """The vault item this agent may use for `host` (a git host, `host[:port]`),
    or None. An item whose address is that host wins over one that only names it."""
    h = str(host or "").strip().lower()
    if not h:
        return None
    named = None
    for row in _rows(db, account(owner)):
        if row.kind not in ("key", "login") or not may_use(row, agent):
            continue
        origins = json.loads(row.addresses or "[]")
        if f"https://{h}" in origins and git_host_of(row.kind, row.label, origins) == h:
            return row
        if named is None and not origins and git_host_of(row.kind, row.label, origins) == h:
            named = row
    return named


def may_use_unasked(owner: Optional[str], session: Optional[str], row) -> bool:
    """Whether a tool that has no card of its own may use `row` now: it is
    set to *Agents may use it*, or to *once per chat* and was used in this one."""
    use = row.use if row.use in USES else "ask"
    return use == "allowed" or (use == "chat" and used_in_chat(owner, session, row.id))


# ── the server's Bitwarden vault, by reference (`P27`) ──────────────────────

BW_PREFIX = "bw:"


async def resolve(db, owner: Optional[str], ref: Any, *, by: str = "agent",
                  session: Optional[str] = None, agent: Optional[str] = None) -> Dict[str, Any]:
    """`for_use`, and also `bw:<id>` — an item in the server's Bitwarden vault,
    an admin's (`routes/vault/`). Same answer shape either way, so the browser
    and the shell sign in with either without knowing which. Records the use
    for this chat (`P27-08`'s *ask once per chat*)."""
    text = str(ref or "").strip()
    if text.lower().startswith(BW_PREFIX):
        got = await _bw_for_use(owner, text[len(BW_PREFIX):].strip())
    else:
        got = for_use(db, owner, text, by=by if not agent else f"{agent} ({by})", agent=agent)
    record_use(owner, got, by=by, session=session, agent=agent)
    return got


def record_use(owner: Optional[str], got: Dict[str, Any], *, by: str, session: Optional[str] = None,
               agent: Optional[str] = None) -> None:
    """What every use of a login leaves behind, whoever read it (`for_use`)."""
    note_chat_use(owner, session, got["id"])
    # `P27-08`. Every use is a row in the events table (`P14`, where the audit
    # trail lives): who, which item, by what, for which addresses — never a value.
    from src.events import record_event
    record_event("vault_use", name=got["label"], session_id=session, owner=owner,
                 detail={"item": got["id"], "by": by, "agent": agent or CHAT_AGENT,
                         "origins": got["origins"][:4]})


async def _bw_for_use(owner: Optional[str], item_id: str) -> Dict[str, Any]:
    # The same question `vault_get` itself is asked — may this person use the
    # server's vault tools — not a second way of asking who is an admin.
    from src.tool_security import blocked_tools_for_owner
    if "vault_get" in blocked_tools_for_owner(owner):
        raise VaultRefused("bw: items are the server's Bitwarden vault, an admin's. Use a login from "
                           "your own vault (Settings → Vault).", 404)
    if not re.fullmatch(r"[A-Za-z0-9-]{6,64}", item_id or ""):
        raise VaultRefused("“bw:” is followed by the item's id from vault_search.")
    from src.tools.vault import bw_item
    item = await bw_item(item_id)
    if item.get("error"):
        raise VaultRefused(str(item["error"]), 404)
    login = item.get("login") or {}
    origins: List[str] = []
    for u in login.get("uris") or []:
        try:
            o = origin_of(u.get("uri"))
        except VaultRefused:
            continue
        if o not in origins:
            origins.append(o)
    otp = ""
    if login.get("totp"):
        try:
            otp = _code_now(_clean_totp(login["totp"]))
        except VaultRefused:
            otp = ""   # a code Bitwarden holds in a form this cannot read is not offered; the form says so
    logger.info("vault: %s used bitwarden item %s", account(owner), item_id)
    return {"id": BW_PREFIX + item_id, "label": str(item.get("name") or item_id)[:LABEL_MAX],
            "kind": "login", "origins": origins, "username": login.get("username") or "",
            "secret": login.get("password") or "", "otp": otp, "use": "ask", "mapped": {}}


# ── `P27-08`: how each item may be used ─────────────────────────────────────

_chat_uses: Dict[tuple, float] = {}
CHAT_USES_KEPT = 5000


def note_chat_use(owner: Optional[str], session: Optional[str], item_id: str) -> None:
    if not session:
        return
    with _lock:
        _chat_uses[(account(owner), str(session), item_id)] = time.time()
        if len(_chat_uses) > CHAT_USES_KEPT:
            for k, _ in sorted(_chat_uses.items(), key=lambda kv: kv[1])[:len(_chat_uses) - CHAT_USES_KEPT]:
                _chat_uses.pop(k, None)


def used_in_chat(owner: Optional[str], session: Optional[str], item_id: str) -> bool:
    if not session:
        return False
    with _lock:
        return (account(owner), str(session), item_id) in _chat_uses


def refs_in_call(tool_name: Any, content: Any) -> List[str]:
    """The vault items a tool call names, or [] — the two tools that sign in by
    naming one. An `infra read` names a thing on the map: `_infra_login`."""
    if tool_name not in ("agent_browser", "shell_with_login"):
        return []
    try:
        args = content if isinstance(content, dict) else json.loads(str(content or ""))
    except ValueError:
        return []
    if not isinstance(args, dict):
        return []
    if tool_name == "agent_browser":
        if str(args.get("action") or "").strip().lower() != "login":
            return []
        ref = args.get("item") or args.get("login")
        return [str(ref).strip()] if isinstance(ref, str) and ref.strip() else []
    logins = args.get("logins", args.get("login"))
    if isinstance(logins, str):
        logins = [logins]
    return [str(x).strip() for x in logins if isinstance(x, str) and x.strip()] if isinstance(logins, list) else []


def _infra_login(owner: Optional[str], content: Any, agent: Optional[str]) -> List[str]:
    """The login an `infra read` signs in with (`B2727`): the one linked to the
    thing it names. A `change` needs no answer here; its card names every login
    it uses, and asks each time whatever the login says."""
    from core.database import SessionLocal
    from src import infra as I
    from src.agent_tools.infra_tools import parse_args
    args, problem = parse_args(content)
    if problem or args["action"] != "read":
        return []
    db = SessionLocal()
    try:
        entry = I.pick(I.entries(db, owner, agent=agent, for_agent=True, login_ids=True), args["name"])
    finally:
        db.close()
    login = entry and entry["url"] and entry["login"]
    return [login["id"]] if login and login["here"] else []


def asks_before(owner: Optional[str], session: Optional[str], tool_name: Any, content: Any,
                agent: Optional[str] = None) -> Optional[str]:
    """The sentence a card shows when an item this call names is set to ask —
    *each time*, or *once per chat* and not yet used in this one — or None.
    Its caller is the run's gate (`ToolRunSecurityContext.vault_use_lookup`),
    before Auto and before a hire's table: how a login may be used is the
    person's standing answer about that login."""
    refs = _infra_login(owner, content, agent) if tool_name == "infra" else refs_in_call(tool_name, content)
    if not refs:
        return None
    from core.database import SessionLocal
    db = SessionLocal()
    try:
        acct = account(owner)
        for ref in refs:
            if ref.lower().startswith(BW_PREFIX):
                return (f"“{ref}” is in the server's Bitwarden vault, and signing in with it asks "
                        "each time.")
            row = _find(db, acct, ref)
            if row is None or not may_use(row, agent):
                continue   # the tool says it is not there, naming what is
            use = row.use if row.use in USES else "ask"
            if use == "ask":
                return f"“{row.label}” is set to ask you each time an agent signs in with it."
            if use == "chat" and not used_in_chat(owner, session, row.id):
                return f"“{row.label}” asks once in each chat before an agent signs in with it."
        return None
    finally:
        db.close()
