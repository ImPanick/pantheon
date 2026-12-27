# SPDX-License-Identifier: AGPL-3.0-or-later
"""
email_helpers.py

Lower-level helpers used by both `email_routes.py` (the FastAPI route file)
and `email_pollers.py` (the background loops):

    - auth dependencies (require_owner / require_user / _assert_owns_account)
    - account config + settings persistence (`_get_email_config`, `_list_email_accounts`)
    - IMAP connection helpers (`_imap_connect`, `_imap`, folder detection)
    - message parsing (`_decode_header`, `_extract_html/text`, attachment helpers)
    - sender context retrieval for the AI-summary / AI-reply pipelines
    - Pydantic models, shared constants, scheduled-DB bootstrap
"""

import os
import base64
import time
import imaplib
import smtplib
import email as email_mod
import email.header
import email.utils
import json
import re
import logging
from email.mime.multipart import MIMEMultipart
from email.mime.base import MIMEBase
from email import encoders
import mimetypes
from pathlib import Path

from fastapi import Query, HTTPException, Request
from pydantic import BaseModel
from typing import Optional, List

from src.auth_helpers import get_current_user
from src.file_names import display_name, mime_attachment_disposition, stored_name  # `B1000`
from src.secret_storage import decrypt as _decrypt

from src import mail_auth as _mail_auth
from src import mail_tls as _mail_tls  # `B2096`: which certificate gets a password
from src import mail_reach as _mail_reach  # `B2102`: which servers an account may reach
from src.imap_expunge import expunge_only

logger = logging.getLogger(__name__)


class EmailNotConfiguredError(RuntimeError):
    """Raised when an IMAP operation is attempted on an account that has no
    inbox configured (e.g. a send-only / SMTP-only account).

    Subclasses RuntimeError so existing broad ``except Exception`` handlers
    keep working; callers that want to treat "no inbox" as an empty result
    rather than a failure can catch this type specifically.
    """


# P18-03. These four moved to `src/mail_auth.py`, which `mcp_servers/` can
# import without reaching into a request-handler module. The names stay because
# ten test files and three modules use them (`Law 1`).
_xoauth2_raw = _mail_auth.xoauth2_raw
_xoauth2_bytes = _mail_auth.xoauth2_bytes


def make_oauth_state(account_id: str, owner: str, code_verifier: str = "") -> str:
    """Return an HMAC-signed, base64-encoded OAuth state token.

    Encodes account_id + owner + a random nonce, signed with the app secret
    so the callback can validate that the flow was initiated by an
    authenticated, owning user (CSRF / state-forgery protection).

    **The PKCE verifier rides here ENCRYPTED, and the distinction is the whole
    reason this works** (`D-2026-09-13-01`). The verifier has to survive the
    redirect, and this flow is deliberately stateless — a signed envelope with
    no server-side record, no TTL and no cleanup job. Signing the verifier into
    it would have defeated PKCE outright: whoever intercepts the authorization
    code intercepts the state beside it, and a signed payload is readable.
    Encrypting it leaves the interceptor holding ciphertext they cannot open
    without the app key, so they cannot produce the verifier and cannot redeem
    the code — which is exactly the guarantee PKCE is supposed to give, with
    the flow still stateless.

    The signature still covers the ciphertext, so the envelope cannot be
    tampered with; encryption alone would leave the account id and owner
    forgeable, which is what the HMAC was here for in the first place. Both,
    not either.
    """
    import hmac as _hmac, hashlib as _hl, secrets as _sec
    from src.secret_storage import _load_or_create_key, encrypt as _enc
    nonce = _sec.token_hex(16)
    body = {"a": account_id, "o": owner, "n": nonce}
    if code_verifier:
        body["v"] = _enc(str(code_verifier))
    payload = json.dumps(body, separators=(",", ":"))
    sig = _hmac.new(_load_or_create_key(), payload.encode(), _hl.sha256).hexdigest()
    return base64.urlsafe_b64encode(f"{payload}|{sig}".encode()).decode()


def verify_oauth_state(state: str) -> dict | None:
    """Verify an OAuth state token's HMAC signature.

    Returns the decoded payload dict ({"a", "o", "n"}, and "v" when the flow
    carried a PKCE verifier) on success, or None if the token is malformed,
    tampered, or signed with a different key.

    **"v" comes back decrypted, and a verifier that will not decrypt comes back
    empty rather than raising.** The caller sends no `code_verifier` in that
    case, the provider refuses the exchange because a challenge was presented,
    and the person is told to reconnect — which is the correct outcome. The
    alternative, an exception escaping state verification, turns an unreadable
    envelope into a 500 on the one route a person reaches by coming back from
    Google.
    """
    import hmac as _hmac, hashlib as _hl
    from src.secret_storage import _load_or_create_key, decrypt as _dec
    try:
        decoded = base64.urlsafe_b64decode(state.encode()).decode()
        payload, sig = decoded.rsplit("|", 1)
        expected = _hmac.new(_load_or_create_key(), payload.encode(), _hl.sha256).hexdigest()
        if not _hmac.compare_digest(sig, expected):
            return None
        body = json.loads(payload)
        if body.get("v"):
            try:
                body["v"] = _dec(body["v"])
            except Exception:
                body["v"] = ""
        return body
    except Exception:
        return None


_refresh_google_token = _mail_auth.refresh_google_token


def _get_valid_google_token(account_id: str, cfg: dict) -> str | None:
    """The Google access token for this account. Kept for its two-argument shape.

    `P18-03`. The work moved to `src.mail_auth.access_token_for`, which picks a
    refresher by the account's `oauth_provider` rather than assuming Google —
    `P18-05` adds a second provider and a hard-coded refresh call would have
    been one more place to sweep.

    **The provider is asserted here rather than read**, and that is the whole
    reason this wrapper still exists. Its name promises Google; callers pass a
    cfg that may carry no `oauth_provider` at all (the connection-test path
    strips those fields from any payload that is not a saved, owner-checked
    account) and the old implementation simply called Google's refresh
    unconditionally. Dropping to `access_token_for` alone would have turned
    those calls into a silent `None` — an account that used to refresh quietly
    ceasing to.
    """
    return _get_valid_oauth_token("google", account_id, cfg)


def _get_valid_oauth_token(provider_id: str, account_id: str, cfg: dict) -> str | None:
    """The access token for this account, under a provider the caller names.

    `P18-05`. The generalisation of the function above, and it keeps that
    function's one important property: **the provider is asserted, not read.**
    It comes from the route's own validated view of the request, never out of
    the cfg — the connection-test path strips the OAuth fields from any payload
    that is not a saved, owner-checked account, so a cfg carrying no
    `oauth_provider` would otherwise refresh nothing and return a silent
    `None`, turning an account that used to work into one that quietly stops.
    """
    merged = dict(cfg or {})
    if account_id:
        merged["account_id"] = account_id
    merged["oauth_provider"] = str(provider_id or "")
    return _mail_auth.access_token_for(merged)


def _starttls(raw) -> bool:
    """`IMAP_STARTTLS`, spelled the way the other resolver of it spells it.

    `env_backed` hands back a stored bool unchanged and an environment value as
    the string it is, so this coercion is the same one `smtp_port` does with
    `int(...)` a few lines up. `"false"` is truthy to Python, which is the whole
    reason a bare `bool()` here would have been a second defect wearing the
    first one's clothes.

    `B20` wrote `== "true"` here **and said why**: `mcp_servers/email_server.py`
    reads this same variable on this same host and accepted only `true`, and two
    resolvers of one variable disagreeing about what `1` means was the defect
    that row was fixing, not a style to add to. That constraint is unchanged and
    the agreement it demanded is still what matters; what changed is that both
    resolvers now read the same rule out of `env_flags` instead of two people
    keeping one spelling in step by hand (`B91`, `Law 13`). `IMAP_STARTTLS=1`
    moves from *off* to *on* at both of them together — the direction is toward
    TLS, and neither can drift from the other again.

    Split on `isinstance(str)` rather than on `isinstance(bool)`: the branch has
    to be the one that says *where the value came from*, and only the string
    case is an environment value needing a spelling rule. A first draft tested
    for `bool` instead and a mutation deleting that branch survived — `str(True)`
    happens to lowercase to `"true"`, so the guard was decoration resting on
    Python's repr rather than on anything stated here.

    A string outside the vocabulary answers `False`, not `True`: this field is
    reached only when the legacy flat-key path is in play, its own default is
    supplied by the caller, and a word nobody recognises must not be read as
    permission to skip TLS negotiation.
    """
    from src.env_flags import env_truthy
    if not isinstance(raw, str):
        return bool(raw)
    return env_truthy(raw) is True


def _smtp_security_mode(cfg: dict) -> str:
    raw = str(cfg.get("smtp_security") or "").strip().lower()
    if raw in {"ssl", "starttls", "none"}:
        return raw
    port = int(cfg.get("smtp_port") or 465)
    if port == 587:
        return "starttls"
    return "ssl"


def _send_smtp_message(cfg: dict, from_addr: str, recipients: list[str], message: str | bytes, timeout: int = 30) -> None:
    """Send through SMTP using the configured transport security mode.

    `B1526`: opened under `_MAIL_CONNECT_SECONDS` — the TCP connect, the TLS
    handshake, the greeting and STARTTLS — and only then given `timeout` for
    the sign-in and the send. smtplib takes one timeout for all of it, so a
    send to a mail server that was not there waited the whole 30 s before the
    pollers or the send route could say so; `P23-07` made this split for the
    IMAP opener below and `B1230` for the agent's own SMTP opener.

    `B2096`: the TLS is opened with `src/mail_tls.py`'s context for the host,
    and the certificate is checked before the sign-in, so an impostor on the
    path is refused before it reads the password. `cfg["owner"]` names whose
    pins are read: the account's owner, as `_get_email_config` sets it.

    `B2102`: the connection is opened through `src/mail_reach.py` under the
    reach of the account's owner and of whoever asked for it
    (`cfg["asked_by"]`), so a host on this machine or the LAN is refused
    before a socket is opened, with one sentence, for whoever may not reach it.
    """
    host = cfg["smtp_host"]
    port = int(cfg.get("smtp_port") or 465)
    user = cfg.get("smtp_user") or ""
    password = cfg.get("smtp_password") or ""
    opening = min(timeout, _MAIL_CONNECT_SECONDS) if timeout else _MAIL_CONNECT_SECONDS

    def _auth_smtp(smtp):
        # P18-03: one spelling, in `src/mail_auth.py`. `user`/`password` above
        # are read from the same cfg, so passing cfg loses nothing.
        _mail_auth.authenticate_smtp(smtp, cfg)

    def _opened(smtp):
        # The session's reads and writes: the caller's full timeout.
        sock = getattr(smtp, "sock", None)
        if sock is not None:
            try:
                sock.settimeout(timeout)
            except OSError:
                # A socket the server already closed: the next command
                # raises `SMTPServerDisconnected`, which the callers turn into
                # their sentence (`_smtp_send_failure`); nothing to add here.
                pass

    security = _smtp_security_mode(cfg)
    owner = str(cfg.get("owner") or "")
    reach = _mail_reach.reach_for(owner, cfg.get("asked_by"))

    if security == "ssl":
        context = _mail_tls.context_for(owner, host, port)
        with _mail_tls.handshake(host, port):
            smtp_ssl = _mail_reach.pinned(smtplib.SMTP_SSL, reach)(
                host, port, timeout=opening, context=context)
        with smtp_ssl as smtp:
            _mail_tls.check_connection(smtp, owner, host, port)
            _opened(smtp)
            _auth_smtp(smtp)
            smtp.sendmail(from_addr, recipients, message)
        return

    with _mail_reach.pinned(smtplib.SMTP, reach)(host, port, timeout=opening) as smtp:
        if security == "starttls":
            with _mail_tls.handshake(host, port):
                smtp.starttls(context=_mail_tls.context_for(owner, host, port))
            _mail_tls.check_connection(smtp, owner, host, port)
        _opened(smtp)
        _auth_smtp(smtp)
        smtp.sendmail(from_addr, recipients, message)


