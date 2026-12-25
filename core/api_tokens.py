# SPDX-License-Identifier: AGPL-3.0-or-later
"""The shape of an API token, and the one hook that revokes one.

Four places mint or invalidate API tokens and, before this module existed, all
four kept their own copy of both facts:

* `routes/api_token_routes.py` — the admin UI's POST /api/tokens
* `companion/pairing.py` — the phone-pairing mint
* `src/agent_tools/admin_tools.py` — the agent's `manage_tokens` tool
* `routes/auth_routes.py` — deleting a user takes their tokens with them

Three of them agreed. The fourth (`admin_tools`) minted a token with **no
prefix**, dropped the `owner` its caller handed it, and never told the auth
middleware anything had changed — so it returned a credential that could not
authenticate, and deleted ones that went on authenticating. That is `B43`, and
the reason the literals live here now: the prefix is protocol surface, and a
fourth copy of a protocol constant is a fourth chance to disagree.

**Minting and accepting are deliberately two different names.** `TOKEN_PREFIX`
is what new tokens get. `ACCEPTED_TOKEN_PREFIXES` is what the middleware will
try. They are equal today and they must be allowed to differ: renaming the
prefix is a migration, not a rename — every token already in a user's
`.env`, in a paired phone, or in someone's Prometheus scrape config was minted
under the old one, and a bare rename invalidates all of them at once.
"""
from __future__ import annotations

import logging
import secrets
import uuid
from datetime import datetime, timedelta
from typing import Any, Callable, Optional, Tuple

logger = logging.getLogger(__name__)

# What new tokens are minted with. `P0-31` renamed this on 2026-09-07; the
# fork's old name was the last thing in this product a user was asked to
# paste into another machine.
TOKEN_PREFIX = "pan_"

# What the auth middleware will accept. Keep the currently-minted prefix first;
# every other entry is a prefix this build still honours from tokens minted by
# an older one. Nothing is ever removed from here without a release note.
#
# `"ody_"` is the fork's inherited prefix and it stays. Every token minted
# before 2026-09-07 carries it — in someone's `.env`, in a paired phone that
# cannot be re-paired without physical access to it, in a Prometheus scrape
# config. Dropping it would revoke all of them at once, silently, on upgrade.
ACCEPTED_TOKEN_PREFIXES: Tuple[str, ...] = ("pan_", "ody_")

# 43 characters of base64url. `secrets.token_urlsafe(32)` is 32 bytes, which is
# what the two mint sites that worked already used; the third used the same
# call and only the prefix was missing.
TOKEN_ENTROPY_BYTES = 32

# The first 8 characters, stored on the row for display and used as the cache
# bucket key. With a 4-character prefix that leaves 4 characters of the secret
# in the bucket key, which is what makes the bucket useful and still shows the
# user something they can recognise in a list.
TOKEN_PREFIX_LEN = 8


def mint_raw_token() -> str:
    """A new token, prefix included. Returned to the caller exactly once."""
    return TOKEN_PREFIX + secrets.token_urlsafe(TOKEN_ENTROPY_BYTES)


# ── `B2741`. How long a token lasts ─────────────────────────────────────────
#
# A token nobody remembers is a way in nobody is watching, so a new one lapses
# unless its maker says otherwise. Tokens made before this carry no date and
# keep working: they are in scripts and on phones that nobody is looking at.
TOKEN_DAYS = 90
#: A paired phone, and a machine that only sends or reads metrics or alerts:
#: replacing one means going to it, so it is asked for once a year.
LONG_TOKEN_DAYS = 365
#: What the form offers; 0 is no end date.
TOKEN_DAY_CHOICES: Tuple[int, ...] = (30, 90, 365, 0)
TOKEN_DAYS_MAX = 3650
#: An admin's ceiling on a new token's life, in days; 0 is none.
MAX_DAYS_SETTING = "api_token_max_days"
MAX_DAYS_RANGE = (0, TOKEN_DAYS_MAX)
_MACHINE_SCOPES = frozenset({"metrics:read", "metrics:write", "alerts:write"})


