# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Authentication module — multi-user password hashing, session tokens, config persistence.
Config stored in data/auth.json. Uses bcrypt directly.
"""

import copy
import enum
import functools
import hashlib
import json
import os
import secrets
import threading
import time
import logging
import uuid
from pathlib import Path
from typing import Optional, Dict, Any, List

import bcrypt
import pyotp

logger = logging.getLogger(__name__)


from core.atomic_io import (  # noqa: E402
    UnreadableTargetError,
    atomic_write_json as _atomic_write_json,
)
from core.platform_compat import safe_chmod  # noqa: E402

DEFAULT_PRIVILEGES = {
    "can_use_agent": True,
    "can_use_browser": True,
    "can_use_bash": False,
    # `P20-02`. The workstation (`D-2026-09-30-03`): a separate Ubuntu machine
    # the agent's shell, Python, files and screen work run in. Off for everyone
    # but admins until an admin grants it, like `can_use_bash` — but granting it
    # hands out a shell on the workstation, not on the machine holding the keys.
    "can_use_workstation": False,
    "can_use_documents": True,
    "can_use_research": True,
    "can_generate_images": True,
    "can_manage_memory": True,
    # `D-2026-10-09-01` §2. Whether this person may set a chat to **Auto** —
    # the approval mode where a stop condition runs the step instead of raising
    # a card (`src/approval_mode.py`). Off for everyone but admins until an
    # admin grants it, like `can_use_workstation`: the ruling says *"an admin
    # decides whether a person may turn Auto on at all"*, and the gate it
    # relaxes is the post-external blocked-effect gate. Granting it does not
    # turn anything on — the person still sets the mode per chat, and the
    # install default stays Manual approve.
    "can_auto_approve": False,
    # `B1191`, `D-2026-10-26-01` §5. A switch per Tools entry that had none —
    # on, so nothing changes until an admin turns one off for a person; what
    # each takes is `src/tool_privileges.py`'s.
    "can_use_assistant": True,
    "can_use_calendar": True,
    "can_use_compare": True,
    "can_use_email": True,
    "can_use_notes": True,
    "can_use_tasks": True,
    "can_use_theme": True,
    "can_use_workbench": True,
    # `B683`. *May run this instance* — the `operator` tier of
    # `.pantheon/P11-AUTH-MAP.md`: models and endpoints, the Forge's serving,
    # diagnostics and logs, webhooks, the embeddings and the personal index,
    # the workstation's machines. `core.middleware.require_operator` is the
    # one gate that reads it (`OPERATOR_PRIVILEGE` below). It never reaches
    # the `superuser` tier — credentials, accounts, roles, the shell, MCP
    # servers, backups — which stays `is_admin`'s alone (`P11-02`). Off for
    # everyone but admins until an admin grants it, per person in Settings →
    # Users or to everyone holding a role.
    "can_run_instance": False,
    # `B2102`. May this person's mail accounts reach a mail server on this
    # machine or a private network (the LAN, Tailscale), or on a port mail does
    # not use? Off for everyone but admins until an admin grants it, because
    # without it the account form's Test told a member which ports on the
    # Pantheon box and the LAN were open. Link-local and cloud metadata stay
    # refused either way (`src/mail_reach.py`).
    "can_reach_private_mail": False,
    # `B2553`. May this person make a group of people (team collaboration
    # plan, phase 2; the owner, 2026-12-11: admins, plus any role given it).
    # Off for everyone but admins until granted per person or by a role. A
    # member of a group is added by its owners or managers either way.
    "can_create_groups": False,
    # `B2559`. May this person publish a document template for everyone on
    # this install, or change or withdraw one that is (team collaboration
    # plan, phase 6b). Off for everyone but admins until granted. Publishing
    # to a group is for that group's owners and managers either way.
    "can_publish_templates": False,
    # `B2595`. May this person's agent read the Prometheus or Grafana an admin
    # linked in Settings → Telemetry: every host's metrics, alerts and scrape
    # targets. Off for everyone but admins until granted per person or by a
    # role, because what it reads is the whole install's infrastructure.
    "can_query_telemetry": False,
    # `B2660`. May this person's agent reach the hosts they own, and their
    # groups' hosts, set up in Settings → Host access: ask them diagnose
    # questions now, and change them behind an approval later. Off for
    # everyone but admins until granted, because a host is a real machine.
    "can_use_hosts": False,
    # `B2672`. May this person approve the fixes Apollo proposes for hosts
    # they own: each one the exact commands, run only after the approval.
    "can_change_hosts": False,
    # `B2681`: turn Autopilot on for hosts they may fix, so Apollo runs those
    # hosts' playbooks without asking until the window ends. Needs
    # `can_auto_approve` too, and a warning accepted each time.
    "can_autopilot_hosts": False,
    "max_messages_per_day": 0,
    "allowed_models": [],
    "allowed_models_restricted": False,
    # Explicit "block every model" sentinel. An empty `allowed_models` list is
    # ambiguous — it's also what gets sent when the admin clicks "[All]" — so
    # we need a dedicated flag to express "this user may use no models at all"
    # distinctly from "this user has no restriction".
    "block_all_models": False,
}

#: `B532`. What *"admins get everything"* is, for each key whose name does not
#: say. A `can_*` key is a permission and its granted value is `True` — the
#: name is the declaration. Every other key is a cap, a list or a sentinel, and
#: whether "everything" is `0`, `[]`, `False` or `True` for it is a fact about
#: what the key MEANS, which its Python type does not carry: `block_all_models`
#: is a boolean whose `True` takes every model away. Until 2026-10-26 the
#: admin map was derived by type (every bool → `True`, every int → `0`,
#: everything else → `[]`) and the two sentinels were patched back by hand
#: underneath, so a new restrictive flag silently restricted every admin and a
#: new cap became "unlimited" only by the accident of meaning that at zero.
#: Now each such key's admin value is written here, beside the registry, and
#: `_admin_privileges` refuses to guess one it is not given — the import fails
#: with the key's name, so the line is added when the key is.
ADMIN_GRANTS = {
    "max_messages_per_day": 0,           # 0 is "no daily cap"
    "allowed_models": [],                # with the two below off: every model
    "allowed_models_restricted": False,  # the allowlist is not enforced
    "block_all_models": False,           # the "no model at all" sentinel is off
}

_GRANT_PREFIX = "can_"

#: `B683`. The key the operator gate reads, named once beside the registry
#: that declares it so the gate and the registry cannot drift apart.
OPERATOR_PRIVILEGE = "can_run_instance"


def _admin_privileges(registry: Dict[str, Any], grants: Dict[str, Any]) -> Dict[str, Any]:
    """`B532`. Every declared privilege at its *granted* value, by declaration.

    A `can_*` boolean is granted at `True`; any other key must have its granted
    value in `grants`. A key that is neither raises, naming the key — the one
    honest answer when nobody has said what "everything" means for it."""
    out: Dict[str, Any] = {}
    for key, declared in registry.items():
        if key in grants:
            granted = grants[key]
            out[key] = list(granted) if isinstance(granted, list) else granted
        elif key.startswith(_GRANT_PREFIX) and isinstance(declared, bool):
            out[key] = True
        else:
            raise RuntimeError(
                f"`{key}` is in DEFAULT_PRIVILEGES and nothing says what an admin holds "
                f"for it. A `can_*` boolean is granted as True; any other key needs its "
                f"granted value in ADMIN_GRANTS beside it (core/auth.py, `B532`).")
    return out


# Admins get everything — every key at its declared granted value (`B532`).
ADMIN_PRIVILEGES = _admin_privileges(DEFAULT_PRIVILEGES, ADMIN_GRANTS)

from src.constants import AUTH_FILE, PASSWORD_MAX_BYTES, PASSWORD_MIN_LENGTH, USERNAME_MAX_LENGTH
from src.owner_identity import RESERVED_AUTH_USERNAMES
# One spelling for the two `auth.json` keys `P11-02` adds. They are defined in
# `src/roles.py` beside the rules that govern them and imported here rather
# than written out again, so a rename cannot land on one file only (`Law 7`).
from src.roles import ROLE_CATALOGUE_KEY, USER_ROLE_FIELD
DEFAULT_AUTH_PATH = AUTH_FILE
TOKEN_TTL = 60 * 60 * 24 * 7  # 7 days

# ── `B2452`. What the account files hold at rest ─────────────────────────────
#
# Someone who gets a copy of the data directory's JSON (a stray backup, a
# mounted volume, a support bundle) must not get in with what they read there.
# So a session is filed under the SHA-256 of its token, never the token: the
# token is 256 random bits, so a fast digest is enough and nothing can be
# worked back from it. The second factor has to be opened to be checked, so it
# is sealed with the data key like every other saved secret
# (`src.secret_storage`, AES-256-GCM).
SESSION_DIGEST = "sha256:"
SECOND_FACTOR_FIELDS = ("totp_secret", "totp_secret_pending")
BACKUP_CODES_FIELD = "totp_backup_codes"
#: The last 30-second step this account signed in with: a code works once.
TOTP_STEP_FIELD = "totp_last_step"

# ── `B2740`. Idle sign-out ───────────────────────────────────────────────────
#
# A session nobody touches for this long ends (HIPAA 164.312(a)(2)(iii)). What
# counts as touching is the person: the page says so when there is a key press,
# a click or a tap (`touch_session`), and a tab left open that only polls does
# not. 24 hours unless an admin sets it; 0 is no idle limit, and the seven days
# above end a session either way.
SESSION_IDLE_KEY = "session_idle_minutes"
SESSION_IDLE_DEFAULT = 24 * 60
SESSION_IDLE_MAX = TOKEN_TTL // 60


def _session_key(token: str) -> str:
    """What a session is filed under: a digest of its token, not the token."""
    return SESSION_DIGEST + hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def _digested(sessions: Dict[str, Any]) -> Dict[str, Any]:
    """*sessions* with every key a digest. A file written before `B2452` (or
    by an older copy sharing the directory) is keyed by the tokens themselves;
    the same people stay signed in, because their token digests to its key."""
    return {k if str(k).startswith(SESSION_DIGEST) else _session_key(k): v
            for k, v in sessions.items()}


def _is_idle(session: Dict[str, Any], idle_seconds: int, now: float) -> bool:
    last = session.get("last_active")
    return bool(idle_seconds) and isinstance(last, (int, float)) and now - last > idle_seconds

# Usernames the auth + middleware layer reserves for request sentinels and
# internal storage owners; they must never belong to a real login account.
# "internal-tool" is the most dangerous because `core.middleware.require_admin`
# treats it as the in-process tool loopback. "api" collides with bearer-token
# attribution. "demo"/"system" are synthetic owners already special-cased by
# scheduler/assistant/research paths. The Default/Local owner is a storage
# bucket for explicit auth-disabled no-login mode, not a login username.
RESERVED_USERNAMES = frozenset(RESERVED_AUTH_USERNAMES)


def username_error(username: str | None) -> Optional[str]:
    """`B1901`. Why a NEW username cannot be used, or `None` when it can.

    The routes that name an account in the URL path (avatar, privileges,
    role, rename, admin) cannot reach one whose name holds a `/` (the server
    decodes `%2F` before it routes) or is `.` or `..` (the browser drops those
    path segments), and a CR, LF or NUL breaks the person's loopback header
    (`X-Pantheon-Owner`). `str.isprintable()` refuses those and every other
    control or invisible character, a no-break space and a zero-width joiner
    among them. Asked of a name being given (setup, sign-up, *Add user*, a
    rename's new name), never of one an account already has, so an account
    named before this rule still signs in and can be renamed out of it.
    """
    name = (username or "").strip()
    if not name:
        return "Username is required"
    if len(name) > USERNAME_MAX_LENGTH:
        return f"Username must be at most {USERNAME_MAX_LENGTH} characters"
    if "/" in name or "\\" in name or not name.isprintable():
        return "Username must not contain a slash, a backslash, or a control or invisible character"
    if name in (".", ".."):
        return 'Username cannot be "." or ".."'
    return None


def normalize_known_username(users: Dict[str, Any], username: str | None) -> Optional[str]:
    """Return a normalized username only when it exists in the auth user map."""
    key = str(username or "").strip().lower()
    if not key or key not in users:
        return None
    return key


# `B1812`. What every door that sets a password answers for one bcrypt cannot
# take, in place of bcrypt's ValueError (a bare 500, or a traceback).
PASSWORD_TOO_LONG = (f"Password must be at most {PASSWORD_MAX_BYTES} bytes: plain letters, "
                     "digits and punctuation take one each, any other character two to four.")


def _valid_account_id(value: Any) -> bool:
    """A UUID in its canonical text form."""
    if not isinstance(value, str):
        return False
    try:
        return str(uuid.UUID(value)) == value
    except ValueError:
        return False


def password_too_long(password: str) -> bool:
    """Whether ``password`` is longer than bcrypt takes (`B1812`)."""
    return len(password.encode("utf-8")) > PASSWORD_MAX_BYTES


def _hash_password(password: str) -> str:
    if password_too_long(password):
        raise ValueError(PASSWORD_TOO_LONG)
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def _verify_password(password: str, hashed: str) -> bool:
    if password_too_long(password):
        # `B1812`: bcrypt 5 raises here, and only for an account that exists, so
        # a sign-in answered 500 for a real name and 401 for any other. bcrypt
        # never kept more than 72 bytes of one, so this is a wrong password,
        # checked at a wrong one's cost.
        bcrypt.checkpw(b"", hashed.encode("utf-8"))
        return False
    return bcrypt.checkpw(password.encode("utf-8"), hashed.encode("utf-8"))


@functools.lru_cache(maxsize=1)
def _dummy_password_hash() -> str:
    """`B1812`. A bcrypt hash of a secret nobody holds, made once, at the cost a
    stored one has, to check a password against when the account does not exist.
    Made with bcrypt itself, not `_hash_password`, so a test's stand-in for that
    can never leave a hash here that bcrypt cannot read."""
    return bcrypt.hashpw(secrets.token_hex(16).encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def _totp_step(secret: str, code: str) -> Optional[int]:
    """The 30-second step *code* is right for, now or one either side (the
    window a phone's clock is given), or None. The newest is asked first."""
    totp = pyotp.TOTP(secret)
    now = int(time.time())
    for offset in (1, 0, -1):
        at = now + offset * totp.interval
        if totp.verify(str(code or ""), for_time=at, valid_window=0):
            return at // totp.interval
    return None


class SetAdminResult(enum.Enum):
    """Outcome of AuthManager.set_admin, so callers can map each case to a
    precise response instead of guessing from a bare bool."""
    OK = "ok"
    USER_NOT_FOUND = "user_not_found"
    NOT_AUTHORIZED = "not_authorized"   # requester is not an admin
    LAST_ADMIN = "last_admin"           # would remove the last remaining admin


# ── Profile fields (2026-10-31) ─────────────────────────────────────────────
# What an account may say about its person beyond the sign-in. Each is
# optional, plain text, and bounded; the picture is a file kept beside the
# account store (`routes/auth_routes.py`), named here by its file name only.
# `B2552` (team collaboration, phase 1): names, title, department, time zone,
# working hours, pronouns and skills; who may read each is `src/profiles.py`.
PROFILE_FIELDS = ("display_name", "first_name", "last_name", "preferred_name", "email",
                  "title", "department", "time_zone", "working_hours", "pronouns",
                  "phone", "bio", "skills")
PROFILE_LIMITS = {"display_name": 64, "first_name": 64, "last_name": 64, "preferred_name": 64,
                  "email": 254, "title": 100, "department": 100, "time_zone": 64,
                  "working_hours": 64, "pronouns": 32, "phone": 32, "bio": 500, "skills": 300}
_EMAIL_RE = __import__("re").compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_PHONE_RE = __import__("re").compile(r"^\+?[0-9 ().\-]{4,32}$")


def _is_time_zone(name: str) -> bool:
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(name)
        return "/" in name or name == "UTC"
    except Exception:  # noqa: BLE001 — not a zone this machine knows
        return False


def clean_profile(changes: Dict[str, Any]) -> Dict[str, str]:
    """The known fields of `changes`, trimmed and checked. Unknown keys are
    dropped; `None` and `""` clear a field. Raises ValueError naming the field
    and what it needs."""
    out: Dict[str, str] = {}
    for key in PROFILE_FIELDS:
        if key not in (changes or {}):
            continue
        value = changes.get(key)
        value = "" if value is None else str(value).strip()
        if len(value) > PROFILE_LIMITS[key]:
            raise ValueError(f"{key.replace('_', ' ').capitalize()} is longer than {PROFILE_LIMITS[key]} characters")
        if value and key == "email" and not _EMAIL_RE.match(value):
            raise ValueError("Email does not look like an address (name@example.com)")
        if value and key == "phone" and not _PHONE_RE.match(value):
            raise ValueError("Phone may hold digits, spaces, + ( ) . and -")
        if value and key == "time_zone" and not _is_time_zone(value):
            raise ValueError("Time zone is a name like America/Anchorage or Europe/London")
        if key != "bio":
            value = " ".join(value.split())
        out[key] = value
    return out


# ── `B2462`. One data directory, more than one copy of Pantheon ──────────────
#
# Accounts (`auth.json`) and sign-in sessions (`sessions.json`) are files every
# copy reads into memory. With one copy that is the whole story. With more than
# one on a shared data directory (an NFS share, a ReadWriteMany volume), which
# needs a shared database and so is never SQLite, a copy must see what another
# wrote: an account made on one copy signs in on the next, and a sign-out on
# one ends the session on all of them. So in that mode a copy re-reads either
# file when it has changed on disk, takes a lock on the file across processes
# before it changes it, and merges sessions rather than writing its own
# memory over another copy's. On SQLite none of this runs.

try:  # POSIX; Windows runs one copy
    import fcntl as _fcntl
except ImportError:  # pragma: no cover - Windows
    _fcntl = None


def _shared_data_dir() -> bool:
    """True where more than one copy may share this data directory: the
    database is not SQLite, which is what more than one copy needs."""
    url = os.getenv("DATABASE_URL", "").strip().lower()
    return bool(url) and not url.startswith("sqlite")


def _file_stamp(path: str):
    """What says a file changed: its modification time, size and inode
    (a rename over it is a new inode). None when it is not there."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def _copied(sessions: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Sessions with each entry its own dict, so a change made in place to
    one (a rename) shows against what was read."""
    return {token: dict(entry) if isinstance(entry, dict) else entry
            for token, entry in sessions.items()}


class _FileLock:
    """An exclusive lock on ``path`` held across processes, so across copies
    of Pantheon on one data directory. `flock`, which Linux carries over NFS
    as a POSIX lock; a no-op where there is no `fcntl`."""

    def __init__(self, path: str):
        self.path = path
        self._fd: Optional[int] = None

    def __enter__(self):
        if _fcntl is not None:
            self._fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
            _fcntl.flock(self._fd, _fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        if self._fd is not None:
            try:
                _fcntl.flock(self._fd, _fcntl.LOCK_UN)
            finally:
                os.close(self._fd)
                self._fd = None
        return False


class _ConfigLock:
    """`_config_lock`: the thread lock every change to the accounts takes,
    and, on a shared data directory, the file lock beside `auth.json` with
    the accounts read again first if another copy changed them, so a change
    is made to the newest accounts and saved before any other copy's."""

    def __init__(self, manager: "AuthManager"):
        self._manager = manager
        self._inner = threading.Lock()
        self._file: Optional[_FileLock] = None

    def __enter__(self):
        self._inner.acquire()
        if self._manager._shared:
            try:
                self._file = _FileLock(self._manager.auth_path + ".lock").__enter__()
                self._manager._reload_config_if_changed()
            except BaseException:
                self._release_file()
                self._inner.release()
                raise
        return self

    def _release_file(self) -> None:
        held, self._file = self._file, None
        if held is not None:
            held.__exit__(None, None, None)

    def __exit__(self, *exc):
        self._release_file()
        self._inner.release()
        return False


class AuthManager:
    """Manages multi-user password + session-token auth system."""

    def __init__(self, auth_path: str = DEFAULT_AUTH_PATH):
        self.auth_path = auth_path
        self._sessions_path = os.path.join(os.path.dirname(auth_path), "sessions.json")
        self._config: Dict[str, Any] = {}
        # `P3-16`. Set when `auth.json` exists and could not be read. An
        # unreadable user database is not an empty one, and the difference
        # decides whether this process offers first-run setup to a stranger and
        # then saves their new account over everybody else's.
        self._load_error: Optional[str] = None
        # The token's digest (`_session_key`) -> {username, uid, expiry, last_active}
        self._sessions: Dict[str, Dict[str, Any]] = {}
        # Guards mutations of self._sessions and the on-disk sessions.json.
        # Validate/create/revoke run concurrently from the FastAPI threadpool.
        self._sessions_lock = threading.RLock()
        # `B2462`: on a shared data directory, what each file held when this
        # copy last read or wrote it, so a change on disk shows and a merge
        # knows which side changed a session.
        self._shared = _shared_data_dir()
        self._config_stamp = None
        self._sessions_stamp = None
        self._sessions_seen: Dict[str, Dict[str, Any]] = {}
        # `B2740`: when each session's last activity was last written.
        self._active_saved: Dict[str, float] = {}
        # Guards all mutations of self._config and the on-disk auth.json so
        # concurrent create/delete/rename/privilege operations don't interleave
        # and corrupt the user database. `B2462`: and, on a shared data
        # directory, other copies' changes too (`_ConfigLock`).
        self._config_lock = _ConfigLock(self)
        # Guards the first-run setup check-and-write so concurrent requests
        # cannot both observe is_configured==False and both create admin accounts.
        self._setup_lock = threading.Lock()
        self._load()
        self._load_sessions()
        self._migrate_single_user()
        self._drop_reserved_loaded_users()
        self._migrate_legacy_admin_role()
        self._assign_account_ids()
        self._seal_second_factors()
        self._close_account_files()

    def _load(self):
        self._config_stamp = _file_stamp(self.auth_path)   # `B2462`: before the read
        try:
            if os.path.exists(self.auth_path):
                with open(self.auth_path, "r", encoding="utf-8") as f:
                    self._config = json.load(f)
                # Normalize all stored usernames to lowercase so they match
                # the .strip().lower() applied at login/verify time. Fixes
                # "Invalid credentials" when auth.json was written with
                # mixed-case keys (e.g. via manual edit or a future migration).
                if "users" in self._config:
                    self._config["users"] = {
                        k.strip().lower(): v
                        for k, v in self._config["users"].items()
                    }
                logger.info("Auth config loaded")
            else:
                self._config = {}
                logger.info("No auth config found — first-run setup required")
        except Exception as e:
            # `P3-16`, and this is the PandaOS failure exactly. The old line
            # here was `self._config = {}` and nothing else — so a truncated,
            # unparseable or unreadable `auth.json` became "no users", which
            # makes `is_configured` False, which puts the app into first-run
            # setup. The first person to reach that box gets an admin account,
            # and `create_user` calls `_save()`, which writes the one-user
            # config straight over the file nobody could read. Total account
            # loss and a handover, from one failed `json.load`.
            #
            # Remembered rather than re-derived: if the operator repairs the
            # file while this process is running, `self._config` is still the
            # empty dict this branch produced, and a write-time check alone
            # would happily persist it over the repaired file.
            self._load_error = f"{e.__class__.__name__}: {e}"
            logger.critical(
                "Failed to load auth config from %s: %s. Refusing to treat this "
                "as an empty user database: first-run setup stays closed and "
                "nothing will be written to that file until it can be read.",
                self.auth_path, e,
            )
            self._config = {}

    def _load_sessions(self):
        """Load persisted session tokens from disk, pruning expired ones."""
        try:
            if os.path.exists(self._sessions_path):
                self._sessions_stamp = _file_stamp(self._sessions_path)
                with open(self._sessions_path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                data = _digested(raw)
                self._sessions_seen = _copied(data)
                now = time.time()
                self._sessions = _copied({k: v for k, v in data.items() if v.get("expiry", 0) > now})
                changed = len(data) != len(self._sessions)
                if any(not k.startswith(SESSION_DIGEST) for k in raw):
                    changed = True
                    logger.info("Session tokens on disk replaced by their digests; nobody is signed out")
                for sess in self._sessions.values():
                    # `B2740`: a session from before idle sign-out starts its
                    # idle clock now, so an upgrade signs nobody out.
                    if not isinstance(sess.get("last_active"), (int, float)):
                        sess["last_active"] = now
                        changed = True
                if changed:
                    self._save_sessions()
                logger.info(f"Loaded {len(self._sessions)} session(s) from disk")
        except Exception as e:
            logger.error(f"Failed to load sessions: {e}")
            self._sessions = {}

    def _save_sessions(self):
        """Persist session tokens to disk (atomic, lock-guarded)."""
        try:
            if self._shared:
                self._save_sessions_merged()
                return
            # Written before the lock is let go: two saves crossing put the older
            # one on disk last, and a signed-out session was back after a restart.
            with self._sessions_lock:
                snapshot = dict(self._sessions)
                _atomic_write_json(self._sessions_path, snapshot, private=True)
        except Exception as e:
            logger.error(f"Failed to save sessions: {e}")

    # ── `B2462`: sessions on a shared data directory ────────────────────────

    def _read_sessions_file(self) -> Dict[str, Dict[str, Any]]:
        try:
            with open(self._sessions_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return {}
        return _digested(data) if isinstance(data, dict) else {}

    def _merged_with(self, disk: Dict[str, Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
        """Three-way: what this copy last saw (`_sessions_seen`), what it
        holds now, and what is on disk. A session only this copy changed takes
        this copy's side; one it did not touch takes the disk's, deletions
        included; one this copy has and another copy removed stays removed,
        because a removal is a sign-out or a revocation and must hold
        everywhere."""
        base, mine = self._sessions_seen, self._sessions
        merged: Dict[str, Dict[str, Any]] = {}
        for token in set(base) | set(mine) | set(disk):
            was, ours, theirs = base.get(token), mine.get(token), disk.get(token)
            if ours == was:
                keep = theirs
            elif ours is None:
                keep = None
            elif was is not None and theirs is None:
                keep = None
            else:
                keep = ours
            if keep is not None:
                if ours and theirs:
                    # `B2740`: the person was last here when either copy saw them.
                    seen = [s["last_active"] for s in (ours, theirs)
                            if isinstance(s.get("last_active"), (int, float))]
                    if seen and max(seen) != keep.get("last_active"):
                        keep = {**keep, "last_active": max(seen)}
                merged[token] = keep
        return merged

    def _save_sessions_merged(self) -> None:
        with self._sessions_lock, _FileLock(self._sessions_path + ".lock"):
            merged = self._merged_with(self._read_sessions_file())
            now = time.time()
            merged = {k: v for k, v in merged.items() if (v or {}).get("expiry", 0) > now}
            _atomic_write_json(self._sessions_path, merged, private=True)
            self._sessions = _copied(merged)
            self._sessions_seen = _copied(merged)
            self._sessions_stamp = _file_stamp(self._sessions_path)

    def _refresh_sessions(self) -> None:
        """Take in another copy's sign-ins and sign-outs, when the file moved."""
        if not self._shared or _file_stamp(self._sessions_path) == self._sessions_stamp:
            return
        with self._sessions_lock:
            stamp = _file_stamp(self._sessions_path)
            if stamp == self._sessions_stamp:
                return
            try:
                disk = self._read_sessions_file()
            except (OSError, ValueError) as e:
                logger.warning("Sessions file unreadable mid-write, kept what was read: %s", e)
                return
            self._sessions = _copied(self._merged_with(disk))
            self._sessions_seen = _copied(disk)
            self._sessions_stamp = stamp

    # ── `B2462`: accounts on a shared data directory ────────────────────────

    def _reload_config_if_changed(self) -> None:
        """Called holding `_config_lock`'s thread lock."""
        if self._load_error or _file_stamp(self.auth_path) == self._config_stamp:
            return
        kept, kept_stamp = self._config, self._config_stamp
        self._load()
        if self._load_error:
            # A read that fails here is not a startup failure: this copy read
            # the accounts once and still holds them. Keep them, and try the
            # file again next time (`P3-16` still guards a copy that never
            # read it).
            logger.warning("auth.json changed on disk but could not be read; keeping "
                           "the accounts read before: %s", self._load_error)
            self._load_error = None
            self._config, self._config_stamp = kept, kept_stamp

    def _refresh_config(self) -> None:
        """Before a read: take in another copy's change to the accounts. A
        thread in the middle of a change already read them when it began, so
        a read on another thread then waits for nothing and changes nothing."""
        if not self._shared or _file_stamp(self.auth_path) == self._config_stamp:
            return
        if self._config_lock._inner.acquire(blocking=False):
            try:
                self._reload_config_if_changed()
            finally:
                self._config_lock._inner.release()

    def _migrate_single_user(self):
        """Migrate old single-user format to multi-user format."""
        if "password_hash" in self._config and "users" not in self._config:
            old_user = str(self._config.get("username", "admin") or "admin").strip().lower()
            if old_user in RESERVED_USERNAMES:
                logger.warning(
                    "Migrating legacy single-user reserved username '%s' to 'admin'",
                    old_user,
                )
                old_user = "admin"
            old_hash = self._config["password_hash"]
            with self._config_lock:
                self._config = {
                    "users": {
                        old_user: {
                            "password_hash": old_hash,
                            "created": time.time(),
                            "is_admin": True,
                        }
                    }
                }
                self._save()
            logger.info(f"Migrated single-user auth to multi-user (admin: {old_user})")

    def _drop_reserved_loaded_users(self):
        """Fail closed for legacy/manual auth rows that collide with sentinels."""
        users = self._config.get("users")
        if not isinstance(users, dict):
            return
        normalized = {}
        removed = []
        for username, data in users.items():
            key = str(username or "").strip().lower()
            if not key:
                continue
            if key in RESERVED_USERNAMES:
                removed.append(key)
                continue
            normalized[key] = data
        if removed or normalized != users:
            with self._config_lock:
                self._config["users"] = normalized
                self._save()
        if removed:
            logger.warning(
                "Removed reserved username(s) from auth config: %s",
                ", ".join(sorted(set(removed))),
            )

    def _migrate_legacy_admin_role(self):
        """Normalize setup.py's old role='admin' marker to is_admin=True."""
        changed = False
        for username, user in self.users.items():
            if user.get("role") == "admin" and "is_admin" not in user:
                user["is_admin"] = True
                changed = True
                logger.info(f"Migrated legacy admin role for '{username}'")
        if changed:
            self._save()

    def _assign_account_ids(self):
        """`B2450`. Every account gets a permanent id, a UUID, the first time
        this runs and at creation after. The id never changes on a rename and
        is never handed to another account, so a session, a held name and,
        later, every row of a person's data can say which person they belong
        to and not only which name they had. Existing sessions are bound to
        the id of the account they were issued for."""
        users = self._config.get("users")
        if not isinstance(users, dict) or self._load_error:
            return
        changed = False
        with self._config_lock:
            missing = [row for row in users.values()
                       if isinstance(row, dict) and not _valid_account_id(row.get("id"))]
            if missing:
                # `B2453`: the accounts file as it was is retired, not lost.
                # No retired copy, no migration: try again next start.
                try:
                    from src.retired_stores import retire
                    retire(os.path.dirname(self.auth_path) or ".", "pre-account-ids",
                           [self.auth_path, self._sessions_path],
                           note="The accounts before each was given a permanent id (B2450).")
                except Exception as e:  # noqa: BLE001 — logged, and the migration waits
                    logger.error("Could not retire a copy of the accounts file, so accounts "
                                 "were not given ids this start: %s", e)
                    return
                for row in missing:
                    row["id"] = str(uuid.uuid4())
                changed = True
                self._save()
        bound = False
        with self._sessions_lock:
            for sess in self._sessions.values():
                if isinstance(sess, dict) and not sess.get("uid"):
                    row = users.get(sess.get("username"))
                    if isinstance(row, dict) and row.get("id"):
                        sess["uid"] = row["id"]
                        bound = True
        if bound:
            self._save_sessions()
        if changed:
            logger.info("Gave every account a permanent id")

    def _save(self):
        if self._load_error:
            # `P3-16`: no write may be derived from a read that failed.
            raise UnreadableTargetError(
                f"refusing to write {self.auth_path}: this process could not read "
                f"it at startup ({self._load_error}), so the user database in "
                "memory is empty for that reason and not because there are no "
                "users. Repair the file and restart."
            )
        _atomic_write_json(self.auth_path, self._config, indent=2, preserve_unreadable=True,
                           private=True)
        self._config_stamp = _file_stamp(self.auth_path)   # `B2462`: our own write is not news

    @property
    def users(self) -> Dict[str, Any]:
        self._refresh_config()
        return self._config.get("users", {})

    @property
    def signup_enabled(self) -> bool:
        self._refresh_config()
        return self._config.get("signup_enabled", False)

    @signup_enabled.setter
    def signup_enabled(self, value: bool):
        with self._config_lock:
            self._config["signup_enabled"] = value
            self._save()

    @property
    def require_2fa(self) -> bool:
        """`B2455`. Everyone signs in with a second factor. Off unless an admin
        turns it on; someone with none sets one up at their next sign-in."""
        return bool(self._config.get("require_2fa", False))

    @require_2fa.setter
    def require_2fa(self, value: bool):
        with self._config_lock:
            self._config["require_2fa"] = bool(value)
            self._save()

    def totp_pending_secret(self, username: str) -> Optional[str]:
        """The secret an unfinished set-up is waiting on, so a second look at
        the sign-in page shows the same code the phone may already hold."""
        user = self.users.get(username.strip().lower())
        return self._opened((user or {}).get("totp_secret_pending")) or None

    # `B2452`. The second factor at rest.

    @staticmethod
    def _sealed(value: str) -> str:
        from src.secret_storage import encrypt
        return encrypt(value)

    @staticmethod
    def _opened(value: Any) -> str:
        """A stored second-factor value as it is used, or "" when the data key
        can't open it (logged there, and named by `/api/ready`)."""
        from src.secret_storage import decrypt
        return decrypt(value) if isinstance(value, str) else ""

    def _seal_second_factors(self) -> None:
        """Seal every second-factor secret and backup code still in plain text.
        Runs at every start and does nothing once they are sealed. A data key
        that can't be used leaves them as they are and tries again next start:
        what is on disk still signs people in."""
        if self._load_error or not isinstance(self._config.get("users"), dict):
            return
        from src.secret_storage import is_encrypted

        def plain(value: Any) -> bool:
            return isinstance(value, str) and bool(value) and not is_encrypted(value)

        def needs(row: Any) -> bool:
            return isinstance(row, dict) and (
                any(plain(row.get(f)) for f in SECOND_FACTOR_FIELDS)
                or any(plain(c) for c in row.get(BACKUP_CODES_FIELD) or []))

        if not any(needs(row) for row in self._config["users"].values()):
            return
        try:
            with self._config_lock:
                sealed: Dict[str, Dict[str, Any]] = {}
                for name, row in self._config["users"].items():
                    if not needs(row):
                        continue
                    new = {f: self._sealed(row[f]) for f in SECOND_FACTOR_FIELDS if plain(row.get(f))}
                    if row.get(BACKUP_CODES_FIELD):
                        new[BACKUP_CODES_FIELD] = [self._sealed(c) if plain(c) else c
                                                   for c in row[BACKUP_CODES_FIELD]]
                    sealed[name] = new
                # Every value sealed before any row changes, so a key that
                # fails half way leaves the accounts as they were.
                for name, new in sealed.items():
                    self._config["users"][name].update(new)
                self._save()
        except Exception as e:  # noqa: BLE001 — logged; the plain values still work
            logger.error("Second-factor secrets are still in plain text in %s, because they "
                         "could not be sealed this start: %s", self.auth_path, e)
            return
        logger.info("Sealed the second-factor secrets of %d account(s)", len(sealed))

    def _close_account_files(self) -> None:
        """The accounts and sessions are for the app alone. A save makes them
        so; this is for files an earlier version left readable to everyone."""
        for path in (self.auth_path, self._sessions_path):
            if os.path.exists(path):
                safe_chmod(path, 0o600)

    def reseal_second_factors(self, ring, *, write: bool) -> Dict[str, int]:
        """For a key rotation (`src.key_rotation`): seal every second-factor
        value again under the ring's newest key. Here and not in a pass over
        the file, because this object holds the accounts in memory and its
        next save would put the old values back. With *write* off, only
        counts. The tally is the rotation's own."""
        from src.secret_storage import _PREFIX, is_encrypted
        tally = {"current": 0, "resealed": 0, "unreadable": 0}

        def again(value: Any) -> Any:
            if not (isinstance(value, str) and is_encrypted(value)):
                return value
            token = value[len(_PREFIX):]
            state = ring.state(token)
            if state != "stale":
                tally[state] += 1
                return value
            tally["resealed"] += 1
            return _PREFIX + ring.reseal(token) if write else value

        with self._config_lock:
            for row in (self._config.get("users") or {}).values():
                if not isinstance(row, dict):
                    continue
                for field in SECOND_FACTOR_FIELDS:
                    if row.get(field):
                        row[field] = again(row[field])
                if row.get(BACKUP_CODES_FIELD):
                    row[BACKUP_CODES_FIELD] = [again(c) for c in row[BACKUP_CODES_FIELD]]
            if write and tally["resealed"]:
                self._save()
        return tally

    def second_factors_unreadable(self) -> List[str]:
        """The accounts whose second factor the data key can't open: they
        can't sign in until the key is back or an admin resets it."""
        from src.secret_storage import get_ring, is_encrypted
        from src.sealing import Unsealable
        names = []
        for name, row in self.users.items():
            value = row.get("totp_secret") if isinstance(row, dict) and row.get("totp_enabled") else None
            if isinstance(value, str) and is_encrypted(value):
                try:
                    get_ring().open(value[4:])
                except Unsealable:
                    names.append(name)
        return names

    # `B2740`. Idle sign-out.

    @property
    def session_idle_minutes(self) -> int:
        """Minutes without the person before a session ends; 0 is no limit."""
        self._refresh_config()
        value = self._config.get(SESSION_IDLE_KEY, SESSION_IDLE_DEFAULT)
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= SESSION_IDLE_MAX:
            return SESSION_IDLE_DEFAULT
        return value

    @session_idle_minutes.setter
    def session_idle_minutes(self, minutes: int):
        if isinstance(minutes, bool) or not isinstance(minutes, int) or not (
                minutes == 0 or 5 <= minutes <= SESSION_IDLE_MAX):
            raise ValueError(f"The idle limit is 0 (off) or 5 to {SESSION_IDLE_MAX} minutes")
        # Whoever is over the new limit already gets a fresh clock rather than
        # being signed out by the change itself, the admin making it included.
        with self._config_lock:
            self._config[SESSION_IDLE_KEY] = minutes
            self._save()
        now = time.time()
        self._refresh_sessions()
        with self._sessions_lock:
            for sess in self._sessions.values():
                if _is_idle(sess, minutes * 60, now):
                    sess["last_active"] = now
        self._save_sessions()

    def touch_session(self, token: Optional[str]) -> Optional[int]:
        """The person behind this session did something. Answers the seconds
        left before it goes idle (0 for no limit), or None when the session is
        over. The file is written once the saved time is a tenth of the limit
        old (a minute to a quarter of an hour), not on every key press."""
        if self.get_username_for_token(token) is None:
            return None
        idle = self.session_idle_minutes * 60
        now = time.time()
        key = _session_key(token)
        with self._sessions_lock:
            sess = self._sessions.get(key)
            if sess is None:
                return None
            sess["last_active"] = now
            every = min(max(idle / 10, 60), 900) if idle else 900
            stale = now - self._active_saved.get(key, 0) >= every
            if stale:
                self._active_saved = {k: v for k, v in self._active_saved.items() if k in self._sessions}
                self._active_saved[key] = now
        if stale:
            self._save_sessions()
        return idle

    def revoke_sessions_without_2fa(self) -> int:
        """`B2455`. End the sessions of everyone who has no second factor, so
        they set one up when they sign in again. Returns how many ended."""
        with self._config_lock:
            bare = {name for name, rec in self.users.items() if not rec.get("totp_enabled")}
        with self._sessions_lock:
            to_drop = [t for t, sess in self._sessions.items() if sess.get("username") in bare]
            for token in to_drop:
                self._sessions.pop(token, None)
            if to_drop:
                self._save_sessions()
        return len(to_drop)

    @property
    def load_error(self) -> Optional[str]:
        """Why `auth.json` could not be read at startup, or None (`P3-16`)."""
        return self._load_error

    def retry_load(self) -> bool:
        """Read an `auth.json` that could not be read at startup, once more.

        `P3-16` keeps a process that failed to read the user database from ever
        writing it, and until now from ever reading it again: the fix was a
        restart, and until then every sign-in answered "Invalid credentials".
        A read that now succeeds replaces the empty stand-in with the real
        accounts and lifts the write guard, exactly as a restart would; one
        that still fails changes nothing. True when the accounts are loaded.
        """
        with self._setup_lock:
            if not self._load_error:
                return True
            previous = self._load_error
            self._load_error = None
            self._load()
            if self._load_error:
                return False
            logger.warning("Auth config readable again (was: %s); accounts loaded", previous)
            for step in (self._migrate_single_user, self._drop_reserved_loaded_users,
                         self._migrate_legacy_admin_role, self._assign_account_ids,
                         self._seal_second_factors):
                try:
                    step()
                except Exception:
                    logger.exception("Auth migration step %s failed after reload", step.__name__)
            return True

    @property
    def is_configured(self) -> bool:
        # `P3-16`. False is the permissive answer everywhere this is consumed —
        # it means "first run", which opens setup (`setup`), lets loopback
        # callers through unauthenticated (`auth_helpers`), redirects to the
        # setup page (`app.py`) and hands note admin rights to anyone
        # (`note_routes`). An unreadable file must never produce it. True is
        # the safe answer: with no users loaded, `is_admin` says no and every
        # gate closes.
        if self._load_error:
            return True
        return len(self.users) > 0

    def policy(self) -> dict:
        """Return public auth policy constants for the frontend."""
        return {
            "password_min_length": PASSWORD_MIN_LENGTH,
            "password_max_bytes": PASSWORD_MAX_BYTES,
            "reserved_usernames": sorted(RESERVED_USERNAMES),
            "signup_enabled": self.signup_enabled,
            "require_2fa": self.require_2fa,
            "session_days": TOKEN_TTL // 86400,
            "session_idle_minutes": self.session_idle_minutes,
        }

    # ------------------------------------------------------------------
    # Account management
    # ------------------------------------------------------------------

    def setup(self, username: str, password: str) -> bool:
        """First-run admin setup. Only works if no users exist."""
        with self._setup_lock:
            if self.is_configured:
                return False
            return self.create_user(username, password, is_admin=True)

    def create_user(self, username: str, password: str, is_admin: bool = False) -> bool:
        """Create a new user account."""
        username = username.strip().lower()
        if not username:
            return False
        if username in RESERVED_USERNAMES:
            logger.warning("Refused to create reserved username '%s'", username)
            return False
        with self._config_lock:
            if username in self.users:
                return False
            if username in self.held_names:
                # `B2450`. A deleted account's data is still filed under this
                # name; whoever took it would inherit it.
                logger.warning("Refused to create '%s': the name is held for a deleted account", username)
                return False
            if "users" not in self._config:
                self._config["users"] = {}
            self._config["users"][username] = {
                "id": str(uuid.uuid4()),
                "password_hash": _hash_password(password),
                "created": time.time(),
                "is_admin": is_admin,
                # `P11-02`. A new non-admin starts with NO per-user overrides,
                # not a full copy of the registry. The effective map is
                # identical — `get_privileges` resolves an absent key to what
                # `DEFAULT_PRIVILEGES` declares — and the difference is the
                # whole role layer: a stored map that names all eleven keys is
                # eleven per-user overrides, and per-user beats role, so a copy
                # of the defaults here would have shadowed every role on every
                # user created through the normal path. Admins keep theirs:
                # the map is inert while `is_admin` is set (`get_privileges`
                # short-circuits) and `set_admin` reads it as the demotion
                # stash.
                "privileges": dict(ADMIN_PRIVILEGES) if is_admin else {},
            }
            self._give_machine_locked(username, None)
            self._save()
        logger.info(f"Created user '{username}' (admin={is_admin})")
        return True

    def delete_user(self, username: str, requesting_user: str) -> bool:
        """Delete a user. Only admins can delete, and can't delete themselves.

        SECURITY: also revoke every active session token belonging to this
        user so any open browser tab they have gets kicked back to /login
        on the next request. Without this the user kept full access until
        their cookie expired naturally (default ~30 days).
        """
        username = username.strip().lower()
        with self._config_lock:
            if username not in self.users:
                return False
            if username == requesting_user:
                return False
            if not self.users.get(requesting_user, {}).get("is_admin"):
                return False
            avatar = self._remove_account_locked(username)
            if avatar is None:
                return False
        self._after_account_removed(username, requesting_user, avatar)
        return True

    def close_own_account(self, username: str) -> str:
        """`B2450`. A person closes their own account (GDPR 17). Answers "ok",
        "not_found", or "last_admin" — the last admin can't, so the install is
        never left with nobody to run it. The caller checks the password and
        erases their data."""
        username = (username or "").strip().lower()
        with self._config_lock:
            row = self.users.get(username)
            if not isinstance(row, dict):
                return "not_found"
            if row.get("is_admin") and not any(
                    isinstance(r, dict) and r.get("is_admin")
                    for n, r in self.users.items() if n != username):
                return "last_admin"
            avatar = self._remove_account_locked(username)
            if avatar is None:
                return "failed"
        self._after_account_removed(username, username, avatar)
        return "ok"

    def _remove_account_locked(self, username: str) -> Optional[str]:
        """Revoke the account's API tokens and drop its row, answering its
        profile picture's file name ("" when none). Holds `_config_lock`. None,
        with nothing changed, when the tokens can't be revoked."""
        # Revoke API bearer tokens before removing the auth row. The bearer
        # path authenticates from ApiToken rows and does not require the
        # owner to still exist, so a successful delete must not leave active
        # rows behind. If the token store is unavailable, fail closed and
        # keep the user/session state intact so the admin can retry.
        try:
            from core.database import get_db_session, ApiToken
            with get_db_session() as db:
                removed_tokens = db.query(ApiToken).filter(ApiToken.owner == username).delete()
            if removed_tokens:
                logger.info(
                    f"Revoked {removed_tokens} API token(s) owned by deleted user '{username}'"
                )
        except Exception:
            logger.warning(f"Failed to revoke API tokens for deleted user '{username}'")
            return None
        avatar = ((self._config["users"][username] or {}).get("profile") or {}).get("avatar") or ""
        self._retire_machine_locked(username)
        del self._config["users"][username]
        self._save()
        return avatar

    def _after_account_removed(self, username: str, requesting_user: str, avatar: str) -> None:
        """What follows a removed account row: its picture and its sessions."""
        # Their profile picture goes with the account (2026-10-31).
        if avatar and Path(avatar).name == avatar and not avatar.startswith("."):
            try:
                (Path(self.auth_path).resolve().parent / "avatars" / avatar).unlink()
            except OSError:
                pass
        # Purge all sessions belonging to this user. validate_token doesn't
        # cross-check `self.users`, so without this step a deleted user's
        # cookie keeps authenticating.
        revoked = 0
        self._refresh_sessions()   # `B2462`: another copy's sign-ins too
        with self._sessions_lock:
            to_drop = [tok for tok, sess in self._sessions.items()
                       if (sess or {}).get("username") == username]
            for tok in to_drop:
                self._sessions.pop(tok, None)
                revoked += 1
        if revoked:
            self._save_sessions()
        logger.info(f"Deleted user '{username}' (by {requesting_user}); revoked {revoked} active session(s)")

    def rename_user(self, old_username: str, new_username: str, requesting_user: str) -> bool:
        """Rename a user in auth config and active sessions. Admin only."""
        old_username = old_username.strip().lower()
        new_username = new_username.strip().lower()
        requesting_user = (requesting_user or "").strip().lower()
        if not old_username or not new_username:
            return False
        if new_username in RESERVED_USERNAMES:
            logger.warning("Refused to rename '%s' into reserved username '%s'", old_username, new_username)
            return False
        with self._config_lock:
            if old_username not in self.users:
                return False
            if new_username in self.users:
                return False
            if not self.users.get(requesting_user, {}).get("is_admin"):
                return False
            theirs = self._machine_under_locked(new_username, (self.users[old_username] or {}).get("id"))
            if theirs or not (self.users[old_username] or {}).get("machine"):
                self._retire_machine_locked(old_username)
            row = self._config["users"].pop(old_username)
            self._config.setdefault("users", {})[new_username] = row
            if theirs:                       # they had this name before, and a machine
                row.pop("machine", None)
                if theirs != new_username:
                    row["machine"] = theirs
            elif not row.get("machine"):     # one of its own goes along
                self._give_machine_locked(new_username, row.get("id"))
            self._save()

        renamed_sessions = 0
        self._refresh_sessions()   # `B2462`: another copy's sign-ins too
        with self._sessions_lock:
            for sess in self._sessions.values():
                sess_user = str((sess or {}).get("username") or "").strip().lower()
                if sess_user == old_username:
                    sess["username"] = new_username
                    renamed_sessions += 1
        if renamed_sessions:
            self._save_sessions()
        logger.info(
            "Renamed user '%s' -> '%s' (by %s); updated %d active session(s)",
            old_username, new_username, requesting_user, renamed_sessions,
        )
        return True

    def is_admin(self, username: str) -> bool:
        return self.users.get(username, {}).get("is_admin", False)

    # ------------------------------------------------------------------
    # Account ids and held names (`B2450`).
    # ------------------------------------------------------------------

    def account_id(self, username: Optional[str]) -> Optional[str]:
        """The permanent id of the account that has this name now, or None."""
        row = self.users.get((username or "").strip().lower())
        if isinstance(row, dict) and _valid_account_id(row.get("id")):
            return row["id"]
        return None

    # ------------------------------------------------------------------
    # Whose machine is whose. A person's workstation account, machine, phone
    # and folders are all called by a short digest of one word
    # (`workstation.protocol.account_name`), and that word was the username:
    # taken again after a deletion it named the earlier person's machine, and
    # a second name could in principle share its digest. The word is still the
    # username wherever that names nothing yet; otherwise the account gets one
    # of its own, kept on its row.
    # ------------------------------------------------------------------

    def machine_of(self, username: Optional[str]) -> str:
        """The word this person's machine is named from. For an account that is
        gone, the one its machine had, so it can still be found and erased."""
        name = (username or "").strip().lower()
        row = self.users.get(name)
        if isinstance(row, dict):
            return row.get("machine") or name
        gone = [m for m, was in self._former_machines().items() if was.get("name") == name]
        return gone[-1] if gone else name

    def _former_machines(self) -> Dict[str, Dict[str, Any]]:
        kept = self._config.get("former_machines")
        return kept if isinstance(kept, dict) else {}

    def _retire_machine_locked(self, username: str) -> None:
        machine = self.machine_of(username)
        former = self._config.setdefault("former_machines", {})
        former.pop(machine, None)    # the newest last, as `machine_of` reads it
        former[machine] = {"name": username, "id": (self.users.get(username) or {}).get("id")}

    def _machine_under_locked(self, username: str, account_id: Optional[str]) -> Optional[str]:
        """The machine this account had when *username* was its name before."""
        had = [m for m, was in self._former_machines().items()
               if account_id and was.get("id") == account_id and was.get("name") == username]
        return had[-1] if had else None

    def _give_machine_locked(self, username: str, account_id: Optional[str]) -> None:
        """Name *username*'s machine: after them, unless that names another
        person's, or one a deleted account had. *account_id* is who is being
        renamed, whose own earlier name may still name theirs."""
        from workstation.protocol import account_name
        words = [self.machine_of(n) for n in self.users if n != username]
        words += [self.machine_of(n) for n, held in self.held_names.items()
                  if not (account_id and held.get("id") == account_id)]
        words += [m for m, was in self._former_machines().items()
                  if not (account_id and was.get("id") == account_id)]
        words += [str(d.get("username") or "") for d in self.deleted_accounts.values()]
        taken = {account_name(w) for w in words if w}
        row = self._config["users"][username]
        row.pop("machine", None)
        word = username
        while account_name(word) in taken:
            word = f"{username}-{uuid.uuid4().hex[:12]}"
        if word != username:
            row["machine"] = word

    def username_for_id(self, account_id: Optional[str]) -> Optional[str]:
        """The name the account with this id has now, or None."""
        if not _valid_account_id(account_id):
            return None
        for name, row in self.users.items():
            if isinstance(row, dict) and row.get("id") == account_id:
                return name
        return None

    @property
    def held_names(self) -> Dict[str, Dict[str, Any]]:
        """Names nobody can take: something a deleted account owned is still
        filed under the name, so a new account with it would inherit it. Each
        says whose it was (`id`, when known) and what is still there (`left`)."""
        held = self._config.get("held_names")
        return held if isinstance(held, dict) else {}

    def hold_name(self, username: str, *, account_id: Optional[str], left: List[str]) -> None:
        username = (username or "").strip().lower()
        if not username:
            return
        with self._config_lock:
            held = self._config.setdefault("held_names", {})
            held[username] = {"id": account_id, "since": time.time(), "left": sorted(set(left))}
            self._save()
        logger.warning("Holding the name '%s': a deleted account's data is still filed under it (%s)",
                       username, ", ".join(sorted(set(left))) or "unknown")

    def release_name(self, username: str) -> bool:
        username = (username or "").strip().lower()
        with self._config_lock:
            held = self._config.get("held_names")
            if not isinstance(held, dict) or username not in held:
                return False
            del held[username]
            self._save()
        logger.info("Released the held name '%s'", username)
        return True

    def record_deleted_account(self, username: str, account_id: Optional[str], *,
                               erased: bool, left: List[str]) -> None:
        """Who was deleted, when, and whether everything of theirs is gone.
        Names and ids only, never their data: the record an operator shows
        an auditor that an erasure request was carried out."""
        with self._config_lock:
            log = self._config.setdefault("deleted_accounts", {})
            key = account_id or f"name:{(username or '').strip().lower()}"
            log[key] = {"username": (username or "").strip().lower(), "deleted": time.time(),
                        "erased": bool(erased), "left": sorted(set(left))}
            self._save()

    @property
    def deleted_accounts(self) -> Dict[str, Dict[str, Any]]:
        log = self._config.get("deleted_accounts")
        return log if isinstance(log, dict) else {}

    # ------------------------------------------------------------------
    # Profile (2026-10-31). Who a person is, beside how they sign in: kept on
    # the account row under `profile`, so an account made before this has
    # none and reads as empty — nothing to migrate, nothing an update breaks.
    # ------------------------------------------------------------------

    def get_profile(self, username: str) -> Dict[str, Any]:
        """The person's profile, every field present (empty when unset)."""
        username = (username or "").strip().lower()
        user = self.users.get(username)
        if not isinstance(user, dict):
            return {}
        stored = user.get("profile")
        stored = stored if isinstance(stored, dict) else {}
        out = {key: str(stored.get(key) or "") for key in PROFILE_FIELDS}
        out["avatar"] = str(stored.get("avatar") or "")
        out["updated"] = stored.get("updated")
        out["created"] = user.get("created")
        # `B2552`: each field's visibility, what is required and what the
        # organization's sign-in locked.
        from src.profiles import describe
        out.update(describe(stored, self.profile_policy))
        return out

    @property
    def profile_policy(self) -> Dict[str, Any]:
        """`B2552`. What an admin requires of a profile, the widest each field
        may be shown, and whether the directory is on."""
        from src.profiles import policy_of
        self._refresh_config()
        return policy_of(self._config)

    def set_profile_policy(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        from src.profiles import clean_policy
        policy = clean_policy(raw)
        with self._config_lock:
            self._config["profile_policy"] = policy
            self._save()
        return policy

    def update_profile(self, username: str, changes: Dict[str, Any],
                       visibility: Optional[Dict[str, Any]] = None, *,
                       from_sign_in: bool = False) -> Optional[Dict[str, Any]]:
        """Write the named profile fields; validated by `clean_profile`, and
        the visibility the person chose for each (`B2552`). Returns the
        profile, or None for an unknown account. Raises ValueError with a
        sentence a person can act on. A person can't clear a required field or
        change one their organization's sign-in supplies; `from_sign_in` is
        that sign-in, which writes those fields and locks them."""
        from src.profiles import FROM_SIGN_IN, clean_visibility, required_or_locked_error
        username = (username or "").strip().lower()
        cleaned = clean_profile(changes)
        chosen = clean_visibility(visibility)
        policy = self.profile_policy
        with self._config_lock:
            user = self.users.get(username)
            if not isinstance(user, dict):
                return None
            profile = user.get("profile")
            profile = dict(profile) if isinstance(profile, dict) else {}
            if from_sign_in:
                # What this sign-in supplied is locked; what it stopped
                # supplying is the person's to change again.
                profile["locked"] = sorted(f for f in cleaned if f in FROM_SIGN_IN)
            else:
                refusal = required_or_locked_error(profile, cleaned, policy)
                if refusal:
                    raise ValueError(refusal)
            profile.update(cleaned)
            if chosen:
                profile["visibility"] = {**(profile.get("visibility") or {}), **chosen}
            profile["updated"] = time.time()
            user["profile"] = profile
            self._save()
        return self.get_profile(username)

    def set_avatar(self, username: str, filename: str) -> bool:
        """Point the profile at a picture file (`""` clears it)."""
        username = (username or "").strip().lower()
        with self._config_lock:
            user = self.users.get(username)
            if not isinstance(user, dict):
                return False
            profile = user.get("profile")
            profile = dict(profile) if isinstance(profile, dict) else {}
            profile["avatar"] = filename
            profile["updated"] = time.time()
            user["profile"] = profile
            self._save()
        return True

    def mark_setup_complete(self, username: str) -> None:
        """Record when the first-run setup finished and who did it. The setup
        flag itself is the account store: a fresh one has no accounts and
        asks; this is the record of the answer."""
        with self._config_lock:
            self._config["setup"] = {"completed": time.time(), "by": (username or "").strip().lower()}
            self._save()

    def list_users(self) -> List[Dict[str, Any]]:
        return [
            {"username": u, "id": d.get("id"), "is_admin": d.get("is_admin", False),
             "display_name": str(((d.get("profile") or {}) if isinstance(d.get("profile"), dict) else {}).get("display_name") or ""),
             "role": self.get_role(u),
             "privileges": self.get_privileges(u),
             # `P11-11`. Which privileges are this person's own, set on them
             # rather than come from their role or the defaults, so the
             # Users panel can offer the way back (`None` clears one).
             "own_privileges": self._own_privilege_keys(d)}
            for u, d in self.users.items()
        ]

    @staticmethod
    def _own_privilege_keys(row: Any) -> List[str]:
        stored = row.get("privileges") if isinstance(row, dict) else None
        if not isinstance(stored, dict) or row.get("is_admin"):
            return []
        return sorted(k for k in stored if k in DEFAULT_PRIVILEGES)

    def get_privileges(self, username: str) -> Dict[str, Any]:
        """Get privileges for a user. Admins get all privileges.

        `P11-02`. Three layers, resolved **built-in default → role → user**,
        and the order lives in exactly one function:
        `src.auth_helpers.resolve_privilege`. This method's job is to say who
        the user is and what their role carries; it does not decide anything
        itself, because a second place that decides is how the two answers
        drift apart (`Law 13`).

        `is_admin` still short-circuits, and still to `ADMIN_PRIVILEGES`. It is
        the superuser role: it outranks every named role, a role cannot confer
        it, and the 107 `require_admin` sites in
        `.pantheon/P11-AUTH-MAP.md` keep reading exactly the flag they read
        before.

        With no roles defined the loop below returns what
        `{**DEFAULT_PRIVILEGES, **stored}` returned — for every declared key,
        `resolve_privilege` with no role IS that merge — so an install that has
        never named a role is byte-for-byte unchanged (`Law 1`).
        """
        from src.auth_helpers import resolve_privilege

        user = self.users.get(username, {})
        if user.get("is_admin"):
            # `B1522`: a copy all the way down. `dict(...)` shared the registry's
            # own `allowed_models` list, so a caller appending to the answer
            # edited every later admin's map.
            return copy.deepcopy(ADMIN_PRIVILEGES)
        stored = user.get("privileges", {})
        if not isinstance(stored, dict):
            # A hand-edited or truncated `auth.json` can put anything here, and
            # `{**DEFAULT_PRIVILEGES, **stored}` raised on it — which
            # `require_privilege` catches and answers by returning the user,
            # i.e. granting. Degrading to "no per-user overrides" resolves to
            # the declared defaults instead, which is `P11-01`'s rule applied
            # to the shape of the map rather than to one key.
            logger.warning(
                "Privileges for '%s' are %s, not an object — resolving to the "
                "declared defaults.", username, type(stored).__name__,
            )
            stored = {}
        role_overrides = self.role_overrides_for_user(username)
        # Keys nobody declared are carried through untouched: they are not
        # resolvable (nothing reads them) and dropping them would lose an
        # operator's hand-edit without saying so (`Law 1`).
        merged = {**DEFAULT_PRIVILEGES, **stored}
        for key in DEFAULT_PRIVILEGES:
            merged[key] = resolve_privilege(
                stored, key, role_overrides=role_overrides)
        # `B1522`: the resolved values are the registry's, the role's or this
        # user's stored objects themselves; the caller gets its own copy.
        return copy.deepcopy(merged)

    def set_privileges(self, username: str, privileges: Dict[str, Any]) -> bool:
        """Update privileges for a user. Can't modify admin privileges.

        Raises `src.roles.RoleError`, naming the first value that is not the
        type its key declares, and then stores nothing (`B1900`).
        """
        from src.roles import RoleError, check_privilege_value

        # `B1900`. Every value is checked before anything moves, by the rule a
        # role's override is held to (`Law 14`). A person's own override
        # outranks the role and was the one layer stored as sent: a string
        # "false" read as on wherever a privilege is tested for truth, and a
        # string daily limit raised in `int()` on each of that person's chat
        # sends. `None` is not a value; it clears, below.
        if not isinstance(privileges, dict):
            raise RoleError("Privileges are an object of privilege names and values.")
        changes = {k: None if v is None else check_privilege_value(k, v)
                   for k, v in privileges.items() if k in DEFAULT_PRIVILEGES}
        username = username.strip().lower()
        with self._config_lock:
            if username not in self.users:
                return False
            if self.users[username].get("is_admin"):
                return False  # admins always have full access
            # Only allow known privilege keys.
            #
            # `P11-02`. What is stored is the user's OVERRIDES, built on what
            # they already had — not the resolved map. Storing the resolved map
            # wrote every declared key on every save, which turned each of them
            # into a per-user override and made the role layer invisible for
            # anybody an admin had ever edited. Effective privileges are
            # unchanged either way, because an unstored key resolves to the
            # role's value and then to the registry's.
            #
            # `None` CLEARS an override rather than storing it: it is the third
            # value `B90` established for booleans, here meaning *inherit* —
            # the role's answer if it has one, the registry's if not. Without
            # it an admin can express "false" and "true" and has no way back to
            # "whatever the role says".
            stored = self.users[username].get("privileges")
            current = dict(stored) if isinstance(stored, dict) else {}
            for k, v in changes.items():
                if v is None:
                    current.pop(k, None)
                else:
                    current[k] = v
            self._config["users"][username]["privileges"] = current
            self._save()
        logger.info(f"Updated privileges for '{username}': {current}")
        return True

    # ------------------------------------------------------------------
    # Roles (`P11-02`) — named overlays on the registries, stored beside the
    # users they apply to.
    #
    # `auth.json` is the store because it is already the file that answers
    # "who may do what", it is already written atomically through `_save`, and
    # it is already the thing `P3-16` refuses to overwrite from a failed read.
    # A role table in a second place would be a second answer to the same
    # question (`Law 14`), and a database table would make authorization depend
    # on the database being up.
    #
    # Both keys are ABSENT on every install that has never defined a role, and
    # every method below returns empty in that case.
    # ------------------------------------------------------------------

    @property
    def roles(self) -> Dict[str, Dict[str, Any]]:
        """The role catalogue: name -> overrides. `{}` when none are defined."""
        self._refresh_config()
        found = self._config.get(ROLE_CATALOGUE_KEY)
        return found if isinstance(found, dict) else {}

    def list_roles(self) -> List[Dict[str, Any]]:
        """Every role, split into its privilege and limit halves."""
        from src.roles import describe
        return [describe(name, body) for name, body in sorted(self.roles.items())]

    def get_role(self, username: str) -> Optional[str]:
        """The role name on this user's row, or `None`.

        A name that is no longer in the catalogue answers `None`: deleting a
        role has to take its grants away, and a dangling name that kept
        resolving would be a permission nobody can see or revoke.
        """
        user = self.users.get(str(username or "").strip().lower(), {})
        name = user.get(USER_ROLE_FIELD)
        if not isinstance(name, str) or not name:
            return None
        return name if name in self.roles else None

    def role_overrides_for_user(self, username: Any) -> Dict[str, Any]:
        """Everything this user's role overrides. `{}` for admins and for
        users with no role — an admin's privileges are `ADMIN_PRIVILEGES`
        wholesale and no role layer applies to the superuser role."""
        key = str(username or "").strip().lower()
        if not key:
            return {}
        if self.users.get(key, {}).get("is_admin"):
            return {}
        name = self.get_role(key)
        if not name:
            return {}
        body = self.roles.get(name)
        return dict(body) if isinstance(body, dict) else {}

    def define_role(self, name: str, overrides: Dict[str, Any]) -> str:
        """Create or replace a role. Returns its stored name.

        Raises `src.roles.RoleError` with a sentence for the operator when the
        name or any override is refused — validation happens before anything is
        written, so a rejected definition leaves the catalogue exactly as it
        was.
        """
        from src.roles import RoleError, normalize_role_name, validate_overrides, MAX_ROLES

        key = normalize_role_name(name)
        body = validate_overrides(overrides)
        with self._config_lock:
            catalogue = self._config.get(ROLE_CATALOGUE_KEY)
            if not isinstance(catalogue, dict):
                catalogue = {}
            if key not in catalogue and len(catalogue) >= MAX_ROLES:
                raise RoleError(
                    f"This install already has {len(catalogue)} roles, which is "
                    "the ceiling. Delete one first."
                )
            catalogue[key] = body
            self._config[ROLE_CATALOGUE_KEY] = catalogue
            self._save()
        logger.info("Defined role '%s' with %d override(s)", key, len(body))
        return key

    def delete_role(self, name: str) -> bool:
        """Remove a role and take it off every user holding it.

        Both halves in one critical section and one `_save`. Leaving the name
        on a user row would be a grant with nothing behind it — `get_role`
        already refuses to resolve a dangling name, and leaving the row dirty
        would mean re-creating a role silently re-granted it to whoever used to
        hold it.
        """
        key = str(name or "").strip().lower()
        with self._config_lock:
            catalogue = self._config.get(ROLE_CATALOGUE_KEY)
            if not isinstance(catalogue, dict) or key not in catalogue:
                return False
            catalogue.pop(key, None)
            cleared = 0
            for row in self._config.get("users", {}).values():
                if isinstance(row, dict) and row.get(USER_ROLE_FIELD) == key:
                    row.pop(USER_ROLE_FIELD, None)
                    cleared += 1
            self._save()
        logger.info("Deleted role '%s'; cleared it from %d user(s)", key, cleared)
        return True

    def set_user_role(self, username: str, role: Optional[str]) -> bool:
        """Give a user a role, or `None` to take it away.

        Refuses an unknown role name rather than storing it: a role assigned
        before it is defined grants nothing and looks configured, which is the
        failure mode a permission surface can least afford.

        Admins are refused for the same reason `set_privileges` refuses them —
        `is_admin` is the superuser role and outranks every named one, so
        assigning a second role to an admin would store a decision that never
        applies.
        """
        from src.roles import RoleError

        key = str(username or "").strip().lower()
        with self._config_lock:
            row = self._config.get("users", {}).get(key)
            if row is None:
                return False
            if row.get("is_admin"):
                raise RoleError(
                    f"'{key}' is an admin. Administrator access is the superuser "
                    "role and outranks every named role; demote them first."
                )
            if role is None or not str(role).strip():
                if row.pop(USER_ROLE_FIELD, None) is None:
                    return True
                self._save()
                logger.info("Cleared role for '%s'", key)
                return True
            wanted = str(role).strip().lower()
            if wanted not in self.roles:
                raise RoleError(f"There is no role called '{wanted}'.")
            row[USER_ROLE_FIELD] = wanted
            self._save()
        logger.info("Set role '%s' for '%s'", wanted, key)
        return True

    def set_admin(self, username: str, is_admin: bool,
                  requesting_user: str) -> SetAdminResult:
        """Promote/demote an existing user to/from admin. Admin only.

        Refuses to remove the last remaining admin so the instance can never
        be locked out of admin access; self-demotion is allowed as long as
        another admin remains. Admin status is re-checked live on every
        request, so a demoted admin's browser sessions are kept and simply
        fail the next is_admin() gate.

        Their API tokens are not kept (`B1819`). Only an admin mints one and
        only its owner, while an admin, revokes or narrows it, and a token keeps
        whatever its scopes reach (cookbook and metrics answer a token by scope
        and a browser by `require_operator`), so after a demotion they kept
        working and nobody could revoke them. Demotion deletes them, a phone
        pairing's included; that cannot be undone, and a later promotion does
        not bring them back. The delete runs before the flag flips: if the
        token store fails, the exception propagates and the person is still
        an admin, as `delete_user` fails closed.

        Promotion stashes the user's current privilege map and demotion
        restores it, so a temporary admin stint can't silently broaden a
        user's non-admin access; users without a stash (created as admin,
        or promoted before stashing existed) demote to no per-user overrides
        (`{}`), which resolves to their role and then to DEFAULT_PRIVILEGES
        (`B680`).

        Counting admins and flipping the flag happen in one critical section
        so two concurrent demotions can't race the admin count to zero.
        """
        username = (username or "").strip().lower()
        requesting_user = (requesting_user or "").strip().lower()
        is_admin = bool(is_admin)
        with self._config_lock:
            target = self._config.get("users", {}).get(username)
            if target is None:
                return SetAdminResult.USER_NOT_FOUND
            if not self.users.get(requesting_user, {}).get("is_admin"):
                return SetAdminResult.NOT_AUTHORIZED
            currently_admin = bool(target.get("is_admin"))
            if currently_admin == is_admin:
                return SetAdminResult.OK  # no-op; leave privileges untouched
            if currently_admin and not is_admin:
                admin_count = sum(1 for d in self.users.values() if d.get("is_admin"))
                if admin_count <= 1:
                    return SetAdminResult.LAST_ADMIN
                # `B1819`. Their API tokens go with the role (see above), and
                # the bearer map is told to rebuild, as for any token deleted.
                from core.database import get_db_session, ApiToken
                with get_db_session() as db:
                    removed_tokens = db.query(ApiToken).filter(ApiToken.owner == username).delete()
                from core.api_tokens import invalidate_token_cache
                invalidate_token_cache()
                if removed_tokens:
                    logger.info(
                        f"Revoked {removed_tokens} API token(s) owned by demoted admin '{username}'"
                    )
            # Write order matters for lock-free readers: get_privileges()
            # reads without _config_lock and trusts is_admin, so the admin
            # flag must be flipped while the stored map is safe to expose —
            # before writing admin privileges on promote, after restoring
            # the pre-admin map on demote.
            if is_admin:
                target["is_admin"] = True
                # Stash the pre-admin map so a later demotion can restore it.
                # While is_admin is set the stored map is inert: get_privileges
                # short-circuits to ADMIN_PRIVILEGES and set_privileges refuses
                # admins, so only set_admin ever touches the stash.
                # `dict(... or {})`, not `or DEFAULT_PRIVILEGES`: a user with
                # no per-user overrides has an empty map, and stashing the
                # registry instead would restore eleven overrides at demotion
                # and shadow their role forever after (`P11-02`). The
                # no-stash-at-all case is still answered with the defaults, on
                # demotion, where the reasoning belongs.
                target["privileges_before_admin"] = dict(
                    target.get("privileges") or {}
                )
                target["privileges"] = dict(ADMIN_PRIVILEGES)
            else:
                # Restore the stashed pre-admin map. With no stash — a user
                # created as an admin, or promoted before the stash existed —
                # the stored map is ADMIN_PRIVILEGES, which must not leak past
                # demotion (e.g. can_use_bash), so it is replaced.
                # `is None`, not falsiness: an empty stash is a real answer
                # ("this user had no per-user overrides") and `or` cannot tell
                # it from "there was no stash". The fallback below is for the
                # second case only.
                #
                # `B680`. And the fallback is `{}`, not a copy of
                # `DEFAULT_PRIVILEGES`: no per-user overrides at all. The
                # effective map is the same — `get_privileges` resolves an
                # absent key to the registry's declared value — but a full copy
                # is eleven-plus per-user overrides, and per-user beats role, so
                # a role given to this person afterwards granted nothing. That
                # is `create_user`'s reasoning for a non-admin (`P11-02`),
                # applied to the one writer it left.
                stash = target.pop("privileges_before_admin", None)
                target["privileges"] = dict(stash) if isinstance(stash, dict) else {}
                target["is_admin"] = False
            self._save()
        logger.info("Set is_admin=%s for '%s' (by '%s')", is_admin, username, requesting_user)
        return SetAdminResult.OK

    def change_password(self, username: str, current_password: str, new_password: str) -> bool:
        username = username.strip().lower()
        if username not in self.users:
            return False
        checked = self.users[username]["password_hash"]
        if not _verify_password(current_password, checked):
            return False
        with self._config_lock:
            row = self.users.get(username)
            if not row or row["password_hash"] != checked:
                return False     # changed, renamed or deleted while it was checked
            row["password_hash"] = _hash_password(new_password)
            self._save()
        return True

    def reset_password(self, username: str, new_password: str, *,
                       disable_2fa: bool = False) -> Optional[int]:
        """`B1272`, `D-2026-10-26-01` §3. Set `username`'s password without the
        old one and sign them out everywhere; answers how many sessions ended,
        or None when there is no such account.

        **No route calls this.** Its one caller is `scripts/reset_password.py`,
        run where the data lives by someone with a shell there — the recovery a
        lost admin password needs, and never an environment variable applied
        on every boot. `disable_2fa` is for a lost authenticator too."""
        username = username.strip().lower()
        if username not in self.users:
            return None
        with self._config_lock:
            rec = self._config["users"][username]
            rec["password_hash"] = _hash_password(new_password)
            if disable_2fa:
                for key in (*SECOND_FACTOR_FIELDS, BACKUP_CODES_FIELD, TOTP_STEP_FIELD):
                    rec.pop(key, None)
                rec["totp_enabled"] = False
            self._save()
        ended = self.revoke_user_sessions(username)
        logger.warning("password reset for '%s' from the command line; %d session(s) ended%s",
                       username, ended, ", two-factor turned off" if disable_2fa else "")
        return ended

    # ------------------------------------------------------------------
    # TOTP two-factor authentication
    # ------------------------------------------------------------------

    def totp_enabled(self, username: str) -> bool:
        """Check if 2FA is enabled for a user."""
        user = self.users.get(username.strip().lower(), {})
        return bool(user.get("totp_enabled"))

    def totp_generate_secret(self, username: str) -> Optional[str]:
        """Generate a new TOTP secret for a user. Returns the secret (not yet enabled)."""
        username = username.strip().lower()
        if username not in self.users:
            return None
        secret = pyotp.random_base32()
        with self._config_lock:
            self._config["users"][username]["totp_secret_pending"] = self._sealed(secret)
            self._save()
        return secret

    def totp_get_provisioning_uri(self, username: str, secret: str) -> str:
        """Get the otpauth:// URI for QR code generation."""
        totp = pyotp.TOTP(secret)
        return totp.provisioning_uri(name=username, issuer_name="Pantheon")

    def totp_confirm_enable(self, username: str, code: str) -> bool:
        """Verify a TOTP code against the pending secret, then enable 2FA."""
        username = username.strip().lower()
        secret = self.totp_pending_secret(username)
        if not secret:
            return False
        step = _totp_step(secret, code)
        if step is None:
            return False
        # Enable 2FA
        with self._config_lock:
            row = self._config["users"][username]
            row["totp_secret"] = self._sealed(secret)
            row["totp_enabled"] = True
            row.pop("totp_secret_pending", None)
            row[TOTP_STEP_FIELD] = step
            # Generate backup codes
            row[BACKUP_CODES_FIELD] = [self._sealed(secrets.token_hex(4)) for _ in range(8)]
            self._save()
        logger.info(f"2FA enabled for '{username}'")
        return True

    def totp_backup_codes(self, username: str) -> List[str]:
        """The account's unused backup codes, for the one screen that shows
        them when two-factor is turned on."""
        user = self.users.get(username.strip().lower()) or {}
        return [c for c in (self._opened(v) for v in user.get(BACKUP_CODES_FIELD) or []) if c]

    def totp_verify(self, username: str, code: str) -> bool:
        """Verify a TOTP code for login."""
        return self.totp_check(username, code) == "ok"

    def totp_check(self, username: str, code: str) -> str:
        """`B2452`. The second factor, once: "ok", "invalid", "used" (a right
        code this account already signed in with) or "unreadable" (the data
        key can't open the secret). A code is good for one sign-in, checked and
        marked in one critical section, so two requests racing with the same
        code can't both get in; nor can two copies of Pantheon on one data
        directory."""
        username = username.strip().lower()
        if not (self.users.get(username) or {}).get("totp_enabled"):
            return "ok"  # 2FA not enabled, always pass
        with self._config_lock:
            user = (self._config.get("users") or {}).get(username) or {}
            # 2FA is enabled but no secret is stored (corrupt/partially-written
            # auth.json), or the key that sealed it is gone. Fail closed:
            # answering yes here bypassed the second factor entirely.
            if not user.get("totp_secret"):
                return "invalid"
            secret = self._opened(user["totp_secret"])
            if not secret:
                return "unreadable"
            # Check backup codes first
            backup = list(user.get(BACKUP_CODES_FIELD) or [])
            for i, stored in enumerate(backup):
                known = self._opened(stored)
                if known and secrets.compare_digest(known.encode(), str(code or "").encode()):
                    del backup[i]
                    user[BACKUP_CODES_FIELD] = backup
                    self._save()
                    logger.info(f"Backup code used for '{username}' ({len(backup)} remaining)")
                    return "ok"
            step = _totp_step(secret, code)
            if step is None:
                return "invalid"
            last = user.get(TOTP_STEP_FIELD)
            if isinstance(last, int) and step <= last:
                return "used"
            user[TOTP_STEP_FIELD] = step
            self._save()
            return "ok"

    def totp_disable(self, username: str, password: str) -> bool:
        """Disable 2FA for a user. Requires password confirmation."""
        username = username.strip().lower()
        if not self.verify_password(username, password):
            return False
        with self._config_lock:
            self._config["users"][username].pop("totp_secret", None)
            self._config["users"][username].pop("totp_secret_pending", None)
            self._config["users"][username].pop("totp_backup_codes", None)
            self._config["users"][username].pop(TOTP_STEP_FIELD, None)
            self._config["users"][username]["totp_enabled"] = False
            self._save()
        logger.info(f"2FA disabled for '{username}'")
        return True

    # ------------------------------------------------------------------
    # Login / logout / session tokens
    # ------------------------------------------------------------------

    def verify_password(self, username: str, password: str) -> bool:
        username = username.strip().lower()
        if username not in self.users:
            # `B1812`: the bcrypt work a wrong password costs, so the time the
            # answer takes does not say whether the account exists.
            _verify_password(password, _dummy_password_hash())
            return False
        return _verify_password(password, self.users[username]["password_hash"])

    def create_session(self, username: str, password: str) -> Optional[str]:
        """Verify credentials and return a session token, or None."""
        username = username.strip().lower()
        checked = (self.users.get(username) or {}).get("password_hash")
        if not self.verify_password(username, password):
            return None
        return self.create_session_trusted(username, checked)

    def create_session_trusted(self, username: str, password_hash: Optional[str] = None) -> Optional[str]:
        """Issue a session token for an already-verified user.
        Call only after verify_password (and TOTP if enabled) have passed.

        *password_hash* is the stored hash the password was checked against,
        read before the check. A password change ends every session there is;
        one still being made with the old password isn't there yet, so it is
        refused here instead."""
        username = username.strip().lower()
        token = secrets.token_hex(32)
        with self._config_lock:
            if username not in self.users:
                logger.warning("Refused to issue session for missing user '%s'", username)
                return None
            if password_hash and self.users[username].get("password_hash") != password_hash:
                logger.warning("Refused a session for '%s': the password changed during the sign-in", username)
                return None
            with self._sessions_lock:
                self._sessions[_session_key(token)] = {
                    "username": username,
                    # `B2450`: the account, not only the name it had.
                    "uid": self.users[username].get("id"),
                    "expiry": time.time() + TOKEN_TTL,
                    "last_active": time.time(),
                }
        self._save_sessions()
        return token

    def validate_token(self, token: Optional[str]) -> bool:
        return self.get_username_for_token(token) is not None

    def get_username_for_token(self, token: Optional[str]) -> Optional[str]:
        """Return the username associated with a valid token."""
        if not token:
            return None
        self._refresh_sessions()
        idle = self.session_idle_minutes * 60
        key = _session_key(token)
        now = time.time()
        with self._sessions_lock:
            session = self._sessions.get(key)
            if session is None:
                return None
            # SECURITY: if the user record has since been removed (admin
            # deleted them while their cookie was still valid), drop the
            # session so the next request kicks them out instead of
            # silently authenticating against a non-existent account.
            # `B2740`: and one nobody has touched for the idle limit is over.
            if (now <= session["expiry"] and not _is_idle(session, idle, now)
                    and self._session_account_matches(session)):
                return session["username"]
            self._sessions.pop(key, None)
        self._save_sessions()
        return None

    def _session_account_matches(self, session: Dict[str, Any]) -> bool:
        """The session's account still exists and is the one it was issued
        for. `B2450`: a name can be deleted and taken again; the id says
        whether this is still the same person. A session from before ids has
        none and is bound when loaded (`_assign_account_ids`)."""
        row = self.users.get(session.get("username"))
        if not isinstance(row, dict):
            return False
        uid = session.get("uid")
        return not uid or uid == row.get("id")

    def revoke_token(self, token: str):
        self._refresh_sessions()   # `B2462`: a sign-in made on another copy
        with self._sessions_lock:
            self._sessions.pop(_session_key(token), None)
        self._save_sessions()

    def revoke_user_sessions(self, username: str, except_token: Optional[str] = None) -> int:
        """Revoke active browser sessions for a user, optionally preserving one."""
        username = username.strip().lower()
        revoked = 0
        kept = _session_key(except_token) if except_token else None
        self._refresh_sessions()   # `B2462`: another copy's sign-ins too
        with self._sessions_lock:
            to_drop = [
                token for token, session in self._sessions.items()
                if token != kept and (session or {}).get("username") == username
            ]
            for token in to_drop:
                self._sessions.pop(token, None)
                revoked += 1
            if revoked:
                self._save_sessions()
        return revoked

    def revoke_all_sessions(self, except_token: Optional[str] = None) -> int:
        """`B2454`. Sign everyone out, the caller's own session aside. Session
        tokens are random and signed by no key, so this is what "rotating"
        them means."""
        kept = _session_key(except_token) if except_token else None
        with self._sessions_lock:
            to_drop = [token for token in self._sessions if token != kept]
            for token in to_drop:
                self._sessions.pop(token, None)
            if to_drop:
                self._save_sessions()
        return len(to_drop)

    def status(self, token: Optional[str]) -> Dict[str, Any]:
        username = self.get_username_for_token(token)
        authenticated = username is not None
        result = {
            "configured": self.is_configured,
            "authenticated": authenticated,
            "username": username,
            "is_admin": self.is_admin(username) if username else False,
        }
        if authenticated:
            result["id"] = self.account_id(username)
            result["session_idle_minutes"] = self.session_idle_minutes
        if authenticated:
            result["privileges"] = self.get_privileges(username)
            # `P11-02`. The resolved privileges already carry the role's effect;
            # the NAME is what lets a surface say *why* — "Operator" rather than
            # nine booleans a person has to reverse-engineer (`Law 15`). `None`
            # for an admin and for anyone with no role.
            result["role"] = self.get_role(username)
        return result


# ── `P23-07` (`PERF-M-15`): one AuthManager per process ──────────────────────
#
# The app registers the manager it holds (`app.py`); policy checks ask for it
# through `src.auth_manager_access.shared_auth_manager`, which reads this
# module at call time — see there for why, and for what a process with no app
# gets.
_SHARED_AUTH_MANAGER: Optional["AuthManager"] = None


def register_shared_auth_manager(manager: Optional["AuthManager"]) -> None:
    """The app's manager, for `src.auth_manager_access` (`None` to forget it)."""
    global _SHARED_AUTH_MANAGER
    _SHARED_AUTH_MANAGER = manager