def _mail_door_failure(host: str, port, error: object) -> str | None:
    """`B2032`. The sentence for a mail connection that failed at the door,
    naming the host and port that were typed and nothing the server sent, or
    `None` past the door (a sign-in the server refused says what it said)."""
    import socket
    import ssl

    if isinstance(error, _mail_reach.MailHostRefused):   # `B2102`: one sentence, nothing answered
        return str(error)
    if isinstance(error, _mail_tls.MailCertificateError):   # `B2096`: its own sentence
        return str(error)
    if isinstance(error, smtplib.SMTPConnectError):   # it did not greet as SMTP
        return _smtp_send_failure(host, port, error)   # `P23-08`'s sentence, said once
    cause = error.__context__ if isinstance(error, smtplib.SMTPServerDisconnected) else None
    if isinstance(cause, OSError) and not isinstance(cause, smtplib.SMTPException):
        error = cause   # smtplib's hang-up over a socket's error: say which
    where = f"{host}:{port}" if host and port else (host or "the mail server")
    if isinstance(error, smtplib.SMTPServerDisconnected):
        return f"The server at {where} closed the connection. Check the host, the port and the security setting."
    if not isinstance(error, OSError) or isinstance(error, smtplib.SMTPException):
        return None
    if isinstance(error, ssl.SSLCertVerificationError):
        return f"The server at {where} sent a TLS certificate that could not be verified. Check the host name."
    if isinstance(error, ssl.SSLError):
        return f"The TLS handshake with {where} failed. Check the port and the security setting."
    if isinstance(error, TimeoutError):   # keeps "timed out": the list's 504 reads it
        return f"The server at {where} did not answer in time (timed out). Check the host and the port."
    if isinstance(error, ConnectionRefusedError):
        return f"The server at {where} refused the connection. Check the host and the port."
    if isinstance(error, socket.gaierror):
        return f"No address was found for {host}. Check the host."
    return f"The connection to {where} failed. Check the host and the port."


def _friendly_email_auth_error(protocol: str, host: str, error: object, port=None) -> str:
    """Return a clearer setup error for known provider auth policies.

    `B2032`: a connection that failed at the door is said in our words first
    (`_mail_door_failure`). `str(e)` of one carried the first line whatever
    listened on that host and port sent (an SSH banner, say), and the account
    form's Test takes any host and port. An IMAP greeting is worded where the
    connection is opened (`_open_imap_connection`), once for every route."""
    door = _mail_door_failure(host, port, error)
    if door:
        return door
    raw = str(error or "")
    lower = raw.lower()
    host_lower = (host or "").lower()
    microsoft_host = any(
        marker in host_lower
        for marker in (
            "outlook.office365.com",
            "smtp.office365.com",
            "office365.com",
            "outlook.com",
            "hotmail.com",
            "live.com",
        )
    )
    microsoft_basic_auth_failure = (
        "5.7.139" in lower
        or "basic authentication is disabled" in lower
        or ("authenticate failed" in lower and microsoft_host)
        or ("authentication unsuccessful" in lower and microsoft_host)
    )
    if microsoft_basic_auth_failure:
        # `P18-05`. This used to end "Pantheon does not support Microsoft
        # OAuth/Graph mail yet, so Outlook accounts cannot be added with this
        # password form" — a dead end, and one that stopped being true when
        # Microsoft became a provider record. The diagnosis was always right;
        # only the second half was wrong, so the second half is now the way
        # out rather than a closed door (`Law 15`).
        return (
            "Microsoft no longer accepts normal mailbox passwords for "
            "Outlook/Office 365 IMAP/SMTP. Use the Sign in with Microsoft "
            "button on this form instead — it needs no password."
        )
    return raw[:200]


def _smtp_send_failure(host: str, port, error: BaseException) -> str:
    """`P23-08` (DOCS-M-5). The sentence a failed send shows, naming the server.

    Measured on `9560d50`: with the SMTP host down the toast read
    ``[Errno 111] Connection refused`` — `str(e)` — which says neither which
    server nor what to check. Every `smtplib` error is an `OSError`, so the
    specific ones are read first and a socket that never connected (refused,
    timed out, no such host, TLS) last.
    """
    where = f"{host}:{port}" if host and port else (host or "the mail server")
    if isinstance(error, _mail_auth.MailAuthUnavailable):
        return str(error)   # already a sentence that says what to do
    if isinstance(error, smtplib.SMTPAuthenticationError):
        friendly = _friendly_email_auth_error("SMTP", host, error)
        if friendly != str(error)[:200]:
            return friendly   # a provider rule it knows (Microsoft's)
        return (f"The mail server ({where}) did not accept the sign-in. "
                "Check the account's SMTP user and password.")
    if isinstance(error, smtplib.SMTPRecipientsRefused):
        return (f"The mail server ({where}) refused every recipient. "
                "Check the addresses in To, Cc and Bcc.")
    if isinstance(error, smtplib.SMTPSenderRefused):
        return (f"The mail server ({where}) refused the sender address. "
                "Check the account's email address.")
    unreachable = (f"Couldn't reach the mail server ({where}). "
                   "Check the account's SMTP settings.")
    if isinstance(error, smtplib.SMTPConnectError):   # a response error, but at the door
        return unreachable
    if isinstance(error, smtplib.SMTPResponseException):
        said = error.smtp_error
        if isinstance(said, bytes):
            said = said.decode("utf-8", "replace")
        said = " ".join(str(said or "").split())[:160]
        return (f"The mail server ({where}) refused this mail: {said}" if said
                else f"The mail server ({where}) refused this mail.")
    if isinstance(error, OSError):   # refused, timed out, no such host, TLS, hung up
        return unreachable
    return f"Couldn't send this mail through {where}."


def _strip_think(text: str) -> str:
    """Email-flavored think strip — thin wrapper over the central helper.

    Email AI features get the prose-strip extension because their outputs
    are short LLM-only generations (replies, summaries, calendar extraction,
    urgency, classification, writing-style) where untagged reasoning leaks
    are common. The central helper only runs the prose-strip when an actual
    `<think>` tag was present in the input, so legit user content is safe.
    """
    if not text:
        return ""
    from src.text_helpers import strip_think as _central, _THINK_TAG_RE
    # Single linear tag check; the old closed/open `.search()` calls could ReDoS.
    had_think = bool(_THINK_TAG_RE.search(text))
    return _central(text, prose=had_think, prompt_echo=True)


import re as _re_reply
# Accept REPLY / SUMMARY / OUTPUT as the opening fence so the same extractor
# serves replies and summaries (any fenced final-output block).
_REPLY_OPEN_RE = _re_reply.compile(r"<<<\s*(?:REPLY|SUMMARY|OUTPUT)\s*>>+", _re_reply.I)
_REPLY_CLOSE_RE = _re_reply.compile(r"<<<\s*END\s*>>+", _re_reply.I)
_REPLY_ROLE_MARKER_RE = _re_reply.compile(r"</?\|(?:assistant|assistan|user|system|tool)\|>?|</\|end\|>?", _re_reply.I)
_SUMMARY_BULLET_RE = _re_reply.compile(r"^(?:[-*\u2022]\s+|\d+[.)]\s+)")


def _extract_reply(text: str) -> str:
    """Pull the final email reply out of a model response.

    Positive extraction beats blocklist stripping: the model is asked to fence
    its reply in <<<REPLY>>> ... <<<END>>> markers, so we keep ONLY that region
    and ignore whatever reasoning came before/after it. Deterministic, and it
    can never clip a legit reply that merely opens reflectively.

    Fallbacks when the markers are absent (older/weaker models): we just run the
    usual think-strip on the whole text — strictly no worse than before. A
    second think-strip pass always runs on the extracted body too, in case the
    model also reasoned *inside* the markers.
    """
    if not text:
        return ""
    t = text
    m = _REPLY_OPEN_RE.search(t)
    if m:
        rest = t[m.end():]
        c = _REPLY_CLOSE_RE.search(rest)
        t = rest[:c.start()] if c else rest
    # Drop any stray/duplicate marker tokens, then strip think markup.
    t = _REPLY_OPEN_RE.sub("", t)
    t = _REPLY_CLOSE_RE.sub("", t)
    t = _REPLY_ROLE_MARKER_RE.sub("", t)
    return _strip_think(t).strip()


_TRANSLATION_OPEN_RE = _re_reply.compile(r"<<<\s*TRANSLATION\s*>>+", _re_reply.I)
_TRANSLATION_MARKER_RE = _re_reply.compile(r"<<<\s*(?:TRANSLATION|END)\s*>>+", _re_reply.I)
_SAME_LANGUAGE_MARKER = "<<<SAME_LANGUAGE>>>"


def _extract_translation(text: str) -> tuple[str, bool]:
    """Pull an email translation out of a model response: `(text, same_language)`.

    `B2025`. Both translate paths (the reader's Translate, `POST
    /api/email/translate`, and the `email_auto_translate` action) ran
    `_extract_reply` and then looked for `<<<TRANSLATION>>> ... <<<END>>>`.
    `_extract_reply` fences only REPLY/SUMMARY/OUTPUT and deletes every
    `<<<END>>>`, so that search never matched: a preamble ("Here is the
    translation:"), a repeated opener or a note after `<<<END>>>` was cached
    and shown as the translation.

    Now the translation is the text after the first `<<<TRANSLATION>>>` up to
    the next `<<<END>>>` (or the end), found once think blocks are gone, so a
    marker the model only named while reasoning is not the one read. Nothing
    else is stripped from it: a translation may open "We need to ...". A reply
    with no opener is read by `_extract_reply`, as before. `<<<SAME_LANGUAGE>>>`
    is read where it always was (after the email reasoning strip), and also
    inside the translation's own markers.
    """
    if not text:
        return "", False
    plain = _extract_reply(text)
    if _SAME_LANGUAGE_MARKER in plain:
        return "", True
    from src.text_helpers import strip_think
    t = strip_think(text, prose=False, prompt_echo=False)
    opener = _TRANSLATION_OPEN_RE.search(t)
    if opener:
        rest = t[opener.end():]
        close = _REPLY_CLOSE_RE.search(rest)
        body = rest[:close.start()] if close else rest
        if _SAME_LANGUAGE_MARKER in body:
            return "", True
    else:
        body = plain
    body = _TRANSLATION_MARKER_RE.sub("", body)
    return _REPLY_ROLE_MARKER_RE.sub("", body).strip(), False


def _build_email_summary_messages(sender: str, subject: str, body_for_llm: str) -> list[dict[str, str]]:
    return [
        {
            "role": "system",
            "content": (
                "You are an email summarizer. Format: 1-3 short bullet points "
                "(use '- '). Cover: main point, action items, deadlines. If the "
                "email has attachments (marked '--- ATTACHMENTS ---'), USE THEIR "
                "CONTENTS - pull invoice totals, deadlines, key clauses, concrete "
                "numbers/dates from PDFs/docs into the bullets. Be terse.\n\n"
                "OUTPUT FORMAT: Put ONLY the bullet points between these exact "
                "markers, each on its own line:\n"
                "<<<SUMMARY>>>\n"
                "- ...\n"
                "<<<END>>>\n"
                "Any reasoning must come BEFORE <<<SUMMARY>>> (ideally inside "
                "<think>...</think>). Only the text between the markers is kept."
            ),
        },
        {
            "role": "user",
            "content": (
                f"From: {sender}\nSubject: {subject}\n\n{body_for_llm[:12000]}"
                "\n\n---\n\nSummarize the email. Output the bullets between "
                "<<<SUMMARY>>> and <<<END>>>."
            ),
        },
    ]


async def _generate_email_summary(
    url: str,
    model: str,
    sender: str,
    subject: str,
    body_for_llm: str,
    *,
    headers: dict | None = None,
    max_tokens: int = 8192,
    timeout: int = 180,
) -> str:
    """Generate an interactive email summary through the shared LLM adapter."""
    from src.llm_core import llm_call_async

    raw = await llm_call_async(
        url=url,
        model=model,
        messages=_build_email_summary_messages(sender, subject, body_for_llm),
        temperature=0.3,
        max_tokens=max_tokens,
        headers=headers,
        timeout=timeout,
        workload="foreground",
    )
    return _normalize_email_summary(raw)


async def _generate_scheduled_email_summary(
    url: str,
    model: str,
    sender: str,
    subject: str,
    body_for_llm: str,
    *,
    headers: dict | None = None,
    owner: str | None = None,
    max_tokens: int = 8192,
    timeout: int = 180,
) -> str:
    """Generate a scheduled summary through the background task candidate chain."""
    from src.task_endpoint import task_llm_call_async

    raw = await task_llm_call_async(
        messages=_build_email_summary_messages(sender, subject, body_for_llm),
        fallback_url=url,
        fallback_model=model,
        fallback_headers=headers,
        owner=owner,
        temperature=0.3,
        max_tokens=max_tokens,
        timeout=timeout,
    )
    return _normalize_email_summary(raw)


def _normalize_email_summary(raw) -> str:
    """Extract a stable cache/UI summary from provider output."""
    raw_text = raw or ""
    if _REPLY_OPEN_RE.search(raw_text):
        summary = _extract_reply(raw_text)
        if summary:
            return summary

    cleaned = _strip_think(raw_text).strip()
    bullets = [
        line.strip()
        for line in cleaned.splitlines()
        if _SUMMARY_BULLET_RE.match(line.strip())
    ]
    if bullets:
        return "\n".join(bullets)
    return cleaned.strip()