def longest_token_days() -> int:
    """The admin's ceiling, in days; 0 when there is none."""
    from src.settings import get_setting
    try:
        value = int(get_setting(MAX_DAYS_SETTING, 0) or 0)
    except (TypeError, ValueError):
        return 0
    return value if 0 < value <= TOKEN_DAYS_MAX else 0


def default_token_days(scopes: str) -> int:
    held = {s.strip() for s in (scopes or "").split(",") if s.strip()}
    return LONG_TOKEN_DAYS if held and held <= _MACHINE_SCOPES else TOKEN_DAYS


def expiry_for(days: int) -> Optional[datetime]:
    """When a token made (or extended) now for *days* stops working; None for
    no end date. Held to the admin's ceiling. Raises ValueError for a number
    of days that is not one."""
    if isinstance(days, bool) or not isinstance(days, int) or not 0 <= days <= TOKEN_DAYS_MAX:
        raise ValueError(f"A token lasts 1 to {TOKEN_DAYS_MAX} days, or 0 for no end date")
    ceiling = longest_token_days()
    if ceiling and (days == 0 or days > ceiling):
        days = ceiling
    from src.utc_clock import utcnow_naive
    return utcnow_naive() + timedelta(days=days) if days else None


def is_expired(expires_at: Optional[datetime]) -> bool:
    from src.utc_clock import utcnow_naive
    return expires_at is not None and utcnow_naive() >= expires_at


def mint_token(db: Any, *, owner: str, name: str, scopes: str,
               days: Optional[int] = None) -> Tuple[Any, str]:
    """Add one API token's row to *db* and answer it with the raw token, which
    exists nowhere else. Every mint goes through here, so a token can't be
    made without the prefix, the owner and the end date the rest rely on."""
    import bcrypt
    from core.database import ApiToken
    raw = mint_raw_token()
    row = ApiToken(
        id=str(uuid.uuid4())[:8],
        owner=owner,
        name=name,
        token_hash=bcrypt.hashpw(raw.encode(), bcrypt.gensalt()).decode(),
        token_prefix=raw[:TOKEN_PREFIX_LEN],
        scopes=scopes,
        is_active=True,
        expires_at=expiry_for(default_token_days(scopes) if days is None else days),
    )
    db.add(row)
    return row, raw


def bearer_credential(auth_header: str) -> Optional[str]:
    """The token out of an `Authorization:` header, or None.

    Returns None for anything that is not a Bearer credential carrying a prefix
    this build accepts, so a caller can fall through to cookie auth rather than
    failing the request. Case is significant in the prefix and not in the
    scheme, which is what RFC 7235 says.
    """
    if not auth_header:
        return None
    scheme, _, credential = auth_header.partition(" ")
    if scheme.lower() != "bearer":
        return None
    credential = credential.strip()
    if not credential.startswith(ACCEPTED_TOKEN_PREFIXES):
        return None
    return credential


# --- Revocation ------------------------------------------------------------
#
# The auth middleware serves bearer auth from an in-memory prefix→tokens map
# that only rebuilds when something flags it dirty. Routes reach that flag
# through `request.app.state.invalidate_token_cache`. The agent's tool layer has
# no `Request` — it is called from the model loop, not from an HTTP handler —
# so before this hook existed it simply could not invalidate anything, and its
# `delete` action left the revoked token authenticating until the next restart.

_invalidators: list[Callable[[], None]] = []


def register_cache_invalidator(fn: Callable[[], None]) -> None:
    """Called once by `app.py` at startup with its own dirty-flag setter."""
    if fn not in _invalidators:
        _invalidators.append(fn)


def invalidate_token_cache() -> None:
    """Tell every registered auth middleware its token map is stale.

    Never raises: a token was just created or destroyed and the caller has
    already committed. Failing here would turn a stale cache into a 500 and
    lose the far more useful log line.
    """
    for fn in list(_invalidators):
        try:
            fn()
        except Exception:  # pragma: no cover — defensive
            logger.warning("API token cache invalidator failed", exc_info=True)
