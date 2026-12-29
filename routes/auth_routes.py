# SPDX-License-Identifier: AGPL-3.0-or-later
"""Authentication routes — login, logout, signup, status, user management."""

from fastapi import APIRouter, Request, Response, HTTPException, UploadFile, File
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel
from typing import Dict, List, Optional
import asyncio
import logging
import os

import json
import re
from pathlib import Path

from core.atomic_io import atomic_write_json, atomic_write_text
from core.shared_store import holding
from core.auth import (
    AuthManager, DEFAULT_PRIVILEGES, PASSWORD_TOO_LONG, RESERVED_USERNAMES, SetAdminResult,
    TOKEN_TTL, PROFILE_FIELDS, clean_profile, password_too_long, username_error,
)
from core.middleware import require_admin, require_operator, sent_from_another_origin
from src.events import record_auth_event
# Imported under its own name, never aliased. An aliased auth call is
# invisible to `.pantheon/check-auth-map.py`'s call-graph closure — which
# is the exact defect that hid five `require_admin` gates in
# `webhook_routes.py` and made `P11-02b`'s count wrong in both directions.
from src.auth_helpers import (get_current_user, only_a_person_can, request_is_a_person,
                               require_user)
from src import account_work
from src.account_data import mail_accounts_of, erase_owner, export_owner, held_or_owned, name_has_data
from src import sso
from src import paced_http  # `B1014`: NO_PROXY ranges, read for every client
from src.roles import RoleError, describe as describe_role
from src.constants import DEEP_RESEARCH_DIR, MEMORY_FILE, PASSWORD_MIN_LENGTH, SKILLS_DIR
from src.rate_limiter import RateLimiter
from src.settings_scrub import scrub_settings
from src.settings import (
    load_settings as _load_settings,
    save_settings as _save_settings,
    load_features as _load_features,
    save_features as _save_features,
    DEFAULT_SETTINGS,
    ENV_BACKED_FLAGS,
    LIMIT_RANGES,
    RETIRED_SETTING_KEYS,
    clamp_int_setting,
    clamp_limit_setting,
    for_browser as _settings_for_browser,
    int_setting_ranges,
)
from src.tool_capabilities import TrustRung
from src.integrations import (
    add_integration,
    update_integration,
    delete_integration,
    get_integration,
    calls_from_server,
    integrations_for,
    is_shared,
    mask_for,
    may_change,
    execute_api_call,
    server_calls_for,
    INTEGRATION_PRESETS,
    migrate_from_settings,
    migrate_to_accounts,
)

logger = logging.getLogger(__name__)

# `B1573`. Why a member's connection is theirs alone (`Law 15`).
SHARING_IS_THE_SERVERS = ("A shared connection is called by the server for everyone, so only an admin "
                          "shares one. Yours stays yours: your agents call it from your workstation.")


class LoginRequest(BaseModel):
    username: str
    password: str
    remember: bool = True
    totp_code: Optional[str] = None


def _totp_qr(uri: str) -> str:
    """The set-up code as a PNG data URL, for the authenticator to scan."""
    import base64
    import io

    import qrcode
    qr = qrcode.make(uri, box_size=6, border=2)
    buf = io.BytesIO()
    qr.save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


class SSOConfigRequest(BaseModel):
    password: str
    config: dict


def _sso_refusal(message: str, status: int = 400) -> HTMLResponse:
    """`B2456`. A sign-in that came back from the identity provider and can't
    go ahead lands here, a page of its own: the message is Pantheon's own
    sentence, escaped, never anything the provider or the address bar said."""
    from html import escape
    body = (
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<title>Sign-in stopped</title></head>'
        '<body style="font-family:Fira Code,monospace;max-width:34em;margin:4em auto;padding:0 1em;">'
        f'<p>{escape(message)}</p><p><a href="/login">Back to the sign-in page</a></p></body></html>'
    )
    return HTMLResponse(body, status_code=status)


class RequireTwoFactorRequest(BaseModel):
    enabled: bool
    password: str


class SessionIdleRequest(BaseModel):
    minutes: int
    password: str


class SetupRequest(BaseModel):
    username: str
    password: str
    # 2026-10-31. The first admin's profile, and whether the sign-in page
    # offers sign-up. All optional: `{username, password}` is still a setup.
    display_name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    allow_signup: Optional[bool] = None


class SignupRequest(BaseModel):
    username: str
    password: str
    display_name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None


class ProfileUpdateRequest(BaseModel):
    """Only the fields sent are written; `null` or `""` clears one.
    `visibility` names who may read a field (`src/profiles.py`, `B2552`)."""
    display_name: Optional[str] = None
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    preferred_name: Optional[str] = None
    email: Optional[str] = None
    title: Optional[str] = None
    department: Optional[str] = None
    time_zone: Optional[str] = None
    working_hours: Optional[str] = None
    pronouns: Optional[str] = None
    phone: Optional[str] = None
    bio: Optional[str] = None
    skills: Optional[str] = None
    visibility: Optional[Dict[str, str]] = None


class ProfilePolicyRequest(BaseModel):
    """`B2552`. An admin's rules for profiles (`src/profiles.clean_policy`)."""
    required: List[str] = []
    widest: Dict[str, str] = {}
    directory: str = "install"


# A profile picture: what a browser can show, small enough to keep beside the
# account store, recognised by its own first bytes rather than by its name.
AVATAR_MAX_BYTES = 2 * 1024 * 1024
_AVATAR_KINDS = (
    (b"\x89PNG\r\n\x1a\n", ".png", "image/png"),
    (b"\xff\xd8\xff", ".jpg", "image/jpeg"),
    (b"GIF87a", ".gif", "image/gif"),
    (b"GIF89a", ".gif", "image/gif"),
)


def _avatar_kind(head: bytes):
    """(extension, media type) for a picture's first bytes, or None."""
    for magic, ext, media in _AVATAR_KINDS:
        if head.startswith(magic):
            return ext, media
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp", "image/webp"
    return None


def _profile_fields(body) -> dict:
    """The profile fields a request named, for `clean_profile`."""
    return {k: v for k, v in body.model_dump(exclude_unset=True).items()
            if k in PROFILE_FIELDS}


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str


class CreateUserRequest(BaseModel):
    username: str
    password: str
    is_admin: bool = False


class DeleteUserRequest(BaseModel):
    username: str


class DeleteOwnAccountRequest(BaseModel):
    password: str


class RotateKeysRequest(BaseModel):
    password: str
    which: str = "both"  # "data", "webhook" or "both"


class RenameUserRequest(BaseModel):
    username: str


class SetAdminRequest(BaseModel):
    is_admin: bool


class SetOpenRegistrationRequest(BaseModel):
    enabled: bool


class DefineRoleRequest(BaseModel):
    """A role body: the overrides, flat, keyed exactly as the registries key
    them. Deliberately not split into `privileges` / `limits` on the wire — the
    split is derived from which registry declares each key (`src/roles.py`), and
    asking the caller to classify a key is asking them to get it wrong."""
    overrides: dict = {}


class SetUserRoleRequest(BaseModel):
    """`role: null` takes the role away; there is no separate DELETE for it."""
    role: Optional[str] = None

SESSION_COOKIE = "pantheon_session"


async def _audit(action: str, **kw) -> None:
    """`record_auth_event`, from an async handler, in a worker thread.

    `B1580`. The writer opens its own database session and commits; called
    inline it ran on the event loop, where a write waiting on a held SQLite
    lock is a wait for every request the server is answering. Awaited rather
    than fired and forgotten, so the row is in the table by the time the
    response is — the audit trail is read by the next request, and a test.
    """
    await asyncio.to_thread(record_auth_event, action, **kw)


def _secure_cookie(request: Request) -> bool:
    """Decide the ``Secure`` attribute of the session cookie.

    ``SECURE_COOKIES`` stays authoritative when it holds an explicit value:
    ``true`` always marks the cookie Secure (the documented knob for a TLS
    proxy), ``false`` never does, which is the escape hatch for an install
    that still answers on plain HTTP alongside HTTPS. Anything else —
    unset, or the present-but-empty value docker-compose injects for a
    variable the host has not defined — derives it from the request, so an
    HTTPS login gets a Secure cookie without any configuration.

    Either the connection scheme or ``X-Forwarded-Proto`` saying https is
    enough, which is the same test ``core/middleware.py`` applies before it
    sends HSTS. Uvicorn's proxy-headers middleware already folds that header
    into the scheme for the proxies it trusts, so reading it here only adds
    the case of a terminator that is not on a trusted address; the cost is
    that a client talking to the app directly can set the header and lock
    its own session out over plain HTTP.
    """
    # env-spelling: `B91` holds this one, and it is the only site whose
    # tri-state is deliberate rather than accidental — `env_flags.env_truthy`
    # returns `None` for exactly this shape and this site is why. It stays on
    # its own rule because widening it would make `SECURE_COOKIES=1` mean *true*
    # where it means *auto-detect* today, and on a plain-HTTP deployment that
    # sets a Secure cookie the browser will not send back: the operator is
    # locked out of their own instance by an upgrade.
    configured = os.getenv("SECURE_COOKIES", "").strip().lower()
    if configured in ("true", "false"):
        return configured == "true"
    # A chained proxy sends a list — the client-facing hop comes first.
    forwarded_proto = request.headers.get("x-forwarded-proto", "").split(",")[0]
    return request.url.scheme == "https" or forwarded_proto.strip().lower() == "https"


_WORKSPACE_TASKS: set = set()


def _make_their_workspace(username: str, auth_manager) -> None:
    """A new account's own workspace (their workstation home), made now and
    not at their first tool call (the owner, 2026-11-25). Started beside the
    answer, never ahead of it: a workstation that is slow or down doesn't hold
    up making the account, and the next tool call makes the home instead."""
    try:
        from src.workstation_access import provision_home
        task = asyncio.get_running_loop().create_task(
            provision_home(username, auth_manager=auth_manager))
    except Exception as e:  # noqa: BLE001
        logger.info("could not start making %r's workspace: %s", username, e)
        return
    _WORKSPACE_TASKS.add(task)
    task.add_done_callback(_WORKSPACE_TASKS.discard)