EMAIL_SUMMARY_ERROR_CODE = "email_summary_unavailable"
EMAIL_SUMMARY_ERROR_MESSAGE = "Failed to summarize"


def _email_summary_failure_log_detail(exc: BaseException) -> str:
    """Return useful provider-failure metadata without echoing exception text."""
    detail = f"type={type(exc).__name__}"
    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(status, int):
        detail += f" status={status}"
    return detail


def _apply_email_style_mechanics(text: str) -> str:
    """Enforce deterministic writing-style mechanics that models often miss."""
    if not text:
        return ""
    return (
        text.replace("—", "--")
        .replace("–", "--")
        .replace("’", "'")
        .replace("‘", "'")
    )


def _require_auth(request: Request) -> str:
    """Defense-in-depth: reject unauthenticated callers even if upstream
    middleware was bypassed (an SSRF from a sibling service).

    v2 review HIGH-13: this once fell open whenever auth_manager wasn't
    `is_configured`, exposing IMAP creds and SMTP send to any network caller
    on a half-configured deploy, and then still answered an anonymous loopback
    caller before setup and anyone at all under `AUTH_ENABLED=false`. There is
    always authentication (`D-2026-10-07-02` §2): a person, or 401.
    """
    u = get_current_user(request)
    if u:
        return u
    raise HTTPException(401, "Not authenticated")


def require_owner(request: Request, account_id: str | None = Query(None)) -> str:
    """FastAPI dependency: authenticate the caller and, if `account_id` is in
    the query string, assert ownership. Returns the resolved owner ("" in
    unconfigured single-user mode). Routes whose `account_id` lives in the
    request body or path must still call `_assert_owns_account(body_id, owner)`
    explicitly. Use `require_user` (no Query read) for path-param routes."""
    owner = _require_auth(request)
    if account_id:
        _assert_owns_account(account_id, owner)
    return owner


def require_user(request: Request) -> str:
    """Auth-only dependency for routes where `account_id` is a path param
    or absent. Avoids `require_owner`'s Query collision with path params."""
    return _require_auth(request)


def _assert_owns_account(account_id: str, owner: str) -> None:
    """Reject requests that name an `account_id` belonging to another user.
    Previously the account lookup in `_get_email_config` filtered only on
    `id == account_id`, letting a multi-user deploy enumerate / operate
    against any other user's IMAP/SMTP mailbox. Call this *before* opening
    the IMAP connection or reading creds. `owner == ""` is the unconfigured /
    single-user case — accept any account."""
    if not account_id or not owner:
        return
    try:
        from core.database import SessionLocal as _SL, EmailAccount as _EA
        db = _SL()
        try:
            row = db.query(_EA).filter(_EA.id == account_id).first()
            if row is None:
                raise HTTPException(404, "Account not found")
            if not _account_visible_to_owner(row, owner):
                # Treat as 404 (not 403) so we don't leak existence.
                raise HTTPException(404, "Account not found")
        finally:
            db.close()
    except HTTPException:
        raise
    except Exception as e:
        # Fail closed — a DB hiccup must not let cross-tenant access slip
        # through. 503 tells the caller to retry; logs preserve detail.
        logger.error(f"Account-owner check failed: {e}")
        raise HTTPException(503, "Account check failed")


def _account_visible_to_owner(row, owner: str) -> bool:
    """Whether an authenticated `owner` may act on this EmailAccount row.

    Mirrors the SQL predicate in `_get_email_config`'s
    `_owner_or_matching_legacy_account`: a caller sees an account they own, or a
    legacy owner-less account (owner NULL/"") only when its own mailbox
    (`imap_user` / `from_address`) is the caller's. `email_accounts` is the one
    owner-scoped table deliberately left out of the legacy-owner migration
    backfill, so ownerless rows persist on multi-user deploys — making this the
    gate that keeps one tenant off another's imported mailbox and its decrypted
    IMAP/SMTP credentials."""
    row_owner = getattr(row, "owner", None) or ""
    if row_owner:
        return row_owner == owner
    return owner in {
        getattr(row, "imap_user", None) or "",
        getattr(row, "from_address", None) or "",
    }

def _q(name: str) -> str:
    """Quote an IMAP mailbox name. Defensive: escapes `\\` and `"` and wraps
    in double quotes so user-supplied folder names with spaces or quotes can't
    confuse `SELECT` / `COPY`. imaplib already rejects CRLF, but quoting also
    handles `[Gmail]/Sent Mail`-style names that need wrapping anyway."""
    return '"' + (name or "").replace("\\", "\\\\").replace('"', '\\"') + '"'


# ── Staged compose attachments (`B1000`) ─────────────────────────────────────
#
# A staged attachment is one file in `COMPOSE_UPLOADS_DIR` called by its
# token, `<32 hex>_<stored name>`. The hex is the key (the browser holds the
# token, a draft and the scheduled-email table save it, `DELETE
# /compose-upload/{token}` names it); the rest is the file's name made safe to
# store (`src/file_names.stored_name`). Until `B1000` the rest was
# `re.sub(r"[^\w\s\-.]", "_", name)`, and it was also what the recipient
# received: `Q3 Board Pack – final (v2).pdf` went out as `Q3 Board Pack _ final
# _v2_.pdf`, and a 250-letter Cyrillic name could not be staged at all
# (`ENAMETOOLONG`). Where the person's name for the file is not its stored
# name — `Minutes: what we agreed?.pdf` is stored `Minutes_ what we
# agreed_.pdf` — it is kept beside the file as `<hex>.name`, and that is what
# the recipient is sent. A token from before this has no `.name` and keeps the
# name it was staged with.

#
# Whose it is stands beside it too, as `<hex>.owner`: only that person sends,
# schedules or removes it (`own_compose_uploads`), and `src/named_stores.py`
# moves and erases it with their account. One staged before this has none.

_COMPOSE_KEY_RE = re.compile(r"[0-9a-f]{32}")
_COMPOSE_BESIDE = (".name", ".owner")


def _compose_key(token: str) -> str:
    """The hex key of a token, or "" when it does not start with one."""
    key = str(token or "").split("_", 1)[0]
    return key if _COMPOSE_KEY_RE.fullmatch(key) else ""


def _compose_name_path(token: str, beside: str = ".name") -> Path | None:
    key = _compose_key(Path(str(token or "")).name)
    return COMPOSE_UPLOADS_DIR / f"{key}{beside}" if key else None


def own_compose_uploads(tokens, owner: str | None) -> list:
    """Of *tokens*, the ones *owner* staged. Another person's is left out as one
    that isn't there is, and so is a name that is not a staged file's."""
    mine = []
    for token in tokens or []:
        name = Path(str(token or "")).name
        if name.endswith(_COMPOSE_BESIDE) and _COMPOSE_KEY_RE.fullmatch(name.rsplit(".", 1)[0]):
            continue
        whose = _compose_name_path(name, ".owner")
        try:
            staged_by = whose.read_text(encoding="utf-8") if whose is not None else None
        except FileNotFoundError:
            staged_by = None
        if staged_by is not None and staged_by != (owner or ""):
            logger.warning("Attachment token not found: %s", name)
            continue
        mine.append(token)
    return mine


def _new_compose_token(raw_name, fallback: str = "attachment") -> tuple[str, str]:
    """``(token, shown)`` for a file about to be staged: a fresh key and the
    name stored on disk, and the person's own name for it. Writes nothing —
    the caller writes the file, then :func:`_remember_compose_name`."""
    import uuid as _uuid
    shown = display_name(str(raw_name or ""), fallback) or fallback
    return f"{_uuid.uuid4().hex}_{stored_name(shown, fallback)}", shown


def _remember_compose_name(token: str, shown: str, owner: str | None) -> None:
    """Keep whose the staged file is beside it, and *shown* when its stored
    name is not it."""
    whose = _compose_name_path(token, ".owner")
    if whose is not None:
        whose.write_text(owner or "", encoding="utf-8")
    path = _compose_name_path(token)
    if path is None or shown == Path(token).name.split("_", 1)[1]:
        return
    path.write_text(shown, encoding="utf-8")


def drop_compose_upload(token: str) -> None:
    """Remove a staged file with what is kept beside it."""
    (COMPOSE_UPLOADS_DIR / Path(token).name).unlink(missing_ok=True)
    for beside in _COMPOSE_BESIDE:
        kept = _compose_name_path(token, beside)
        if kept is not None:
            kept.unlink(missing_ok=True)


def staged_beside(marker: str) -> str:
    """The token of the staged file that *marker*, kept beside it, is about."""
    key = Path(marker).name.split(".", 1)[0]
    return next((p.name for p in COMPOSE_UPLOADS_DIR.glob(f"{key}_*")), f"{key}_")


def _compose_upload_name(safe_token: str) -> str:
    """The name a staged attachment is sent under: the person's name kept
    beside it, else the token's stored name (every token from before
    `B1000`, and every one whose stored name is the person's name)."""
    stored = safe_token.split("_", 1)[1] if "_" in safe_token else safe_token
    path = _compose_name_path(safe_token)
    if path is not None:
        try:
            kept = display_name(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            kept = ""
        if kept:
            return kept
    return stored


def _attach_compose_uploads(outer: MIMEMultipart, tokens) -> None:
    """Read each staged upload token, build a MIMEBase part, and attach to
    `outer`. Tokens are sanitized via Path(token).name to prevent traversal.
    Missing files are skipped silently. Used by /send, scheduled delivery,
    and the agent send pipeline."""
    if not tokens:
        return
    for token in tokens:
        safe_token = Path(token).name
        path = COMPOSE_UPLOADS_DIR / safe_token
        if not path.exists():
            logger.warning(f"Attachment token not found: {safe_token}")
            continue
        ctype, encoding = mimetypes.guess_type(str(path))
        if ctype is None or encoding is not None:
            ctype = "application/octet-stream"
        maintype, subtype = ctype.split("/", 1)
        with open(path, "rb") as f:
            part = MIMEBase(maintype, subtype)
            part.set_payload(f.read())
        encoders.encode_base64(part)
        # `B1000`: the person's name, RFC 2231-encoded when it is not plain
        # ASCII, folded when long; never a raw header parameter a CR/LF in a
        # sender's name could end (`mime_attachment_disposition`).
        part.add_header("Content-Disposition",
                        mime_attachment_disposition(_compose_upload_name(safe_token)))
        outer.attach(part)


def _cleanup_compose_uploads(tokens) -> None:
    """Best-effort unlink of staged uploads after delivery (or failure), with
    the name kept beside each (`B1000`)."""
    if not tokens:
        return
    for token in tokens:
        try:
            drop_compose_upload(token)
        except Exception:
            pass


from src.constants import DATA_DIR as _DATA_DIR, MAIL_ATTACHMENTS_DIR, SCHEDULED_EMAILS_DB
DATA_DIR = Path(_DATA_DIR)
# Override at deploy time via PANTHEON_MAIL_ATTACHMENTS_DIR. Defaults to a
# subdir of the install's data/ tree so the app works out-of-the-box without
# a hardcoded /home/<user>/ path.
ATTACHMENTS_DIR = Path(MAIL_ATTACHMENTS_DIR)
ATTACHMENTS_DIR.mkdir(parents=True, exist_ok=True)
COMPOSE_UPLOADS_DIR = ATTACHMENTS_DIR / "_compose"
COMPOSE_UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
SCHEDULED_DB = Path(SCHEDULED_EMAILS_DB)


OWNER_SCOPED_EMAIL_CACHE_TABLES = {
    "email_summaries",
    "email_ai_replies",
    "email_translations",
    "email_calendar_extractions",
    "email_urgency_alerts",
    "sender_signatures",
}


def email_translation_body_hash(body: str) -> str:
    import hashlib as _hashlib
    normalized = (body or "").strip()
    return _hashlib.sha256(normalized.encode("utf-8", errors="ignore")).hexdigest()


def _email_cache_owner_clause(owner: str = "") -> tuple[str, tuple[str, ...]]:
    owner = (owner or "").strip()
    if owner:
        return "owner = ?", (owner,)
    return "(owner = '' OR owner IS NULL)", ()


def _ensure_owner_scoped_email_cache_table(
    conn,
    table: str,
    create_sql: str,
    columns: list[str],
    pk_columns: list[str] | None = None,
):
    """Rebuild legacy Message-ID-only cache tables with owner in the PK."""
    desired_pk_cols = pk_columns or ["message_id", "owner"]
    conn.execute(create_sql)
    try:
        info = conn.execute(f"PRAGMA table_info({table})").fetchall()
        cols = [r[1] for r in info]
        pk_cols = [r[1] for r in sorted((r for r in info if r[5]), key=lambda r: r[5])]
        for col in columns:
            if col not in cols:
                if col == "owner":
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN owner TEXT DEFAULT ''")
                elif col in {"event_uids"}:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} TEXT DEFAULT '[]'")
                elif col.startswith("has_") or col.endswith("_created") or col.endswith("_count"):
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} INTEGER DEFAULT 0")
                elif col == "created_at":
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} TEXT DEFAULT ''")
                else:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} TEXT")
                cols.append(col)
        if "owner" in cols and pk_cols == desired_pk_cols:
            return

        conn.execute(f"ALTER TABLE {table} RENAME TO {table}__old")
        conn.execute(create_sql)
        old_cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table}__old)").fetchall()]
        copy_cols = [c for c in columns if c != "owner" and c in old_cols]
        source_owner = "COALESCE(owner, '')" if "owner" in old_cols else "''"
        target_cols = ["owner", *copy_cols]
        select_exprs = [source_owner, *copy_cols]
        conn.execute(
            f"INSERT OR IGNORE INTO {table} ({', '.join(target_cols)}) "
            f"SELECT {', '.join(select_exprs)} FROM {table}__old"
        )
        conn.execute(f"DROP TABLE {table}__old")
    except Exception as _mig_e:
        import logging as _lg
        _lg.getLogger(__name__).warning(f"{table} owner-migration skipped: {_mig_e}")


