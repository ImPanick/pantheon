#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""deploy-smoke — prove that a running Pantheon works, and that it still does after a restart or an upgrade.

`B2751`, `B2752`. CI rendered every deployment file and started none of them,
so "does a clean install come up" and "does an upgrade keep people's accounts
and secrets" had no answer but the owner's own machine. This is the answer,
as one script that CI's Compose and Kubernetes jobs and a person at a terminal
run the same way, against nothing but an address:

    scripts/deploy-smoke.py seed   --url http://127.0.0.1:7000 --state smoke.json
    (restart it, recreate it, upgrade it)
    scripts/deploy-smoke.py verify --url http://127.0.0.1:7000 --state smoke.json

`seed` is a first day on a fresh install: it waits for `/api/ready`, makes the
admin, signs in, turns on two-factor sign-in, saves a provider's API key, makes
an API token and uses it, writes a note and keeps a chat. **It refuses an
install that already has an account**, so it can never be pointed at a real one
by mistake; an install started with a throwaway `PANTHEON_ADMIN_PASSWORD` is
seeded as that admin with `--admin-password`. `verify` proves that each of
those is still there and still works: the browser that was signed in before
stays signed in, the password and a fresh code open a new session, the token
still answers, the saved key still opens, and the note and the chat still say
what they said.

A saved key is only proven by using it. `model` runs a tiny OpenAI-shaped
server that answers nobody without the right key; point `--model-url` at it (as
Pantheon reaches it, which is not always as you do) and the chat is a real turn
whose reply is only possible if Pantheon opened the key it saved:

    scripts/deploy-smoke.py model --port 8099 &
    scripts/deploy-smoke.py seed --url ... --state ... --model-url http://host.docker.internal:8099/v1

Without it the provider is an address nothing answers, and the key is proven by
`/api/ready`, which opens every saved secret (`src/readiness.py`).

The state file holds the throwaway admin's password, two-factor secret, cookie
and token, and is written for its owner alone. Standard library only: it runs
on a CI runner, on a host with nothing installed, and inside a pod. To add an
assertion, write a function under SEEDS or CHECKS; every check runs and each
failure is named, and the exit status is 1 if any failed.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import http.server
import json
import os
import re
import secrets
import struct
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

MODEL_NAME = "smoke-echo"
# The key the stand-in model asks for. It opens nothing but this script's own
# server, on a machine that is thrown away; `--key` picks another.
MODEL_KEY = "smoke-provider-key-6f1d"
# A provider that cannot exist (RFC 2606), for a run with no `--model-url`:
# saving it reaches nobody (`Law 16`).
NOWHERE = "http://provider.invalid/v1"
NOTE_TITLE = "Smoke note"
NOTE_TEXT = "Written before the restart. \u00e9\u00df\u6f22\u5b57"
CHAT_ASKED = "What did we decide on Tuesday?"
CHAT_SAID = "To ship it once it boots."


class SmokeError(Exception):
    """An answer that is not the one a working install gives."""


# ── one person's browser, or one program with a token ─────────────────────────


class Client:
    def __init__(self, base: str, cookies: dict | None = None, token: str = ""):
        self.base = base.rstrip("/")
        self.cookies = dict(cookies or {})
        self.token = token

    def call(self, method: str, path: str, *, body=None, form=None,
             timeout: float = 60) -> tuple[int, object]:
        """`(status, parsed body)`; a refusal is an answer, not an exception."""
        headers = {"Accept": "application/json"}
        data = None
        if form is not None:
            data = urllib.parse.urlencode(form).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        elif self.cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with _OPENER.open(req, timeout=timeout) as resp:
                self._keep(resp.headers)
                return resp.status, _parsed(resp.read())
        except urllib.error.HTTPError as exc:
            self._keep(exc.headers)
            return exc.code, _parsed(exc.read())

    def _keep(self, headers) -> None:
        for line in headers.get_all("Set-Cookie") or []:
            name, _, rest = line.partition("=")
            value = rest.split(";", 1)[0]
            if value and value != '""':
                self.cookies[name.strip()] = value
            else:
                self.cookies.pop(name.strip(), None)

    def ok(self, method: str, path: str, **kw):
        status, body = self.call(method, path, **kw)
        if status not in (200, 201):
            raise SmokeError(f"{method} {path} answered {status}: {_short(body)}")
        return body