def move_owner_rows(old_username: str, new_username: str) -> None:
    """Every owner-scoped database row of *old_username* becomes *new_username*'s,
    in one transaction. Raises when it can't, and then nothing moved.

    Usernames are ownership keys for user data. Renaming them keeps the account's
    access to its sessions, docs, email accounts, tasks, etc. Moved out of the
    rename route so a deletion can move a person's rows off their name too
    (`B2450`)."""
    from sqlalchemy import func
    from core.database import (
        Base,
        EmailAccount,
        SessionLocal,
        lock_email_account_owner_mutations,
    )
    db = SessionLocal()
    try:
        # Email-account defaults are protected by per-owner mutex rows.
        # A rename crosses two owner partitions, so lock both in the
        # shared helper's canonical order before inspecting either.
        lock_email_account_owner_mutations(
            db, old_username, new_username
        )

        source_default_ids = [
            row[0]
            for row in (
                db.query(EmailAccount.id)
                .filter(
                    func.lower(EmailAccount.owner) == old_username,
                    EmailAccount.is_default == True,  # noqa: E712
                )
                .order_by(EmailAccount.created_at.asc(), EmailAccount.id.asc())
                .all()
            )
        ]
        destination_default_ids = [
            row[0]
            for row in (
                db.query(EmailAccount.id)
                .filter(
                    func.lower(EmailAccount.owner) == new_username,
                    EmailAccount.is_default == True,  # noqa: E712
                )
                .order_by(EmailAccount.created_at.asc(), EmailAccount.id.asc())
                .all()
            )
        ]
        if destination_default_ids:
            clear_default_ids = (
                destination_default_ids[1:] + source_default_ids
            )
        else:
            clear_default_ids = source_default_ids[1:]
        if clear_default_ids:
            (
                db.query(EmailAccount)
                .filter(EmailAccount.id.in_(clear_default_ids))
                .update(
                    {EmailAccount.is_default: False},
                    synchronize_session=False,
                )
            )

        # `B2745`: a chained audit row keeps the name its hash was made with.
        from src.audit_chain import keep_name_through_rename
        keep_name_through_rename(db, old_username)
        for mapper in Base.registry.mappers:
            model = mapper.class_
            if not hasattr(model, "owner"):
                continue
            (
                db.query(model)
                .filter(func.lower(model.owner) == old_username)
                .update({"owner": new_username}, synchronize_session=False)
            )
        # `B2550`: the person's name on rows filed under someone else, and
        # their place in other people's member lists and shares.
        from src.account_data import rename_references
        rename_references(db, old_username, new_username)
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def move_owner_files(app_state, old_username: str, new_username: str) -> None:
    """Everything of *old_username*'s kept outside the database, best effort:
    preferences, running and finished research, memory.json, uploads, personal
    knowledge uploads, skills, the chat cache and the API token cache. Each
    store that fails is logged and the rest still move. *app_state* is the
    app's `request.app.state`."""
    # Per-user prefs are JSON-backed, not SQL-backed.
    try:
        from routes.prefs_routes import _load as _load_prefs, _save as _save_prefs
        prefs = _load_prefs()
        users = prefs.get("_users") if isinstance(prefs, dict) else None
        if isinstance(users, dict):
            prefs_key = next(
                (k for k in users if str(k).strip().lower() == old_username),
                None,
            )
            new_taken = any(str(k).strip().lower() == new_username for k in users)
            if prefs_key is not None and not new_taken:
                users[new_username] = users.pop(prefs_key)
                _save_prefs(prefs)
    except Exception as e:
        logger.warning("Failed to rename user prefs %s -> %s: %s", old_username, new_username, e)

    # In-flight deep-research tasks live in the process-local
    # ResearchHandler registry. They are not covered by the persisted JSON
    # migration above, but the research routes filter and cancel by this
    # owner field while the job is running. Do this before sweeping
    # completed JSON files so a job that finishes during the rename saves
    # with the new owner or is caught by the disk sweep below.
    try:
        rh = getattr(app_state, "research_handler", None)
        rename_owner = getattr(rh, "rename_owner", None)
        if callable(rename_owner):
            rename_owner(old_username, new_username)
    except Exception as e:
        logger.warning("Failed to rename active research tasks %s -> %s: %s", old_username, new_username, e)

    # deep_research: each completed report is a standalone JSON file with
    # an `owner` field. research_routes filters by d.get("owner") == user,
    # so a stale owner makes every report invisible to the renamed user.
    try:
        dr_dir = Path(DEEP_RESEARCH_DIR)
        if dr_dir.is_dir():
            for p in dr_dir.glob("*.json"):
                try:
                    d = json.loads(p.read_text(encoding="utf-8"))
                    if str(d.get("owner", "")).strip().lower() == old_username:
                        d["owner"] = new_username
                        atomic_write_json(str(p), d)
                except Exception as err:
                    logger.warning("Failed to update research owner in %s: %s", p.name, err)
    except Exception as e:
        logger.warning("Failed to rename research owner references %s -> %s: %s", old_username, new_username, e)

    # memory.json: a flat JSON array where each entry carries an `owner`
    # field. memory_manager.load(owner=user) filters on it, so stale
    # entries disappear from the memory panel.
    try:
        with holding(MEMORY_FILE):
            entries = None
            if os.path.isfile(MEMORY_FILE):
                with open(MEMORY_FILE, encoding="utf-8") as fh:
                    entries = json.loads(fh.read())
            if isinstance(entries, list):
                changed = False
                for entry in entries:
                    if isinstance(entry, dict) and str(entry.get("owner", "")).strip().lower() == old_username:
                        entry["owner"] = new_username
                        changed = True
                if changed:
                    atomic_write_json(MEMORY_FILE, entries)
    except Exception as e:
        logger.warning("Failed to rename memory.json owner references %s -> %s: %s", old_username, new_username, e)

    # uploads.json: upload rows use owner metadata for access checks and
    # owner-prefixed index keys for dedupe. Rename both so attachments keep
    # resolving after the account username changes.
    try:
        upload_handler = getattr(app_state, "upload_handler", None)
        rename_owner = getattr(upload_handler, "rename_owner", None)
        if callable(rename_owner):
            rename_owner(old_username, new_username)
    except Exception as e:
        logger.warning("Failed to rename upload owner references %s -> %s: %s", old_username, new_username, e)

    # direct personal RAG uploads live in per-owner directories and the
    # vector metadata also carries the username used for owner-filtered
    # search. Keep both in sync with the auth rename.
    try:
        from routes.personal_routes import rename_personal_upload_owner
        personal_docs_manager = getattr(app_state, "personal_docs_manager", None)
        if personal_docs_manager is not None:
            rag_manager = getattr(personal_docs_manager, "rag_manager", None)
            rename_personal_upload_owner(
                old_username,
                new_username,
                personal_docs_manager=personal_docs_manager,
                rag_manager=rag_manager,
            )
    except Exception as e:
        logger.warning("Failed to rename personal RAG upload owner references %s -> %s: %s", old_username, new_username, e)

    # skills: SKILL.md frontmatter carries owner: <username>; the usage
    # sidecar (_usage.json) keys entries as owner::skill-name. Both must
    # be updated or the renamed user's Skills panel goes empty.
    try:
        skills_root = Path(SKILLS_DIR)
        if skills_root.is_dir():
            _owner_re = re.compile(
                r'(?m)^(owner:\s*)' + re.escape(old_username) + r'\s*$',
                re.IGNORECASE,
            )
            for p in skills_root.rglob("SKILL.md"):
                try:
                    text = p.read_text(encoding="utf-8")
                    new_text = _owner_re.sub(r'\g<1>' + new_username, text)
                    if new_text != text:
                        atomic_write_text(str(p), new_text)
                except Exception as err:
                    logger.warning("Failed to update skill owner in %s: %s", p, err)
            usage_path = skills_root / "_usage.json"
            if usage_path.is_file():
                try:
                    with holding(usage_path):
                        usage = json.loads(usage_path.read_text(encoding="utf-8"))
                        if isinstance(usage, dict):
                            new_usage = {}
                            changed = False
                            for k, v in usage.items():
                                owner_part, sep, skill_part = k.partition("::")
                                if sep and owner_part.lower() == old_username:
                                    new_usage[new_username + "::" + skill_part] = v
                                    changed = True
                                else:
                                    new_usage[k] = v
                            if changed:
                                atomic_write_json(str(usage_path), new_usage)
                except Exception as err:
                    logger.warning("Failed to update skills usage keys %s -> %s: %s", old_username, new_username, err)
    except Exception as e:
        logger.warning("Failed to rename skills owner references %s -> %s: %s", old_username, new_username, e)

    # The in-memory session cache (session_manager.sessions) stores each
    # session's owner at load time. Without this patch the renamed user's
    # chats that have no message yet are missing from the next
    # /api/sessions call: `list_page` lists such a chat only when the cache
    # says it is this person's (an exact `s.owner == username`), and the
    # cache still holds the old name. (`B1510`: this comment named
    # `get_sessions_for_user`, which nothing called after `B1224`.)
    sm = getattr(app_state, "session_manager", None)
    if sm is not None:
        for sess in list(getattr(sm, "sessions", {}).values()):
            if str(getattr(sess, "owner", None) or "").strip().lower() == old_username:
                sess.owner = new_username

    # The owner-rename loop above updated ApiToken.owner in the DB, but the
    # bearer-token cache still maps each token to the OLD owner. Without
    # refreshing it, the renamed user's API tokens resolve to the old (now
    # non-existent) owner and stop reaching their data until the cache next
    # goes dirty. Invalidate it now, like the token CRUD routes do.
    invalidator = getattr(app_state, "invalidate_token_cache", None)
    if callable(invalidator):
        invalidator()

    # Service connections, notification devices, mail, skill groups, agents,
    # goal leads and projects.
    from src.named_stores import move_mail_folders, rename as rename_named
    rename_named(old_username, new_username)
    try:
        move_mail_folders(old_username, new_username, mail_accounts_of(new_username))
    except Exception as e:
        logger.warning("Failed to move the files of %s's mail to %s: %s", old_username, new_username, e)