def _ensure_sender_signatures_table(conn):
    """Create/migrate learned sender signatures to an owner-scoped cache."""
    create_sql = """
        CREATE TABLE IF NOT EXISTS sender_signatures (
            from_address TEXT,
            owner TEXT DEFAULT '',
            signature_text TEXT,
            sample_count INTEGER,
            last_built_at TEXT NOT NULL,
            model_used TEXT,
            source TEXT,
            PRIMARY KEY (from_address, owner)
        )
    """
    conn.execute(create_sql)
    try:
        info = conn.execute("PRAGMA table_info(sender_signatures)").fetchall()
        cols = [r[1] for r in info]
        pk_cols = [r[1] for r in sorted((r for r in info if r[5]), key=lambda r: r[5])]
        if "owner" in cols and pk_cols == ["from_address", "owner"]:
            return

        conn.execute("ALTER TABLE sender_signatures RENAME TO sender_signatures__old")
        conn.execute(create_sql)
        old_cols = [r[1] for r in conn.execute("PRAGMA table_info(sender_signatures__old)").fetchall()]
        copy_cols = [
            c for c in (
                "from_address",
                "signature_text",
                "sample_count",
                "last_built_at",
                "model_used",
                "source",
            )
            if c in old_cols
        ]
        source_owner = "COALESCE(owner, '')" if "owner" in old_cols else "''"
        conn.execute(
            f"INSERT OR IGNORE INTO sender_signatures "
            f"({', '.join([*copy_cols, 'owner'])}) "
            f"SELECT {', '.join([*copy_cols, source_owner])} "
            f"FROM sender_signatures__old"
        )
        conn.execute("DROP TABLE sender_signatures__old")
    except Exception as _mig_e:
        import logging as _lg
        _lg.getLogger(__name__).warning(f"sender_signatures owner-migration skipped: {_mig_e}")


def attachment_extract_dir(folder: str, uid: str, *, owner: str, account_id: str | None = None) -> Path:
    """Containment-safe extraction directory for an attachment.

    `folder` and `uid` are user-controlled (query/path params). Flatten them to
    a single safe path segment so a value like folder='../../tmp' can't escape
    ATTACHMENTS_DIR, then assert containment as belt-and-suspenders.

    `B2034`: under a folder of the owner's and the account's own
    (`src/mail_attachment_paths`). Named by folder and UID alone, two people's
    "INBOX 42" were one folder, and each extraction rewrote the file the other
    had just been handed."""
    from src.mail_attachment_paths import attachment_scope_dir

    try:
        return attachment_scope_dir(ATTACHMENTS_DIR, folder, uid, owner=owner, account_id=account_id)
    except ValueError:
        raise HTTPException(400, "Invalid attachment location") from None


def _init_scheduled_db():
    import sqlite3
    conn = sqlite3.connect(SCHEDULED_DB)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS scheduled_emails (
            id TEXT PRIMARY KEY,
            to_addr TEXT NOT NULL,
            cc TEXT,
            bcc TEXT,
            subject TEXT,
            body TEXT NOT NULL,
            in_reply_to TEXT,
            references_hdr TEXT,
            attachments TEXT,
            send_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            error TEXT,
            owner TEXT DEFAULT ''
        )
    """)
    # Email summary cache. SECURITY: Message-IDs are global, so AI-derived
    # cache rows must be owner-scoped just like email_tags.
    _ensure_owner_scoped_email_cache_table(conn, "email_summaries", """
        CREATE TABLE IF NOT EXISTS email_summaries (
            message_id TEXT,
            owner TEXT DEFAULT '',
            uid TEXT,
            folder TEXT,
            subject TEXT,
            sender TEXT,
            summary TEXT NOT NULL,
            model_used TEXT,
            created_at TEXT NOT NULL,
            PRIMARY KEY (message_id, owner)
        )
    """, ["message_id", "owner", "uid", "folder", "subject", "sender", "summary", "model_used", "created_at"])
    # Email AI reply cache (pre-generated draft replies)
    _ensure_owner_scoped_email_cache_table(conn, "email_ai_replies", """
        CREATE TABLE IF NOT EXISTS email_ai_replies (
            message_id TEXT,
            owner TEXT DEFAULT '',
            uid TEXT,
            folder TEXT,
            reply TEXT NOT NULL,
            model_used TEXT,
            created_at TEXT NOT NULL,
            PRIMARY KEY (message_id, owner)
        )
    """, ["message_id", "owner", "uid", "folder", "reply", "model_used", "created_at"])
    _ensure_owner_scoped_email_cache_table(conn, "email_translations", """
        CREATE TABLE IF NOT EXISTS email_translations (
            body_hash TEXT,
            owner TEXT DEFAULT '',
            target_language TEXT DEFAULT 'English',
            uid TEXT,
            folder TEXT,
            subject TEXT,
            sender TEXT,
            translation TEXT,
            same_language INTEGER DEFAULT 0,
            model_used TEXT,
            created_at TEXT NOT NULL,
            PRIMARY KEY (body_hash, owner, target_language)
        )
    """, [
        "body_hash", "owner", "target_language", "uid", "folder", "subject", "sender",
        "translation", "same_language", "model_used", "created_at",
    ], ["body_hash", "owner", "target_language"])
    # Email tags / spam classification cache. SECURITY: keyed by
    # (message_id, owner) because Message-IDs are GLOBAL (a newsletter goes
    # to many users with the same Message-ID). Without owner-scoping, a
    # tag-write for user A's row clobbered user B's row and surfaced A's
    # UID in B's `tag:urgent` IMAP filter (review C2).
    conn.execute("""
        CREATE TABLE IF NOT EXISTS email_tags (
            message_id TEXT,
            owner TEXT DEFAULT '',
            account_id TEXT DEFAULT '',
            uid TEXT,
            folder TEXT,
            subject TEXT,
            sender TEXT,
            tags TEXT,
            spam_verdict INTEGER DEFAULT 0,
            spam_reason TEXT,
            moved_to TEXT,
            model_used TEXT,
            created_at TEXT NOT NULL,
            PRIMARY KEY (message_id, owner, account_id)
        )
    """)
    # Backfill migration: older installs created the table with
    # message_id as a bare PK and no owner column. Add the column +
    # promote it into the PK by rebuild-copy-swap (SQLite can't ALTER PK).
    try:
        _cols = [r[1] for r in conn.execute("PRAGMA table_info(email_tags)")]
        _pk_cols = [r[1] for r in sorted(conn.execute("PRAGMA table_info(email_tags)").fetchall(), key=lambda row: row[5] or 99) if r[5]]
        if "owner" not in _cols:
            conn.execute("ALTER TABLE email_tags ADD COLUMN owner TEXT DEFAULT ''")
            _cols.append("owner")
        if "account_id" not in _cols:
            conn.execute("ALTER TABLE email_tags ADD COLUMN account_id TEXT DEFAULT ''")
            _cols.append("account_id")
        if _pk_cols != ["message_id", "owner", "account_id"]:
            # Rebuild with account-aware composite PK. Existing rows get
            # account_id='' and are still readable as legacy fallback rows;
            # fresh task runs write exact account ids and no longer block each
            # other when two accounts share a Message-ID.
            conn.execute("""
                CREATE TABLE IF NOT EXISTS email_tags__new (
                    message_id TEXT,
                    owner TEXT DEFAULT '',
                    account_id TEXT DEFAULT '',
                    uid TEXT, folder TEXT, subject TEXT, sender TEXT,
                    tags TEXT, spam_verdict INTEGER DEFAULT 0,
                    spam_reason TEXT, moved_to TEXT, model_used TEXT,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (message_id, owner, account_id)
                )
            """)
            conn.execute("""
                INSERT OR IGNORE INTO email_tags__new
                  (message_id, owner, account_id, uid, folder, subject, sender, tags,
                   spam_verdict, spam_reason, moved_to, model_used, created_at)
                SELECT message_id, COALESCE(owner, ''), COALESCE(account_id, ''), uid, folder, subject,
                       sender, tags, spam_verdict, spam_reason, moved_to,
                       model_used, created_at
                FROM email_tags
            """)
            conn.execute("DROP TABLE email_tags")
            conn.execute("ALTER TABLE email_tags__new RENAME TO email_tags")
    except Exception as _mig_e:
        # Best-effort — log via the module logger if available
        import logging as _lg
        _lg.getLogger(__name__).warning(f"email_tags owner-migration skipped: {_mig_e}")
    _ensure_owner_scoped_email_cache_table(conn, "email_calendar_extractions", """
        CREATE TABLE IF NOT EXISTS email_calendar_extractions (
            message_id TEXT,
            owner TEXT DEFAULT '',
            uid TEXT,
            event_uids TEXT DEFAULT '[]',
            events_created INTEGER DEFAULT 0,
            created_at TEXT NOT NULL,
            PRIMARY KEY (message_id, owner)
        )
    """, ["message_id", "owner", "uid", "event_uids", "events_created", "created_at"])
    _ensure_owner_scoped_email_cache_table(conn, "email_urgency_alerts", """
        CREATE TABLE IF NOT EXISTS email_urgency_alerts (
            message_id TEXT,
            owner TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            PRIMARY KEY (message_id, owner)
        )
    """, ["message_id", "owner", "created_at"])
    # (`B1480`: this table also kept each urgent email's uid, folder, subject,
    # sender, urgency and the model's reason, and nothing read them — it is the
    # set of messages already alerted about. An install that has those columns
    # keeps them; nothing new is written to them.)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS email_event_seen (
            owner TEXT NOT NULL,
            account_key TEXT NOT NULL,
            folder TEXT NOT NULL,
            message_key TEXT NOT NULL,
            first_seen_at TEXT NOT NULL,
            PRIMARY KEY (owner, account_key, folder, message_key)
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS email_message_index (
            owner TEXT NOT NULL DEFAULT '',
            account_key TEXT NOT NULL DEFAULT '',
            folder TEXT NOT NULL,
            uid TEXT NOT NULL,
            message_id TEXT,
            subject TEXT,
            from_name TEXT,
            from_address TEXT,
            to_text TEXT,
            cc_text TEXT,
            date_iso TEXT,
            date_display TEXT,
            date_epoch REAL DEFAULT 0,
            size INTEGER DEFAULT 0,
            flags TEXT DEFAULT '',
            has_attachments INTEGER DEFAULT 0,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (owner, account_key, folder, uid)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS ix_email_message_index_folder_date
        ON email_message_index(owner, account_key, folder, date_epoch DESC)
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS ix_email_message_index_message_id
        ON email_message_index(owner, account_key, message_id)
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS email_body_preview_cache (
            owner TEXT NOT NULL DEFAULT '',
            account_key TEXT NOT NULL DEFAULT '',
            folder TEXT NOT NULL,
            uid TEXT NOT NULL,
            message_id TEXT,
            payload_json TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (owner, account_key, folder, uid)
        )
    """)
    conn.execute("""
        CREATE INDEX IF NOT EXISTS ix_email_body_preview_message_id
        ON email_body_preview_cache(owner, account_key, message_id)
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS email_attachment_metadata_cache (
            owner TEXT NOT NULL DEFAULT '',
            account_key TEXT NOT NULL DEFAULT '',
            folder TEXT NOT NULL,
            uid TEXT NOT NULL,
            message_id TEXT,
            attachments_json TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (owner, account_key, folder, uid)
        )
    """)
    # (`B1466`: an `email_boundaries` cache was created here for LLM-detected
    # signature/quote offsets. Its writer was retired and nothing filled it, so
    # it is no longer created; an install that has the table keeps it, empty.)
    # Lazy migration: add account_id column to scheduled_emails if missing
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(scheduled_emails)").fetchall()]
        if "account_id" not in cols:
            conn.execute("ALTER TABLE scheduled_emails ADD COLUMN account_id TEXT")
        if "pantheon_kind" not in cols:
            conn.execute("ALTER TABLE scheduled_emails ADD COLUMN pantheon_kind TEXT")
        if "odysseus_kind" in cols:
            # `B1161`. The column was `odysseus_kind` before the rename, and
            # adding `pantheon_kind` beside it copied nothing, so a row queued
            # before the upgrade — a reminder, an alert — went out as
            # `X-Pantheon-Kind: scheduled`. Carried across on every start
            # rather than only the one that adds the column, because an
            # install that has already upgraded holds such rows now; a row
            # Pantheon queued has its own kind and is left alone.
            conn.execute(
                "UPDATE scheduled_emails SET pantheon_kind = odysseus_kind "
                "WHERE (pantheon_kind IS NULL OR pantheon_kind = '') "
                "AND odysseus_kind IS NOT NULL AND odysseus_kind != ''"
            )
        if "owner" not in cols:
            conn.execute("ALTER TABLE scheduled_emails ADD COLUMN owner TEXT DEFAULT ''")
        if "claimed_at" not in cols:
            # When a poller took the row to send it (`_give_back_cut_off_sends`).
            conn.execute("ALTER TABLE scheduled_emails ADD COLUMN claimed_at TEXT")
        conn.execute("CREATE INDEX IF NOT EXISTS ix_scheduled_emails_owner_status ON scheduled_emails(owner, status)")
        # Backfill owner on legacy rows from the owning email account so the
        # owner-scoped list/cancel routes surface pre-migration scheduled
        # sends to the right user (the poller already resolves these by
        # account at send time; this aligns the UI with that).
        legacy_accounts = conn.execute(
            "SELECT DISTINCT account_id FROM scheduled_emails "
            "WHERE (owner IS NULL OR owner = '') AND account_id IS NOT NULL AND account_id != ''"
        ).fetchall()
        if legacy_accounts:
            try:
                from core.database import SessionLocal as _SL, EmailAccount as _EA
                _db = _SL()
                try:
                    for (acct_id,) in legacy_accounts:
                        row = _db.query(_EA.owner).filter(_EA.id == acct_id).first()
                        acct_owner = (row[0] or "") if row else ""
                        if acct_owner:
                            conn.execute(
                                "UPDATE scheduled_emails SET owner = ? "
                                "WHERE account_id = ? AND (owner IS NULL OR owner = '')",
                                (acct_owner, acct_id),
                            )
                finally:
                    _db.close()
            except Exception:
                pass
    except Exception:
        pass
    # Per-sender signature cache. Populated by `learn_sender_signatures`.
    # Message sender addresses are global, so signatures must be scoped to the
    # mailbox owner before `/read` returns them to the renderer.
    _ensure_sender_signatures_table(conn)
    conn.commit()
    conn.close()


