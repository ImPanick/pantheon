# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Host access: the hosts Apollo may reach (`B2660`, `src/hosts.py`).

Every database read and write is handed to a thread (`B1598`). A signed-in
person holding `can_use_hosts` sets up and changes their own hosts; an admin
sees and changes every host and may give one to a person or a group. A host
carries a credential, so a token goes in once and never comes back out — the
list says only that one is set — and a blank one on an edit keeps the one
already there. A bearer token is refused: a host is set up by a person at a
screen, not by a script holding a token.

`B2663` adds the SSH backend: its certificate authority (an admin's, made
here or imported), the key fetch a host form pins, each SSH host's setup
script, and the revocation list a set-up host fetches by a path secret —
the one route here that answers before a sign-in (`AUTH_EXEMPT_PATTERNS`).

`B2667` adds the outbound runner: whether its listener is up and which
library carries it, and each runner host's enrollment file, issued anew on
each ask and shown once.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import PlainTextResponse, Response

from core.middleware import require_admin

logger = logging.getLogger(__name__)


def setup_host_routes() -> APIRouter:
    router = APIRouter(prefix="/api/hosts", tags=["hosts"])

    async def _body(request: Request) -> Dict[str, Any]:
        try:
            data = await request.json()
        except Exception:  # noqa: BLE001 — not JSON is a refusal, said plainly
            raise HTTPException(400, "Send the host as JSON.")
        if not isinstance(data, dict):
            raise HTTPException(400, "Send the host as JSON.")
        return data

    def _as_admin(request: Request) -> bool:
        """Whether the asker acts as an admin here. `require_admin` decides;
        a refusal only means "not as an admin" (`group_routes._as_admin`)."""
        try:
            require_admin(request)
            return True
        except HTTPException:
            return False

    async def _person(request: Request):
        """The signed-in person, holding `can_use_hosts`; and whether an admin."""
        from src.auth_helpers import get_current_user
        from src import hosts as H
        if getattr(request.state, "api_token", False):
            raise HTTPException(403, "Hosts are set up by a signed-in person, not a token.")
        person = get_current_user(request)
        if not person:
            raise HTTPException(401, "Sign in first.")
        if not await asyncio.to_thread(H.may_use, person):
            raise HTTPException(403, "This account may not reach hosts. An admin allows it in "
                                     "Settings → Users (“Reach hosts”).")
        return person, _as_admin(request)

    async def _mine(host_id: str, person: str, admin: bool) -> Dict[str, Any]:
        """The host, when this person may change it: an admin any but the
        local one; anyone else only a host they own."""
        from src import hosts as H
        if host_id == H.LOCAL_ID:
            raise HTTPException(400, "This host is the network agent in Settings → Networks; change it there.")
        host = await asyncio.to_thread(H.load, host_id)
        if host is None or not (admin or (host.get("owner") or "").lower() == person.lower()):
            raise HTTPException(404, "That host is not here any more.")
        return host

    def _ownership(data: Dict[str, Any], person: str, admin: bool) -> Dict[str, Any]:
        """Anyone but an admin sets up hosts of their own; an admin may give a
        host to a person or a group."""
        if not admin:
            data = dict(data)
            data.pop("group_id", None)
            data["owner"] = person
        return data

    # ── SSH (`B2663`) ──────────────────────────────────────────────────────
    # Declared before the `/{host_id}` routes so `ssh` is never read as an id.

    @router.get("/ssh")
    async def ssh_state(request: Request):
        """What a host form needs to know: whether a CA is set up, its public
        key, and which post-quantum key exchanges this server's OpenSSH offers."""
        from src import host_ssh as S
        _, admin = await _person(request)
        state = await asyncio.to_thread(S.ca_state)
        try:
            kex, kex_sentence = await asyncio.to_thread(S.offered_kex), ""
        except S.SSHError as no:
            # Named from the module's own two sentences, never the exception text.
            kex, kex_sentence = [], (S.NO_MLKEM if str(no) == S.NO_MLKEM else S.NO_HYBRID_KEX)
        return {"ca": state, "openssh": await asyncio.to_thread(S.openssh),
                "kex": kex, "kex_sentence": kex_sentence, "admin": admin}

    @router.post("/ssh/ca")
    async def ssh_ca(request: Request):
        """An admin sets up the CA: `generate`, `import` (a pasted private key
        and its passphrase), `rollover` (a second key beside the first) or
        `finish` (the second key signs, the first is revoked)."""
        from src import host_ssh as S
        require_admin(request)
        person, _ = await _person(request)
        data = await _body(request)
        action = str(data.get("action") or "")
        try:
            if action == "generate":
                state = await asyncio.to_thread(S.make_ca)
            elif action == "import":
                state = await asyncio.to_thread(S.import_ca, str(data.get("private_key") or ""),
                                                str(data.get("passphrase") or ""))
            elif action == "rollover":
                state = await asyncio.to_thread(S.start_rollover)
            elif action == "finish":
                state = await asyncio.to_thread(S.finish_rollover)
            else:
                raise HTTPException(400, "Say generate, import, rollover or finish.")
        except S.SSHError as no:
            raise HTTPException(400, str(no))
        logger.info("SSH certificate authority: %s by %s", action, person)
        return {"ca": state}

    @router.post("/ssh/options")
    async def ssh_options(request: Request):
        """An admin narrows the certificates: the addresses they may be used
        from, and whether only ML-KEM key exchange is offered."""
        from src import host_ssh as S
        require_admin(request)
        await _person(request)
        data = await _body(request)
        mlkem = data.get("mlkem_only")
        try:
            state = await asyncio.to_thread(
                S.set_options, source_addresses=data.get("source_addresses"),
                mlkem_only=None if mlkem is None else bool(mlkem))
        except S.SSHError as no:
            raise HTTPException(400, str(no))
        return {"ca": state}

    @router.post("/ssh/scan")
    async def ssh_scan(request: Request):
        """Reads a host's keys for its owner to compare and pin. Nothing is
        trusted by reading them."""
        from src import host_ssh as S
        from src import hosts as H
        await _person(request)
        data = await _body(request)
        try:
            address, port = H.ssh_target(data.get("address"), data.get("port", 22))
            keys = await S.scan(address, port, tailnet=data.get("backend") == "tailscale")
        except (H.HostError, S.SSHError) as no:
            raise HTTPException(400, str(no))
        return {"keys": keys}

    @router.get("/ssh/krl/{token}")
    async def ssh_krl(token: str):
        """The revocation list, for the timer each set-up host runs. The path
        is its credential, compared in constant time; anything else is 404,
        the same as a path that does not exist."""
        from src import host_ssh as S
        if not await asyncio.to_thread(S.krl_token_matches, token):
            raise HTTPException(404, "Not Found")
        body = await asyncio.to_thread(S.krl)
        return Response(body, media_type="application/octet-stream",
                        headers={"Cache-Control": "no-store"})

    # ── the outbound runner (`B2667`) ──────────────────────────────────────

    @router.get("/runner")
    async def runner_state(request: Request):
        """Whether the listener runners dial is up, on which port, and the
        TLS library that carries it."""
        from src import host_runner as R
        await _person(request)
        return {"runner": await asyncio.to_thread(R.state)}

    @router.get("")
    async def list_hosts(request: Request):
        from src import host_runner as R
        from src import hosts as H
        person, admin = await _person(request)
        hosts = await asyncio.to_thread(H.list_hosts, person, admin=admin)
        out = []
        for h in hosts:
            h = {k: v for k, v in h.items() if k != "secret"}
            h["warnings"] = H.warnings(h)
            if h.get("backend") == "runner":
                h["runner"] = await asyncio.to_thread(R.link, h["id"])
                h["enrolled"] = bool((h.get("options") or {}).get("serial"))
            out.append(h)
        return {"hosts": out, "backends": list(H.BACKENDS), "admin": admin}

    @router.post("")
    async def add_host(request: Request):
        from src import hosts as H
        person, admin = await _person(request)
        data = _ownership(await _body(request), person, admin)
        try:
            saved = await asyncio.to_thread(H.save_host, data)
        except H.HostError as exc:
            raise HTTPException(400, str(exc))
        logger.info("host %r set up by %s (%s)", saved["name"], person, saved["backend"])
        return {"host": saved}

    @router.patch("/{host_id}")
    async def edit_host(host_id: str, request: Request):
        from src import hosts as H
        person, admin = await _person(request)
        await _mine(host_id, person, admin)
        data = _ownership(await _body(request), person, admin)
        try:
            saved = await asyncio.to_thread(H.save_host, data, host_id)
        except H.HostError as exc:
            raise HTTPException(400, str(exc))
        return {"host": saved}

    @router.delete("/{host_id}")
    async def remove_host(host_id: str, request: Request):
        from src import hosts as H
        person, admin = await _person(request)
        await _mine(host_id, person, admin)
        removed = await asyncio.to_thread(H.delete_host, host_id)
        if not removed:
            raise HTTPException(404, "That host is not here any more.")
        logger.info("host %s removed by %s", host_id, person)
        return {"removed": True}

    @router.post("/{host_id}/test")
    async def test_host(host_id: str, request: Request):
        """Asks the host which questions it answers, with its stored
        credential, from this server, at the owner's own address."""
        from src import hosts as H
        person, admin = await _person(request)
        host = await asyncio.to_thread(H.load, host_id)
        if host is None or not await asyncio.to_thread(H.reaches, host, person, admin=admin):
            raise HTTPException(404, "That host is not here any more.")
        result = await H.verbs(host)
        if result.get("error"):
            return {"ok": False, "sentence": f"“{host['name']}” did not answer: {result['error']}"}
        count = len(result.get("verbs") or [])
        return {"ok": True, "sentence": f"“{host['name']}” answers {count} diagnose questions.",
                "verbs": result.get("verbs") or []}

    @router.post("/{host_id}/enroll")
    async def host_enroll(host_id: str, request: Request):
        """A runner host's enrollment file: a new key and certificate, which
        refuses any it was issued before. Shown once."""
        from urllib.parse import urlsplit
        from src import host_runner as R
        from src.public_origin import public_origin
        person, admin = await _person(request)
        host = await _mine(host_id, person, admin)
        try:
            text = await asyncio.to_thread(R.enroll, host, urlsplit(public_origin(request)).hostname or "")
        except R.RunnerError as no:
            raise HTTPException(400, str(no))
        logger.info("runner host %r enrolled by %s", host["name"], person)
        return PlainTextResponse(text, headers={"Cache-Control": "no-store"})

    @router.get("/{host_id}/setup")
    async def host_setup(host_id: str, request: Request):
        """The script an SSH host's owner reads and runs there as root."""
        from src import host_ssh as S
        from src import hosts as H
        from src.public_origin import public_origin
        person, admin = await _person(request)
        host = await _mine(host_id, person, admin)
        if host.get("backend") not in ("ssh", "tailscale"):
            raise HTTPException(400, "Only an SSH or Tailscale SSH host has a setup script.")
        try:
            if host["backend"] == "tailscale":
                script = await asyncio.to_thread(S.tailscale_setup_script, host)
            else:
                script = await asyncio.to_thread(S.setup_script, host, public_origin(request))
        except S.SSHError as no:
            raise HTTPException(400, str(no))
        return PlainTextResponse(script, headers={"Cache-Control": "no-store"})

    return router