class _StayHere(urllib.request.HTTPRedirectHandler):
    """A redirect to the sign-in page is an answer about being signed out."""

    def redirect_request(self, *a, **k):
        return None


# No proxy: the address is this machine's or a port forwarded to it.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _StayHere)


def _parsed(raw: bytes):
    try:
        return json.loads(raw)
    except ValueError:
        return raw.decode("utf-8", "replace")


def _short(body) -> str:
    text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
    return text if len(text) <= 400 else text[:400] + "\u2026"


# ── two-factor codes (RFC 6238), one use each ─────────────────────────────────


def totp(secret: str, step: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    at = digest[-1] & 0x0F
    return f"{(struct.unpack('>I', digest[at:at + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def fresh_code(state: dict) -> str:
    """A code never offered before. A server may refuse a code it has already
    taken, so each use waits for the next 30 seconds rather than repeat one."""
    while int(time.time()) // 30 <= state.get("totp_step", 0):
        time.sleep(0.5)
    state["totp_step"] = int(time.time()) // 30
    return totp(state["totp_secret"], state["totp_step"])


def sign_in(base: str, state: dict, code: str = "") -> tuple[Client, int, object]:
    client = Client(base)
    status, body = client.call("POST", "/api/auth/login", body={
        "username": state["username"], "password": state["password"],
        "totp_code": code or None, "remember": True})
    return client, status, body


# ── the first day ─────────────────────────────────────────────────────────────


def wait_ready(base: str, timeout: float, *, old: bool = False) -> float:
    """Until `/api/ready` says the app is whole. `up -d` returns long before.
    `old`: 0.2.0, which an upgrade starts from, answers it only to someone
    signed in (`B441` came after), so there `/api/health` is asked instead."""
    started = time.monotonic()
    last = "nothing answered"
    while time.monotonic() - started < timeout:
        try:
            status, body = Client(base).call("GET", "/api/ready", timeout=10)
            if status == 200 and isinstance(body, dict) and body.get("ready") is True:
                return time.monotonic() - started
            if old and status == 401 and Client(base).call("GET", "/api/health")[0] == 200:
                return time.monotonic() - started
            last = f"{status}: {_short(body)}"
        except OSError as exc:
            last = str(getattr(exc, "reason", exc))
        time.sleep(2)
    raise SmokeError(f"{base}/api/ready did not say ready in {timeout:.0f}s; last: {last}")


def seed_admin(run) -> str:
    state = run.state
    status = Client(run.base).ok("GET", "/api/auth/status")
    if run.args.admin_password:
        if not status.get("configured"):
            raise SmokeError("PANTHEON_ADMIN_PASSWORD made no admin: the install is still unclaimed")
        state["username"], state["password"] = run.args.admin, run.args.admin_password
        return "the admin was made from PANTHEON_ADMIN_PASSWORD"
    if status.get("configured"):
        raise SmokeError("this install already has an account. `seed` is for a fresh, "
                         "throwaway install only, and has changed nothing")
    state["username"] = "smoke"
    state["password"] = secrets.token_urlsafe(18)
    Client(run.base).ok("POST", "/api/auth/setup", body={
        "username": state["username"], "password": state["password"]})
    again, body = Client(run.base).call("POST", "/api/auth/setup", body={
        "username": "second", "password": state["password"]})
    if again == 200:
        raise SmokeError(f"a second person could make themselves the admin: {_short(body)}")
    return "the first visit made the admin, and a second one was refused"


def seed_sign_in(run) -> str:
    state = run.state
    wrong, _ = Client(run.base).call("POST", "/api/auth/login", body={
        "username": state["username"], "password": "not the password"})
    if wrong != 401:
        raise SmokeError(f"a wrong password answered {wrong}, not 401")
    run.me, status, body = sign_in(run.base, state)
    if status != 200 or not body.get("ok"):
        raise SmokeError(f"the right password answered {status}: {_short(body)}")
    return "a wrong password is refused, the right one signs in"


def seed_two_factor(run) -> str:
    state = run.state
    state["totp_secret"] = run.me.ok("POST", "/api/auth/2fa/setup")["secret"]
    confirmed = run.me.ok("POST", "/api/auth/2fa/confirm", body={"code": fresh_code(state)})
    if not confirmed.get("backup_codes"):
        raise SmokeError("two-factor sign-in came on with no backup codes")
    _, _, body = sign_in(run.base, state)
    if body.get("ok") or not body.get("requires_totp"):
        raise SmokeError(f"the password alone was enough with two-factor on: {_short(body)}")
    # The browser that `verify` finds still signed in: password and code.
    run.me, status, body = sign_in(run.base, state, fresh_code(state))
    if status != 200 or not body.get("ok"):
        raise SmokeError(f"the password and a code answered {status}: {_short(body)}")
    state["cookies"] = run.me.cookies
    return "two-factor is on: the password alone is not enough, with a code it is"


def seed_provider(run) -> str:
    state = run.state
    base_url = run.args.model_url or NOWHERE
    state["model_url"] = run.args.model_url or ""
    made = run.me.ok("POST", "/api/model-endpoints", form={
        "name": "Smoke provider", "base_url": base_url, "api_key": run.args.key,
        "endpoint_kind": "local", "skip_probe": "false" if state["model_url"] else "true",
        "pinned_models": MODEL_NAME})
    state["endpoint_id"] = made["id"]
    listed = run.me.ok("GET", "/api/model-endpoints")
    if run.args.key in json.dumps(listed):
        raise SmokeError("the saved key was sent back to the browser")
    return f"a provider with an API key is saved ({base_url}), and the key is never sent back"


def seed_token(run) -> str:
    made = run.me.ok("POST", "/api/tokens", form={
        "name": "smoke", "scopes": "todos:read,todos:write"})
    run.state["token"] = made["token"]
    _token_reads(run)
    refused, _ = Client(run.base, token=made["token"][:-4] + "0000").call("GET", "/api/codex/todos")
    if refused != 401:
        raise SmokeError(f"a changed token answered {refused}, not 401")
    return "an API token answers, and one changed in four letters does not"


def seed_note(run) -> str:
    made = run.me.ok("POST", "/api/notes", body={"title": NOTE_TITLE, "content": NOTE_TEXT})
    run.state["note_id"] = made["id"]
    return "a note is written"


def seed_chat(run) -> str:
    state = run.state
    made = run.me.ok("POST", "/api/session", form={
        "name": "Smoke chat", "endpoint_id": state["endpoint_id"], "model": MODEL_NAME,
        "skip_validation": "true"})
    state["chat_id"] = made["id"]
    run.me.ok("POST", f"/api/session/{state['chat_id']}/inject_messages", body={"messages": [
        {"role": "user", "content": CHAT_ASKED}, {"role": "assistant", "content": CHAT_SAID}]})
    said = "a chat is kept"
    if state["model_url"]:
        _model_answers(run, "before")
        said += ", and the model answered in it with the saved key"
    return said


# ── what has to survive ───────────────────────────────────────────────────────


def check_still_signed_in(run) -> str:
    who = run.old.ok("GET", "/api/auth/status")
    if not who.get("authenticated") or who.get("username") != run.state["username"]:
        raise SmokeError(f"the browser signed in before is signed out: {_short(who)}")
    if not who.get("is_admin"):
        raise SmokeError("the admin is no longer an admin")
    return "the browser that was signed in still is, as the same admin"


def check_sign_in(run) -> str:
    state = run.state
    _, _, body = sign_in(run.base, state)
    if not isinstance(body, dict) or body.get("ok") or not body.get("requires_totp"):
        raise SmokeError(f"the password alone answered {_short(body)}; it should ask for a code")
    good = fresh_code(state)
    bad = f"{(int(good) + 500_000) % 1_000_000:06d}"
    _, status, _ = sign_in(run.base, state, bad)
    if status != 401:
        raise SmokeError(f"a wrong code answered {status}, not 401")
    client, status, body = sign_in(run.base, state, good)
    if status != 200 or not body.get("ok"):
        raise SmokeError(f"the password and a fresh code answered {status}: {_short(body)}")
    if not client.ok("GET", "/api/auth/status").get("authenticated"):
        raise SmokeError("the new session is not signed in")
    return "the password and a fresh code still sign in, and neither alone does"


def check_secrets(run) -> str:
    report = run.old.ok("GET", "/api/ready")
    checks = report.get("checks") or {}
    found = checks.get("secrets")
    if found is None:
        return f"{report.get('version')} has no saved-secrets check; skipped"
    if not found.get("ok"):
        raise SmokeError(f"saved secrets can't be opened: {_short(found)}")
    if not found.get("checked"):
        raise SmokeError("the app found no saved secret to open, and one was saved")
    return f"every saved secret opens ({found['checked']} tried)"


def check_token(run) -> str:
    _token_reads(run)
    return "the API token still answers"


def check_note(run) -> str:
    note = run.old.ok("GET", f"/api/notes/{run.state['note_id']}")
    note = note.get("note", note)
    if (note.get("title"), note.get("content")) != (NOTE_TITLE, NOTE_TEXT):
        raise SmokeError(f"the note changed: {_short(note)}")
    return "the note says what it said"


def check_chat(run) -> str:
    state = run.state
    kept = json.dumps(run.old.ok("GET", f"/api/history/{state['chat_id']}"), ensure_ascii=False)
    lost = [text for text in (CHAT_ASKED, CHAT_SAID, *state.get("replies", [])) if text not in kept]
    if lost:
        raise SmokeError(f"the chat lost: {lost}")
    said = "the chat says what it said"
    if state["model_url"]:
        _model_answers(run, "after")
        said += ", and the model answers in it with the saved key"
    return said


def check_workstation(run) -> str:
    """The agents' desktop, paired and answering the app (`--workstation`)."""
    if not run.args.workstation:
        return "the workstation was not asked about (--workstation)"
    person, note = run.old_or_me(), ""
    # An install upgraded from a version whose workstation was off keeps that
    # answer (`D-2026-10-31-03`), so its admin switches it on, as here. A fresh
    # one is on by itself, and being off there is a failure.
    now = Client(run.base).ok("GET", "/api/version").get("version")
    if (now != run.state.get("version", {}).get("version")
            and person.ok("POST", "/api/workstation/check").get("state") == "off"):
        person.ok("POST", "/api/auth/settings", body={"workstation_enabled": True})
        note = "switched on after the upgrade, "
    deadline = time.monotonic() + 90
    while True:
        said = person.ok("POST", "/api/workstation/check")
        if said.get("state") == "up":
            inside = ((said.get("daemon") or {}).get("system") or {}).get("name")
            return f"the workstation is {note}paired and answers ({inside})"
        if time.monotonic() > deadline:
            raise SmokeError(f"the workstation is {said.get('state')}: {_short(said.get('sentence'))}")
        time.sleep(3)


def check_copies(run) -> str:
    """With `--copy` for each copy of the app: a token made on one is good on
    all, and one revoked on one is good on none (`B2756`). Each copy is asked
    twice, so its own memory of the tokens is warm and has to be corrected."""
    if not run.args.copy:
        return "copies were not asked about (--copy)"
    person = run.old_or_me()
    _each_copy(run, run.state["token"], 200, "the token every copy knows")
    made = person.ok("POST", "/api/tokens", form={"name": "smoke-copies", "scopes": "todos:read"})
    try:
        _each_copy(run, made["token"], 200, "a token just made")
    finally:
        person.ok("DELETE", f"/api/tokens/{made['id']}")
    _each_copy(run, made["token"], 401, "a token just revoked")
    return f"a token made or revoked on one copy is on all {len(run.args.copy)}"


def _each_copy(run, token: str, want: int, what: str) -> None:
    for base in run.args.copy:
        deadline = time.monotonic() + 30   # a copy told nothing reads again within 15
        while True:
            status, _ = Client(base, token=token).call("GET", "/api/codex/todos")
            if status == want:
                break
            if time.monotonic() > deadline:
                raise SmokeError(f"{base} answered {status} to {what}, not {want}")
            time.sleep(1)


def check_version(run) -> str:
    now = Client(run.base).ok("GET", "/api/version")
    before = run.state.get("version", {})
    want = getattr(run.args, "expect_version", "")
    if want and now.get("version") != want:
        raise SmokeError(f"this is {now.get('version')}, not {want}")
    return f"running {_version(now)} (seeded on {_version(before)})"


def _version(v: dict) -> str:
    return f"{v.get('version')} {(v.get('commit') or '')[:8]}".strip()


def _token_reads(run) -> None:
    status, body = Client(run.base, token=run.state["token"]).call("GET", "/api/codex/todos")
    if status != 200:
        raise SmokeError(f"the API token answered {status}: {_short(body)}")


def _model_answers(run, when: str) -> None:
    word = f"{when}-{secrets.token_hex(4)}"
    body = run.old_or_me().ok("POST", "/api/chat", body={
        "message": f"Say the word {word}", "session": run.state["chat_id"]}, timeout=180)
    want = f"echo {word}"
    if want not in json.dumps(body):
        raise SmokeError(f"the model's reply did not reach the chat: {_short(body)}")
    run.state.setdefault("replies", []).append(want)


SEEDS = (seed_admin, seed_sign_in, seed_two_factor, seed_provider, seed_token,
         seed_note, seed_chat, check_workstation, check_copies)
CHECKS = (check_version, check_still_signed_in, check_sign_in, check_secrets,
          check_token, check_note, check_chat, check_workstation,
          check_copies)


# ── the stand-in model ────────────────────────────────────────────────────────


class _Model(http.server.BaseHTTPRequestHandler):
    """`/v1/models` and `/v1/chat/completions`, for whoever holds the key.
    It answers "echo <word>" to the last "Say the word <word>" it is sent."""

    key = MODEL_KEY
    protocol_version = "HTTP/1.1"

    def _answer(self, status: int, payload: dict) -> None:
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _allowed(self) -> bool:
        if hmac.compare_digest(self.headers.get("Authorization", ""), f"Bearer {self.key}"):
            return True
        self._answer(401, {"error": {"message": "wrong key"}})
        return False

    def do_GET(self):  # noqa: N802
        if self.path == "/health":
            self._answer(200, {"ok": True})
        elif self._allowed():
            self._answer(200, {"object": "list", "data": [
                {"id": MODEL_NAME, "object": "model", "owned_by": "smoke"}]})

    def do_POST(self):  # noqa: N802
        asked = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if not self._allowed():
            return
        words = re.findall(r"Say the word ([\w-]+)", json.dumps(asked.get("messages") or []))
        text = f"echo {words[-1]}" if words else "ok"
        head = {"id": "smoke", "created": int(time.time()), "model": MODEL_NAME}
        usage = {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
        if not asked.get("stream"):
            self._answer(200, {**head, "object": "chat.completion", "usage": usage, "choices": [
                {"index": 0, "finish_reason": "stop",
                 "message": {"role": "assistant", "content": text}}]})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for delta, finish in (({"role": "assistant", "content": text}, None), ({}, "stop")):
            chunk = {**head, "object": "chat.completion.chunk", "choices": [
                {"index": 0, "delta": delta, "finish_reason": finish}]}
            self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")
        self.close_connection = True

    def log_message(self, *a):  # quiet: the key would not be in it, but nor is it news
        pass


def serve_model(args) -> int:
    handler = type("Model", (_Model,), {"key": args.key})
    server = http.server.ThreadingHTTPServer((args.bind, args.port), handler)
    print(f"a stand-in model on {args.bind}:{args.port}", flush=True)
    server.serve_forever()
    return 0


# ── running it ────────────────────────────────────────────────────────────────


class Run:
    def __init__(self, args, state: dict):
        self.args, self.state, self.base = args, state, args.url.rstrip("/")
        self.me = Client(self.base)
        self.old = Client(self.base, cookies=state.get("cookies"))

    def old_or_me(self) -> Client:
        return self.old if self.old.cookies else self.me


def _save(path: Path, state: dict) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2)


def _step(fn, run) -> bool:
    started = time.monotonic()
    try:
        said = fn(run)
    except (SmokeError, OSError, KeyError, TypeError, AttributeError) as exc:
        detail = str(exc) if isinstance(exc, SmokeError) else f"{exc.__class__.__name__}: {exc}"
        print(f"  FAILED  {fn.__name__}: {detail}", flush=True)
        return False
    print(f"  ok      {said}  ({time.monotonic() - started:.1f}s)", flush=True)
    return True


def seed(args) -> int:
    print(f"seed · {args.url}")
    print(f"  ok      ready after {wait_ready(args.url, args.timeout, old=True):.0f}s", flush=True)
    run = Run(args, {"version": Client(args.url).ok("GET", "/api/version")})
    for fn in SEEDS:  # each needs the one before it, so the first failure ends it
        if not _step(fn, run):
            return 1
    _save(args.state, run.state)
    print(f"seed · {_version(run.state['version'])} · {len(SEEDS)} steps · passed")
    return 0


def verify(args) -> int:
    print(f"verify · {args.url}")
    state = json.loads(args.state.read_text(encoding="utf-8"))
    print(f"  ok      ready after {wait_ready(args.url, args.timeout):.0f}s", flush=True)
    run = Run(args, state)
    failed = [fn.__name__ for fn in CHECKS if not _step(fn, run)]
    _save(args.state, run.state)
    print(f"verify · {len(CHECKS)} checks · " + (f"FAILED {len(failed)}" if failed else "passed"))
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="command", required=True)
    for name, fn, what in (("seed", seed, "a first day on a fresh, throwaway install"),
                           ("verify", verify, "prove everything `seed` made survived")):
        p = sub.add_parser(name, help=what)
        p.add_argument("--url", default="http://127.0.0.1:7000", help="where Pantheon answers")
        p.add_argument("--state", type=Path, default=Path("deploy-smoke.json"),
                       help="what `seed` made and `verify` reads (holds credentials)")
        p.add_argument("--timeout", type=float, default=300, help="seconds to wait for ready")
        p.add_argument("--workstation", action="store_true",
                       help="also require the agents' workstation to answer the app")
        p.add_argument("--copy", action="append", default=[], metavar="URL",
                       help="one copy of the app, asked directly past the router (once per copy)")
        p.add_argument("--key", default=MODEL_KEY, help=argparse.SUPPRESS)
        p.set_defaults(run=fn)
        if name == "seed":
            p.add_argument("--model-url", default="",
                           help="the `model` server's /v1, as Pantheon reaches it")
            p.add_argument("--admin", default="admin", help="with --admin-password")
            p.add_argument("--admin-password", default="",
                           help="the throwaway PANTHEON_ADMIN_PASSWORD this install was started "
                                "with; signs in as that admin instead of making one")
        else:
            p.add_argument("--expect-version", default="", help="fail unless this version runs")
    p = sub.add_parser("model", help="a stand-in model that answers only with the right key")
    p.add_argument("--bind", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8099)
    p.add_argument("--key", default=MODEL_KEY)
    p.set_defaults(run=serve_model)
    args = ap.parse_args(argv)
    try:
        return args.run(args)
    except SmokeError as exc:
        print(f"  FAILED  {exc}", flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