_init_scheduled_db()


# `B988`. These two were a second door onto `settings.json`: a raw
# `json.loads` of the file and an `atomic_write_json` back, beside
# `src.settings`' cached one. The save never invalidated that cache, so for up
# to `_CACHE_TTL` every `get_setting` reader answered the value from before the
# save, and any `src.settings` writer in that window saved its cached copy over
# it. Measured on `0317787`: `PUT /api/email/config` stored `email_auto_tag:
# true`, `get_setting` still answered `False`, and one unrelated
# `save_settings(load_settings())` put `false` back on disk. They are now the
# one door (`Law 7`) — the `P3-16` refusal to overwrite an unreadable file, the
# defaults merge and the cache invalidation come with it. The names stay
# because `email_routes` and `email_pollers` import them, and the module is
# looked up at call time so a test (or a reload) that redirects
# `src.settings` redirects these too.
def _load_settings():
    import src.settings as _settings
    return _settings.load_settings()


def _save_settings(settings):
    import src.settings as _settings
    _settings.save_settings(settings)


def _get_email_config(account_id: str | None = None, owner: str = "") -> dict:
    """Return IMAP/SMTP config as a dict.

    Resolution order:
      1. If account_id given → that specific EmailAccount row.
      2. Else → the row with is_default=True (scoped to `owner` when given).
      3. Else → the first enabled row (scoped to `owner` when given).
      4. Else → legacy flat keys in data/settings.json (kept for envs
         where the migration hasn't run yet or accounts table is empty).
      5. Else → env vars (SMTP_HOST / IMAP_HOST / ...).

    Returned dict always has the same shape as before; an `account_id` key is
    added so callers can stamp derivative records (email_ai_replies etc.).

    SECURITY: without `owner`, the fallback queries (is_default, first-enabled)
    don't filter by user — so on a multi-user deploy a brand-new account would
    inherit whoever else's IMAP/SMTP creds happened to be the default. Pass
    `owner` from the route's auth dependency to scope the lookup.
    """
    import os
    from core.database import SessionLocal as _SL, EmailAccount as _EA

    def _owner_or_matching_legacy_account(query):
        if not owner:
            return query
        from sqlalchemy import and_, or_
        unowned = or_(_EA.owner == None, _EA.owner == "")  # noqa: E711
        same_mailbox = or_(_EA.imap_user == owner, _EA.from_address == owner)
        return query.filter(or_(_EA.owner == owner, and_(unowned, same_mailbox)))

    resolved_id = None
    row = None
    try:
        db = _SL()
        try:
            if account_id:
                row = db.query(_EA).filter(_EA.id == account_id, _EA.enabled == True).first()  # noqa: E712
                # If the resolved row isn't visible to this owner, treat as
                # not-found rather than silently serving it. This is a defense
                # in depth — `require_owner` already calls `_assert_owns_account`
                # for query-param account_ids, but other callers (cookbook
                # rules, scheduled poller) may not. Ownerless legacy rows are
                # only visible on a mailbox match, same as the fallback below.
                if row is not None and owner and not _account_visible_to_owner(row, owner):
                    row = None
            # Fallback path — restrict to this owner's accounts so we don't
            # leak another user's default mailbox to an unconfigured user.
            if row is None:
                q = db.query(_EA).filter(_EA.is_default == True, _EA.enabled == True)  # noqa: E712
                q = _owner_or_matching_legacy_account(q)
                row = q.first()
            if row is None:
                q = db.query(_EA).filter(_EA.enabled == True)  # noqa: E712
                q = _owner_or_matching_legacy_account(q)
                row = q.order_by(_EA.created_at.asc()).first()
            if row is not None:
                resolved_id = row.id
                cfg = {
                    "account_id": row.id,
                    "account_name": row.name,
                    # `B2096`: whose certificate pins the connections read
                    # (`src/mail_tls.py`), the account's owner whoever asks.
                    "owner": row.owner or "",
                    # `B2102`: who asked, so a connection made from this cfg
                    # (`_send_smtp_message`) is asked of them too.
                    "asked_by": owner or "",
                    "smtp_host": row.smtp_host or "",
                    "smtp_port": int(row.smtp_port or 465),
                    "smtp_security": _smtp_security_mode({"smtp_security": getattr(row, "smtp_security", ""), "smtp_port": row.smtp_port}),
                    "smtp_user": row.smtp_user or "",
                    "smtp_password": _decrypt(row.smtp_password or ""),
                    "imap_host": row.imap_host or "",
                    "imap_port": int(row.imap_port or 993),
                    "imap_user": row.imap_user or "",
                    "imap_password": _decrypt(row.imap_password or ""),
                    "imap_starttls": bool(row.imap_starttls),
                    "from_address": row.from_address or row.imap_user or "",
                    "oauth_provider": row.oauth_provider or "",
                    "oauth_access_token": row.oauth_access_token or "",
                    "oauth_refresh_token": row.oauth_refresh_token or "",
                    "oauth_token_expiry": row.oauth_token_expiry or "",
                    "display_name": row.display_name or "",
                }
                is_oauth = bool(cfg.get("oauth_provider"))
                if not is_oauth and not (cfg["smtp_host"] and cfg["smtp_user"] and cfg["smtp_password"]):
                    logger.warning(f"SMTP not configured for account {row.name!r}")
                if not is_oauth and not (cfg["imap_host"] and cfg["imap_user"] and cfg["imap_password"]):
                    logger.warning(f"IMAP not configured for account {row.name!r}")
                return cfg
        finally:
            db.close()
    except Exception as e:
        logger.debug(f"email_accounts lookup failed, falling back to settings.json: {e}")

    # Legacy fallback — flat keys in settings.json / env vars
    settings = _load_settings()
    # `H07`. Ten fields that read `settings.get(k, os.environ.get(K, ""))` — a
    # dict default, which fires on **absence** and not on blank. This is the
    # same idiom that killed CardDAV's three env credentials permanently the
    # first time anyone pressed Remove. It is latent rather than live here only
    # because no writer creates these flat keys any more; one future write of
    # `""` reproduces it across a whole mail configuration, and there would be
    # nothing in `settings.json` to see. Named before it fires.
    from src.settings import env_backed
    _v = lambda k, e, d="": env_backed(settings, k, e, d)  # noqa: E731
    # Audit 2026-11-11 #10. The flat keys and the env are the install's own
    # mailbox: whoever runs the instance's, and the system's (a poller asks
    # with no owner). A member with no account of their own has none
    # configured; they were handed this one, passwords included.
    if owner:
        from src.mail_reach import runs_instance
        if not runs_instance(owner):
            _v = lambda k, e, d="": d  # noqa: E731
    cfg = {
        "account_id": resolved_id,
        "account_name": "legacy",
        "owner": "",   # `B2096`: the install's one mailbox, nobody's own pins
        "asked_by": owner or "",   # `B2102`
        "smtp_host": _v("smtp_host", "SMTP_HOST"),
        "smtp_port": int(_v("smtp_port", "SMTP_PORT", "465") or 465),
        "smtp_security": _smtp_security_mode({
            "smtp_security": _v("smtp_security", "SMTP_SECURITY"),
            "smtp_port": _v("smtp_port", "SMTP_PORT", "465"),
        }),
        "smtp_user": _v("smtp_user", "SMTP_USER"),
        "smtp_password": _v("smtp_password", "SMTP_PASSWORD"),
        "imap_host": _v("imap_host", "IMAP_HOST"),
        "imap_port": int(_v("imap_port", "IMAP_PORT", "993") or 993),
        "imap_user": _v("imap_user", "IMAP_USER"),
        "imap_password": _v("imap_password", "IMAP_PASSWORD"),
        # `B20`. The eleventh field. `H07` converted the ten above and left this
        # one on `settings.get(k, True)`, so `IMAP_STARTTLS` was honoured by
        # `mcp_servers/email_server.py`'s `_load_config` and ignored here — same host, same
        # mailbox, two answers. Measured with the variable set to `false` and
        # nothing else configured: that resolver said False, this one said True,
        # and `_imap_connect` therefore dialled a plaintext socket at an
        # implicit-TLS port and failed every poll with nothing in settings.json
        # to look at.
        #
        # This is NOT the `H06` shape. The default here is truthy, but the read
        # is `settings.get` on a flat key that `DEFAULT_SETTINGS` does not ship,
        # so no merge fires and no default is materialised — `setting_is_explicit`
        # has nothing to compare against and is the wrong tool. `env_backed` is
        # the right one and is what the other ten already use.
        "imap_starttls": _starttls(_v("imap_starttls", "IMAP_STARTTLS", "true")),
        "from_address": _v("email_from", "EMAIL_FROM"),
    }
    # `P23-07` (`PERF-M-16`): a state, said once per process per account — it
    # was two WARNING lines on every mail request and every minute's poll.
    from src.log_once import clear as _clear_said, log_once
    _who = cfg.get("account_name") or account_id or "default"
    for _kind, _ok in (("SMTP", cfg["smtp_host"] and cfg["smtp_user"] and cfg["smtp_password"]),
                       ("IMAP", cfg["imap_host"] and cfg["imap_user"] and cfg["imap_password"])):
        _key = f"mail-not-configured:{_kind}:{_who}"
        if _ok:
            _clear_said(_key)
        else:
            log_once(logger, logging.WARNING, _key,
                     "%s not configured — add an Email Account in Settings or set env vars", _kind)
    return cfg


