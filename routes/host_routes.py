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
from typing import Any, Dict, Optional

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
        """The host, when this person may set it up: an admin any but the
        local one; anyone else a host they own, or (`B2675`) one of a group
        they own or manage."""
        from src import hosts as H
        if host_id == H.LOCAL_ID:
            raise HTTPException(400, "This host is the network agent in Settings → Networks; change it there.")
        host = await asyncio.to_thread(H.load, host_id)
        if host is None:
            raise HTTPException(404, "That host is not here any more.")
        if admin or (host.get("owner") or "").lower() == person.lower():
            return host
        if host.get("group_id") and await asyncio.to_thread(
                H.runs_group, host["group_id"], person, admin=False, roles=("owner", "manager")):
            return host
        raise HTTPException(404, "That host is not here any more.")

    async def _ownership(data: Dict[str, Any], person: str, admin: bool,
                         existing: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Anyone sets up hosts of their own; an admin may give a host to a
        person or a group, and (`B2675`) a group's owner or manager to their
        group. An edit that names no group keeps the host's."""
        from src import hosts as H
        if admin:
            return data
        data = dict(data)
        gid = str(data.get("group_id") if "group_id" in data
                  else (existing or {}).get("group_id") or "").strip()
        if gid:
            if not await asyncio.to_thread(H.runs_group, gid, person, admin=False,
                                           roles=("owner", "manager")):
                raise HTTPException(403, "Only the group's owner or a manager sets up hosts for it.")
            data["owner"] = ""
            return data
        data.pop("group_id", None)
        data["owner"] = person
        return data

    def _any_root_by_a_person(request: Request, data: Dict[str, Any]) -> None:
        """`B2731`. Letting plans run anything as root is a person's own press,
        never a tool's or a token's; so is letting questions read as root (`B2902`)."""
        from src.auth_helpers import request_is_a_person
        if data.get("root_reads") is True and not request_is_a_person(request):
            raise HTTPException(403, "Only a person lets questions read what only root can, in Settings → Host access or on "
                                     "the Network page.")
        if data.get("any_root") is True and not request_is_a_person(request):
            raise HTTPException(403, "Only a person lets plans run any command as root, in Settings → Host access or on "
                                     "the Network page.")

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

    # ── jobs (`B3063`) ─────────────────────────────────────────────────────

    @router.get("/jobs")
    async def host_jobs_going(request: Request):
        """What runs now on the hosts this person may change, as far as it is."""
        from src import host_jobs as J
        person, admin = await _person(request)
        return {"jobs": await asyncio.to_thread(J.going, person, admin)}

    @router.post("/jobs/{job_id}/stop")
    async def stop_host_job(job_id: str, request: Request):
        """A person ends a job on a host. Without `sure`, what that can leave behind."""
        from src import host_jobs as J
        from src.auth_helpers import request_is_a_person
        person, admin = await _person(request)
        if not request_is_a_person(request):
            raise HTTPException(403, "Only a person stops a job on a host.")
        try:
            body = await request.json()
        except ValueError:
            body = {}
        try:
            return {"job": await J.stop(person, admin, job_id, sure=isinstance(body, dict) and body.get("sure") is True)}
        except J.JobRefused as no:
            raise HTTPException(no.status, no.sentence)

    # ── the outbound runner (`B2667`) ──────────────────────────────────────

    @router.get("/runner")
    async def runner_state(request: Request):
        """Whether the listener runners dial is up, on which port, and the
        TLS library that carries it."""
        from src import host_runner as R
        await _person(request)
        return {"runner": await asyncio.to_thread(R.state)}

    # ── Autopilot (`B2681`) ────────────────────────────────────────────────
    # A person's own act, never a token's or the assistant's loopback.

    async def _autopilot_person(request: Request):
        from src.auth_helpers import request_is_a_person
        if not request_is_a_person(request):
            raise HTTPException(403, "Autopilot is turned on and off by a signed-in person.")
        return await _person(request)

    def _autopilot_refused(no) -> HTTPException:
        return HTTPException(no.status, no.sentence)

    @router.get("/autopilot")
    async def autopilot_state(request: Request):
        from src import host_autopilot as AP
        person, admin = await _person(request)
        return {"windows": await asyncio.to_thread(AP.windows_for, person, admin=admin),
                "warning": AP.warning(), "may_turn_on": await asyncio.to_thread(AP.may_turn_on, person),
                "max_days": AP.MAX_DAYS, "per_hour": AP.PER_HOUR, "admin": admin}

    @router.post("/autopilot")
    async def autopilot_on(request: Request):
        """Open a window: the hosts, how many hours, an optional backup, and
        the id of the warning as it reads now."""
        from src import host_autopilot as AP
        person, admin = await _autopilot_person(request)
        data = await _body(request)
        try:
            view = await asyncio.to_thread(
                AP.open_window, person, data.get("host_ids"), hours=data.get("hours"),
                accepted_warning=data.get("accepted_warning"), admin=admin, backup=data.get("backup"))
        except AP.AutopilotRefused as no:
            raise _autopilot_refused(no)
        logger.info("Autopilot turned on by %s until %s", person, view["ends_at"])
        return {"window": view}

    @router.post("/autopilot/off")
    async def autopilot_all_off(request: Request):
        """The admin's switch: every window off at once."""
        from src import host_autopilot as AP
        require_admin(request)
        person, _ = await _autopilot_person(request)
        return {"ended": await asyncio.to_thread(AP.end_all, person)}

    @router.post("/autopilot/{window_id}/off")
    async def autopilot_off(window_id: str, request: Request):
        from src import host_autopilot as AP
        person, admin = await _autopilot_person(request)
        try:
            view = await asyncio.to_thread(AP.end_window, window_id, person, admin=admin)
        except AP.AutopilotRefused as no:
            raise _autopilot_refused(no)
        return {"window": view}

    @router.post("/autopilot/{window_id}/hosts/{host_id}")
    async def autopilot_host(window_id: str, host_id: str, request: Request):
        """Stop Autopilot on one host (`on: false`), or turn it back on there."""
        from src import host_autopilot as AP
        person, admin = await _autopilot_person(request)
        data = await _body(request)
        try:
            view = await asyncio.to_thread(AP.set_host, window_id, host_id, bool(data.get("on")),
                                           person, admin=admin)
        except AP.AutopilotRefused as no:
            raise _autopilot_refused(no)
        return {"window": view}

    # ── who may use which way in, and who may fix (`B2675`) ─────────────────

    @router.post("/backends")
    async def set_backends(request: Request):
        """An admin sets the ways in hosts may use; with `group_id`, a group's
        owner (or an admin) narrows them for that group. `backends: null`
        clears the list (every way in, or the install's for a group)."""
        from src import hosts as H
        person, admin = await _person(request)
        data = await _body(request)
        gid = str(data.get("group_id") or "").strip() or None
        try:
            allowed = await asyncio.to_thread(H.set_backends, data.get("backends"), actor=person,
                                              group_id=gid, admin=admin)
        except H.HostError as no:
            raise HTTPException(403 if "Only" in str(no) else 400, str(no))
        return {"allowed_backends": allowed, "group_id": gid}

    @router.post("/{host_id}/rights")
    async def set_right(host_id: str, request: Request):
        """A group's owner raises a member to fixing its host, lowers someone
        to diagnose, or puts them back to their role's default."""
        from src import hosts as H
        person, admin = await _person(request)
        data = await _body(request)
        try:
            host = await asyncio.to_thread(H.set_right, host_id, str(data.get("username") or ""),
                                           str(data.get("right") or ""), actor=person, admin=admin)
        except H.HostError as no:
            raise HTTPException(403 if "Only" in str(no) else 400, str(no))
        return {"people": await asyncio.to_thread(H.rights_view, host)}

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
            # `B2675`: what this person may do here, and on a group's host,
            # who may fix it (to the group's owner and admins, who set it).
            h["may_change"] = await asyncio.to_thread(H.may_change, h, person, admin=admin)
            h["allowed_backends"] = H.allowed_backends(h.get("group_id") or None)
            if h.get("group_id") and await asyncio.to_thread(H.runs_group, h["group_id"], person,
                                                              admin=admin):
                h["people"] = await asyncio.to_thread(H.rights_view, h)
            (h.get("options") or {}).pop("rights", None)
            if h.get("backend") == "runner":
                h["runner"] = await asyncio.to_thread(R.link, h["id"])
                h["enrolled"] = bool((h.get("options") or {}).get("serial"))
            out.append(h)
        from src import host_playbooks as P
        return {"hosts": out, "backends": list(H.BACKENDS), "admin": admin,
                "playbooks": P.catalogue(),
                "allowed_backends": H.allowed_backends(None),
                "groups": await asyncio.to_thread(H.groups_for_setup, person, admin=admin)}

    @router.post("")
    async def add_host(request: Request):
        from src import hosts as H
        person, admin = await _person(request)
        data = await _ownership(await _body(request), person, admin)
        _any_root_by_a_person(request, data)
        try:
            saved = await asyncio.to_thread(H.save_host, data)
        except H.HostError as exc:
            raise HTTPException(400, str(exc))
        logger.info("host %r set up by %s (%s)", saved["name"], person, saved["backend"])
        await asyncio.to_thread(H._audit, "host_registered", person, saved,
                                detail={"backend": saved["backend"]})
        await asyncio.to_thread(H.audit_root, person, saved, None)
        return {"host": saved}

    @router.patch("/{host_id}")
    async def edit_host(host_id: str, request: Request):
        from src import hosts as H
        person, admin = await _person(request)
        existing = await _mine(host_id, person, admin)
        data = await _ownership(await _body(request), person, admin, existing)
        _any_root_by_a_person(request, data)
        try:
            saved = await asyncio.to_thread(H.save_host, data, host_id)
        except H.HostError as exc:
            raise HTTPException(400, str(exc))
        await asyncio.to_thread(H._audit, "host_changed", person, saved,
                                detail={"backend": saved["backend"]})
        await asyncio.to_thread(H.audit_root, person, saved, existing)
        return {"host": saved}

    @router.delete("/{host_id}")
    async def remove_host(host_id: str, request: Request):
        from src import hosts as H
        person, admin = await _person(request)
        host = await _mine(host_id, person, admin)
        removed = await asyncio.to_thread(H.delete_host, host_id)
        if not removed:
            raise HTTPException(404, "That host is not here any more.")
        await asyncio.to_thread(H._audit, "host_removed", person, host)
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
        from src import host_jobs as J
        sentence = f"“{host['name']}” answers {count} diagnose questions."
        if await asyncio.to_thread(H.may_change, host, person, admin=admin) and await J.older(host):     # `B3061`
            sentence += f" It cuts off a job that takes longer than a few minutes. {J.renew(host)}"
        return {"ok": True, "sentence": sentence,
                "verbs": result.get("verbs") or []}

    @router.get("/{host_id}/history")
    async def host_history(host_id: str, request: Request):
        """`B2685`. Everything done to a host, newest first, from the access
        audit, to anyone who may reach it."""
        from src import hosts as H
        person, admin = await _person(request)
        host = await asyncio.to_thread(H.load, host_id)
        if host is None or not await asyncio.to_thread(H.reaches, host, person, admin=admin):
            raise HTTPException(404, "That host is not here any more.")
        return {"history": await asyncio.to_thread(H.history, host)}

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