def setup_auth_routes(auth_manager: AuthManager) -> APIRouter:
    router = APIRouter(prefix="/api/auth", tags=["auth"])

    # `P12-05b`. The numbers below are the BUILT-IN DEFAULTS, not the limits.
    # Each limiter re-reads `auth_*_rate_limit` / `auth_*_rate_window_seconds`
    # from the settings store on every `check()`, so an admin who lowers the
    # login-attempt limit has the next attempt honour it with no restart.
    # Until 2026-09-18 these three were literals and an operator could not
    # change a throttle without a rebuild — the thing the owner asked for by
    # name ("adding admin controls, such as throttling and such").
    #
    # `FORBIDDEN.md` Part 2 keeps these as a control that never lifts, and
    # `RateLimiter.effective` resolves with `minimum=1`: the number is policy,
    # the limiter is not. The agent may read these keys and may not write them
    # — see `_SELF_RESTRAINT_KEYS` in `src/agent_tools/admin_tools.py`.
    _login_limiter = RateLimiter(
        max_requests=15, window_seconds=60,
        limit_key="auth_login_rate_limit",
        window_key="auth_login_rate_window_seconds")
    _signup_limiter = RateLimiter(
        max_requests=3, window_seconds=300,
        limit_key="auth_signup_rate_limit",
        window_key="auth_signup_rate_window_seconds")
    _setup_limiter = RateLimiter(
        max_requests=3, window_seconds=300,
        limit_key="auth_setup_rate_limit",
        window_key="auth_setup_rate_window_seconds")

    def _get_current_user(request: Request) -> Optional[str]:
        token = request.cookies.get(SESSION_COOKIE)
        return auth_manager.get_username_for_token(token)

    @router.post("/setup")
    async def first_run_setup(body: SetupRequest, request: Request):
        """Create initial admin account. Only works if no accounts exist."""
        if not _setup_limiter.check(request.client.host):
            await _audit("setup", outcome="error",
                         detail={"reason": "rate_limited"})
            raise HTTPException(429, "Too many requests — try again later")
        if auth_manager.is_configured:
            raise HTTPException(400, "Already configured")
        if len(body.password) < PASSWORD_MIN_LENGTH:
            raise HTTPException(400, f"Password must be at least {PASSWORD_MIN_LENGTH} characters")
        if password_too_long(body.password):
            raise HTTPException(400, PASSWORD_TOO_LONG)   # `B1812`: not bcrypt's 500
        name_error = username_error(body.username)   # `B1901`
        if name_error:
            raise HTTPException(400, name_error)
        if body.username.lower() in RESERVED_USERNAMES:
            raise HTTPException(403, "Username is reserved")
        try:
            profile = clean_profile(_profile_fields(body))
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        ok = await asyncio.to_thread(auth_manager.setup, body.username, body.password)
        if not ok:
            await _audit("setup", subject=body.username, outcome="error",
                         detail={"reason": "setup_failed"})
            raise HTTPException(500, "Setup failed")
        username = body.username.strip().lower()
        if profile:
            await asyncio.to_thread(auth_manager.update_profile, username, profile)
        if body.allow_signup is not None:
            auth_manager.signup_enabled = bool(body.allow_signup)
        await asyncio.to_thread(auth_manager.mark_setup_complete, username)
        # The person's own skills are on disk with the owner of the account
        # they were made under. Boot re-assigns unclaimed ones to the admin
        # (app.py), but boot ran before this account existed — so after an
        # install was recovered by moving auth.json aside, every skill the
        # person had stayed hidden until the next restart. Claim them now.
        try:
            from services.memory.skills import SkillsManager
            claimed = await asyncio.to_thread(
                SkillsManager(os.path.dirname(SKILLS_DIR)).backfill_owner, username, {username})
            if claimed:
                logger.info("Assigned %s existing skill file(s) to %s at setup", claimed, username)
        except Exception as exc:
            logger.warning("Could not assign existing skills to %s at setup: %s", username, exc)
        await _audit("user_create", actor=body.username,
                     subject=body.username,
                     detail={"via": "setup", "is_admin": True,
                             "signup_enabled": auth_manager.signup_enabled})
        reply = {"ok": True, "message": "Admin account created"}
        if body.allow_signup is not None:
            # Said back only to a caller that chose; the reply is otherwise
            # the one it always was.
            reply["signup_enabled"] = auth_manager.signup_enabled
        return reply

    @router.post("/signup")
    async def signup(body: SignupRequest, request: Request):
        """Create a new user account. Only works if signup is enabled by admin."""
        if not _signup_limiter.check(request.client.host):
            await _audit("user_create", outcome="error",
                         detail={"via": "signup", "reason": "rate_limited"})
            raise HTTPException(429, "Too many requests — try again later")
        if not auth_manager.is_configured:
            raise HTTPException(400, "Run setup first")
        if not auth_manager.signup_enabled:
            await _audit("user_create", subject=body.username, outcome="error",
                         detail={"via": "signup", "reason": "signup_disabled"})
            raise HTTPException(403, "Registration is disabled. Ask an admin for an account.")
        if len(body.password) < PASSWORD_MIN_LENGTH:
            raise HTTPException(400, f"Password must be at least {PASSWORD_MIN_LENGTH} characters")
        if password_too_long(body.password):
            raise HTTPException(400, PASSWORD_TOO_LONG)   # `B1812`: not bcrypt's 500
        name_error = username_error(body.username)   # `B1901`
        if name_error:
            raise HTTPException(400, name_error)
        if body.username.lower() in RESERVED_USERNAMES:
            raise HTTPException(403, "Username is reserved")
        try:
            profile = clean_profile(_profile_fields(body))
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        # `B2450`: a name a deleted person's data is still filed under is
        # taken, as far as a stranger is told.
        held = await asyncio.to_thread(held_or_owned, body.username, auth_manager, request.app.state)
        ok = (not held) and await asyncio.to_thread(
            auth_manager.create_user, body.username, body.password, is_admin=False)
        if not ok:
            await _audit("user_create", subject=body.username, outcome="error",
                         detail={"via": "signup", "reason": "name_held" if held else "username_taken"})
            raise HTTPException(409, "Username already taken")
        if profile:
            await asyncio.to_thread(auth_manager.update_profile, body.username, profile)
        _make_their_workspace(body.username, auth_manager)
        await _audit("user_create", actor=body.username, subject=body.username,
                     detail={"via": "signup", "is_admin": False})
        return {"ok": True, "message": "Account created"}

    @router.post("/login")
    async def login(body: LoginRequest, request: Request, response: Response):
        if not _login_limiter.check(request.client.host):
            await _audit("login", actor=body.username, outcome="error",
                         detail={"reason": "rate_limited"})
            raise HTTPException(429, "Too many requests — try again later")
        username = body.username.strip().lower()
        # `P3-16`. With `auth.json` unreadable there are no accounts in memory,
        # so every password "fails" and the person was told their credentials
        # were wrong. Try the file again (it may have been repaired) and, if it
        # still can't be read, say so: no password is being judged at all.
        if auth_manager.load_error and not await asyncio.to_thread(auth_manager.retry_load):
            await _audit("login", actor=username, outcome="error",
                         detail={"reason": "accounts_unreadable"})
            raise HTTPException(
                503,
                "Pantheon can't read its account file, so nobody can sign in "
                "until it can. The accounts in it are untouched; the server log "
                "says what is wrong with the file.",
            )
        backup_codes: list = []
        # Verify password first
        checked = (auth_manager.users.get(username) or {}).get("password_hash")
        if not await asyncio.to_thread(auth_manager.verify_password, username, body.password):
            # The reason is `invalid_credentials` whether the account exists or
            # not, deliberately: the 401 above does not distinguish them and an
            # audit row that does would be a username oracle for anyone who can
            # read it, which on a shared instance is every admin.
            await _audit("login", actor=username, outcome="error",
                         detail={"reason": "invalid_credentials"})
            raise HTTPException(401, "Invalid credentials")
        # Check 2FA if enabled
        if auth_manager.totp_enabled(username):
            if not body.totp_code:
                # Password OK but need TOTP — tell client to show code input
                return {"ok": False, "requires_totp": True, "username": username}
            # `B2452`: a code signs in once. Off the loop, since it is saved.
            answer = await asyncio.to_thread(auth_manager.totp_check, username, body.totp_code)
            if answer != "ok":
                await _audit("login", actor=username, outcome="error",
                             detail={"reason": {"used": "reused_totp", "unreadable": "totp_unreadable"}
                                     .get(answer, "invalid_totp")})
                if answer == "unreadable":
                    raise HTTPException(503, "Pantheon can't open this account's two-factor secret: its "
                                             "data key (data/.app_key) was replaced or can't be read. "
                                             "Restore that file, or have whoever runs the server reset "
                                             "your two-factor sign-in.")
                raise HTTPException(401, "That code was already used. Wait for the next one your "
                                         "authenticator shows." if answer == "used" else "Invalid 2FA code")
        elif auth_manager.require_2fa:
            # `B2455`. A second factor is required and this account has none:
            # no session until one is set up. The password has just been
            # checked, so the set-up happens here, through the sign-in door,
            # and nothing else answers a person without a session.
            if not body.totp_code:
                secret = (auth_manager.totp_pending_secret(username)
                          or auth_manager.totp_generate_secret(username))
                if not secret:
                    raise HTTPException(500, "Could not start two-factor set-up")
                uri = auth_manager.totp_get_provisioning_uri(username, secret)
                await _audit("login", actor=username, outcome="error",
                             detail={"reason": "totp_setup_required"})
                return {"ok": False, "requires_totp_setup": True, "username": username,
                        "secret": secret, "uri": uri, "qr_code": _totp_qr(uri)}
            if not auth_manager.totp_confirm_enable(username, body.totp_code):
                await _audit("login", actor=username, outcome="error",
                             detail={"reason": "invalid_totp_setup"})
                raise HTTPException(401, "That code didn't match. Enter the six digits "
                                         "your authenticator shows now.")
            backup_codes = auth_manager.totp_backup_codes(username)
            await _audit("totp_enable", actor=username, detail={"via": "required_at_sign_in"})
        # All checks passed — create session (password already verified above)
        token = await asyncio.to_thread(auth_manager.create_session_trusted, username, checked)
        if not token:
            await _audit("login", actor=username, outcome="error",
                         detail={"reason": "session_refused"})
            raise HTTPException(401, "Invalid credentials")
        cookie_kwargs = dict(
            key=SESSION_COOKIE,
            value=token,
            httponly=True,
            samesite="lax",
            secure=_secure_cookie(request),
            path="/",
        )
        if body.remember:
            cookie_kwargs["max_age"] = TOKEN_TTL
        response.set_cookie(**cookie_kwargs)
        # `B2464`: with more than one copy, the router sends this person to
        # one of them from now on (`src/route_cookie.py`).
        from src.route_cookie import set_on, wanted_for
        route = wanted_for(username, request)
        if route:
            set_on(response, route, secure=cookie_kwargs["secure"],
                   max_age=cookie_kwargs.get("max_age"))
        await _audit("login", actor=username,
                     detail={"remember": bool(body.remember),
                             "totp": auth_manager.totp_enabled(username)})
        if backup_codes:
            return {"ok": True, "username": username, "backup_codes": backup_codes}
        return {"ok": True, "username": username}

    @router.post("/logout")
    async def logout(request: Request, response: Response):
        token = request.cookies.get(SESSION_COOKIE)
        if token:
            # Resolved before the revoke, or there is nobody to name.
            await _audit("logout", actor=auth_manager.get_username_for_token(token))
            auth_manager.revoke_token(token)
        response.delete_cookie(SESSION_COOKIE, path="/")
        return {"ok": True}

    @router.get("/status")
    async def auth_status(request: Request):
        token = request.cookies.get(SESSION_COOKIE)
        result = auth_manager.status(token)
        result["signup_enabled"] = auth_manager.signup_enabled
        result["require_2fa"] = auth_manager.require_2fa
        result["sso"] = sso.providers(sso.config(auth_manager))
        # Include the caller's effective privileges so the frontend can
        # hide / dim UI controls the user isn't allowed to use. Admins get
        # ADMIN_PRIVILEGES (everything on), regular users get their stored
        # set merged with DEFAULT_PRIVILEGES.
        try:
            u = result.get("username")
            if u:
                result["privileges"] = auth_manager.get_privileges(u)
                result["shell"] = _shell_for(u, is_admin=bool(result.get("is_admin")))
                prof = auth_manager.get_profile(u)
                result["display_name"] = prof.get("display_name", "")
                result["has_avatar"] = bool(prof.get("avatar"))
        except Exception:
            pass
        return result

    def _shell_for(username: str, *, is_admin: bool) -> str:
        """Where this person's agent shell runs: `workstation`, `pantheon` or
        `none`. `B966` (`D-2026-10-01-01`): the composer offers its Shell switch
        on this answer rather than on `can_use_bash`, which grants a non-admin
        nothing — `NON_ADMIN_BLOCKED_TOOLS` keeps Pantheon's own shell for
        admins — while a person whose shell runs in their workstation needs the
        switch. `routes_tools` is the rule the dispatcher itself follows."""
        from src.workstation_access import routes_tools
        if routes_tools(username, auth_manager=auth_manager):
            return "workstation"
        return "pantheon" if is_admin else "none"

    @router.get("/policy")
    async def auth_policy():
        """Return public auth policy constants for the frontend."""
        return auth_manager.policy()

    # ------------------------------------------------------------------
    # Profile (2026-10-31): the signed-in person's own; nobody else's.
    # ------------------------------------------------------------------

    def _avatar_dir() -> Path:
        return Path(auth_manager.auth_path).resolve().parent / "avatars"

    @router.get("/profile")
    async def read_own_profile(request: Request):
        user = require_user(request)
        return {"username": user, **auth_manager.get_profile(user)}

    @router.put("/profile")
    async def update_own_profile(body: ProfileUpdateRequest, request: Request):
        user = require_user(request)
        try:
            prof = await asyncio.to_thread(auth_manager.update_profile, user, _profile_fields(body),
                                           body.visibility)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        if prof is None:
            raise HTTPException(404, "No such account")
        detail = {"fields": sorted(_profile_fields(body))}
        if body.visibility:
            detail["visibility"] = dict(sorted(body.visibility.items()))
        await _audit("profile_update", actor=user, subject=user, detail=detail)
        return {"ok": True, "username": user, **prof}

    @router.get("/profile-policy")
    async def read_profile_policy(request: Request):
        """`B2552`. What profiles must hold, how widely each field may be
        shown, and whether the directory is on. Admins."""
        require_admin(request)
        from src.profiles import LABELS, LEVEL_WORDS, REQUIRABLE, VISIBLE_BY_CHOICE
        return {**auth_manager.profile_policy,
                "requirable": [{"name": f, "label": LABELS[f]} for f in REQUIRABLE],
                "fields": [{"name": f, "label": LABELS[f]} for f in VISIBLE_BY_CHOICE],
                "levels": [{"value": k, "label": v} for k, v in LEVEL_WORDS.items()]}

    @router.put("/profile-policy")
    async def write_profile_policy(body: ProfilePolicyRequest, request: Request):
        admin = require_admin(request)
        try:
            policy = await asyncio.to_thread(auth_manager.set_profile_policy, body.model_dump())
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        await _audit("profile_policy", actor=admin, detail=policy)
        return {"ok": True, **policy}

    @router.post("/profile/avatar")
    async def upload_own_avatar(request: Request, file: UploadFile = File(...)):
        user = require_user(request)
        data = await file.read(AVATAR_MAX_BYTES + 1)
        if len(data) > AVATAR_MAX_BYTES:
            raise HTTPException(413, "The picture is larger than 2 MB")
        kind = _avatar_kind(data[:16])
        if not kind:
            raise HTTPException(415, "The picture must be a PNG, JPEG, GIF or WebP image")
        ext, _media = kind
        folder = _avatar_dir()
        await asyncio.to_thread(folder.mkdir, parents=True, exist_ok=True)
        # A random name, not the username: a rename moves the account row and
        # its profile, and the picture goes with it untouched.
        name = __import__("secrets").token_hex(12) + ext
        await asyncio.to_thread((folder / name).write_bytes, data)
        old = auth_manager.get_profile(user).get("avatar") or ""
        auth_manager.set_avatar(user, name)
        if old and old != name and "/" not in old and "\\" not in old:
            try:
                (folder / old).unlink()
            except OSError:
                pass
        await _audit("profile_update", actor=user, subject=user, detail={"fields": ["avatar"]})
        return {"ok": True, "avatar": name}

    @router.delete("/profile/avatar")
    async def remove_own_avatar(request: Request):
        user = require_user(request)
        old = auth_manager.get_profile(user).get("avatar") or ""
        auth_manager.set_avatar(user, "")
        if old and "/" not in old and "\\" not in old:
            try:
                (_avatar_dir() / old).unlink()
            except OSError:
                pass
        return {"ok": True}

    @router.get("/avatar/{username}")
    async def read_avatar(username: str, request: Request):
        """A signed-in person may see a picture its person shows them
        (`B2552`: everyone, unless they chose narrower); a caller with no
        session is refused by the gate."""
        viewer = require_user(request)
        prof = auth_manager.get_profile(username)
        from src.profiles import may_see
        shown = next((f["visibility"] for f in prof.get("fields") or [] if f["name"] == "avatar"), "everyone")
        try:
            require_admin(request)
            as_admin = True
        except HTTPException:
            as_admin = False
        # `may_see` reads groups (`B2553`), so it runs off the event loop.
        if not await asyncio.to_thread(may_see, shown, viewer=viewer,
                                       person=(username or "").strip().lower(),
                                       viewer_is_admin=as_admin):
            raise HTTPException(404, "No picture")
        name = prof.get("avatar") or ""
        # A bare file name this module wrote; anything with a path in it is
        # not one, whatever a hand-edited auth.json says.
        safe = bool(name) and Path(name).name == name and not name.startswith(".")
        path = _avatar_dir() / name if safe else None
        if not path or not path.is_file():
            raise HTTPException(404, "No picture")
        media = _avatar_kind(path.read_bytes()[:16])
        return FileResponse(path, media_type=media[1] if media else "application/octet-stream",
                            headers={"Cache-Control": "private, max-age=300"})

    @router.post("/change-password")
    async def change_password(body: ChangePasswordRequest, request: Request):
        user = _get_current_user(request)
        if not user:
            raise HTTPException(401, "Not authenticated")
        if len(body.new_password) < PASSWORD_MIN_LENGTH:
            raise HTTPException(400, f"Password must be at least {PASSWORD_MIN_LENGTH} characters")
        if password_too_long(body.new_password):
            raise HTTPException(400, PASSWORD_TOO_LONG)   # `B1812`: not bcrypt's 500
        current_token = request.cookies.get(SESSION_COOKIE)
        ok = await asyncio.to_thread(auth_manager.change_password, user, body.current_password, body.new_password)
        if not ok:
            raise HTTPException(400, "Current password is incorrect")
        await asyncio.to_thread(auth_manager.revoke_user_sessions, user, current_token)
        return {"ok": True}

    # ------------------------------------------------------------------
    # Two-factor authentication
    # ------------------------------------------------------------------

    @router.post("/2fa/setup")
    async def totp_setup(request: Request):
        """Generate a TOTP secret and return the QR code URI."""
        user = _get_current_user(request)
        if not user:
            raise HTTPException(401, "Not authenticated")
        if auth_manager.totp_enabled(user):
            raise HTTPException(400, "2FA is already enabled")
        secret = auth_manager.totp_generate_secret(user)
        if not secret:
            raise HTTPException(500, "Failed to generate secret")
        uri = auth_manager.totp_get_provisioning_uri(user, secret)
        return {"secret": secret, "uri": uri, "qr_code": _totp_qr(uri)}

    class TotpVerifyRequest(BaseModel):
        code: str

    @router.post("/2fa/confirm")
    async def totp_confirm(body: TotpVerifyRequest, request: Request):
        """Verify a TOTP code to confirm 2FA setup. Returns backup codes."""
        user = _get_current_user(request)
        if not user:
            raise HTTPException(401, "Not authenticated")
        if not auth_manager.totp_confirm_enable(user, body.code):
            raise HTTPException(400, "Invalid code — try again")
        return {"ok": True, "backup_codes": auth_manager.totp_backup_codes(user)}

    class TotpDisableRequest(BaseModel):
        password: str

    @router.post("/2fa/disable")
    async def totp_disable(body: TotpDisableRequest, request: Request):
        """Disable 2FA. Requires password confirmation."""
        user = _get_current_user(request)
        if not user:
            raise HTTPException(401, "Not authenticated")
        if auth_manager.require_2fa:
            raise HTTPException(409, "Your admin requires two-factor sign-in, so it "
                                     "can't be turned off. An admin can reset it if "
                                     "you've lost your authenticator.")
        if not auth_manager.totp_disable(user, body.password):
            raise HTTPException(400, "Invalid password")
        return {"ok": True}

    @router.get("/2fa/status")
    async def totp_status(request: Request):
        """Check if 2FA is enabled for the current user."""
        user = _get_current_user(request)
        if not user:
            raise HTTPException(401, "Not authenticated")
        return {"enabled": auth_manager.totp_enabled(user)}

    # Admin-only routes
    @router.get("/users")
    async def list_users(request: Request):
        require_admin(request)
        return {"users": auth_manager.list_users()}

    # `B1705`. Auto-approve acceptances are readable one chat or hire at a
    # time, by their own person; an admin could not see who had accepted
    # Auto where. The list, and the one act an admin may take on another
    # person's acceptance: turn the gate back on.
    @router.get("/auto-approve")
    async def list_auto_approve(request: Request):
        """Every open Auto-approve acceptance: person, chat or hire, when,
        and whether it still lifts anything (`in_effect`)."""
        require_admin(request)
        from src.approval_mode import open_acceptances
        try:
            records = await asyncio.to_thread(
                open_acceptances,
                auth_manager=getattr(request.app.state, "auth_manager", None))
        except Exception as exc:  # noqa: BLE001 — *could not load*, never *no one*
            logger.warning("could not list Auto-approve acceptances: %s", exc)
            raise HTTPException(500, "Could not read who has Auto-approve on. Try again.")
        return {"acceptances": [
            {key: record.get(key) for key in
             ("subject", "subject_id", "name", "owner", "by", "at", "effects",
              "effect_words", "in_effect")}
            for record in records]}

    @router.post("/auto-approve/withdraw")
    async def withdraw_auto_approve(request: Request):
        """Turn one chat back to Manual approve, or stop a hire running its
        allowed actions unasked. Body: `{subject: chat|hire, subject_id}`."""
        require_admin(request)
        from src.approval_mode import AutoRefused, withdraw_for
        try:
            body = await request.json()
        except Exception:
            body = {}
        body = body if isinstance(body, dict) else {}
        try:
            was_open = await asyncio.to_thread(
                withdraw_for, body.get("subject"), body.get("subject_id"))
        except AutoRefused as refused:
            raise HTTPException(refused.status, refused.sentence) from None
        logger.info("[approval] %s turned Auto-approve off for %s %s",
                    get_current_user(request), body.get("subject"), body.get("subject_id"))
        return {"ok": True, "was_on": was_open}

    @router.post("/users")
    async def admin_create_user(body: CreateUserRequest, request: Request):
        require_admin(request)
        user = get_current_user(request)
        if len(body.password) < PASSWORD_MIN_LENGTH:
            raise HTTPException(400, f"Password must be at least {PASSWORD_MIN_LENGTH} characters")
        if password_too_long(body.password):
            raise HTTPException(400, PASSWORD_TOO_LONG)   # `B1812`: not bcrypt's 500
        name_error = username_error(body.username)   # `B1901`
        if name_error:
            raise HTTPException(400, name_error)
        if body.username.lower() in RESERVED_USERNAMES:
            raise HTTPException(403, "Username is reserved")
        # `B2450`: the admin is told why, and that they can erase what is left.
        held = await asyncio.to_thread(held_or_owned, body.username, auth_manager, request.app.state)
        if held:
            await _audit("user_create", actor=user, subject=body.username,
                         outcome="error", detail={"via": "admin", "reason": "name_held"})
            raise HTTPException(409, held)
        # `B1580`: in a worker thread, as `signup` does — it hashes a password
        # and writes the account store, and both are a wait for every request.
        ok = await asyncio.to_thread(auth_manager.create_user, body.username, body.password,
                                     body.is_admin)
        if not ok:
            await _audit("user_create", actor=user, subject=body.username,
                         outcome="error",
                         detail={"via": "admin", "reason": "username_taken"})
            raise HTTPException(409, "Username already taken")
        _make_their_workspace(body.username, auth_manager)
        await _audit("user_create", actor=user, subject=body.username,
                     detail={"via": "admin", "is_admin": bool(body.is_admin)})
        return {"ok": True}

    @router.put("/users/{username}/privileges")
    async def update_user_privileges(username: str, request: Request):
        require_admin(request)
        user = get_current_user(request)
        # `B1900`. A body that is not a JSON object, and a value that is not the
        # type its privilege declares, answered a 500 or were stored as sent.
        # Each is now a 400 that says which, written down as a refusal, as
        # `upsert_role` answers a role's.
        try:
            body = await request.json()
        except ValueError:  # not JSON, or not UTF-8
            body = None
        if not isinstance(body, dict):
            await _audit("privilege_change", actor=user, subject=username,
                         outcome="error", detail={"reason": "not_a_json_object"})
            raise HTTPException(400, "Request body must be a JSON object")
        try:
            ok = auth_manager.set_privileges(username, body)
        except RoleError as exc:
            await _audit("privilege_change", actor=user, subject=username,
                         outcome="error", detail={"reason": str(exc)})
            raise HTTPException(400, str(exc))
        if not ok:
            await _audit("privilege_change", actor=user, subject=username,
                         outcome="error",
                         detail={"reason": "not_found_or_admin"})
            raise HTTPException(404, "User not found or is admin")
        # The keys the admin actually moved, and what to. `P11-08` asks for
        # privilege grants specifically; a row saying only "privileges changed"
        # cannot answer *which* grant let somebody do the thing they did.
        await _audit(
            "privilege_change", actor=user, subject=username,
            detail={"set": {k: v for k, v in (body or {}).items() if v is not None},
                    "cleared": sorted(k for k, v in (body or {}).items() if v is None)})
        return {"ok": True, "privileges": auth_manager.get_privileges(username)}

    # ---- Roles (`P11-02`) ----
    #
    # These four are the caller `P11-02`'s role layer would otherwise not have.
    # A resolution layer nothing can reach is `Law 13`'s unwired half, and
    # "hand-edit auth.json and restart" is the failure `P11-11` was filed to
    # stop. `P11-11` is the SCREEN for these; this is the API under it.
    #
    # They gate with `core.middleware.require_admin` rather than this module's
    # inline `_get_current_user(...) + is_admin(...)` pattern, on purpose.
    # `require_admin` is the one gate that knows the internal-tool loopback and
    # the person it names (`B1175`) — it was also the only one that consulted
    # an auth-off install (`B543`) until there was none (`D-2026-10-07-02` §2);
    # and `check-auth-map.py`'s rule C ratchets the count of admin decisions taken
    # some other way, which may fall and may not rise. Both reasons point the
    # same way.

    @router.get("/roles")
    async def list_roles(request: Request):
        """Every defined role, split into its privilege and limit halves."""
        require_admin(request)
        # `P12-02`. `role_limit_ranges()` rather than `LIMIT_RANGES`: the panel
        # this feeds must offer exactly the keys `roles.validate_overrides`
        # accepts, and four limits that consult the role leg on every call are
        # outside the nullable-settings table. The bounds travel with them so a
        # form can show the floor and the ceiling instead of discovering them by
        # being refused (`Law 15`).
        from src.settings import role_limit_ranges
        ranges = role_limit_ranges()
        return {"roles": auth_manager.list_roles(),
                "privilege_keys": sorted(DEFAULT_PRIVILEGES),
                # `P11-11`. What each privilege is when nothing sets it, which
                # is also its type: the Roles editor draws a switch for a
                # true/false, a number box for a count, and leaves a list
                # (allowed models) to each person's own panel.
                "privilege_defaults": {k: DEFAULT_PRIVILEGES[k]
                                       for k in sorted(DEFAULT_PRIVILEGES)},
                "limit_keys": sorted(ranges),
                "limit_ranges": {k: list(v) for k, v in sorted(ranges.items())}}

    @router.put("/roles/{name}")
    async def upsert_role(name: str, body: DefineRoleRequest, request: Request):
        """Create or replace one role. Admin only."""
        require_admin(request)
        actor = get_current_user(request)
        try:
            stored = auth_manager.define_role(name, body.overrides)
        except RoleError as exc:
            await _audit("role_define", actor=actor, subject=name,
                         outcome="error", detail={"reason": str(exc)})
            raise HTTPException(400, str(exc))
        await _audit("role_define", actor=actor, subject=stored,
                     detail={"overrides": dict(body.overrides or {})})
        return {"ok": True, "role": describe_role(stored, auth_manager.roles.get(stored))}

    @router.delete("/roles/{name}")
    async def remove_role(name: str, request: Request):
        """Delete a role and take it off every user holding it. Admin only."""
        require_admin(request)
        actor = get_current_user(request)
        if not auth_manager.delete_role(name):
            await _audit("role_delete", actor=actor, subject=name,
                         outcome="error", detail={"reason": "not_found"})
            raise HTTPException(404, "No such role")
        await _audit("role_delete", actor=actor, subject=name)
        return {"ok": True}

    @router.put("/users/{username}/role")
    async def set_user_role(username: str, body: SetUserRoleRequest, request: Request):
        """Assign a role to a user, or clear it with `role: null`. Admin only."""
        require_admin(request)
        actor = get_current_user(request)
        try:
            ok = auth_manager.set_user_role(username, body.role)
        except RoleError as exc:
            await _audit("role_change", actor=actor, subject=username,
                         outcome="error", detail={"reason": str(exc)})
            raise HTTPException(400, str(exc))
        if not ok:
            await _audit("role_change", actor=actor, subject=username,
                         outcome="error", detail={"reason": "user_not_found"})
            raise HTTPException(404, "User not found")
        await _audit("role_change", actor=actor, subject=username,
                     detail={"role": body.role})
        return {"ok": True, "username": (username or "").strip().lower(),
                "role": auth_manager.get_role(username),
                "privileges": auth_manager.get_privileges(
                    (username or "").strip().lower())}

    @router.put("/users/{username}/rename")
    def rename_user(username: str, body: RenameUserRequest, request: Request):
        require_admin(request)
        user = get_current_user(request)
        old_username = (username or "").strip().lower()
        new_username = (body.username or "").strip().lower()
        if not new_username:
            raise HTTPException(400, "Username required")
        if old_username == new_username:
            return {"ok": True, "username": new_username, "renamed_self": old_username == user}
        # `B1901`. The new name, and only it: the one the account has is not
        # asked about, so a name given before the rule can be renamed out of.
        name_error = username_error(new_username)
        if name_error:
            raise HTTPException(400, name_error)
        if old_username not in auth_manager.users:
            raise HTTPException(404, "User not found")
        if new_username in auth_manager.users:
            raise HTTPException(409, "Username already taken")
        # `B2450`: renaming into a name a deleted person's data sits under
        # would hand it all to this account.
        account_id = auth_manager.account_id(old_username)
        held = held_or_owned(new_username, auth_manager, request.app.state, for_account=account_id)
        if held:
            raise HTTPException(409, held)

        # Gate on auth first. Every mutation below is contingent on this
        # succeeding — doing it last meant a rejected rename (e.g. reserved
        # username) left file-backed owner fields already rewritten with no
        # way to roll them back.
        machine = auth_manager.machine_of(old_username)
        ok = auth_manager.rename_user(old_username, new_username, user)
        if not ok:
            raise HTTPException(400, "Cannot rename user")

        def _rollback_auth_rename() -> bool:
            # On self-rename the admin session has already moved to the new
            # username, so the rollback must authenticate as the new user.
            rollback_user = new_username if user == old_username else user
            try:
                return bool(auth_manager.rename_user(new_username, old_username, rollback_user))
            except Exception as rollback_err:
                logger.error(
                    "Failed to roll back auth rename %s -> %s after owner migration failure: %s",
                    new_username, old_username, rollback_err,
                )
                return False

        # Usernames are ownership keys for user data (`move_owner_rows`).
        try:
            move_owner_rows(old_username, new_username)
        except Exception as e:
            logger.error("Failed to rename owner references %s -> %s: %s", old_username, new_username, e)
            if not _rollback_auth_rename():
                logger.error(
                    "Auth rename %s -> %s could not be rolled back after owner migration failure",
                    old_username, new_username,
                )
            raise HTTPException(500, "Failed to rename user data")

        move_owner_files(request.app.state, old_username, new_username)
        # `B2745`. Both names, so the trail joins what each of them did.
        record_auth_event("user_rename", actor=user, subject=old_username,
                          detail={"to": new_username})
        # The old name is not handed out while anything of this person's is
        # still under it. A workstation's home and projects stay with the name
        # they were made for, so where there is one the old name is held.
        account_work.renamed(request.app.state, old_username, new_username)
        auth_manager.release_name(new_username)
        left = name_has_data(old_username, app_state=request.app.state)
        from src.workstation_client import enabled as workstation_enabled
        if workstation_enabled() and auth_manager.machine_of(new_username) != machine:
            left.append(f"the workstation home {new_username} had under this name")
        if left:
            auth_manager.hold_name(old_username, account_id=account_id, left=left)
        return {"ok": True, "username": new_username, "renamed_self": old_username == user}

    @router.put("/users/{username}/admin")
    async def set_user_admin(username: str, body: SetAdminRequest, request: Request):
        """Promote/demote a user to/from admin. Admin only.

        The last remaining admin can't be demoted (no lockout). Self-demotion
        is allowed while another admin exists; the `self` flag tells the UI to
        reload the acting user into the normal-user view.
        """
        require_admin(request)
        user = get_current_user(request)
        # `B1819`: a demotion deletes the person's API tokens, which is database
        # work, so it runs off the event loop (`B1223`).
        result = await asyncio.to_thread(auth_manager.set_admin, username, body.is_admin, user)
        if result is not SetAdminResult.OK:
            await _audit("admin_change", actor=user, subject=username,
                         outcome="error",
                         detail={"is_admin": bool(body.is_admin),
                                 "reason": result.value})
        if result is SetAdminResult.USER_NOT_FOUND:
            raise HTTPException(404, "User not found")
        if result is SetAdminResult.NOT_AUTHORIZED:
            raise HTTPException(403, "Admin only")
        if result is SetAdminResult.LAST_ADMIN:
            raise HTTPException(400, "Cannot demote the last admin")
        await _audit("admin_change", actor=user, subject=username,
                     detail={"is_admin": bool(body.is_admin)})
        target = (username or "").strip().lower()
        return {
            "ok": True,
            "is_admin": body.is_admin,
            "self": target == (user or "").strip().lower(),
        }

    @router.post("/signup-toggle", deprecated=True)
    async def toggle_signup(request: Request):
        """
        Toggle open registration on/off. Admin only.

        DEPRECATED: This endpoint uses toggle semantics which can lead to unsafe state changes.
        Use PUT /open-signup instead.

        This endpoint is kept for backward compatibility and may be removed in future versions.
        """
        require_admin(request)
        auth_manager.signup_enabled = not auth_manager.signup_enabled
        return {"ok": True, "signup_enabled": auth_manager.signup_enabled}

    @router.put("/open-signup")
    async def set_signup_enabled(body: SetOpenRegistrationRequest, request: Request):
        """Set open signup enabled state. Admin only."""
        require_admin(request)
        auth_manager.signup_enabled = body.enabled
        return {"ok": True,"signup_enabled": auth_manager.signup_enabled}

    async def _end_account(username: str, account_id, app_state) -> dict:
        """The account is closed: what runs for it stops, then everything it
        owned is erased, then whatever began in between stops too and what is
        held in memory under its names goes."""
        names = [username] + [n for n, row in auth_manager.held_names.items()
                              if account_id and row.get("id") == account_id]
        chats, tasks = await account_work.stop(app_state, names)
        report = await asyncio.to_thread(_erase_deleted, username, account_id, app_state)
        await account_work.stop(app_state, names, chats=chats, tasks=tasks)
        account_work.forget(app_state, names)
        return report

    def _erase_deleted(username: str, account_id, app_state) -> dict:
        """`B2450`. Erase what a just-deleted account owned, hold its name
        while anything is left, and write down that it happened."""
        report = erase_owner(app_state, [username], workstation_owner=username)
        # What a rename left under a name they had before was held for them;
        # it goes with them, and the name is free again.
        for name in [n for n, row in auth_manager.held_names.items()
                     if account_id and n != username and row.get("id") == account_id]:
            before = erase_owner(app_state, [name], workstation_owner=name)
            for store, n in before["erased"].items():
                report["erased"][store] = report["erased"].get(store, 0) + n
            if before["left"]:
                auth_manager.hold_name(name, account_id=account_id, left=before["left"])
            else:
                auth_manager.release_name(name)
        # `B2553`: their group memberships end, and a group they alone ran
        # is handed to its longest-standing member; the rows stay, so each
        # group page shows "Former member".
        from src.groups import forget_account
        ended = forget_account(account_id)
        if ended:
            report.setdefault("erased", {})["group memberships"] = ended
        # `B2554`: their shares, given and received, are revoked and go.
        from src.access import forget_account as forget_grants
        dropped = forget_grants(account_id)
        if dropped:
            report.setdefault("erased", {})["shares"] = dropped
        # `B2555`: their inbox and how they heard about it.
        from src.notifications import forget_account as forget_inbox
        cleared = forget_inbox(account_id)
        if cleared:
            report.setdefault("erased", {})["notifications"] = cleared
        # `B2556`: the cards they watched. What a group spent for them stays,
        # as a ledger does, and the group page names them "Former member".
        from src.boards.service import forget_watching
        stopped = forget_watching(account_id)
        if stopped:
            report.setdefault("erased", {})["board_watching"] = stopped
        # `B2560`: their own numbered series go with their templates; the
        # numbers they took in a group's or everyone's stay, as a ledger does.
        from src.template_numbers import forget_account as forget_series
        numbers = forget_series(account_id)
        if numbers:
            report.setdefault("erased", {})["template_numbers"] = numbers
        # `B2561`: the copies of their chats they shared.
        from src.chat_snapshots import forget_account as forget_copies
        copies = forget_copies(account_id)
        if copies:
            report.setdefault("erased", {})["chat_snapshots"] = copies
        # `B2568`: what they offered a group's library and is still waiting is withdrawn.
        from src.group_library import forget_account as forget_offers
        forget_offers(account_id)
        # `B2567`: goals handed to them in group spaces go back to each keeper.
        from src.apollo.group_spaces import forget_account as forget_handoffs
        forget_handoffs(account_id)
        # `B2566`: the Code projects they shared stop being shared.
        from src.code_projects import forget_account as forget_projects
        projects = forget_projects(account_id)
        if projects:
            report.setdefault("erased", {})["shared code projects"] = projects
        # `B2570`: the pairs on their workstation screen, or on others', end.
        from src.workstation_pairs import forget_account as forget_pairs
        pairs = forget_pairs(account_id)
        if pairs:
            report.setdefault("erased", {})["workstation pairs"] = pairs
        # `B2563`: the keys to labeled chats others brought them into.
        from src.chat_participants import forget_account as forget_chat_keys
        keys = forget_chat_keys(account_id)
        if keys:
            report.setdefault("erased", {})["chat keys"] = keys
        if report["left"]:
            auth_manager.hold_name(username, account_id=account_id, left=report["left"])
        auth_manager.record_deleted_account(username, account_id,
                                            erased=not report["left"], left=report["left"])
        return report

    @router.delete("/users")
    async def admin_delete_user(body: DeleteUserRequest, request: Request):
        require_admin(request)
        user = get_current_user(request)
        target = (body.username or "").strip().lower()
        account_id = auth_manager.account_id(target)

        def _invalidate_api_token_cache():
            try:
                invalidator = getattr(request.app.state, "invalidate_token_cache", None)
                if invalidator:
                    invalidator()
            except Exception:
                pass

        try:
            ok = auth_manager.delete_user(body.username, user)
        except Exception:
            # delete_user can touch ApiToken rows before a later auth-store write
            # fails. Dirty the bearer cache anyway so a partial token purge does
            # not leave already-cached tokens authenticating until restart.
            _invalidate_api_token_cache()
            raise
        if not ok:
            await _audit("user_delete", actor=user, subject=body.username,
                         outcome="error", detail={"reason": "refused"})
            raise HTTPException(400, "Cannot delete user")
        # delete_user removes the user's ApiToken rows, but the bearer-auth
        # middleware serves from an in-memory prefix->token cache that only
        # rebuilds when flagged dirty. Without this, a deleted user's already
        # cached token keeps authenticating until some other token op or a
        # restart clears the cache. Mirror what the token routes do.
        _invalidate_api_token_cache()
        # `B2450`: and everything they owned goes with them.
        report = await _end_account(target, account_id, request.app.state)
        await _audit("user_delete", actor=user, subject=body.username,
                     detail={"id": account_id, "erased": report["erased"], "left": report["left"]})
        return {"ok": True, "erased": report["erased"], "left": report["left"]}

    # ---- A person's own data (`B2450`, GDPR 15, 17 and 20) ----

    @router.get("/me/export")
    async def export_my_data(request: Request):
        """Everything of the caller's, as one zip."""
        user = get_current_user(request)
        if not user or user not in auth_manager.users:
            raise HTTPException(401, "Sign in first")
        if not request_is_a_person(request):
            raise HTTPException(403, only_a_person_can("download everything of theirs"))
        result = await asyncio.to_thread(export_owner, request.app.state, user,
                                         auth_manager=auth_manager)
        await _audit("data_export", actor=user, subject=user,
                     detail={"counts": result["manifest"]["counts"]})
        return FileResponse(result["path"], media_type="application/zip",
                            filename=result["filename"],
                            background=BackgroundTask(os.remove, result["path"]))

    @router.post("/me/delete")
    async def delete_my_account(body: DeleteOwnAccountRequest, request: Request):
        """Close the caller's own account and erase everything of theirs. The
        password is asked again; the last admin can't close theirs."""
        user = get_current_user(request)
        if not user or user not in auth_manager.users:
            raise HTTPException(401, "Sign in first")
        if not request_is_a_person(request):
            raise HTTPException(403, only_a_person_can("close their own account"))
        ok = await asyncio.to_thread(auth_manager.verify_password, user, body.password or "")
        if not ok:
            await _audit("user_delete", actor=user, subject=user, outcome="error",
                         detail={"via": "self", "reason": "bad_password"})
            raise HTTPException(403, "That password isn't right")
        account_id = auth_manager.account_id(user)
        result = await asyncio.to_thread(auth_manager.close_own_account, user)
        if result == "last_admin":
            raise HTTPException(400, "You're the last admin. Make someone else an admin first.")
        if result != "ok":
            raise HTTPException(500, "Couldn't close the account")
        invalidator = getattr(request.app.state, "invalidate_token_cache", None)
        if callable(invalidator):
            invalidator()
        report = await _end_account(user, account_id, request.app.state)
        await _audit("user_delete", actor=user, subject=user,
                     detail={"via": "self", "id": account_id, "erased": report["erased"],
                             "left": report["left"]})
        return {"ok": True, "erased": report["erased"], "left": report["left"]}

    @router.get("/held-names")
    async def list_held_names(request: Request):
        """Names a deleted account's data still sits under, and every deleted
        account with whether its data is gone. Admin only. `account` is the
        name of the person a held name's data belongs to, when their account is
        still here: they were renamed, and what stayed behind is theirs."""
        require_admin(request)
        return {"held": {name: {**row, "account": auth_manager.username_for_id(row.get("id"))}
                         for name, row in auth_manager.held_names.items()},
                "deleted": auth_manager.deleted_accounts}

    @router.post("/held-names/{username}/erase")
    async def erase_held_name(username: str, request: Request):
        """Erase what is still filed under a name no account has, and free the
        name when nothing is left. Also reaches data from accounts deleted
        before deletion erased it. Admin only."""
        require_admin(request)
        actor = get_current_user(request)
        name = (username or "").strip().lower()
        if name in auth_manager.users:
            raise HTTPException(409, "An account has that name. Delete the account instead.")
        held = auth_manager.held_names.get(name) or {}
        living = auth_manager.username_for_id(held.get("id"))
        if living:
            raise HTTPException(409, f"What is kept under {name} belongs to {living}, who had that name "
                                     f"before. It is erased when {living}'s account is removed.")
        report = await asyncio.to_thread(erase_owner, request.app.state, [name],
                                         workstation_owner=name)
        account_work.forget(request.app.state, [name])
        if not report["left"]:
            auth_manager.release_name(name)
            auth_manager.record_deleted_account(name, held.get("id"), erased=True, left=[])
        else:
            auth_manager.hold_name(name, account_id=held.get("id"), left=report["left"])
        await _audit("data_erase", actor=actor, subject=name,
                     detail={"erased": report["erased"], "left": report["left"]})
        return {"ok": True, "erased": report["erased"], "left": report["left"],
                "released": not report["left"]}

    # ---- Retired copies (`B2453`) ----

    def _data_dir() -> str:
        return os.path.dirname(auth_manager.auth_path) or "."

    @router.get("/retired")
    async def list_retired_copies(request: Request):
        """What a migration set aside before it changed a store. Admin only."""
        require_admin(request)
        from src.retired_stores import list_retired
        return {"retired": await asyncio.to_thread(list_retired, _data_dir())}

    @router.delete("/retired/{name}")
    async def purge_retired_copy(name: str, request: Request):
        """Delete one retired copy for good. Nothing else ever does. Admin only."""
        require_admin(request)
        actor = get_current_user(request)
        if not request_is_a_person(request):
            raise HTTPException(403, only_a_person_can("purge a retired copy"))
        from src.retired_stores import purge_retired
        if not await asyncio.to_thread(purge_retired, _data_dir(), name):
            raise HTTPException(404, "No retired copy by that name")
        await _audit("retired_purge", actor=actor, subject=name, detail={})
        return {"ok": True}

    # ---- Keys (`B2454`) ----

    @router.get("/keys")
    async def key_status(request: Request):
        """Whether a key rotation was left open, how saved secrets are sealed
        (`B2626`). Admin only. The count reads the database, so off the loop."""
        require_admin(request)
        from src.key_rotation import status
        return await asyncio.to_thread(status, _data_dir())

    @router.post("/keys/rotate")
    async def rotate_keys(body: RotateKeysRequest, request: Request):
        """Seal every saved secret again under a new key and retire the old
        key. The admin's password is asked again. Admin only, and a person."""
        require_admin(request)
        actor = get_current_user(request)
        if not request_is_a_person(request):
            raise HTTPException(403, only_a_person_can("rotate the instance's keys"))
        if body.which not in ("data", "webhook", "both"):
            raise HTTPException(400, "Say which key: data, webhook or both")
        if not await asyncio.to_thread(auth_manager.verify_password, actor, body.password or ""):
            await _audit("key_rotate", actor=actor, outcome="error", detail={"reason": "bad_password"})
            raise HTTPException(403, "That password isn't right")
        from src.key_rotation import RotationBusy, rotate_app_key, rotate_webhook_key
        report: dict = {}
        try:
            if body.which in ("data", "both"):
                report["data"] = await asyncio.to_thread(rotate_app_key, _data_dir())
            if body.which in ("webhook", "both"):
                report["webhook"] = await asyncio.to_thread(rotate_webhook_key, _data_dir())
        except RotationBusy as e:
            raise HTTPException(409, str(e))
        except Exception as e:  # noqa: BLE001 — logged and audited; both keys still work
            logger.exception("Key rotation failed")
            await _audit("key_rotate", actor=actor, outcome="error",
                         detail={"which": body.which, "error": e.__class__.__name__})
            raise HTTPException(500, "The rotation stopped part way. Both keys still "
                                     "open everything; rotate again to finish.")
        if (report.get("data") or {}).get("finished"):
            # The mail tools run in their own process, which loaded the old key.
            from src.tool_utils import get_mcp_manager
            manager = get_mcp_manager()
            if manager is not None and "email" in getattr(manager, "_sessions", {}):
                try:
                    await manager._reconnect_builtin("email")
                except Exception as e:  # noqa: BLE001 — reconnects on its next failed call
                    logger.warning("Mail tools not restarted after the key rotation: %s", e)
        await _audit("key_rotate", actor=actor,
                     detail={"which": body.which,
                             "retired": [r.get("retired") for r in report.values()],
                             "finished": all(r.get("ok") for r in report.values())})
        return report

    # ------------------------------------------------------------------
    # `B2456`: single sign-on, OIDC and SAML, off until an admin turns it on
    # ------------------------------------------------------------------

    def _sso_signed_in(username: str, request: Request, cfg: dict, kind: str) -> Response:
        token = auth_manager.create_session_trusted(username)
        if not token:
            return _sso_refusal("Pantheon couldn't start a session for this account.")
        response = RedirectResponse(f"{cfg['public_url']}/", status_code=303)
        response.set_cookie(key=SESSION_COOKIE, value=token, httponly=True, samesite="lax",
                            secure=_secure_cookie(request), path="/", max_age=TOKEN_TTL)
        response.delete_cookie(sso.BIND_COOKIE, path="/api/auth/sso")
        return response

    def _sso_begin(kind: str, request: Request, link: bool) -> Response:
        cfg = sso.config(auth_manager)
        if not sso.kind_on(cfg, kind):
            raise HTTPException(404, "Single sign-on isn't turned on here")
        if not _login_limiter.check(request.client.host):
            raise HTTPException(429, "Too many requests — try again later")
        link_uid = None
        if link:
            # A change made by following a link, so asked as a change is.
            if sent_from_another_origin("POST", request.headers, ()):
                raise HTTPException(403, "Link your account from Settings, Account.")
            user = _get_current_user(request)
            if not user:
                raise HTTPException(401, "Sign in first to link your account")
            link_uid = auth_manager.account_id(user)
        try:
            state, url = (sso.oidc_start if kind == "oidc" else sso.saml_start)(cfg, link_uid=link_uid)
        except sso.SSOError as e:
            return _sso_refusal(str(e), 502)
        response = RedirectResponse(url, status_code=303)
        # SAML answers with a cross-site POST, which only a SameSite=None
        # cookie rides along on; `validate` keeps the address https for that.
        same_site = "none" if kind == "saml" and sso.secure_base(cfg) else "lax"
        response.set_cookie(key=sso.BIND_COOKIE, value=sso.bind_value(state), httponly=True,
                            samesite=same_site, secure=sso.secure_base(cfg) or _secure_cookie(request),
                            path="/api/auth/sso", max_age=sso.PENDING_TTL)
        return response

    async def _sso_complete(kind: str, request: Request, state: str, finish) -> Response:
        cfg = sso.config(auth_manager)
        if not sso.kind_on(cfg, kind):
            raise HTTPException(404, "Single sign-on isn't turned on here")
        if not _login_limiter.check(request.client.host):
            raise HTTPException(429, "Too many requests — try again later")
        try:
            sso.check_binding(state, request.cookies.get(sso.BIND_COOKIE))
            entry = sso.take_pending(state, kind)
            subject, claims = await asyncio.to_thread(finish, cfg, entry)
            if entry.get("link_uid"):
                user = auth_manager.username_for_id(entry["link_uid"])
                if not user:
                    raise sso.SSOError("The account this was linking to is gone.")
                sso.link(auth_manager, user, subject)
                await _audit("sso_link", actor=user, detail={"kind": kind})
                return RedirectResponse(f"{cfg['public_url']}/?sso=linked", status_code=303)
            username, made = await asyncio.to_thread(sso.resolve, auth_manager, cfg, subject, claims, kind,
                                                      request.app.state)
        except sso.SSOError as e:
            await _audit("login", outcome="error", detail={"via": kind, "reason": str(e)[:120]})
            return _sso_refusal(str(e))
        if made:
            _make_their_workspace(username, auth_manager)
            await _audit("user_create", actor=username, subject=username, detail={"via": kind})
        # `B2552`: names and work email from the organization, locked here.
        filled = await asyncio.to_thread(sso.fill_profile, auth_manager, username, claims, kind)
        if filled:
            await _audit("profile_update", actor=username, subject=username,
                         detail={"fields": filled, "via": kind})
        await _audit("login", actor=username, detail={"via": kind})
        return _sso_signed_in(username, request, cfg, kind)

    @router.get("/sso/oidc/start")
    async def sso_oidc_start(request: Request, link: int = 0):
        """Send the browser to the OIDC provider. Exempt: a sign-in door."""
        return await asyncio.to_thread(_sso_begin, "oidc", request, bool(link))

    @router.get("/sso/oidc/callback")
    async def sso_oidc_callback(request: Request, state: str = "", code: str = "", error: str = ""):
        """The OIDC provider's answer. Exempt: a sign-in door."""
        if error or not code:
            return _sso_refusal("The identity provider didn't sign you in.")
        return await _sso_complete("oidc", request, state,
                                   lambda cfg, entry: sso.oidc_finish(cfg, entry, code))

    @router.get("/sso/saml/start")
    async def sso_saml_start(request: Request, link: int = 0):
        """Send the browser to the SAML IdP. Exempt: a sign-in door."""
        return await asyncio.to_thread(_sso_begin, "saml", request, bool(link))

    @router.post("/sso/saml/acs")
    async def sso_saml_acs(request: Request):
        """The SAML IdP's answer, posted by the browser. Exempt: a sign-in door."""
        form = await request.form()
        state = str(form.get("RelayState") or "")
        response_b64 = str(form.get("SAMLResponse") or "")
        return await _sso_complete("saml", request, state,
                                   lambda cfg, entry: sso.saml_finish(cfg, entry, response_b64))

    @router.get("/sso/saml/metadata")
    async def sso_saml_metadata(request: Request):
        """This server's SAML metadata, for the IdP. Exempt: public by nature."""
        cfg = sso.config(auth_manager)
        if not sso.kind_on(cfg, "saml"):
            raise HTTPException(404, "SAML isn't turned on here")
        return Response(sso.saml_metadata(cfg), media_type="application/samlmetadata+xml")

    @router.get("/sso")
    async def get_sso_config(request: Request):
        """The single sign-on set-up, client secret shown only as set. Admin only."""
        require_admin(request)
        return sso.public_view(sso.config(auth_manager))

    @router.put("/sso")
    async def set_sso_config(body: SSOConfigRequest, request: Request):
        """Set up single sign-on. Admin only, a person, password asked again."""
        require_admin(request)
        actor = get_current_user(request)
        if not request_is_a_person(request):
            raise HTTPException(403, only_a_person_can("change single sign-on"))
        if not await asyncio.to_thread(auth_manager.verify_password, actor, body.password or ""):
            await _audit("sso_config", actor=actor, outcome="error", detail={"reason": "bad_password"})
            raise HTTPException(403, "That password isn't right")
        try:
            new = sso.validate(body.config, sso.config(auth_manager))
        except sso.SSOError as e:
            raise HTTPException(400, str(e))
        with auth_manager._config_lock:
            auth_manager._config["sso"] = new
            auth_manager._save()
        await _audit("sso_config", actor=actor,
                     detail={"enabled": new["enabled"], "oidc": new["oidc"]["enabled"],
                             "saml": new["saml"]["enabled"], "auto_create": new["auto_create"],
                             "trust_idp_mfa": new["trust_idp_mfa"]})
        return sso.public_view(new)

    @router.get("/sso/links")
    async def my_sso_links(request: Request):
        """Which sign-ins are linked to the caller's account, and what is on offer."""
        user = _get_current_user(request)
        if not user:
            raise HTTPException(401, "Not authenticated")
        cfg = sso.config(auth_manager)
        return {"linked": sso.linked_kinds(auth_manager, user), "providers": sso.providers(cfg)}

    @router.delete("/sso/links/{kind}")
    async def unlink_my_sso(kind: str, request: Request):
        """Unlink one kind of sign-in from the caller's own account."""
        user = _get_current_user(request)
        if not user:
            raise HTTPException(401, "Not authenticated")
        if kind not in ("oidc", "saml"):
            raise HTTPException(400, "Say oidc or saml")
        n = sso.unlink(auth_manager, user, kind)
        await _audit("sso_unlink", actor=user, detail={"kind": kind, "removed": n})
        return {"ok": True, "removed": n}

    @router.get("/require-2fa")
    async def get_require_2fa(request: Request):
        """`B2455`. Whether a second factor is required, and who has none yet.
        Admin only."""
        require_admin(request)
        missing = sorted(n for n, rec in auth_manager.users.items() if not rec.get("totp_enabled"))
        return {"enabled": auth_manager.require_2fa, "without_2fa": missing}

    @router.put("/require-2fa")
    async def set_require_2fa(body: RequireTwoFactorRequest, request: Request):
        """`B2455`. Require a second factor for everyone, or stop requiring it.
        Admin only, a person, password asked again. Turning it on needs the
        admin's own second factor first, and ends the sessions of everyone
        without one, who set theirs up at their next sign-in."""
        require_admin(request)
        actor = get_current_user(request)
        if not request_is_a_person(request):
            raise HTTPException(403, only_a_person_can("change whether two-factor is required"))
        if not await asyncio.to_thread(auth_manager.verify_password, actor, body.password or ""):
            await _audit("require_2fa", actor=actor, outcome="error", detail={"reason": "bad_password"})
            raise HTTPException(403, "That password isn't right")
        if body.enabled and not auth_manager.totp_enabled(actor):
            raise HTTPException(409, "Set up two-factor on your own account first, under "
                                     "Settings > Account, so turning this on can't lock you out.")
        ended = 0
        auth_manager.require_2fa = body.enabled
        if body.enabled:
            ended = await asyncio.to_thread(auth_manager.revoke_sessions_without_2fa)
        await _audit("require_2fa", actor=actor,
                     detail={"enabled": body.enabled, "sessions_ended": ended})
        return {"ok": True, "enabled": auth_manager.require_2fa, "sessions_ended": ended}

    @router.put("/session-idle")
    async def set_session_idle(body: SessionIdleRequest, request: Request):
        """`B2740`. How long a browser may sit untouched before it is signed
        out: 0 for no limit, else 5 minutes to the seven days a session lasts
        at most. Admin only, a person, password asked again. Read it from
        `/api/auth/policy`."""
        require_admin(request)
        actor = get_current_user(request)
        if not request_is_a_person(request):
            raise HTTPException(403, only_a_person_can("change when idle people are signed out"))
        if not await asyncio.to_thread(auth_manager.verify_password, actor, body.password or ""):
            await _audit("session_idle", actor=actor, outcome="error", detail={"reason": "bad_password"})
            raise HTTPException(403, "That password isn't right")
        was = auth_manager.session_idle_minutes
        try:
            auth_manager.session_idle_minutes = body.minutes
        except ValueError as e:
            raise HTTPException(400, str(e))
        await _audit("session_idle", actor=actor, detail={"from": was, "to": body.minutes})
        return {"ok": True, "minutes": auth_manager.session_idle_minutes}

    @router.post("/activity")
    async def person_is_here(request: Request):
        """`B2740`. The page says its person pressed, clicked or tapped, so
        their session isn't idle. Nothing else counts: a tab left open keeps
        polling, and a poll is not a person. Answers how long is left."""
        left = await asyncio.to_thread(auth_manager.touch_session,
                                       request.cookies.get(SESSION_COOKIE))
        if left is None:
            raise HTTPException(401, "Not authenticated")
        return {"ok": True, "idle_seconds": left}

    @router.post("/sessions/revoke-all")
    async def sign_everyone_out(request: Request):
        """Sign every browser out but the caller's. Admin only, and a person."""
        require_admin(request)
        actor = get_current_user(request)
        if not request_is_a_person(request):
            raise HTTPException(403, only_a_person_can("sign everyone out"))
        n = auth_manager.revoke_all_sessions(except_token=request.cookies.get(SESSION_COOKIE))
        await _audit("sessions_revoke_all", actor=actor, detail={"revoked": n})
        return {"ok": True, "revoked": n}

    # ---- Feature visibility (admin-managed) ----

    @router.get("/features")
    async def get_features():
        """Public: returns which UI features are enabled."""
        return _load_features()

    @router.post("/features")
    async def set_features(request: Request):
        """Whoever runs the instance (`require_operator`, `B683`): update feature toggles."""
        require_operator(request)
        body = await request.json()
        current = _load_features()
        for key in current:
            if key in body and isinstance(body[key], bool):
                current[key] = body[key]
        _save_features(current)
        return current

    # ---- App settings (admin-managed) ----

    @router.get("/settings")
    async def get_settings(request: Request):
        """Returns app settings. Admins get the full set; non-admins get
        a scrubbed copy with secret keys blanked. The frontend uses this
        for keybinds + TTS prefs, so it stays callable without admin.

        A caller with no session is answered, and told nothing: the sign-in page
        asks only once it has signed in, and what is configured here is not a
        stranger's to read."""
        user = _get_current_user(request)
        if not user:
            return {}
        # `P20-02`. `for_browser`, not the generic view: `workstation_token` is
        # written from a browser and never read back into one, an admin's
        # included (`WITHHELD_SETTING_KEYS`). Left out rather than masked, so a
        # page that posts back what it was given cannot blank the real value.
        settings = _settings_for_browser(_load_settings())
        if user and auth_manager.is_admin(user):
            return settings
        return scrub_settings(settings)

    @router.post("/networks/check")
    async def check_networks(request: Request):
        """Whoever runs the instance (`require_operator`, `B683`): validate a proposed `networks` value and say what it claims.

        `P17-09`. One endpoint answering both questions the panel has, because
        both are answered by the same Python and a JavaScript copy of CIDR
        matching would be the rule living in two places (`Law 13`). Nothing is
        saved here — the panel asks about what is on screen, before the operator
        commits to it.
        """
        require_operator(request)
        body = await request.json()
        value = body.get("networks", [])
        probe = str(body.get("probe") or "").strip()
        from src.networks import matches_for, validate_networks
        return {
            "problems": validate_networks(value),
            "probe": probe,
            "matched": matches_for(value, probe) if probe else None,
        }

    @router.get("/networks/agent")
    async def network_agent_health(request: Request):
        """Whoever runs the instance (`require_operator`, `B683`): is the network agent there, and is it the agent?

        `P17-01`. A 200 from the configured address is not enough — the most
        likely other listener on a LAN port is a router's admin page, and
        reporting that as a healthy agent sends the operator hunting the wrong
        fault. `netagent_client.health()` checks the name.
        """
        require_operator(request)
        from src import netagent_client
        if not netagent_client.configured():
            return {"configured": False, "reachable": False,
                    "detail": "No agent address and credential are set."}
        verdict = await netagent_client.health()
        verdict["configured"] = True
        return verdict

    @router.get("/networks/guard")
    async def host_guard_rules(request: Request):
        """Whoever runs the instance (`require_operator`, `B683`): the agent's permanent list, read-only.

        `P17-11`. A boundary nobody can read is a boundary nobody can check, and
        showing it beside the editable list is the clearest way to say that only
        one of the two can be edited. Fetched from the agent when one is
        configured, so what is displayed is what that agent will actually apply —
        falling back to this build's copy when it is not, rather than showing
        nothing and letting the page imply there is no boundary.
        """
        require_operator(request)
        from src import netagent_client
        if netagent_client.configured():
            answer = await netagent_client.call("guard")
            if isinstance(answer.get("rules"), list):
                answer["source"] = "the configured agent"
                return answer
        from netagent import guard
        rules = guard.rules()
        return {"rules": rules, "count": len(rules),
                "source": "this build (no agent configured)"}

    @router.get("/networks/devices")
    async def network_devices(request: Request):
        """Whoever runs the instance (`require_operator`, `B683`): the device inventory, refreshed from the agent if it is up.

        `P17-04`. The agent observes and this remembers, so a refresh is a merge
        rather than a replacement — a device that has gone quiet keeps its record
        and its name, because *"where is the printer"* has an answer even on a
        day the printer has not spoken.
        """
        require_operator(request)
        from src import device_inventory, netagent_client

        refreshed = None
        if netagent_client.configured():
            answer = await netagent_client.call("neighbours")
            rows = answer.get("neighbours") if isinstance(answer, dict) else None
            if isinstance(rows, list):
                refreshed = device_inventory.observe(rows)
            elif answer.get("error"):
                refreshed = {"error": answer["error"]}
        try:
            state = device_inventory.inventory()
        except device_inventory.DeviceStoreUnreadable as e:
            raise HTTPException(500, str(e))
        state["refreshed"] = refreshed
        return state

    @router.post("/networks/devices/name")
    async def name_network_device(request: Request):
        """Whoever runs the instance (`require_operator`, `B683`): give a device a name that survives a DHCP reshuffle.

        It is hung on the MAC, which is the identity, so it survives by
        construction rather than by anybody remembering to move it.
        """
        require_operator(request)
        body = await request.json()
        from src import device_inventory
        mac = str(body.get("mac") or "")
        if not device_inventory.rename(mac, str(body.get("name") or "")):
            raise HTTPException(400, f"{mac!r} is not a MAC address")
        return {"ok": True}

    @router.get("/settings/flag-sources")
    async def settings_flag_sources(request: Request):
        """Whoever runs the instance (`require_operator`, `B683`): which layer answers each tri-state env-backed flag.

        `B95`. `metrics_enabled`, `searxng_widen_engines` and
        `allow_model_download` ship `None` so a stored `False` can mean *no*
        rather than *unset* (`B90`, `D-2026-09-15-01`). A two-state checkbox
        cannot express that, and one that wrote `false` on first paint would
        manufacture for every operator who opens the panel exactly the choice
        `B90` was filed to stop. The panel needs three states and it needs to
        know what *unset* currently resolves to on this host — a compose file
        forwarding `${PANTHEON_ALLOW_MODEL_DOWNLOAD:-0}` makes "unset" a
        different sentence from "unset with nothing underneath".

        The operator tier (`B683`) for the same reason the full settings read is: it reports
        what the process environment says, which is deployment configuration.
        """
        require_operator(request)
        from src.settings import env_backed_flag_report
        return {"flags": env_backed_flag_report()}

    @router.get("/settings/ranges")
    async def settings_ranges(request: Request):
        """Whoever runs the instance (`require_operator`, `B683`): the range each whole-number setting is held to.

        `B1539`. The bounds travel to the panel rather than being typed into
        it a second time, so a field can say its floor and ceiling before a
        save is clamped (`Law 15`) and cannot disagree with the route that
        clamps (`Law 7`) — `GET /roles`' `limit_ranges` (`P12-02`) for the
        instance settings. `unset_by_null` names the ones a blank leaves
        unset. The operator tier (`B683`); writing these settings stays the admin's.
        """
        require_operator(request)
        from src.settings import INT_SETTINGS_UNSET_BY_NULL
        return {"ranges": {k: list(v) for k, v in sorted(int_setting_ranges().items())},
                "unset_by_null": sorted(INT_SETTINGS_UNSET_BY_NULL)}

    @router.get("/settings/limit-sources")
    async def settings_limit_sources(request: Request):
        """Whoever runs the instance (`require_operator`, `B683`): every instance-wide limit, now.

        `B2514`, re-opening `P12-07` (`D-2026-10-17-02` §5's own condition: a
        second account exists). One row per `LIMIT_RANGES` key — the stored
        value, the effective value, the layer that decided it (`setting`, `env`
        with the variable's name, or `default`), the floor and ceiling — so the
        Limits card in Settings → System can say which number is in force and
        why, which `resolve_limit` has always computed and nothing rendered.

        The rows are built by `src.limit_panel`, which asks the resolvers the
        enforcing code asks. The three sign-in throttles are this function's
        locals, so they are handed in: the card shows the limiter's own answer,
        not a second resolution beside it. Writing stays the admin's, through
        `POST /api/auth/settings` below; this is the operator tier for the same
        reason `/settings/flag-sources` is — it reports the deploy environment.
        """
        require_operator(request)
        from src.limit_panel import limit_panel_report
        return limit_panel_report(
            auth_limiters=(_login_limiter, _signup_limiter, _setup_limiter))

    @router.post("/settings")
    async def set_settings(request: Request):
        """Admin only: update app settings."""
        require_admin(request)
        body = await request.json()
        # A COPY. `load_settings()` hands back its two-second cache itself, and
        # this loop assigns into it key by key before a later key can be
        # refused — so until `P20-02` a 400 left the keys before the refused
        # one applied in-process, and the next save inside the cache window
        # wrote them to disk. Measured: `{"workstation_enabled": true,
        # "workstation_url": "http://ws/v1/x"}` answered 400 and
        # `get_setting("workstation_enabled")` then said True. A refusal
        # refuses the whole request.
        current = _load_settings()
        # Per-key validation for numeric settings: coerce to int and clamp to a
        # sane range so a bad value can't disable the agent or let it run away.
        #
        # `B931` moved the table to `src.settings.int_setting_ranges`, with the
        # reason for every bound beside it: `manage_settings` writes the same
        # store and has to hold these numbers to the same ranges, and a table
        # only this route could read was a rule only this door kept. The name
        # below is unchanged, so the validation under it reads as it did.
        _INT_RANGES = int_setting_ranges()
        # Per-key validation for settings whose values are a closed set. A
        # security setting must not be *quietly* rejected: `coerce_trust_rung`
        # deliberately falls back to the default rather than the strictest rung,
        # so an unrecognised value stored here would hand the operator less
        # protection than they asked for while answering 200 and echoing their
        # typo back. Refutation reproduced exactly that with `ask_every_tim`,
        # `Ask every time` and `ask-every-time`. Reject at the door instead.
        from routes.image_proxy_routes import VALID_MODES as _IMAGE_MODES
        _ENUMS = {
            "trust_rung": tuple(rung.value for rung in TrustRung),
            # `B1718`. How long a silence ends a voice chat turn; the three
            # `static/js/voiceCapture.js` `PAUSES` knows.
            "voice_chat_pause": ("short", "normal", "relaxed"),
            # `B2515`. What happens to images nobody here wrote; the three
            # modes `routes/image_proxy_routes.py` reads. Any other word was
            # stored and then read as `ask`, a 200 for a setting that did
            # nothing.
            "remote_images": _IMAGE_MODES,
            # `B2598`. Which alerts open an Apollo goal (`src/telemetry_alerts.GOAL_MODES`).
            "server_alert_goals": ("off", "critical", "warning"),
        }
        # `P12-01` / `P12-05b`. The eighteen numeric limits, whose shipped value
        # is `None` — the third value an integer needs so the flat merged dict
        # can hold *nothing is stored here* apart from *an operator typed this*
        # (`B90`, applied to numbers). `null` is therefore a legal value and
        # means "let the environment or the built-in default answer"; anything
        # else must be an integer, and is clamped here so the STORED value and
        # the EFFECTIVE value are the same number — the reasoning
        # `otlp_interval_seconds` and `index_max_file_mb` already carry.
        #
        # **The floor is 1 on every one of them, and it is deliberate.** A byte
        # cap of 0 rejects every upload while reading as a configured limit, and
        # `FORBIDDEN.md` Part 2 keeps the auth rate limiters as a control that
        # never lifts: there must be no value here meaning *off*. The ceilings
        # are sanity rather than policy — a terabyte cap and a day-long throttle
        # window are past the point where the number is a decision rather than a
        # typo.
        # `P11-02` moved the table to `src.settings.LIMIT_RANGES`: a role is a
        # named set of overrides and has to refuse exactly the keys this route
        # refuses, and two lists answering "which settings keys are limits" is
        # the fork `Law 14` exists to stop. The name below is unchanged, so the
        # validation under it reads as it did.
        _NULLABLE_INT_RANGES = LIMIT_RANGES
        # Settings whose value must be a map of strings. `otlp_headers` given a
        # list is *ignored* by the exporter rather than refused, which is the
        # same defect as the enum above wearing different clothes: a 200, the
        # operator's value echoed back, and a collector that never gets an auth
        # header. (`P16-19`)
        _STRING_MAPS = ("otlp_headers", "otlp_resource_attributes")
        from src.workstation_access import (
            SETTING_KEYS as _WORKSTATION_KEYS,
            validate_setting as _validate_workstation_setting,
        )
        for key in DEFAULT_SETTINGS:
            if key in RETIRED_SETTING_KEYS:
                continue
            if key not in body:
                continue
            val = body[key]
            if key in _ENUMS:
                if not isinstance(val, str) or val.strip().casefold() not in _ENUMS[key]:
                    raise HTTPException(
                        400,
                        f"{key} must be one of: {', '.join(_ENUMS[key])}",
                    )
                val = val.strip().casefold()
            if key in _INT_RANGES:
                try:
                    val = clamp_int_setting(key, val, _INT_RANGES)
                except (TypeError, ValueError):
                    raise HTTPException(400, f"{key} must be an integer")
            if key in _NULLABLE_INT_RANGES:
                # `B1027`. The rule — blank or null unsets, a boolean is
                # refused, an integer is held to the range — is
                # `src.settings.clamp_limit_setting` now, so the agent's
                # `manage_settings` stores what this route stores.
                try:
                    val = clamp_limit_setting(key, val)
                except ValueError as exc:
                    raise HTTPException(400, str(exc))
            if key == "netagent_url" and str(val or "").strip():
                # `P17-01`. Same reasoning as the `networks` block below, and
                # `P17-09`'s lesson applied before it can happen again: this
                # route accepts the key only because the loop iterates
                # `DEFAULT_SETTINGS`, so an unparseable address would be stored
                # and then rejected silently by `agent_base()` on every call —
                # leaving the operator with a configured-looking agent that never
                # answers and nothing saying why. Empty stays legal; empty is
                # "no agent", which is the shipped state.
                from src.netagent_client import parse_agent_base
                if not parse_agent_base(val):
                    raise HTTPException(
                        400,
                        "netagent_url must be a plain http(s) origin such as "
                        "http://127.0.0.1:7010 — no path, no query string, and "
                        "no credentials in the URL.")
            if key in _WORKSTATION_KEYS:
                # `P20-02`. Every workstation key, refused at the door rather
                # than stored and ignored — `netagent_url`'s reasoning above,
                # applied to seven keys at once. The rules live beside the
                # client that reads the values (`src/workstation_access.py`),
                # so the check and the reader cannot drift (`Law 13`); a bad
                # address, a non-boolean switch, a backend or network mode the
                # protocol does not name, and a token that could not travel in
                # a header are each a sentence here instead of a 200.
                try:
                    val = _validate_workstation_setting(key, val)
                except ValueError as exc:
                    raise HTTPException(400, str(exc))
            if key == "code_complete_default":
                # `B2336`. The Code window's Tab completions for anyone with no
                # model of their own: a shared endpoint and a model, or empty.
                from src.code_assist import checked_default
                try:
                    val = await asyncio.to_thread(checked_default, val)
                except ValueError as exc:
                    raise HTTPException(400, str(exc))
            if key == "research_academic_sources":
                # `DR-2`. Each name is a third party a research run may then
                # reach (`Law 16`), so an unknown one is refused, not stored.
                from src.research_retrieval import ACADEMIC_SOURCES
                if isinstance(val, str):
                    val = [v.strip() for v in val.split(",") if v.strip()]
                if not isinstance(val, list) or any(v not in ACADEMIC_SOURCES for v in val):
                    raise HTTPException(
                        400, f"research_academic_sources lists any of: {', '.join(ACADEMIC_SOURCES)}")
                val = [v for v in ACADEMIC_SOURCES if v in val]
            if key == "research_parallel":
                # `DR-3`. Off, Auto or a team size the run knows; anything
                # else is refused, not stored and read as Off.
                from src.research_workers import check as _check_parallel
                try:
                    val = _check_parallel(val)
                except ValueError as exc:
                    raise HTTPException(400, str(exc))
            if key == "github_token":
                # `B927`. Written from the GitHub token panel in MCP &
                # Integrations. It travels in an `Authorization` header, so a
                # value that could not (a newline, a space) is refused here
                # rather than stored and answered with a 401 on every import.
                # Empty removes it, and the importer falls back to
                # `PANTHEON_GITHUB_TOKEN`.
                if not isinstance(val, str):
                    raise HTTPException(400, "github_token is text, or empty to remove it.")
                val = val.strip()
                if len(val) > 255 or any(c.isspace() or not c.isprintable() for c in val):
                    raise HTTPException(
                        400,
                        "That is not a GitHub token: a token is one word of visible "
                        "characters, at most 255 of them (ghp_…, github_pat_…).")
            if key == "eval_suites":
                # `B490`. Written from Diagnostics → Evals. `load_suites` drops
                # an entry with no name and anything that is not a list, so a
                # malformed save would answer 200 and then show no suite — the
                # `P17-09` shape. The suites' own content (checks, run ids) is
                # judged by `validate_suite` and shown beside each suite, where
                # a typo is one line to fix rather than a refused save.
                if not isinstance(val, list) or not all(isinstance(x, dict) for x in val):
                    raise HTTPException(400, "eval_suites is a list of suites, each an object.")
                names = [str(x.get("name") or "").strip() for x in val]
                if not all(names):
                    raise HTTPException(400, "Every eval suite needs a name.")
                dupes = sorted({n for n in names if names.count(n) > 1})
                if dupes:
                    raise HTTPException(400, f"Two eval suites are called {dupes[0]!r}; "
                                             "a suite is run by its name, so names are unique.")
            if key in ("host_exec_denylist", "host_exec_allowlist"):
                # `P17-09`'s lesson a third time: a list stored and then silently
                # ignored is worse than a refusal, because the operator believes
                # they set a rule and the rule is not there.
                from src.host_exec_policy import validate as _validate_host_lists
                _problems = _validate_host_lists(val, key=key)
                if _problems:
                    raise HTTPException(400, " ".join(_problems))
            if key == "networks":
                # `P17-09`. `src/networks.py` is enforcing — it is consulted
                # inside `check_outbound_url` and `outbound_fetch` before DNS —
                # and until now this route accepted it with no validation at all,
                # purely because the loop iterates `DEFAULT_SETTINGS`. An
                # unparseable CIDR was stored, then dropped by `Network.__init__`
                # with a `logger.warning`, and the operator got a 200 with their
                # own text echoed back and a network that classifies nothing.
                # Same defect as `B63`'s compose warning and `P16-19`'s
                # unparseable OTLP endpoint: accepted, logged, and silently inert.
                #
                # The validator lives in `src/networks.py` beside the loader, so
                # the rule and the thing it describes cannot drift (`Law 13`).
                from src.networks import validate_networks
                problems = validate_networks(val)
                if problems:
                    raise HTTPException(400, "networks: " + " ".join(problems))
                from src.zones import tidy
                val = tidy(json.loads(val) if isinstance(val, str) else val)
            if key in ENV_BACKED_FLAGS:
                # `B95`. The tri-state, refused at the door rather than stored
                # and silently misread. `null` is *unset* — let the environment
                # or the default answer — and `true`/`false` are the operator's
                # own yes and no. A string in this slot is judged by
                # `env_flags.env_truthy` downstream, so `"maybe"` would store
                # cleanly, read as unset, and leave the panel showing a choice
                # that is not being honoured: the `P17-09` shape, on the one
                # group of keys where one of them is a `Law 16` gate.
                if not (val is None or isinstance(val, bool)):
                    raise HTTPException(
                        400,
                        f"{key} must be true, false, or null (null means "
                        f"'let {ENV_BACKED_FLAGS[key][0]} or the default decide')")
            if key in ("agents_paused", "agents_judge") and not isinstance(val, bool):
                # `P24-10`. Read as `is True` (`src/agents/runtime.agents_paused`),
                # so a string would store and pause nothing.
                raise HTTPException(400, f"{key} must be true or false")
            if key == "model_swap_unload" and not isinstance(val, bool):
                # `B2510`. Read as `is not False` (`model_swap.unloading_on`),
                # so a string would store and switch nothing off.
                raise HTTPException(400, f"{key} must be true or false")
            if key in ("consoles_enabled", "consoles_stopped") and not isinstance(val, bool):
                # `B2790`. Read as `is True` and `is not False` (`src/oob.py`).
                raise HTTPException(400, f"{key} must be true or false")
            if key == "consoles_old_gear":
                from src.oob import OLD_GEAR
                if val not in OLD_GEAR:
                    raise HTTPException(400, "consoles_old_gear must be empty, “ssh” or “clear”")
            if key in ("consoles_enabled", "consoles_stopped", "consoles_old_gear", "networks") and not request_is_a_person(request):
                # `B2790`. A token or the agent's own loopback may close the
                # out-of-band network, never open or move it.
                from src.oob import person_only
                said_no = person_only(key, val)
                if said_no:
                    raise HTTPException(403, said_no)
            if key == "networks_per_person" and not isinstance(val, bool):
                # `B1475`. Read as `is True` (`person_networks.enabled`), so a
                # string would store and turn nothing on.
                raise HTTPException(400, f"{key} must be true or false")
            if key in ("voice_chat_enabled", "voice_chat_barge_in", "tts_read_aloud") and not isinstance(val, bool):
                # `B1718`. Read as booleans by the voice chat and the reply's
                # read-aloud button; a string would store and switch nothing.
                raise HTTPException(400, f"{key} must be true or false")
            if key == "telemetry_receive" and not isinstance(val, bool):
                # `B2597`. `telemetry_sources.receive_on` reads only a stored
                # `true` as yes, for the reason the switch below gives.
                raise HTTPException(400, f"{key} must be true or false")
            if key == "forge_model_hubs" and not isinstance(val, bool):
                # `B1229`. The switch that lets the Forge reach Hugging Face
                # and Ollama. `src/model_hubs.allowed` reads only a stored
                # `true` as yes, so a string here would store cleanly and
                # leave the panel saying on over a Forge that stays off.
                raise HTTPException(400, f"{key} must be true or false")
            if key in _STRING_MAPS:
                if not isinstance(val, dict) or not all(
                        isinstance(k, str) and isinstance(v, (str, int, float, bool))
                        for k, v in val.items()):
                    raise HTTPException(400, f"{key} must be a map of names to values")
                val = {k: str(v) for k, v in val.items()}
            if key == "otlp_endpoint":
                # `P16-19`. Empty is the shipped state and means "no push". A
                # non-empty value that will not parse must be refused HERE: the
                # push loop only logs a warning and carries on, so accepting a
                # typo returns 200, echoes it back, and leaves the operator
                # watching a collector that will never receive anything. Same
                # reasoning as `trust_rung` above — a setting that does nothing
                # must not answer as though it did.
                val = (val or "").strip() if isinstance(val, str) else ""
                if val:
                    from src.otlp_export import normalise_endpoint
                    try:
                        normalise_endpoint(val)
                    except ValueError as e:
                        raise HTTPException(400, f"otlp_endpoint: {e}")
            if key == "source_url":
                # `P0-17`. Same reasoning as `otlp_endpoint` above and one step
                # sharper: this value is written into an `href` on the **login
                # page**, the one document served before anyone authenticates.
                # The renderer already refuses a non-http(s) scheme, so a bad
                # value cannot reach the DOM — but accepting it here would
                # answer 200, echo it back, and leave the operator looking at a
                # settings field that holds their URL and a page that shows no
                # link, with nothing saying why.
                val = (val or "").strip() if isinstance(val, str) else ""
                if val:
                    from src.source_link import normalise_source_url
                    if not normalise_source_url(val):
                        raise HTTPException(
                            400,
                            "source_url: must be an absolute http:// or https:// URL "
                            "(empty means PANTHEON_SOURCE_URL, or else this project's "
                            "own repository)")
            if key == "issue_tracker_url":
                # `B2515`. The *Report a bug* link's address, an `href` like
                # `source_url` above, so held to the same rule: empty, or an
                # absolute http(s) URL. Before, any string was kept and the
                # report pointed at it.
                val = (val or "").strip() if isinstance(val, str) else ""
                if val:
                    from src.source_link import normalise_source_url
                    if not normalise_source_url(val):
                        raise HTTPException(
                            400,
                            "issue_tracker_url: must be an absolute http:// or https:// URL "
                            "(empty means PANTHEON_ISSUE_TRACKER_URL, or else this project's "
                            "own issues page)")
            if key == "elevenlabs_api_key":
                # `B2636`. Sealed as `POST /api/tts/elevenlabs/key` seals it,
                # so a key written here is not kept in the clear either.
                from src.secret_storage import encrypt
                val = encrypt(val.strip()) if isinstance(val, str) else ""
            current[key] = val
        _save_settings(current)
        return _settings_for_browser(current)

    # ---- Integrations CRUD ----

    # Run migration on startup
    migrate_from_settings()
    # `P27-02`. Once: today's entries become the admin's who made them, shared.
    migrate_to_accounts()

    def _changeable_integration(request: Request, integration_id: str) -> dict:
        """`P27-02`. The integration this person may change: another
        person's own is not found (404, never *forbidden* — its existence is
        not theirs to learn), and a shared one somebody else owns is
        read-only (403, with whose it is)."""
        user = get_current_user(request)
        item = get_integration(integration_id, user)
        if not item:
            raise HTTPException(404, "Integration not found")
        if not may_change(item, user):
            # `B1573`: one from before `P27-02` has no owner yet — it is any
            # admin's, and a member now reaches this route.
            owner = item.get("owner")
            raise HTTPException(
                403, f"“{item.get('name') or integration_id}” is {owner + chr(39) + 's' if owner else 'an admin' + chr(39) + 's'}, "
                     f"shared with everyone to use; only {owner or 'an admin'} can change or remove it.")
        return item

    @router.get("/integrations")
    async def list_integrations_route(request: Request):
        """The caller's own integrations and the shared ones (`P27-02`),
        keys masked; another person's own are not listed. `B1573`: anyone
        signed in — a member owns connections too — told whether they may
        share one (`may_share`: the server calls a shared one for everyone)."""
        user = require_user(request)
        return {"integrations": [mask_for(item, user) for item in integrations_for(user)],
                "may_share": server_calls_for(user)}

    @router.get("/integrations/presets")
    async def list_presets():
        """List available integration presets."""
        return {"presets": {k: {kk: vv for kk, vv in v.items() if kk != "api_key"} for k, v in INTEGRATION_PRESETS.items()}}

    def _may_share(user, body: dict, item: Optional[dict] = None) -> None:
        """`B1573`. A shared connection is called by the server for
        everyone, so only someone the server makes those requests for shares
        one; a member's stays theirs. And one already shared — an admin's who
        is a member now — is not re-pointed by them: they may take it back
        (`shared: false`) or switch it off, not change where the server calls."""
        if server_calls_for(user):
            return
        if body.get("shared") is True:
            raise HTTPException(403, SHARING_IS_THE_SERVERS)
        if item is not None and is_shared(item) and set(body) - {"shared", "enabled"}:
            raise HTTPException(403, "This connection is shared, so the server calls it for everyone: "
                                     "only an admin changes it. You may stop sharing it or switch it off.")

    @router.post("/integrations")
    async def create_integration(request: Request):
        """Create a new integration — the caller's own, shared with everyone
        only when the body says `"shared": true` (`P27-02`). `B1573`: anyone
        signed in; a member's is never shared, and is called from their
        workstation (`integrations.calls_from_server`)."""
        user = require_user(request)
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(400, "An integration is an object.")
        _may_share(user, body)
        item = add_integration(body, owner=user)
        return {"ok": True, "integration": mask_for(item, user)}

    @router.put("/integrations/{integration_id}")
    async def update_integration_route(integration_id: str, request: Request):
        """Update an integration — one's own (`P27-02`; `B1573`: anyone's own)."""
        user = require_user(request)
        current = _changeable_integration(request, integration_id)
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(400, "An integration is an object.")
        _may_share(user, body, current)
        item = update_integration(integration_id, body)
        if not item:
            raise HTTPException(404, "Integration not found")
        return {"ok": True, "integration": mask_for(item, user)}

    @router.delete("/integrations/{integration_id}")
    async def delete_integration_route(integration_id: str, request: Request):
        """Delete an integration — one's own (`P27-02`; `B1573`: anyone's own)."""
        require_user(request)
        _changeable_integration(request, integration_id)
        ok = delete_integration(integration_id)
        if not ok:
            raise HTTPException(404, "Integration not found")
        return {"ok": True}

    @router.post("/integrations/{integration_id}/test")
    async def test_integration_route(integration_id: str, request: Request):
        """Test connectivity to an integration — one's own or a shared one
        (`P27-02`). `B1573`: a member's own is tested from their workstation,
        as their agent calls it (the GET below, through `execute_api_call`);
        one the server calls is tested by the server, for a caller the server
        makes such requests for."""
        _tester = require_user(request)
        integ = get_integration(integration_id, _tester)
        if not integ:
            raise HTTPException(404, "Integration not found")
        from_server = calls_from_server(integ)
        if from_server and not server_calls_for(_tester):
            raise HTTPException(403, f"“{integ.get('name') or integration_id}” is called by the server, "
                                     "for everyone; testing it is its owner's or an admin's.")
        preset = (integ.get("preset") or integ.get("name", "")).lower()

        # ntfy is special: a GET / proves the server is reachable but
        # publishes nothing, so the user has no way to know whether
        # subscribers will actually receive notifications. Instead, do
        # the real thing — POST a one-line "connectivity test" message
        # to the topic the Reminders panel is configured to use. If the
        # subscriber app is wired up correctly, this is what the green
        # checkmark + a phone ping confirms together.
        # `B1573`: these two post from this machine, so only for one the
        # server calls; a member's own ntfy or Discord hook is asked by the
        # GET below, from their workstation.
        if preset == "ntfy" and from_server:
            import httpx
            from urllib.parse import urlparse
            # Strip any path/query the user accidentally pasted in the
            # base URL (e.g. `http://host:8091/pantheon`) — otherwise
            # the topic gets appended after the path and we publish to
            # `/pantheon/pantheon` (which ntfy 404s on). ntfy itself
            # only ever serves from the root.
            raw_base = (integ.get("base_url") or "").strip()
            parsed = urlparse(raw_base)
            base = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else raw_base.rstrip("/")
            settings = _load_settings()
            topic = (settings.get("reminder_ntfy_topic") or "reminders").strip() or "reminders"
            full_url = f"{base}/{topic}"
            api_key = integ.get("api_key", "")
            auth_type = (integ.get("auth_type") or "none").lower()
            headers = {
                "Title": "Pantheon connectivity test",
                "Tags": "white_check_mark",
                "Priority": "default",
            }
            if api_key:
                if auth_type == "bearer":
                    headers["Authorization"] = f"Bearer {api_key}"
                elif auth_type == "header":
                    headers[integ.get("auth_header") or "Authorization"] = api_key
            try:
                # `B1014`: paced (ntfy.sh limits) and routed by NO_PROXY's ranges.
                async with httpx.AsyncClient(timeout=8.0,
                                             mounts=paced_http.direct_mounts(full_url)) as client:
                    r = await paced_http.request(
                        "POST", full_url, client=client, authenticated=bool(api_key),
                        content="Connectivity test from Pantheon. If you see this on your phone, ntfy is wired up correctly.",
                        headers=headers,
                    )
                if r.is_success:
                    # Tell the user EXACTLY where it went and what to
                    # subscribe to on their phone, so they can match
                    # without guesswork. The doubled-topic / wrong-host
                    # mistakes are easier to spot when the actual URL
                    # is right there in the success line.
                    return {
                        "ok": True,
                        "message": (
                            f"Sent to {full_url} — on your ntfy app, "
                            f"subscribe to topic \"{topic}\" with server "
                            f"\"{base}\" (or paste the full URL: {full_url})."
                        ),
                    }
                return {"ok": False, "message": f"ntfy returned HTTP {r.status_code} from {full_url}: {r.text[:200]}"}
            except Exception as e:
                hint = ""
                if parsed.hostname not in ("127.0.0.1", "localhost"):
                    hint = " If this is Docker Compose ntfy, set NTFY_BIND to that host/Tailscale IP and NTFY_BASE_URL to the same server URL in .env, then recreate ntfy."
                return {"ok": False, "message": f"ntfy publish to {full_url} failed: {e}.{hint}"[:500]}

        if preset == "discord_webhook" and from_server:
            import httpx
            webhook_url = (integ.get("base_url") or "").strip()
            if not webhook_url:
                return {"ok": False, "message": "No webhook URL set — paste the full Discord webhook URL into the Base URL field."}
            payload = {
                "embeds": [{
                    "title": "Pantheon connectivity test",
                    "description": "If you see this, your Discord Webhook integration is wired up correctly.",
                    "color": 5793266,
                }]
            }
            try:
                # `B1014`: paced (Discord answers 429 to a burst) and routed.
                async with httpx.AsyncClient(timeout=8.0,
                                             mounts=paced_http.direct_mounts(webhook_url)) as client:
                    r = await paced_http.request("POST", webhook_url, client=client, json=payload)
                if r.is_success:
                    return {"ok": True, "message": "Test embed sent — check your Discord channel to confirm it arrived."}
                return {"ok": False, "message": f"Discord returned HTTP {r.status_code}: {r.text[:200]}"}
            except Exception as e:
                return {"ok": False, "message": f"Request failed: {e}"[:400]}

        # All other presets: GET against a known health endpoint.
        # Fall back to detecting from name if preset is missing.
        health_paths = {
            "miniflux": "/v1/me",
            "gitea": "/api/v1/version",
            "linkding": "/api/tags/",
            "homeassistant": "/api/",
            "home assistant": "/api/",
        }
        path = health_paths.get(preset, "/")
        result = await execute_api_call(integration_id, "GET", path, owner=_tester)
        if result.get("exit_code", 1) == 0:
            return {"ok": True, "message": "Connection successful"}
        return {"ok": False, "message": (result.get("error") or "Connection failed")[:300]}

    return router