def _list_email_accounts() -> list[dict]:
    """Return all enabled accounts in creation order. Used by background loops
    that iterate over every account (auto-summarize, urgency, etc.)."""
    from core.database import SessionLocal as _SL, EmailAccount as _EA
    try:
        db = _SL()
        try:
            rows = (
                db.query(_EA)
                .filter(_EA.enabled == True)  # noqa: E712
                .order_by(_EA.is_default.desc(), _EA.created_at.asc())
                .all()
            )
            return [_get_email_config(r.id) for r in rows]
        finally:
            db.close()
    except Exception as e:
        logger.debug(f"_list_email_accounts failed, returning [default]: {e}")
        return [_get_email_config()]


# ── IMAP helpers ──

def _coerce_imap_timeout_seconds(raw: str | None) -> int:
    try:
        value = int(raw or "30")
    except (TypeError, ValueError):
        value = 30
    return max(5, min(value, 300))


_IMAP_TIMEOUT_SECONDS = _coerce_imap_timeout_seconds(os.environ.get("PANTHEON_IMAP_TIMEOUT_SECONDS"))

# `P23-07` (`PERF-M-10`). How long opening a connection may take — the TCP
# connect, the TLS handshake and the server's greeting — apart from the reads
# after it. imaplib takes one timeout for all of it, so a mail server on an
# address that drops packets was reported after the whole 30 s (measured on
# `32df791`: `GET /api/email/unread-state` 30.0 s, `GET /api/email/list`
# 30.0 s). A reachable server has greeted well inside five seconds; the reads
# that follow keep the full timeout (a large mailbox's UID SEARCH can be slow).
#
# `B1526`: the same five seconds open the routes' SMTP sender
# (`_send_smtp_message`), so the number is stated once for both openers and
# `_IMAP_CONNECT_SECONDS` keeps its name for the IMAP side and its tests.
_MAIL_CONNECT_SECONDS = 5
_IMAP_CONNECT_SECONDS = _MAIL_CONNECT_SECONDS

#: `B2032`. Bound at import: tests put fakes with no `error` in for `imaplib.IMAP4`.
_IMAP_ERROR = imaplib.IMAP4.error


def _imap_greeted(open_imap, host, port, **kwargs):
    """`B2032`. ``open_imap(host, port, **kwargs)``, imaplib's IMAP4 or
    IMAP4_SSL, with a greeting that is not an IMAP server's said in our words.
    imaplib's error quotes the first line the server sent, an SSH banner say,
    and every route that shows `str(e)` for a mail connection repeated it. The
    same class is raised, so every handler catches what it caught; a timeout or
    a refused connection is not this error and is left as it is."""
    try:
        return open_imap(host, port, **kwargs)
    except _IMAP_ERROR as exc:
        logger.warning("IMAP server %s:%s did not greet as one: %r", host, port, str(exc)[:200])
        raise type(exc)(f"The server at {host}:{port} did not answer like an IMAP server.") from None


def _open_imap_connection(
    host: str,
    port: int,
    *,
    starttls: bool,
    timeout: int = _IMAP_TIMEOUT_SECONDS,
    ssl_context=None,
    owner: str = "",
    reach=None,
):
    """Open an IMAP connection using the configured security mode.

    `B2096`: the TLS is opened with `src/mail_tls.py`'s context for the host
    unless the caller hands one in, and the certificate is checked before the
    connection is returned, so no caller can sign in to a server it has not
    checked. `owner` names whose pins are read.

    `B2102`: the socket is opened by `src/mail_reach.py` under `reach`
    (`mail_reach.reach_for`, asked by the caller of the account's owner and of
    whoever asked); none is a member's, the narrowest.
    """
    port = int(port or 993)
    # `B1963`: 993 is implicit TLS (RFC 8314), so the port wins over a STARTTLS
    # flag left on (the column default, and the form's for a custom host): a
    # plain socket there waits for a greeting the server never sends. Upstream
    # Odysseus #6990.
    if starttls and port == 993:
        starttls = False
    full = timeout
    timeout = min(full, _IMAP_CONNECT_SECONDS) if full else _IMAP_CONNECT_SECONDS
    if starttls or port == 993:
        ssl_context = ssl_context or _mail_tls.context_for(owner, host, port)
    plain = _mail_reach.pinned(imaplib.IMAP4, reach)
    if starttls:
        conn = _imap_greeted(plain, host, port, timeout=timeout)
        try:
            with _mail_tls.handshake(host, port):
                conn.starttls(ssl_context=ssl_context)
        except Exception:
            # Don't leak the open plain socket if the STARTTLS upgrade is
            # rejected; close it before propagating. (#3174)
            try:
                conn.shutdown()
            except Exception:
                pass
            raise
        _mail_tls.check_connection(conn, owner, host, port)
    elif port == 993:
        with _mail_tls.handshake(host, port):
            conn = _imap_greeted(_mail_reach.pinned(imaplib.IMAP4_SSL, reach), host, port,
                                 timeout=timeout, ssl_context=ssl_context)
        _mail_tls.check_connection(conn, owner, host, port)
    else:
        conn = _imap_greeted(plain, host, port, timeout=timeout)
    try:
        conn.sock.settimeout(full)   # the session's reads: the full timeout
    except Exception:
        pass
    # Raise the IMAP line-length limit from the default 1 MB to 50 MB so that
    # large mailboxes (tens of thousands of messages) don't crash with
    # "got more than 1000000 bytes" on UID SEARCH ALL.  (#2883)
    imaplib._MAXLINE = 50_000_000
    return conn

def _imap_connect(account_id: str | None = None, owner: str = "",
                  timeout: int = _IMAP_TIMEOUT_SECONDS):
    # SECURITY: passing `owner` scopes the fallback config lookup so a brand
    # new user doesn't get connected against another user's default mailbox
    # when they have no account configured.
    #
    # `timeout` is overridable so short-lived callers (e.g. the service-health
    # probe) can impose a tighter budget than the default IMAP timeout.
    cfg = _get_email_config(account_id, owner=owner)
    # Send-only (SMTP-only) account: no IMAP host means there is no inbox to
    # read. Bail out with a clear, typed error instead of handing an empty
    # host to imaplib — IMAP4("", 993) silently dials localhost:993 and fails
    # with a confusing "[Errno 111] Connection refused" on every inbox poll.
    if not cfg.get("imap_host"):
        raise EmailNotConfiguredError(
            f"IMAP is not configured for account {cfg.get('account_name') or 'default'!r}"
        )
    # Connection mode:
    #   port 993 → implicit SSL (IMAPS), whatever the STARTTLS flag (`B1963`)
    #   STARTTLS on + any other port → plain + upgrade
    #   STARTTLS off + any other port → plain (local Dovecot, custom ports)
    # The last branch is critical: previously this fell into IMAP4_SSL
    # for any non-STARTTLS port, which would fail the TLS handshake on
    # plain local servers (Dovecot on 31143, etc.).
    conn = _open_imap_connection(
        cfg["imap_host"],
        cfg["imap_port"],
        starttls=bool(cfg.get("imap_starttls")),
        timeout=timeout,
        owner=str(cfg.get("owner") or ""),
        # `B2102`: the account's owner and whoever asked, the narrower winning.
        reach=_mail_reach.reach_for(cfg.get("owner"), owner),
    )
    try:
        _mail_auth.authenticate_imap(conn, cfg)
    except Exception:
        # A failed AUTHENTICATE (e.g. an Office 365 app password on an
        # MFA-enabled tenant, #3174, or an expired/revoked OAuth token)
        # otherwise orphans the already-connected socket; close it before
        # propagating so a misconfigured account can't leak one descriptor
        # per retry / background poller pass.
        try:
            conn.shutdown()
        except Exception:
            pass
        raise
    return conn


from contextlib import contextmanager


# Filled in by setup_email_routes() once its closure-scoped pool helpers are
# defined. Keyed so we can swap them out in tests.
_POOL_HOOKS: dict = {"connect": None, "release": None}


@contextmanager
def _imap(account_id: str | None = None, owner: str = ""):
    """IMAP connection scoped to a `with` block.

    Uses the connection pool when available so we don't pay the
    TCP+TLS+LOGIN handshake (~30-100ms with Dovecot) on every request.
    Falls back to a fresh connect+logout pair before `setup_email_routes()`
    has run (e.g. background pollers spinning up early).

    SECURITY: `owner` flows through `_imap_connect` → `_get_email_config`
    so the fallback config lookup (when `account_id` is missing) is scoped
    to this user's accounts.
    """
    pool_connect = _POOL_HOOKS.get("connect")
    pool_release = _POOL_HOOKS.get("release")
    if pool_connect and pool_release:
        # SECURITY: forward owner so the pool slot is per-user and the
        # fresh-connection fallback runs through a scoped config lookup.
        try:
            conn, _reused = pool_connect(account_id, owner=owner)
        except TypeError:
            # Older hook signature without owner — fall back transparently.
            conn, _reused = pool_connect(account_id)
        ok = True
        try:
            yield conn
        except Exception:
            ok = False
            raise
        finally:
            try:
                try:
                    pool_release(account_id, conn, ok=ok, owner=owner)
                except TypeError:
                    pool_release(account_id, conn, ok=ok)
            except Exception:
                pass
        return
    # Fallback: plain connect+logout. Used pre-setup or in tests.
    conn = _imap_connect(account_id, owner=owner)
    try:
        yield conn
    finally:
        try:
            conn.logout()
        except Exception:
            pass


# `B1232`. The header decode lives in `src/mail_headers.py` now, so the agent's
# mail tools (`mcp_servers/email_server.py`, a separate process that cannot
# import this module) read an 8-bit Subject the way this module does. This
# name is kept for its importers here and in `src/builtin_actions.py` and
# `routes/document/document_routes.py` (`Law 1`); it is the same object.
from src.mail_headers import decode_header as _decode_header  # noqa: E402


def _detect_sent_folder(conn):
    """Find the server's Sent folder name. Returns 'Sent' if nothing matches.

    Different IMAP servers expose the sent folder under different names:
      Dovecot/typical: "Sent"
      Gmail:          "[Gmail]/Sent Mail"
      Outlook/EWS:    "Sent Items"
      Some hosts:     "INBOX.Sent"
    """
    candidates = ("Sent", "[Gmail]/Sent Mail", "Sent Mail", "Sent Items", "INBOX.Sent")
    try:
        status, folders = conn.list()
        if status != "OK" or not folders:
            return "Sent"
        names = []
        for f in folders:
            decoded = f.decode() if isinstance(f, bytes) else str(f)
            m = re.search(r'"([^"]*)"\s*$|(\S+)\s*$', decoded)
            if m:
                names.append(m.group(1) or m.group(2))
        # Prefer \Sent flag in LIST response if present.
        for f in folders:
            decoded = f.decode() if isinstance(f, bytes) else str(f)
            if r"\Sent" in decoded:
                m = re.search(r'"([^"]*)"\s*$|(\S+)\s*$', decoded)
                if m:
                    return m.group(1) or m.group(2)
        for c in candidates:
            if c in names:
                return c
    except Exception:
        pass
    return "Sent"


def _detect_drafts_folder(conn):
    """Find the server's Drafts folder name. Gmail usually exposes
    "[Gmail]/Drafts"; other servers often use "Drafts"."""
    candidates = ("Drafts", "[Gmail]/Drafts", "Draft", "INBOX.Drafts")
    try:
        status, folders = conn.list()
        if status != "OK" or not folders:
            return "Drafts"
        names = []
        for f in folders:
            decoded = f.decode() if isinstance(f, bytes) else str(f)
            m = re.search(r'"([^"]*)"\s*$|(\S+)\s*$', decoded)
            if m:
                names.append(m.group(1) or m.group(2))
        for f in folders:
            decoded = f.decode() if isinstance(f, bytes) else str(f)
            if r"\Drafts" in decoded or r"\Draft" in decoded:
                m = re.search(r'"([^"]*)"\s*$|(\S+)\s*$', decoded)
                if m:
                    return m.group(1) or m.group(2)
        for c in candidates:
            if c in names:
                return c
    except Exception:
        pass
    return "Drafts"


def _detect_spam_folder(conn):
    """Find the server's Junk/Spam folder name, if any."""
    try:
        status, folders = conn.list()
        if status != "OK" or not folders:
            return None
        preferred = None
        fallback = None
        for f in folders:
            decoded = f.decode() if isinstance(f, bytes) else str(f)
            m = re.search(r'"([^"]*)"\s*$|(\S+)\s*$', decoded)
            if not m:
                continue
            name = m.group(1) or m.group(2)
            if r"\Junk" in decoded:
                preferred = name
                break
            low = name.lower()
            if low in ("junk", "spam", "junk mail", "junk e-mail") or low.endswith("/junk") or low.endswith("/spam"):
                fallback = fallback or name
        return preferred or fallback
    except Exception:
        return None


def _imap_move(uid, dest, src="INBOX", account_id: str | None = None, owner: str = ""):
    """Move a single IMAP UID from src folder to dest. Returns True on success."""
    c = None
    try:
        c = _imap_connect(account_id, owner=owner)
        c.select(_q(src))
        # Callers pass a real IMAP UID (from conn.uid("SEARCH", ...)). copy()
        # and store() operate on message SEQUENCE NUMBERS, so addressing them
        # with a UID moved/deleted the wrong message (or silently no-oped when
        # the UID exceeded the message count). Use the UID commands, matching
        # the move/delete path in email_routes.py.
        status, _ = c.uid("COPY", uid, _q(dest))
        if status != "OK":
            return False
        c.uid("STORE", uid, "+FLAGS", "\\Deleted")
        expunge_only(c, [uid])
        return True
    except Exception as e:
        logger.warning(f"IMAP move {uid} → {dest} failed: {e}")
        return False
    finally:
        if c:
            try:
                c.logout()
            except Exception:
                pass


def _extract_attachment_text(msg, max_chars: int = 6000) -> str:
    """Pull readable text out of an email's attachments — PDF, plain text,
    markdown, csv, log. Caps total at `max_chars`. Returns a
    formatted string with `[Attachment: filename]\\n<content>` blocks
    separated by `---`. Empty string if there's nothing useful.

    PDF text is extracted by `src.personal_docs.extract_pdf_text`, which uses
    **pypdf** (BSD-3-Clause). PyMuPDF is not used on this path and is not
    required for it; this docstring previously credited PyMuPDF, which was
    wrong. See CREDITS.md § "PyMuPDF — scope and licence".

    Used by the summarize/reply pipeline so an email like "see attached
    invoice" produces a summary that actually references the invoice.
    """
    if not msg or not msg.is_multipart():
        return ""
    out_parts: list[str] = []
    total = 0
    import os as _os
    import tempfile as _tempfile
    for part in msg.walk():
        if part.is_multipart():
            continue
        cd = str(part.get("Content-Disposition", ""))
        ct = (part.get_content_type() or "").lower()
        if ct in ("text/plain", "text/html") and "attachment" not in cd.lower():
            continue
        filename = part.get_filename() or ""
        if filename:
            try:
                filename = _decode_header(filename)
            except Exception:
                pass
        fname_lower = (filename or "").lower()
        payload = part.get_payload(decode=True)
        if not payload:
            continue
        # Cap per-attachment size to avoid huge PDFs blowing the budget.
        if len(payload) > 2_000_000:
            continue
        text = ""
        try:
            if ct == "application/pdf" or fname_lower.endswith(".pdf"):
                tmp = _tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
                try:
                    tmp.write(payload)
                    tmp.close()
                    from src.personal_docs import extract_pdf_text
                    text = extract_pdf_text(tmp.name) or ""
                finally:
                    try:
                        _os.unlink(tmp.name)
                    except Exception:
                        pass
            elif ct.startswith("text/") or fname_lower.endswith((".txt", ".md", ".csv", ".log", ".json")):
                text = payload.decode("utf-8", errors="replace")
        except Exception as e:
            logger.debug(f"attachment-text extract failed for {filename}: {e}")
            continue
        text = (text or "").strip()
        if not text:
            continue
        remaining = max_chars - total
        if remaining <= 0:
            break
        snippet = text[:remaining]
        out_parts.append(f"[Attachment: {filename or 'file'}]\n{snippet}")
        total += len(snippet)
        if total >= max_chars:
            break
    return "\n\n---\n\n".join(out_parts)


def _made_up_attachment_name(idx, ct: str) -> str:
    """The name of an attachment its sender did not name: from its type."""
    ct = str(ct or "")
    ext = "eml" if ct == "message/rfc822" else (ct.split("/")[-1] if "/" in ct else "bin")
    return f"attachment_{idx}.{ext}"


def _shown_listed_name(item: dict) -> dict:
    """A listing entry saved before `B1000` (`email_attachment_metadata_cache`)
    holds the raw decoded name — a folder, a bidi override — so it is shown
    the way a fresh listing shows it, and agrees with the download."""
    if not isinstance(item, dict) or not isinstance(item.get("filename"), str):
        return item
    shown = display_name(item["filename"]) or _made_up_attachment_name(
        item.get("index", 0), item.get("content_type"))
    return item if shown == item["filename"] else {**item, "filename": shown}


def _attachment_filename(part, idx: int) -> str:
    """What attachment *idx* is called: the sender's name for it, decoded and
    made safe to show (`src/file_names.display_name` — no folder, no control
    or bidi characters, so `invoice<U+202E>FDP.exe` cannot draw itself as
    `invoiceexe.PDF`), or a name made up from its type when it has none.

    `B1000`. The one answer the listing, the extraction cache, the download,
    the forward and the document opener all give. The listing and the
    extraction each computed it, and the extraction then mangled it (every
    character outside `\\w`, `\\s`, `-` and `.` → `_`), so the chip said
    `Q3 Board Pack – final (v2).pdf` and the file that downloaded said
    `Q3 Board Pack _ final _v2_.pdf`.
    """
    ct = part.get_content_type()
    made_up = _made_up_attachment_name(idx, ct)
    filename = part.get_filename()
    if not filename:
        return made_up
    filename = display_name(_decode_header(filename))
    if not filename:
        return made_up
    if ct == "message/rfc822" and not re.search(r"\.[A-Za-z0-9]{1,8}$", filename):
        filename = f"{filename}.eml"
    return filename


def _iter_attachment_parts(msg):
    """``(index, part)`` for every part the reader lists as an attachment, in
    the order that numbers them. One walk, so an index means the same part to
    the listing, the extraction and the name lookup."""
    if not msg.is_multipart():
        return
    idx = 0
    for part in msg.walk():
        cd = str(part.get("Content-Disposition", ""))
        ct = part.get_content_type()
        is_attached_email = ct == "message/rfc822" and ("attachment" in cd.lower() or part.get_filename())
        if part.is_multipart() and not is_attached_email:
            continue
        # Skip text/html body parts (only consider real attachments)
        if ct in ("text/plain", "text/html") and "attachment" not in cd:
            continue
        yield idx, part
        idx += 1


def _attachment_name(msg, index: int) -> str | None:
    """The name attachment *index* is shown, downloaded and sent under, or
    None when the message has no such attachment."""
    for idx, part in _iter_attachment_parts(msg):
        if idx == index:
            return _attachment_filename(part, idx)
    return None


def _list_attachments_from_msg(msg):
    """Return a list of attachment metadata from an email message."""
    attachments = []
    for idx, part in _iter_attachment_parts(msg):
        cd = str(part.get("Content-Disposition", ""))
        ct = part.get_content_type()
        filename = _attachment_filename(part, idx)
        payload = part.get_payload(decode=True)
        if payload is None and ct == "message/rfc822":
            try:
                payload = part.as_bytes()
            except Exception:
                payload = b""
        size = len(payload) if payload is not None else 0
        content_id = (part.get("Content-ID") or "").strip().strip("<>")
        attachments.append({
            "index": idx,
            "filename": filename,
            "content_type": ct,
            "size": size,
            "is_inline": "inline" in cd.lower(),
            "content_id": content_id,
        })
    return attachments


def _is_likely_signature_image_attachment(att: dict) -> bool:
    """Match the reader's inline signature/logo image filter — by name only.

    `P2-12`. This used to end ``return 0 < size < 30 * 1024``, so **any** image
    under 30 KB was a "signature": measured, a 640×400 screenshot PNG is
    15.9 KB and a 320×240 JPEG 17.3 KB, and both were demoted into the reader's
    collapsed "Hidden inline attachments" section and left out of the
    download-all ZIP. The two filename shapes below are what mail clients
    actually stamp on the images they inline (Outlook's ``image001.png``, a
    ``logo``/``signature`` part), and they stay (`D-2026-08-26-06`). Size was
    never evidence of anything.

    The same predicate lives in ``static/js/emailLibrary.js``
    (``_isLikelySignatureImage``) and the two must agree: the reader decides
    which chips count toward the ZIP button and this decides what the ZIP holds.

    Not a security control. A demoted chip was still a chip, still clickable
    and downloadable; every route that serves one sends it as an attachment.
    The one route that serves sender bytes inline, ``/inline-image``, has its
    own ``image/`` check and does not read this.
    """
    filename = str((att or {}).get("filename") or "").lower()
    if not re.search(r"\.(png|jpe?g|gif|bmp|svg|webp)$", filename):
        return False
    if re.search(r"^image\d{3,}\.(png|jpe?g|gif)$", filename):
        return True
    if re.search(r"^(signature|logo|sig|footer|banner)[-_\d]*\.(png|jpe?g|gif|svg)$", filename):
        return True
    return False


def _is_signature_or_small_image_attachment(att: dict) -> bool:
    """The filter exactly as it stood before `P2-12`: a signature name, or any image under 30 KB.

    Kept for the related-thread lookup and nothing else. `D-2026-08-26-06`
    dropped the size clause from what the reader shows and the ZIP carries,
    and ruled the lookup out of scope: *"pin `_has_visible_attachments` to the
    old predicate … the related-thread lookup is out of scope and stays out."*
    Two things in that lookup read this, and both keep their old answer —
    whether the reader goes searching earlier messages in the thread at all
    (``_has_visible_attachments``), and which of their attachments it brings
    back (``routes/email_routes._related_thread_attachments_sync``).
    """
    if _is_likely_signature_image_attachment(att):
        return True
    filename = str((att or {}).get("filename") or "").lower()
    if not re.search(r"\.(png|jpe?g|gif|bmp|svg|webp)$", filename):
        return False
    size = int((att or {}).get("size") or 0)
    return 0 < size < 30 * 1024


def _has_visible_attachments(msg) -> bool:
    """True when the message has an attachment the related-thread lookup counts.

    It said *"only for attachments the reader will render as chips"* until
    `P2-12`, and that stopped being its question: the reader now shows an
    image under 30 KB as an attachment, and this still answers with the
    pre-`P2-12` predicate so a reply carrying only a small screenshot keeps
    sending the reader to look for the thread's earlier attachments. The name
    is kept because ``routes/email_routes.py`` imports it by that name.
    """
    return any(
        not _is_signature_or_small_image_attachment(att)
        for att in _list_attachments_from_msg(msg)
    )


def _extract_attachment_to_disk(msg, index, target_dir):
    """Extract a specific attachment to disk and return the file path.

    `B1000`. Stored as `stored_name(<its name>)` — the name the person sees,
    made safe to store, so the extraction cache reads `Q3 Board Pack – final
    (v2).pdf` and not `Q3 Board Pack _ final _v2_.pdf`. That regex kept every
    `\\s`, so a sender's name carrying CR/LF reached the disk, the forward
    token and from there an outgoing header; and it had no length cap, so a
    long non-Latin name failed with `ENAMETOOLONG`. `stored_name` never makes
    a dotfile: a sender's `.bashrc` is stored `bashrc`, and the routes that
    refuse dotfiles ask the sender's name, not this one.
    """
    for idx, part in _iter_attachment_parts(msg):
        if idx != index:
            continue
        ct = part.get_content_type()
        safe_name = stored_name(_attachment_filename(part, idx), f"attachment_{idx}")
        payload = part.get_payload(decode=True)
        if payload is None and ct == "message/rfc822":
            try:
                payload = part.as_bytes()
            except Exception:
                payload = b""
        if payload is None:
            return None
        target_dir.mkdir(parents=True, exist_ok=True)
        filepath = target_dir / safe_name
        with open(filepath, "wb") as f:
            f.write(payload)
        return filepath
    return None


# `B1822`, `B1823`. A message's body as text, and its raw HTML, are read in
# `src/mail_headers.py` now, the one definition the agent's mail tools import
# too. The names are kept (the same objects) for their importers in
# `routes/email_routes.py`, `routes/email_pollers.py`, `src/builtin_actions.py`
# and `scripts/pantheon-mail`.
from src.mail_headers import extract_html as _extract_html, extract_text as _extract_text  # noqa: E402,F401


def _fetch_sender_thread_context(sender_addr: str,
                                 exclude_uid: str = "",
                                 exclude_folder: str = "INBOX",
                                 limit: int = 3,
                                 max_chars_per_email: int = 1500,
                                 max_attachment_chars: int = 4000,
                                 account_id: str | None = None,
                                 owner: str = "") -> str:
    """Pull the last N emails from `sender_addr` (across common folders),
    extract their body snippets + attachment text, and return one formatted
    block ready to be glued into an LLM system prompt as "REFERENCED MATERIAL".

    Returns empty string if nothing useful was found. Never raises.

    Used by the AI reply path so a follow-up like "regarding question 3 of the
    document you sent" can actually quote that document instead of pretending.
    """
    if not sender_addr:
        return ""
    sender_addr = sender_addr.strip().lower()
    if not sender_addr:
        return ""

    blocks: list[str] = []
    seen_uids: set[tuple[str, str]] = set()  # (folder, uid)
    if exclude_uid:
        seen_uids.add((exclude_folder or "INBOX", str(exclude_uid)))

    conn = None
    try:
        conn = _imap_connect(account_id, owner=owner)
        for folder in ["INBOX", "Sent", "Archive", "Drafts"]:
            if len(blocks) >= limit:
                break
            try:
                st_sel, _ = conn.select(_q(folder), readonly=True)
                if st_sel != "OK":
                    continue
            except Exception:
                continue
            try:
                addr_escaped = sender_addr.replace('"', '\\"')
                status, sdata = conn.search(None, f'(FROM "{addr_escaped}")')
                if status != "OK" or not sdata or not sdata[0]:
                    continue
                uids = sdata[0].split()
                # Most recent first.
                uids = list(reversed(uids))
            except Exception:
                continue

            for raw_uid in uids:
                if len(blocks) >= limit:
                    break
                uid = raw_uid.decode() if isinstance(raw_uid, bytes) else str(raw_uid)
                key = (folder, uid)
                if key in seen_uids:
                    continue
                seen_uids.add(key)

                try:
                    st_f, msg_data = conn.fetch(raw_uid, "(RFC822)")
                    if st_f != "OK" or not msg_data:
                        continue
                    raw_bytes = None
                    for part in msg_data:
                        if isinstance(part, tuple) and len(part) >= 2 and part[1]:
                            raw_bytes = part[1]
                            break
                    if not raw_bytes:
                        continue
                    msg = email_mod.message_from_bytes(raw_bytes)
                except Exception as e:
                    logger.debug(f"sender-thread-context fetch fail uid={uid}: {e}")
                    continue

                try:
                    subj = _decode_header(msg.get("Subject", "(no subject)"))
                    date_hdr = msg.get("Date", "")
                    body_text = (_extract_text(msg) or "").strip()
                    body_text = re.sub(r"\n{3,}", "\n\n", body_text)
                    if len(body_text) > max_chars_per_email:
                        body_text = body_text[:max_chars_per_email].rstrip() + "…"
                    atts_text = _extract_attachment_text(msg, max_chars=max_attachment_chars)
                except Exception as e:
                    logger.debug(f"sender-thread-context parse fail uid={uid}: {e}")
                    continue

                if not body_text and not atts_text:
                    continue

                lines = [f"— {folder} · {date_hdr} · Subject: {subj}"]
                if body_text:
                    lines.append(body_text)
                if atts_text:
                    lines.append(atts_text)
                blocks.append("\n".join(lines))
    except Exception as e:
        logger.warning(f"sender-thread-context: imap failed: {e}")
    finally:
        if conn:
            try: conn.close()
            except Exception: pass
            try: conn.logout()
            except Exception: pass

    if not blocks:
        return ""
    return "\n\n=====\n\n".join(blocks)


def _pre_retrieve_context(
    body: str,
    sender: str,
    account_id: str | None = None,
    owner: str = "",
) -> tuple:
    """Extract key terms from an incoming email and search past emails + contacts.

    Returns (context_snippets, terms_list). Best-effort; never raises.

    Sec note: this is called from the auto-reply path. An attacker who can
    craft an inbound email's content to contain Capitalized words matching
    private context (legal/medical names, project codenames) can coerce the
    LLM reply to quote that context back in the auto-reply. To narrow the
    blast radius:
      - require terms ≥ 5 chars (was 4),
      - require multiword for an unknown sender,
      - cap to 3 terms (was 4),
      - skip entirely for senders with no prior contact / no past mail.
    """
    STOPWORDS = {"dear", "hello", "hi", "hey", "thanks", "thank", "regards",
                 "best", "kind", "sincerely", "cheers", "the", "this", "that",
                 "from", "subject", "re", "fwd", "yours", "my", "our", "your"}
    context_snippets = []
    terms_list = []
    try:
        # ── Known-sender check: only retrieve context for senders we already
        # have a relationship with. New / cold senders get an empty context.
        sender_addr = email.utils.parseaddr(sender or "")[1].lower()
        # The CardDAV address book is global admin data backed by a single
        # Radicale instance, so only fold it into reply context for an admin /
        # single-user owner. Non-admin owners still get their own (owner-scoped)
        # IMAP history below, just not the shared contacts.
        try:
            from src.tool_security import owner_is_admin
            contacts_allowed = owner_is_admin(owner or None)
        except Exception:
            contacts_allowed = not bool(owner)
        is_known = False
        if contacts_allowed:
            try:
                from routes.contacts_routes import _fetch_contacts
                for c in _fetch_contacts() or []:
                    # Contacts are normalized to plural `emails` lists, but
                    # keep the legacy singular key fallback for older data.
                    contact_emails = []
                    raw_emails = c.get("emails")
                    if isinstance(raw_emails, list):
                        contact_emails.extend(str(e or "") for e in raw_emails)
                    legacy_email = c.get("email")
                    if legacy_email:
                        contact_emails.append(str(legacy_email))
                    if any((addr or "").strip().lower() == sender_addr for addr in contact_emails):
                        is_known = True
                        break
            except Exception:
                pass
        if not is_known and sender_addr:
            try:
                with _imap(account_id, owner=owner) as _ck:
                    _ck.select("INBOX", readonly=True)
                    st_known, dk = _ck.search(None, f'(FROM "{sender_addr}")')
                    if st_known == "OK" and dk and dk[0]:
                        is_known = True
            except Exception:
                pass
        if not is_known:
            logger.info(f"Pre-retrieval skipped — unknown sender {sender_addr}")
            return [], []

        seen = set()
        multiword = []
        singleword = []
        for m in re.finditer(r"\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})\b", body or ""):
            term = m.group(1).strip()
            key = term.lower()
            if key in seen:
                continue
            first = term.split()[0].lower()
            if first in STOPWORDS:
                continue
            if len(term) < 5:
                continue
            seen.add(key)
            (multiword if " " in term else singleword).append(term)
        sender_name_clean = _decode_header(sender or "").split("<")[0].strip().lower()
        # Multiword terms are far less likely to collide with unrelated context
        # than single capitalized words. Prefer them; only fall back to
        # singletons when we don't have enough multiwords.
        ranked = [t for t in (multiword + singleword) if t.lower() != sender_name_clean]
        terms_list = ranked[:3]
        logger.info(f"Pre-retrieval terms={terms_list}")

        if not terms_list:
            return context_snippets, terms_list

        ctx_conn = None
        try:
            ctx_conn = _imap_connect(account_id, owner=owner)
            for folder in ["INBOX", "Sent", "Archive", "Drafts"]:
                try:
                    st_sel, _sd = ctx_conn.select(_q(folder), readonly=True)
                    if st_sel != "OK":
                        continue
                except Exception:
                    continue
                for term in terms_list:
                    try:
                        safe_term = term.replace('"', '').replace('\\', '')
                        st, data2 = ctx_conn.search(None, "TEXT", f'"{safe_term}"')
                        if st != "OK" or not data2 or not data2[0]:
                            continue
                        all_hits = data2[0].split()
                        hit_uids = all_hits[-2:]
                        logger.info(f"  [{folder}] term={term!r} hits={len(all_hits)}")
                        for huid in hit_uids:
                            try:
                                st2, hd = ctx_conn.fetch(huid, "(RFC822)")
                                if st2 != "OK" or not hd or not hd[0]:
                                    continue
                                hmsg = email_mod.message_from_bytes(hd[0][1])
                                hsubj = _decode_header(hmsg.get("Subject", ""))
                                hfrom = _decode_header(hmsg.get("From", ""))
                                hdate = hmsg.get("Date", "")
                                hbody = _extract_text(hmsg)[:600]
                                context_snippets.append(
                                    f"[{folder} match for \"{term}\"]\nFrom: {hfrom}\nDate: {hdate}\nSubject: {hsubj}\n{hbody}"
                                )
                            except Exception:
                                continue
                    except Exception as _e:
                        logger.warning(f"  search {folder} {term!r} failed: {_e}")
                        continue
        except Exception as _e:
            logger.warning(f"IMAP context search failed: {_e}")
        finally:
            if ctx_conn:
                try: ctx_conn.logout()
                except Exception: pass

        try:
            from routes.contacts_routes import _fetch_contacts
            all_contacts = _fetch_contacts() if contacts_allowed else []
            for term in terms_list:
                t_lower = term.lower()
                matches = [c for c in all_contacts
                           if t_lower in (c.get("name") or "").lower()
                           or any(t_lower in (e or "").lower() for e in (c.get("emails") or []))]
                for c in matches[:2]:
                    parts = [f"Name: {c.get('name','')}"]
                    if c.get("emails"):
                        parts.append(f"Email: {', '.join(c['emails'])}")
                    if c.get("phones"):
                        parts.append(f"Phone: {', '.join(c['phones'])}")
                    context_snippets.append(f"[Contact match for \"{term}\"] " + ", ".join(parts))
        except Exception:
            pass
    except Exception as e:
        logger.warning(f"Pre-retrieval failed: {e}")
    logger.info(f"Pre-retrieval snippets={len(context_snippets)}")
    return context_snippets, terms_list


_EMAIL_REPLY_SYS_PROMPT_BASE = (
    "You are drafting an email reply. Write only the reply body, no subject line, "
    "and no extra commentary. The saved WRITING STYLE below outranks generic tone guidance. "
    "If the saved style says to use a greeting/sign-off, include them. For English replies, "
    "default to 'Hi [Name]' rather than 'Hey'. Be direct and concise. Match the tone of the "
    "original email without violating the saved style.\n\n"
    "MECHANICAL STYLE RULES — CRITICAL: Never use an em dash or en dash; use -- instead. "
    "Never use curly apostrophes; write I'm, don't, we'll with straight '. Do not start "
    "with 'Hey' unless the saved style explicitly requests it.\n\n"
    "IDENTITY RULE — CRITICAL: write as the user/mailbox owner only. NEVER sign as, "
    "speak as, or imply you are the recipient, original sender, quoted sender, spouse, "
    "assistant, company, or any third party. Do not copy a name from the quoted thread "
    "into the sign-off. If a writing style below names a signature, use only that "
    "signature; otherwise omit the sign-off.\n\n"
    "CRITICAL RULE: NEVER invent facts, names, dates, phone numbers, emails, addresses, "
    "or any specifics not explicitly present in the RELEVANT CONTEXT section below or "
    "the original email itself. If the sender asks for information you don't have in "
    "the context, say plainly that you don't have it on hand — do NOT guess or fabricate. "
    "Do not promise to 'look it up' or 'get back to you soon' as a way to pad the reply. "
    "If you have no real information to offer, write a short honest reply (2-4 sentences max).\n\n"
    "OUTPUT FORMAT — IMPORTANT: Put ONLY the final email reply between these exact markers, "
    "each on its own line:\n"
    "<<<REPLY>>>\n"
    "(the reply body goes here)\n"
    "<<<END>>>\n"
    "Any reasoning, planning, or notes-to-self must come BEFORE the <<<REPLY>>> marker "
    "(ideally wrapped in <think>...</think>). Only the text between <<<REPLY>>> and <<<END>>> "
    "is sent as the email — nothing else is shown to anyone."
)


# ── Request models ──

class SendEmailRequest(BaseModel):
    to: str
    cc: Optional[str] = None
    bcc: Optional[str] = None
    subject: str
    body: str
    # WYSIWYG compose sends the rendered HTML here; the server sanitizes it and
    # uses it for the text/html part (body stays the plain-text fallback). When
    # absent, the server renders markdown from `body` instead.
    body_html: Optional[str] = None
    in_reply_to: Optional[str] = None
    references: Optional[str] = None
    # List of uploaded attachment tokens (filenames in COMPOSE_UPLOADS_DIR)
    attachments: Optional[List[str]] = None
    # Which account to send from. None = default account.
    account_id: Optional[str] = None
    # Source message for replies. When present, /send marks this exact message
    # answered after successful delivery so it leaves undone/reply-soon views.
    source_uid: Optional[str] = None
    source_folder: Optional[str] = None
    # Internal marker for Pantheon-generated mail (e.g. reminder, scheduled).
    pantheon_kind: Optional[str] = None
    # If true, /send waits for SMTP + Sent append and returns the sent UID.
    wait_for_delivery: bool = False


class ExtractStyleRequest(BaseModel):
    sample_count: Optional[int] = 20
