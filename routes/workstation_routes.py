# SPDX-License-Identifier: AGPL-3.0-or-later
"""The workstation, as Settings sees it — `P20-02`, `D-2026-09-30-03` — and as
the person watching it sees it — `P20-05`.

Settings has three routes, and who may call each is the row:

  GET  /api/workstation/status   anyone signed in. Is it on, may I use it, does
                                 it answer right now and what it said, my
                                 account and whether my home was there. An
                                 admin's answer also carries the settings in
                                 effect and where each came from — never the
                                 token. A person without the privilege is told
                                 so and nothing is probed on their behalf.
  POST /api/workstation/check    admins. *Check now*: the same answer, probed
                                 even while the workstation is switched off, so
                                 an admin can start the overlay, check it, and
                                 then turn it on. Pushes the admin's `sudo`.
  POST /api/workstation/reset    anyone who may use it, for themselves only.
                                 There is no parameter naming whose home: the
                                 account is derived from the caller, so there
                                 is nothing to tamper with. The panel asks
                                 first.
  POST /api/workstation/restart  the same people, the same way: their own
                                 workstation started again, nothing erased
                                 (their machine on the VM backend, their
                                 desktop where accounts share a system).
  GET  /api/workstation/power    the same people, their own: whether it is on,
                                 and what is open in it. Starts nothing.
  POST /api/workstation/power    `{"action": "on" | "off"}`: turn it on or off.
                                 A person's press; an agent's is `computer`'s
                                 `power_on` and `power_off`, behind the checks
                                 in `src/workstation_power.py` (`B2762`).

**Gated with `require_user` and `require_admin`, nothing hand-rolled.** A
further way of asking "is this an admin" is what `.pantheon/check-auth-map.py`
rule C ratchets. (`require_admin` also once honoured an auth-off install,
`B543`; there is none now, `D-2026-10-07-02` §2.) The
status answer needs to know whether to include the admin's view, so it asks
`require_admin` and treats a 403 as "no" (`_caller_is_admin`); both sites are
mapped in `.pantheon/P11-AUTH-MAP.md`. `require_user` refuses a bearer API
token outright — a delegated credential does not inherit its owner's
workstation (`B70`).

The agent's generic `app_api` bridge is refused `POST /api/workstation…`
(`src/tools/system.py`): a reset erases a person's home, and the bridge is the
owner on every route it is not refused.

`P20-05` — a window onto the workstation. Four more, all for the caller's own
display and nobody else's, and all through `workstation_for` — so the admin's
switch, the address and `can_use_workstation` are asked exactly as the agent's
tools ask them, with the same sentence when one says no:

  GET  /api/workstation/screen   the person's own screen, as one JPEG frame
                                 (an admin may add `?person=<name>` to watch
                                 someone else's, `B1424`; GET /control too —
                                 watching only, never their input):
                                 `{mime, data_b64, width, height, digest}`.
                                 `?if_none_match=<digest>` and an unchanged
                                 screen is `304` with no body — the protocol's
                                 own conditional, passed through, so a frame
                                 nobody changed is not sent twice.
  POST /api/workstation/input    the person's mouse and keyboard: one of the
                                 protocol's actions, sent with `holder:
                                 "person"`. Only the protocol's input fields are
                                 passed on; the daemon validates every one.
  GET  /api/workstation/control  who has the screen now (`ensure`'s answer —
                                 the protocol reads it there on purpose).
  POST /api/workstation/control  take over (`person`) or hand back (`agent`).
                                 While a person holds it, the agent's input is
                                 `busy` with the daemon's sentence (`P20-04`).

`P25-06` — the agent browser's window. Two more, the caller's own browser only,
through `_mine` like the input route:

  GET  /api/workstation/browser  one frame of the page (not the desktop) with
                                 its address, title and tabs; `?if_none_match`
                                 and an unchanged page is `304`.
  POST /api/workstation/browser  the person's own action — open an address, a
                                 click or a wheel at a point on the frame, typed
                                 text, a key, back, forward, reload, a tab —
                                 sent with `holder: "person"`. Taking the
                                 browser over is the screen's own `control`: it
                                 is on that screen, so there is one holder.

**Why a person's input carries `holder: "person"` and nothing else can.** The
body's own `holder` is dropped: this route speaks for the person at the
keyboard, which is the one thing the daemon cannot tell from the wire. The
bridge is refused every `POST` here by the prefix above, so an agent cannot
reach this route to type as the person past its own `busy`.

`D-2026-10-31-01` — the live desktop. The screen as it moves, through KasmVNC,
in place of frames — the window falls back to frames wherever there is no
stream:

  GET  /api/workstation/desktop  whether the caller's screen (or, for an admin,
                                 `?person=`'s, to watch) streams, who holds it,
                                 and the page the window frames to show it —
                                 Pantheon's own copy of KasmVNC's web client
                                 (`src/desktop_client.py`); or why not.
  GET  /api/workstation/desktop/activity  `B1754`: what the agent's hand did
                                 on that screen after `?since`, for the window
                                 to draw it (`src/desktop_activity.py`).
  WS   /api/workstation/desktop/websockify
                                 the stream itself, relayed: browser to
                                 Pantheon to the workstation's daemon to the
                                 display, RFB byte for byte. The caller's own
                                 desktop as `person` — who drives exactly while
                                 they hold the screen, set by POST /control as
                                 before, at the workstation, live — or, with
                                 `?person=` and only for an admin, someone
                                 else's as `watch`, which never drives.

`B2570` — the pair view (`src/workstation_pairs.py`). The owner of a screen
invites someone in a group with them; once that person joins they pass
`?person=<owner>` to the screen, control, desktop and activity routes and the
stream as an admin does, and while the owner hands them control, to POST
/input and POST /control too, and their stream is `person`. An admin's watch is
an access-audit row, and the watched person's page shows a banner:

  GET    /api/workstation/pair      the caller's pairs, either side, and the
                                    group mates they may invite.
  POST   /api/workstation/pair      `{person}`: invite them to watch.
  POST   /api/workstation/pair/{id}/join | /decline   the guest's answer.
  POST   /api/workstation/pair/{id}/control  `{control}`: the owner hands
                                    the mouse and keyboard over, or back.
  DELETE /api/workstation/pair/{id}  either ends it.
  GET    /api/workstation/watchers  who is looking at the caller's screen now.

`D-2026-11-01-01` — the browser on a screen of its own. The browser the agent
drives runs alone on a second display of the person's (the workstation's, or
Pantheon's own where there is none), streamed through the same client:

  GET  /api/workstation/browser/screen
                                 whether the caller's browser streams, who
                                 holds it, and the client's page pointed at the
                                 stream below; or why not, and the window shows
                                 frames as before.
  WS   /api/workstation/browser/websockify
                                 that screen's stream, relayed like the
                                 desktop's: the caller's own browser only, as
                                 `person`, who drives exactly while they hold
                                 it. No `?person=`: an admin watches a person's
                                 desktop, not their browser.
  GET  /api/workstation/browser?live=1
                                 a frame's answer without the picture — the
                                 agent's hand and where the page sits on the
                                 screen — for the window drawing it live.

`B1751` — the phone. A real Android device (`workstation/phone.py`) on a
third screen of the person's, streamed through the same client:

  GET  /api/workstation/phone    whether the caller's workstation can run a
                                 phone (and why not), its devices, which one is
                                 chosen, and its state. Starts nothing.
  POST /api/workstation/phone    the person's own hand: start, stop, device,
                                 a side or navigation key, fold, rotate, open
                                 an address — sent with `holder: "person"`.
  GET  /api/workstation/phone/screen
                                 whether the phone's screen streams, who holds
                                 it, and the client's page pointed at the
                                 stream below; or why not.
  WS   /api/workstation/phone/websockify
                                 that screen's stream, relayed like the
                                 browser's: the caller's own phone only, as
                                 `person`, driving exactly while they hold it.

Images of your own (the owner, 2026-12-10: *"Direct image upload, and the
link. For admin controls, admin only."*). An admin's alone, and a person's —
never a bearer token's or the agent's (`request_is_a_person`) — for the VM
backend's library of operating-system images (`src/workstation_own_images.py`):

  GET    /api/workstation/own-images         the library, who runs each image,
                                             the link jobs, the cap; or why
                                             there is none (not the VM backend,
                                             or it does not answer).
  PUT    /api/workstation/own-images/upload  one image as the raw request body
                                             (not a form: a multi-GB ISO is
                                             streamed to disk, never parsed
                                             into memory); `?name=&sha256=`.
  POST   /api/workstation/own-images/link    `{"url", "name", "sha256"?}`:
                                             fetched in the background
                                             through the guarded download.
  DELETE /api/workstation/own-images/{image} out of the library, and out of
                                             `workstation_own_image_people`.

Who runs which image is `POST /api/auth/settings` with
`workstation_own_image_people`, pushed by `sync_config` like placement.

A websocket passes no HTTP middleware, `AuthMiddleware` included, so the
stream routes ask for themselves what the middleware would: a session cookie
that `validate_token` accepts (a bearer token is not a person, `B70`), and an
`Origin` whose host is this request's own `Host` — a page on another site
cannot open a person's desktop with their cookie. Then `_watched` (the
browser's: `_browser_mine`), the same door the frames go through. A stream
stays open for hours, so both are asked again every `VIEW_CHECK_S` for as long
as it does (`_still_theirs`): a sign-in that ended, an access taken back or an
admin who no longer is one closes it.

**The token never reaches the browser**: a frame is the daemon's picture
re-sent, and nothing else of its answer passes through; the stream is the
display's bytes and nothing of the daemon's. JPEG because it is
real in the image and about 20 ms a grab there against 65–70 ms for PNG
(measured in `P20-01`).
"""
from __future__ import annotations

import asyncio
import base64
import logging
import re
from typing import Any, Dict, Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request, WebSocket
from fastapi.responses import JSONResponse, Response

from core.middleware import require_admin, require_operator
from src import workstation_access as wa
from src.auth_helpers import require_user
from src.workstation_client import WorkstationError
from workstation import protocol as P

logger = logging.getLogger(__name__)

# A refusal from the workstation layer, as an HTTP status. The sentence travels
# as the detail unchanged — it was written for a person (`protocol.error_body`).
_STATUS_FOR = {
    "not_permitted": 403,
    "off": 409,
    "unconfigured": 409,
    "busy": 409,
    "unavailable": 503,
    "not_found": 404,
    "bad_request": 400,
    "license": 409,
    "powered_off": 409,   # `B2762`: turned off, by the person or an agent of theirs
    "restarted": 409,
}
#: Which refusal it was, for the window: "turned off" has a button that answers
#: it, and the sentence alone can't say so to a program.
CODE_HEADER = "X-Workstation-Code"


def _http_error(e: WorkstationError) -> HTTPException:
    # Anything else — Pantheon's token refused, the daemon's own failure — is the
    # workstation's answer passed through, which is a gateway's 502.
    return HTTPException(_STATUS_FOR.get(e.code, 502), e.message, headers={CODE_HEADER: str(e.code or "internal")})


# ── `P20-05`: the screen ──────────────────────────────────────────────────────

#: The format the window asks for. Real JPEG in the image (`P20-01`: 20–24 ms a
#: grab, against 65–70 ms for PNG), and a viewer polling a few times a second is
#: what JPEG is for.
FRAME_FORMAT = "jpeg"
# What a frame may be drawn as. The daemon names its picture's type; the window
# builds a `data:` URL from it, so only these two pass — anything else is a
# workstation answering with something that is not a screen.
_FRAME_MIMES = frozenset({"image/jpeg", "image/png"})
# `digest` is the daemon's 16 hex characters (`agentd.screenshot`), checked on
# the way out. The conditional on the way in is passed on as it came: the
# client URL-encodes it and the daemon only ever compares it with the frame's
# digest, so any other string gets the frame (a check here was measured
# unobservable — the one mutation of this route that survived).
_DIGEST_RE = re.compile(r"^[0-9a-f]{16}$")
_BASE64_RE = re.compile(r"^[A-Za-z0-9+/]*={0,2}$")
# The fields a person's input may carry: the protocol's own, minus `holder`
# (this route sets it) and `screenshot_after` (the window is already watching).
_INPUT_FIELDS = ("x", "y", "to_x", "to_y", "text", "keys", "dx", "dy", "ms")
_NO_STORE = {"Cache-Control": "no-store"}

# What the window says about who has the screen. Said here, beside the routes
# that answer the question, so the window has no sentences of its own to drift.
TAKEN_OVER_SENTENCE = ("You have the mouse and keyboard. The agent waits until you hand "
                       "them back.")
HANDED_BACK_SENTENCE = "The agent has the mouse and keyboard again."
WATCHING_SENTENCE = "The agent has the mouse and keyboard. You are watching."


def _holder_answer(holder: Any, *, changed: bool = False) -> Dict[str, Any]:
    holder = holder if holder in P.HOLDERS else "agent"
    if holder == "person":
        sentence = TAKEN_OVER_SENTENCE
    else:
        sentence = HANDED_BACK_SENTENCE if changed else WATCHING_SENTENCE
    return {"holder": holder, "sentence": sentence}


def _frame(shot: Dict[str, Any]) -> Dict[str, Any]:
    """The daemon's screenshot answer, as the window is given it — the picture
    and its size and digest, and nothing else of what the daemon said."""
    mime = shot.get("mime")
    data = shot.get("data_b64")
    digest = shot.get("digest")
    width, height = shot.get("width"), shot.get("height")
    if (mime not in _FRAME_MIMES or not isinstance(data, str) or not _BASE64_RE.match(data)
            or not isinstance(digest, str) or not _DIGEST_RE.match(digest)
            or not isinstance(width, int) or not isinstance(height, int)
            or isinstance(width, bool) or isinstance(height, bool)):
        raise WorkstationError("internal", "The workstation sent a screen Pantheon cannot show.")
    return {"mime": mime, "data_b64": data, "width": width, "height": height,
            "digest": digest}


async def _body(request: Request) -> Dict[str, Any]:
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 — an empty or broken body is "nothing was sent"
        body = None
    if not isinstance(body, dict):
        raise HTTPException(400, "The request body is a JSON object.")
    return body


#: `B2570`. The live views this copy relays for pair guests, by pair id, as
#: `(loop, websocket)`: closed when the owner takes control back or the pair
#: ends, here or on another copy (`src.workstation_pairs.cut`).
_guest_views: Dict[str, set] = {}


#: How often an open live view is asked again whether its viewer may have it.
VIEW_CHECK_S = 5.0


def _cut_guest_views(pair_id: str) -> None:
    for loop, ws in list(_guest_views.pop(pair_id, set())):
        try:
            loop.call_soon_threadsafe(
                lambda w=ws: asyncio.ensure_future(
                    _close_quietly(w, 4403, "The screen's owner ended this view.")))
        except RuntimeError:  # that loop is closed: the view went with it
            pass


def _pair_error(e: Exception) -> HTTPException:
    return HTTPException(getattr(e, "status", 400), getattr(e, "sentence", str(e)))


def setup_workstation_routes() -> APIRouter:
    router = APIRouter(prefix="/api/workstation", tags=["workstation"])
    from src import workstation_pairs as _pairs
    _pairs.on_cut(_cut_guest_views)

    def _auth_manager(request: Request):
        return getattr(request.app.state, "auth_manager", None)

    def _caller_runs_instance(request: Request) -> bool:
        """Whether the status answer includes the admin's view. Asked of
        the operator gate itself rather than restated, so this view and the
        routes beside it that act on it (`/check`, `/machines`, `/backend`)
        answer the same people: an admin, or a person an admin let run the
        instance (`require_operator`, `B683`)."""
        try:
            require_operator(request)
        except HTTPException:
            return False
        return True

    @router.get("/status")
    async def workstation_status(request: Request):
        """Is the workstation on, may I use it, and does it answer."""
        owner = require_user(request)
        return await wa.status_for(owner, is_admin=_caller_runs_instance(request),
                                   auth_manager=_auth_manager(request))

    @router.post("/check")
    async def workstation_check(request: Request):
        """Whoever runs the instance (`B683`): ask the workstation now, even while it is switched off."""
        require_operator(request)
        owner = require_user(request)
        return await wa.status_for(owner, is_admin=True, auth_manager=_auth_manager(request),
                                   probe_when_off=True)

    @router.post("/reset")
    async def workstation_reset(request: Request):
        """The caller's own workstation home, back to a clean start."""
        owner = require_user(request)
        try:
            answer = await wa.reset_home(owner, auth_manager=_auth_manager(request))
        except WorkstationError as e:
            raise _http_error(e)
        logger.info("workstation home reset for %s", answer.get("account"))
        # `B1733`: back to the person's own starting point, when they saved one.
        sentence = "Your workstation home is back to a clean start."
        try:
            point = await wa.starting_point(owner, auth_manager=_auth_manager(request))
        except WorkstationError:
            point = {}
        if point.get("saved"):
            sentence = "Your workstation is back at the starting point you saved."
        return {"ok": True, "account": answer.get("account"), "sentence": sentence}

    @router.post("/restart")
    async def workstation_restart(request: Request):
        """The caller's own workstation started again, nothing erased — the
        way back from a desktop they cannot reach (logged out of, frozen)."""
        owner = require_user(request)
        try:
            answer = await wa.restart_mine(owner, auth_manager=_auth_manager(request))
        except WorkstationError as e:
            raise _http_error(e)
        logger.info("workstation %s restarted for %s", answer.get("restarted"),
                    answer.get("account"))
        return {"ok": True, **answer}

    # `B2762`. The power switch, in the person's own hands: the account is the
    # caller's, so there is nobody else's to name.
    @router.get("/power")
    async def workstation_power(request: Request):
        """Is my VM on, may it be turned off on its own, and what is open in it."""
        from src import workstation_power as wpow
        owner = require_user(request)
        try:
            return await wpow.look(owner, auth_manager=_auth_manager(request))
        except WorkstationError as e:
            raise _http_error(e)

    @router.post("/power")
    async def workstation_power_set(request: Request):
        """`{"action": "on"}` or `{"action": "off"}`, for my own VM."""
        from src import workstation_power as wpow
        from src.auth_helpers import request_is_a_person
        owner = require_user(request)
        if not request_is_a_person(request):
            raise HTTPException(403, "Only you can use this switch.")
        action = (await _body(request)).get("action")
        # flag-spelling: two named actions, not a yes and a no
        if action not in ("on", "off"):
            raise HTTPException(400, "Your VM is turned on or off.")
        try:
            return await wpow.switch(owner, action, by="person", auth_manager=_auth_manager(request))
        except WorkstationError as e:
            raise _http_error(e)

    # `B1733` / `D-2026-11-01-02`. The caller's own starting point — what
    # Reset puts back. Saving and forgetting are the person's (`POST
    # /api/workstation…` is refused to the agent by `app_api` besides).
    @router.get("/starting-point")
    async def workstation_starting_point(request: Request):
        """Have I saved a starting point, and what does Reset put back."""
        owner = require_user(request)
        try:
            return await wa.starting_point(owner, auth_manager=_auth_manager(request))
        except WorkstationError as e:
            raise _http_error(e)

    @router.post("/starting-point")
    async def workstation_starting_point_set(request: Request):
        """`{"action": "save"}`: my workstation as it is now is what Reset
        puts back. `{"action": "forget"}`: Reset is the clean start again."""
        from src.auth_helpers import request_is_a_person
        owner = require_user(request)
        if not request_is_a_person(request):
            raise HTTPException(403, "Only you can save or forget your starting point.")
        body = await _body(request)
        action = body.get("action")
        if action not in ("save", "forget"):
            raise HTTPException(400, "A starting point is saved or forgotten.")
        try:
            answer = await wa.starting_point(owner, action, auth_manager=_auth_manager(request))
        except WorkstationError as e:
            raise _http_error(e)
        logger.info("workstation starting point %s for %s", "saved" if action == "save"
                    else "forgotten", owner)
        return answer

    # The caller's own VM machine's processors, inside the pool the admin
    # makes available (`workstation_vm_cpus_max`). Theirs alone: the account
    # is derived from the caller, and only the person sets it.
    @router.get("/cpus")
    async def workstation_cpus(request: Request):
        """How many processors my machine starts with, and the most I may give it."""
        owner = require_user(request)
        try:
            return await wa.machine_cpus(owner, auth_manager=_auth_manager(request))
        except WorkstationError as e:
            raise _http_error(e)

    @router.post("/cpus")
    async def workstation_cpus_set(request: Request):
        """`{"cpus": n}` gives my machine n processors on its next start;
        `{"cpus": null}` gives it the default again."""
        from src.auth_helpers import request_is_a_person
        owner = require_user(request)
        if not request_is_a_person(request):
            raise HTTPException(403, "Only you can choose your machine's processors.")
        body = await _body(request)
        count = body.get("cpus", "missing")
        if count is not None and (isinstance(count, bool) or not isinstance(count, int)):
            raise HTTPException(400, "“cpus” is a whole number of processors, or null for "
                                     "the default.")
        try:
            answer = await wa.machine_cpus(owner, count, auth_manager=_auth_manager(request))
        except WorkstationError as e:
            raise _http_error(e)
        logger.info("workstation machine processors for %s: %s", owner,
                    "the default" if count is None else count)
        return answer

    # ── `B1725` / `D-2026-11-01-02`: Computer Use, on the caller's own workstation ──
    #
    # No card for a step the agent takes inside the caller's workstation, on
    # their acceptance of the warning — a person's act, never the agent's
    # (`request_is_a_person`; `app_api` refuses every `POST /api/workstation…`
    # besides). Turning it off never asks.

    @router.get("/computer-use")
    async def workstation_computer_use(request: Request):
        """Is Computer Use on for me, may I turn it on, and its warning."""
        from src.approval_mode import computer_use_state
        owner = require_user(request)
        return await asyncio.to_thread(computer_use_state, owner,
                                       auth_manager=_auth_manager(request))

    @router.post("/computer-use")
    async def workstation_computer_use_set(request: Request):
        """`{"on": true, "accept_warning": <id>}` turns it on, on the
        caller's acceptance of the warning `GET` serves now (400 with none,
        409 for other words, 403 for someone who may not); `{"on": false}`
        turns it off."""
        from src.approval_mode import (
            AutoRefused, computer_use_state, turn_computer_use_off, turn_computer_use_on,
        )
        from src.auth_helpers import request_is_a_person
        owner = require_user(request)
        if not request_is_a_person(request):
            raise HTTPException(403, "Only you can turn Computer Use on or off.")
        body = await _body(request)
        on = body.get("on")
        if not isinstance(on, bool):
            raise HTTPException(400, "Say whether Computer Use is on: true or false.")
        try:
            if on:
                await asyncio.to_thread(turn_computer_use_on, owner, body.get("accept_warning"),
                                        auth_manager=_auth_manager(request))
            else:
                await asyncio.to_thread(turn_computer_use_off, owner)
        except AutoRefused as refused:
            raise HTTPException(refused.status, refused.sentence)
        return await asyncio.to_thread(computer_use_state, owner,
                                       auth_manager=_auth_manager(request))

    # ── `B1478`: the admin controls the workstation's containers ──────────────
    #
    # `D-2026-10-25-04` §3. Only where the operator gave Pantheon the host's
    # Docker (`docker/host-docker.yml`); otherwise each answer says how to give
    # it. Admin only: these start and stop containers on the host. Only the
    # workstation's own services in Pantheon's own compose project are named,
    # and only start, stop and restart (`src/workstation_control.py`).

    def _docker():
        from src import workstation_control as wctl
        if not wctl.available():
            raise HTTPException(409, wctl.ENABLE_SENTENCE)
        api = wctl.DockerAPI()
        try:
            project = wctl.own_project(api)
        except wctl.DockerControlError as e:
            raise HTTPException(503, str(e))
        if not project:
            raise HTTPException(409, "Pantheon can't tell which compose project it runs in, "
                                     "so it won't touch any container.")
        return wctl, api, project

    @router.get("/machines")
    async def workstation_machines(request: Request):
        """Whoever runs the instance (`B683`): the workstation's containers and what Pantheon may do."""
        require_operator(request)
        from src import workstation_control as wctl
        out: Dict[str, Any] = {"available": wctl.available(), "choice": wa.wc.backend_choice(),
                               "backend": wa.backend_setting(), "vm_configured": wa.wc.vm_configured(),
                               "containers": [], "sentence": ""}
        if not out["available"]:
            out["sentence"] = wctl.ENABLE_SENTENCE
            return out
        try:
            wctl_, api, project = _docker()
            out["project"] = project
            out["containers"] = wctl_.workstation_containers(api, project)
        except HTTPException as e:
            out["sentence"] = e.detail
        except wctl.DockerControlError as e:
            out["sentence"] = str(e)
        return out

    @router.post("/machines/{service}/{action}")
    async def workstation_machine_act(request: Request, service: str, action: str):
        """Whoever runs the instance (`B683`): start, stop or restart one workstation service."""
        require_operator(request)
        wctl, api, project = _docker()
        try:
            done = wctl.act(api, project, service, action)
        except wctl.DockerControlError as e:
            raise HTTPException(400, str(e))
        logger.info("workstation %s: %s by %s", service, action,
                    getattr(request.state, "current_user", None) or "Pantheon")
        return {"ok": True, **done}

    @router.get("/machines/{service}/logs")
    async def workstation_machine_logs(request: Request, service: str, tail: int = 200):
        """Whoever runs the instance (`B683`): the last lines a workstation service wrote."""
        require_operator(request)
        wctl, api, project = _docker()
        try:
            return {"service": service, "text": wctl.logs(api, project, service, tail)}
        except wctl.DockerControlError as e:
            raise HTTPException(400, str(e))

    @router.post("/backend")
    async def workstation_backend(request: Request):
        """Whoever runs the instance (`B683`): choose the backend — stored, and with the host's Docker,
        that backend started and the other stopped."""
        require_operator(request)
        body = await _body(request)
        try:
            choice = wa.validate_setting("workstation_backend", body.get("backend"))
        except (KeyError, ValueError) as e:
            raise HTTPException(400, str(e))
        from src.settings import load_settings, save_settings
        settings = load_settings()
        settings["workstation_backend"] = choice
        save_settings(settings)
        wa.wc.forget_vm_accel()
        backend = wa.backend_setting()
        out: Dict[str, Any] = {"ok": True, "choice": choice, "backend": backend, "steps": [],
                               "sentence": ""}
        from src import workstation_control as wctl
        if not wctl.available():
            out["sentence"] = ("Saved. " + ("Pantheon now talks to that workstation. "
                               if wa.wc.vm_configured() else "") + wctl.ENABLE_SENTENCE)
            return out
        try:
            wctl_, api, project = _docker()
            out.update(wctl_.switch(api, project, backend))
            out["sentence"] = f"Switched to the {backend} workstation: " + ", ".join(out["steps"]) + "."
        except HTTPException as e:
            out["sentence"] = f"Saved, but nothing was switched: {e.detail}"
        except wctl.DockerControlError as e:
            out["sentence"] = f"Saved, but nothing was switched: {e}"
        logger.info("workstation backend set to %s (%s) by %s", choice, backend,
                    getattr(request.state, "current_user", None) or "Pantheon")
        return out

    # ── images of your own (the owner, 2026-12-10): admin only ────────────────
    #
    # "For admin controls, admin only. Admins provide the image to the
    # backend." `require_admin`, not the operator gate: choosing what operating
    # system a person's machine runs is the owner's decision, like who may use
    # the workstation at all. Adding and removing are a person's act as well
    # (`request_is_a_person`): the agent's bridge reaching here in its admin's
    # name would be the agent choosing the machine it works in.

    def _own_image_admin(request: Request, *, acting: bool) -> None:
        require_admin(request)
        if acting:
            from src.auth_helpers import request_is_a_person
            if not request_is_a_person(request):
                raise HTTPException(403, "Only an admin, in Pantheon itself, adds or removes "
                                         "images: not an API token and not an assistant.")

    @router.get("/own-images")
    async def workstation_own_images(request: Request):
        """The VM host's images of your own, who runs each, and the link jobs."""
        from src import workstation_own_images as oi
        _own_image_admin(request, acting=False)
        return await oi.library_view(_auth_manager(request))

    @router.put("/own-images/upload")
    async def workstation_own_image_upload(request: Request, name: str = "", sha256: str = ""):
        """One image, as the raw request body with its Content-Length."""
        from src import workstation_own_images as oi
        _own_image_admin(request, acting=True)
        try:
            name = oi.checked_name(name)
            digest = oi.checked_sha256(sha256)
        except ValueError as e:
            raise HTTPException(400, str(e))
        raw = (request.headers.get("content-length") or "").strip()
        if not raw.isdigit() or int(raw) < 1:
            raise HTTPException(411, "Send the image as the request body, with its length "
                                     "(Content-Length).")
        try:
            image = await oi.receive_upload(request.stream(), length=int(raw), name=name,
                                            sha256=digest, max_bytes=wa.own_image_max_bytes())
        except oi.Busy as e:
            raise HTTPException(409, str(e))
        except WorkstationError as e:
            if e.code == "too_large":
                raise HTTPException(413, e.message)
            raise _http_error(e)
        logger.info("own image %s added by %s", image.get("id"),
                    getattr(request.state, "current_user", None))
        return {"ok": True, "image": image, "sentence": f"Added {image.get('name') or name}."}

    @router.post("/own-images/link")
    async def workstation_own_image_link(request: Request):
        """`{"url", "name", "sha256"?}`: fetch an image from a link, in the
        background; the job is in `GET /own-images` until it ends."""
        from src import workstation_own_images as oi
        _own_image_admin(request, acting=True)
        body = await _body(request)
        try:
            name = oi.checked_name(body.get("name"))
            digest = oi.checked_sha256(body.get("sha256"))
            job = await oi.start_link(body.get("url"), name=name, sha256=digest,
                                      max_bytes=wa.own_image_max_bytes())
        except ValueError as e:
            raise HTTPException(400, str(e))
        except oi.Busy as e:
            raise HTTPException(409, str(e))
        logger.info("own image link job %s started by %s (%s)", job["id"],
                    getattr(request.state, "current_user", None), job["source"])
        return {"ok": True, "job": job, "sentence": oi.LINK_STARTED}

    @router.delete("/own-images/{image}")
    async def workstation_own_image_remove(request: Request, image: str):
        """The image out of the library; whoever ran it is back on Pantheon's desktop."""
        from src import workstation_own_images as oi
        _own_image_admin(request, acting=True)
        if not P.OWN_IMAGE_ID_RE.match(image or ""):
            raise HTTPException(400, "That is not an image id.")
        try:
            answer = await oi.remove(image)
        except WorkstationError as e:
            raise _http_error(e)
        logger.info("own image %s removed by %s", image,
                    getattr(request.state, "current_user", None))
        moved = answer["people"]
        sentence = ("Removed." if not moved else
                    f"Removed. Back on Pantheon's desktop: {', '.join(moved)}.")
        return {"ok": True, **answer, "sentence": sentence}

    # ── `P20-05`: watch it, take it over, hand it back ────────────────────────

    def _mine(request: Request):
        """`(client, account)` for the caller's own display. The account is the
        caller's — there is no parameter naming whose, here or in any route
        below — and every refusal is `workstation_for`'s own sentence."""
        owner = require_user(request)
        try:
            return wa.workstation_for(owner, auth_manager=_auth_manager(request))
        except WorkstationError as e:
            raise _http_error(e)

    def _browser_mine(request: Request):
        """`(client, account)` for the caller's own browser: their
        workstation's when it would answer them, Pantheon's own otherwise
        (`src/local_browser.browser_for`)."""
        from src.local_browser import browser_for
        owner = require_user(request)
        try:
            return browser_for(owner, auth_manager=_auth_manager(request))
        except WorkstationError as e:
            raise _http_error(e)

    def _control_target(request: Request):
        """Whose holder `/control` reads and sets: the workstation's screen
        when it answers the caller (with Pantheon's own browser behind it for
        a moment the workstation cannot take, `FallbackBrowser`); Pantheon's
        own browser when the workstation does not answer and that browser is
        theirs; otherwise the workstation's refusal."""
        from src.local_browser import LocalBrowserClient, browser_for
        owner = require_user(request)
        try:
            wa.workstation_for(owner, auth_manager=_auth_manager(request))
        except WorkstationError as refusal:
            try:
                client, account = browser_for(owner, auth_manager=_auth_manager(request))
            except WorkstationError:
                raise _http_error(refusal)
            if not isinstance(client, LocalBrowserClient):
                raise _http_error(refusal)
            return client, account
        try:
            client, account = browser_for(owner, auth_manager=_auth_manager(request))
        except WorkstationError as e:
            raise _http_error(e)
        return client, account

    def _users(request: Request):
        manager = _auth_manager(request)
        if manager is None:
            from src.auth_manager_access import shared_auth_manager
            manager = shared_auth_manager()
        return manager

    def _looking(request: Request, person: str):
        """`(client, account, pair)` for the screen being looked at: the
        caller's own (`pair` None); another person's who let the caller in
        as a pair guest (`B2570`, `pair` that pair); or, for an admin, and
        only to watch, anyone's (`B1424`), each such watch a row of the
        access audit and a banner on that person's page (`B2570`)."""
        from src import workstation_pairs as pairs
        person = (person or "").strip()
        if not person:
            client, account = _mine(request)
            return client, account, None
        caller = require_user(request)
        name = person.lower()
        if name == caller:
            client, account = _mine(request)
            return client, account, None
        manager = _users(request)
        users = getattr(manager, "users", {}) or {}
        pair = pairs.access(manager, caller, name) if name in users else None
        if pair is None:
            require_admin(request)
            if name not in users:
                raise HTTPException(404, f"There is no person called {person}.")
        try:
            client, account = wa.workstation_for(name, auth_manager=manager)
        except WorkstationError as e:
            raise _http_error(e)
        pairs.seen(manager, name, caller, "pair" if pair else "admin")
        return client, account, pair

    def _watched(request: Request, person: str):
        """`B1424`. `(client, account)` for the screen being watched: the
        caller's own, a pair guest's host's (`B2570`), or — for an admin, and
        only to watch — another person's. An admin may not type, take over or
        reset for them (those routes take a `person` only for a pair guest
        the owner handed control, `_driving`)."""
        client, account, _pair = _looking(request, person)
        return client, account

    def _driving(request: Request, person: str):
        """`B2570`. `(client, account)` of the screen whose owner handed the
        caller its mouse and keyboard for this pair session; refused
        otherwise, an admin included."""
        client, account, pair = _looking(request, person)
        if pair is None or not pair["control"]:
            raise HTTPException(403, "Only the screen's owner can hand you its mouse and keyboard.")
        return client, account

    @router.get("/screen")
    async def workstation_screen(request: Request, if_none_match: str = "", person: str = ""):
        """The caller's own screen, one frame; `304` when it has not changed.
        An admin may pass `person` to watch someone else's (`B1424`)."""
        client, account = await asyncio.to_thread(_watched, request, person)   # `B1223`
        try:
            shot = await client.screenshot(account, fmt=FRAME_FORMAT,
                                           if_none_match=if_none_match or None)
            if shot is None:
                return Response(status_code=304, headers=_NO_STORE)
            frame = _frame(shot)
        except WorkstationError as e:
            raise _http_error(e)
        return JSONResponse(frame, headers=_NO_STORE)

    @router.post("/input")
    async def workstation_input(request: Request, person: str = ""):
        """The person's own mouse and keyboard, on their own display — or, as
        a pair guest the owner handed control, on theirs (`B2570`)."""
        client, account = (await asyncio.to_thread(_driving, request, person)   # `B1223`
                           if (person or "").strip() else _mine(request))
        body = await _body(request)
        action = body.get("action")
        if action not in P.INPUT_ACTIONS:
            raise HTTPException(400, f"“action” is one of {', '.join(P.INPUT_ACTIONS)}.")
        fields = {k: body[k] for k in _INPUT_FIELDS if k in body}
        try:
            answer = await client.input(account, action, holder="person", **fields)
        except WorkstationError as e:
            raise _http_error(e)
        return {"ok": bool(answer.get("ok")), "action": answer.get("action")}

    @router.get("/control")
    async def workstation_holder(request: Request, person: str = ""):
        """Who has the mouse and keyboard right now — on the caller's screen,
        or on the one an admin is watching (`B1424`)."""
        client, account = (await asyncio.to_thread(_watched, request, person)   # `B1223`
                           if (person or "").strip() else _control_target(request))
        try:
            made = await client.ensure(account)
        except WorkstationError as e:
            raise _http_error(e)
        return _holder_answer(made.get("holder"))

    @router.post("/control")
    async def workstation_control(request: Request, person: str = ""):
        """Take over (`person`) or hand back (`agent`) the caller's own screen,
        or, as a pair guest the owner handed control, theirs (`B2570`)."""
        client, account = (await asyncio.to_thread(_driving, request, person)   # `B1223`
                           if (person or "").strip() else _control_target(request))
        holder = (await _body(request)).get("holder")
        if holder not in P.HOLDERS:
            raise HTTPException(400, "“holder” is “person” (take over) or “agent” (hand back).")
        try:
            answer = await client.control(account, holder)
        except WorkstationError as e:
            raise _http_error(e)
        logger.info("workstation screen of %s: %s holds it", account, holder)
        return {**_holder_answer(answer.get("holder"), changed=True),
                "since": answer.get("since")}

    # ── `D-2026-10-31-01`: the live desktop ────────────────────────────────────

    @router.get("/desktop")
    async def workstation_desktop(request: Request, person: str = ""):
        """Whether the caller's screen streams, and the page that shows it —
        or, for an admin, the screen of the `person` they watch (`B1424`)."""
        from src import desktop_client
        client, account, pair = await asyncio.to_thread(_looking, request, person)   # `B1223`
        try:
            answer = await client.desktop(account)
        except WorkstationError as e:
            raise _http_error(e)
        kind = answer.get("kind") if answer.get("kind") in P.DESKTOP_KINDS else None
        out: Dict[str, Any] = {"kind": kind, **_holder_answer(answer.get("holder")),
                               "watching": bool((person or "").strip()),
                               # `B2570`: a pair guest the owner handed control drives.
                               "control": bool(pair and pair["control"])}
        if kind and not desktop_client.available():
            kind = out["kind"] = None
            out["why"] = desktop_client.UNAVAILABLE_SENTENCE
        elif kind:
            out["client"] = desktop_client.page_url(
                watch_person=(person or "").strip().lower() or None)
        else:
            out["why"] = str(answer.get("why") or "This screen is shown as pictures.")[:500]
        return JSONResponse(out, headers=_NO_STORE)

    @router.get("/desktop/activity")
    async def workstation_desktop_activity(request: Request, since: int = 0, person: str = ""):
        """`B1754`. What the agent's hand did on the caller's desktop after
        `since` (or, for an admin, on the `person`'s they watch), for the
        screen window's hand: `src/desktop_activity.py`. Read from Pantheon's
        own memory, so it asks nothing of the workstation."""
        from src import desktop_activity
        _client, account = await asyncio.to_thread(_watched, request, person)   # `B1223`
        return JSONResponse(desktop_activity.since(account, max(0, int(since or 0))),
                            headers=_NO_STORE)

    def _socket_person(websocket: WebSocket) -> Optional[str]:
        """The signed-in person a desktop websocket comes from, or None —
        what `AuthMiddleware` decides for a request, decided here because a
        websocket passes no HTTP middleware (module docstring). The person is
        stamped where `require_user` reads it, so `_watched` works unchanged."""
        from routes.auth_routes import SESSION_COOKIE
        manager = _auth_manager(websocket)
        if manager is None:
            return None
        if websocket.headers.get("authorization"):
            return None  # a bearer token is a delegated credential, not a person (`B70`)
        origin = websocket.headers.get("origin") or ""
        host = (websocket.headers.get("host") or "").strip().lower()
        if not origin or not host or urlsplit(origin).netloc.lower() != host:
            return None
        token = websocket.cookies.get(SESSION_COOKIE)
        if not token or not manager.validate_token(token):
            return None
        user = manager.get_username_for_token(token)
        if not user:
            return None
        websocket.state.current_user = user
        websocket.state.api_token = False
        return user

    def _still_theirs(websocket: WebSocket, door, granted):
        """What `_relay` asks while a stream is open: None while the person
        who opened it is still signed in and `door` still answers `granted`,
        else `(code, reason)` to close with. A workstation that is down for a
        moment (a 5xx) is not a right taken away."""
        who = websocket.state.current_user

        def ask() -> Optional[tuple]:
            if _socket_person(websocket) != who:
                return 4401, "Your sign-in ended. Sign in again to see this screen."
            try:
                now = door()
            except HTTPException as e:
                return None if e.status_code >= 500 else (4403, str(e.detail))
            return None if now == granted else (4403, "Your access to this screen changed.")
        return ask

    @router.websocket("/desktop/websockify")
    async def workstation_desktop_stream(websocket: WebSocket, person: str = ""):
        """The live desktop's stream, relayed (module docstring)."""
        if _socket_person(websocket) is None:
            await websocket.close(code=4401)
            return
        try:
            client, account, pair = await asyncio.to_thread(  # `B1223`: off the loop
                _looking, websocket, person)  # type: ignore[arg-type]
        except HTTPException as e:
            await websocket.close(code=4403, reason=_close_reason(str(e.detail)))
            return
        if P.DESKTOP_SUBPROTOCOL not in (websocket.scope.get("subprotocols") or []):
            await websocket.close(code=1002)
            return
        # `B2570`: a pair guest the owner handed control drives as the owner.
        viewer = "watch" if (person or "").strip() and not (pair and pair["control"]) else "person"

        def seat() -> tuple:
            _client, now, theirs = _looking(websocket, person)  # type: ignore[arg-type]
            lost = pair and viewer == "person" and not (theirs and theirs["control"])
            return now, "watch" if lost else viewer

        try:
            async with client.desktop_stream(account, viewer) as upstream:
                await websocket.accept(subprotocol=P.DESKTOP_SUBPROTOCOL)
                logger.info("workstation desktop of %s: %s viewer connected", account, viewer)
                if pair:
                    _guest_views.setdefault(pair["id"], set()).add(
                        (asyncio.get_running_loop(), websocket))
                try:
                    ended = await _relay(websocket, upstream,
                                         _still_theirs(websocket, seat, (account, viewer)))
                finally:
                    if pair:
                        _guest_views.get(pair["id"], set()).discard(
                            (asyncio.get_running_loop(), websocket))
        except WorkstationError as e:
            logger.info("workstation desktop of %s: %s", account, e.message)
            await _close_quietly(websocket, 1011, e.message)
            return
        await _close_quietly(websocket, *(ended or (1000, "")))
        logger.info("workstation desktop of %s: %s viewer gone", account, viewer)

    # ── `B2570`: the pair view, and who is looking ─────────────────────────────

    @router.get("/pair")
    async def workstation_pairs(request: Request):
        """The caller's pairs: the guests of their own screen, the screens
        they were invited to, and the group mates they may invite."""
        mine = await asyncio.to_thread(_pairs.list_for, _users(request), require_user(request))
        return JSONResponse(mine,
                            headers=_NO_STORE)

    @router.post("/pair")
    async def workstation_pair_invite(request: Request):
        """Invite someone in a group with the caller to watch their screen."""
        body = await _body(request)
        try:
            return await asyncio.to_thread(_pairs.invite, _users(request), require_user(request),
                                           body.get("person"))
        except _pairs.PairRefused as e:
            raise _pair_error(e)

    @router.post("/pair/{pair_id}/join")
    async def workstation_pair_join(request: Request, pair_id: str):
        """The guest's consent: they join the screen they were invited to."""
        try:
            return await asyncio.to_thread(_pairs.answer, _users(request), require_user(request),
                                           pair_id, True)
        except _pairs.PairRefused as e:
            raise _pair_error(e)

    @router.post("/pair/{pair_id}/decline")
    async def workstation_pair_decline(request: Request, pair_id: str):
        try:
            return await asyncio.to_thread(_pairs.answer, _users(request), require_user(request),
                                           pair_id, False)
        except _pairs.PairRefused as e:
            raise _pair_error(e)

    @router.post("/pair/{pair_id}/control")
    async def workstation_pair_control(request: Request, pair_id: str):
        """The owner hands the guest the mouse and keyboard (`control` true)
        for this session, or takes them back."""
        body = await _body(request)
        try:
            return await asyncio.to_thread(_pairs.hand_control, _users(request),
                                           require_user(request), pair_id, bool(body.get("control")))
        except _pairs.PairRefused as e:
            raise _pair_error(e)

    @router.delete("/pair/{pair_id}")
    async def workstation_pair_end(request: Request, pair_id: str):
        """Either of them ends the pair; the guest's live view closes."""
        try:
            return await asyncio.to_thread(_pairs.end, _users(request), require_user(request), pair_id)
        except _pairs.PairRefused as e:
            raise _pair_error(e)

    @router.get("/watchers")
    async def workstation_watchers(request: Request):
        """Who is looking at the caller's own screen now: an admin, or a pair
        guest, by name — the banner on their page."""
        who = await asyncio.to_thread(_pairs.watchers, _users(request), require_user(request))
        return JSONResponse({"watchers": who},
                            headers=_NO_STORE)

    # ── `P25-06`: the agent browser's window ───────────────────────────────────

    @router.get("/browser")
    async def workstation_browser(request: Request, if_none_match: str = "", since: int = 0,
                                  live: bool = False):
        """The caller's own browser: one frame of the page, its address, title
        and tabs, and what it did after `since` (`P25-07`); `304` when none
        of that changed. `D-2026-11-01-01`: with `live`, the same without the
        picture — the window draws the browser's own screen live and wants only
        the agent's hand and where the page sits on that screen."""
        from src.local_browser import runs_in
        client, account = _browser_mine(request)
        if live:
            try:
                answer = await client.browser(account, "activity", since=max(0, int(since or 0))) or {}
            except WorkstationError as e:
                raise _http_error(e)
            return JSONResponse({**_browser_state(answer), "live": True,
                                 "runs_in": runs_in(client) or "pantheon"}, headers=_NO_STORE)
        try:
            shot = await client.browser(account, "frame", if_none_match=if_none_match or None,
                                        since=max(0, int(since or 0)))
            if shot is None:
                return Response(status_code=304, headers=_NO_STORE)
            frame = _frame(shot)
        except WorkstationError as e:
            raise _http_error(e)
        return JSONResponse({**frame, **_browser_state(shot),
                             # Which browser this is: the workstation's, or
                             # Pantheon's own (`src/local_browser.py`).
                             "runs_in": runs_in(client) or "pantheon"},
                            headers=_NO_STORE)

    # ── `D-2026-11-01-01`: the browser's own screen, live ─────────────────────

    @router.get("/browser/screen")
    async def workstation_browser_screen(request: Request):
        """Whether the caller's browser runs on a screen of its own that
        streams, who holds it, and the page the window frames to show it —
        Pantheon's own copy of KasmVNC's client, pointed at the stream below;
        or why not, and the window shows frames."""
        from src import desktop_client
        client, account = _browser_mine(request)
        try:
            answer = await client.browser_screen(account)
        except WorkstationError as e:
            raise _http_error(e)
        kind = answer.get("kind") if answer.get("kind") in P.DESKTOP_KINDS else None
        out: Dict[str, Any] = {"kind": kind, **_holder_answer(answer.get("holder"))}
        if kind and not desktop_client.available():
            kind = out["kind"] = None
            out["why"] = desktop_client.UNAVAILABLE_SENTENCE
        elif kind:
            out["client"] = desktop_client.page_url(stream=desktop_client.BROWSER_STREAM_PATH)
        else:
            out["why"] = str(answer.get("why") or "The browser is shown as pictures.")[:500]
        return JSONResponse(out, headers=_NO_STORE)

    @router.websocket("/browser/websockify")
    async def workstation_browser_stream(websocket: WebSocket):
        """The browser screen's stream, relayed as the desktop's is (module
        docstring): the caller's own browser only, as `person` — who drives
        exactly while they hold it."""
        if _socket_person(websocket) is None:
            await websocket.close(code=4401)
            return
        try:
            client, account = _browser_mine(websocket)  # type: ignore[arg-type]
        except HTTPException as e:
            await websocket.close(code=4403, reason=_close_reason(str(e.detail)))
            return
        if P.DESKTOP_SUBPROTOCOL not in (websocket.scope.get("subprotocols") or []):
            await websocket.close(code=1002)
            return
        try:
            async with client.browser_screen_stream(account, "person") as upstream:
                await websocket.accept(subprotocol=P.DESKTOP_SUBPROTOCOL)
                logger.info("browser screen of %s: viewer connected", account)
                ended = await _relay(websocket, upstream, _still_theirs(
                    websocket, lambda: _browser_mine(websocket)[1], account))  # type: ignore[arg-type]
        except WorkstationError as e:
            logger.info("browser screen of %s: %s", account, e.message)
            await _close_quietly(websocket, 1011, e.message)
            return
        await _close_quietly(websocket, *(ended or (1000, "")))
        logger.info("browser screen of %s: viewer gone", account)

    @router.post("/browser")
    async def workstation_browser_act(request: Request):
        """The person's own hand on their browser."""
        client, account = _browser_mine(request)
        body = await _body(request)
        action = body.get("action")
        if action not in _BROWSER_PERSON_ACTIONS:
            raise HTTPException(400, f"“action” is one of {', '.join(_BROWSER_PERSON_ACTIONS)}.")
        fields = {k: body[k] for k in _BROWSER_FIELDS if k in body}
        if action in ("open", "reload", "tab_new"):
            from src.agent_tools.browser_tools import sync_names
            await sync_names(client, account, require_user(request))   # `P27-04`
        try:
            answer = await client.browser(account, action, holder="person", **fields) or {}
        except WorkstationError as e:
            raise _http_error(e)
        out = {"ok": bool(answer.get("ok")), "action": action,
               "url": str(answer.get("url") or "")[:4000], "title": str(answer.get("title") or "")[:300]}
        if isinstance(answer.get("notes"), list):
            out["notes"] = [_note(n) for n in answer["notes"] if isinstance(n, dict)]
        if isinstance(answer.get("pointed"), dict):
            out["pointed"] = _pointed(answer["pointed"])
        return out

    def _phone_mine(request):
        from src.phone_runtime import phone_for
        owner = require_user(request)
        try:
            return phone_for(owner, auth_manager=_auth_manager(request))
        except WorkstationError as error:
            raise _http_error(error)

    @router.post("/phone/control")
    async def workstation_phone_control(request: Request):
        client, account = _phone_mine(request)
        body = await _body(request)
        if body.get("holder") not in P.HOLDERS:
            raise HTTPException(400, "holder is person or agent.")
        try:
            answer = await client.control(account, body["holder"])
        except WorkstationError as error:
            raise _http_error(error)
        return JSONResponse(_holder_answer(answer.get("holder"), changed=True), headers=_NO_STORE)

    # ── `B1751`: the phone ─────────────────────────────────────────────────────

    @router.get("/phone")
    async def workstation_phone(request: Request):
        """The caller's own phone: whether this workstation can run one (and
        why not), the devices it can be, which one is chosen, and its state.
        Starts nothing."""
        client, account = _phone_mine(request)
        try:
            answer = await client.phone(account, "status", holder="person")
        except WorkstationError as e:
            if e.code != "unavailable":
                raise _http_error(e)
            answer = {"available": False, "state": "unavailable", "why": e.message}
        from src.phone_usb import status as usb_status
        shaped = _phone_state(answer)
        shaped['usb'] = usb_status(require_user(request),(shaped['device'],shaped['edition']))
        return JSONResponse(shaped, headers=_NO_STORE)

    @router.post("/phone")
    async def workstation_phone_act(request: Request):
        """The person's own hand on their phone: turn it on or off, choose the
        device, press a side or navigation key, fold it, turn it, open an
        address. Touch itself travels in the stream, while they hold it."""
        client, account = _phone_mine(request)
        body = await _body(request)
        action = body.get("action")
        if action not in _PHONE_PERSON_ACTIONS:
            raise HTTPException(400, f"“action” is one of {', '.join(_PHONE_PERSON_ACTIONS)}.")
        fields = {k: body[k] for k in _PHONE_FIELDS if k in body}
        try:
            if action in ("start", "install", "preview", "edition", "device"):
                # VM startup and SDK installation are command/file traffic:
                # sync policy and learn the VM cold-start timeout first.
                if not getattr(client, "native_android", False):
                    await wa.sync_config(client)
            answer = await client.phone(account, action, holder="person", **fields)
        except WorkstationError as e:
            raise _http_error(e)
        logger.info("phone of %s: %s", account, action)
        return JSONResponse(_phone_state(answer), headers=_NO_STORE)

    @router.get("/phone/screen")
    async def workstation_phone_screen(request: Request):
        """Whether the caller's phone's screen streams now, who holds it, and
        the client's page pointed at the stream below; or why not."""
        from src import desktop_client
        client, account = _phone_mine(request)
        try:
            answer = await client.phone_screen(account)
        except WorkstationError as e:
            raise _http_error(e)
        kind = answer.get("kind") if answer.get("kind") in P.DESKTOP_KINDS else None
        out: Dict[str, Any] = {"kind": kind, **_holder_answer(answer.get("holder"))}
        if kind and not desktop_client.available():
            kind = out["kind"] = None
            out["why"] = desktop_client.UNAVAILABLE_SENTENCE
        elif kind:
            out["client"] = desktop_client.page_url(stream=desktop_client.PHONE_STREAM_PATH)
        else:
            out["why"] = str(answer.get("why") or "The phone has no live screen.")[:500]
        return JSONResponse(out, headers=_NO_STORE)

    @router.post("/phone/usb")
    async def workstation_phone_usb(request: Request):
        client, account = _phone_mine(request)
        owner = require_user(request)
        body = await _body(request)
        if set(body) != {"action"} or body.get("action") not in ("connect", "eject"):
            raise HTTPException(400, "Choose connect or eject.")
        from src import phone_usb
        try:
            answer = await phone_usb.connect(owner, client, account) if body["action"] == "connect" else await phone_usb.eject(owner)
        except (RuntimeError, ValueError, OSError, WorkstationError) as error:
            raise HTTPException(409, str(error))
        return JSONResponse(answer, headers=_NO_STORE)

    @router.get("/phone/usb/file")
    async def workstation_phone_usb_file(request: Request, name: str):
        _phone_mine(request)
        from src.phone_usb import download
        from urllib.parse import quote
        try:
            data = await download(require_user(request), name)
        except (RuntimeError, ValueError, OSError) as error:
            raise HTTPException(409, str(error))
        return Response(data, media_type="application/octet-stream", headers={**_NO_STORE,
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(name, safe="")})

    @router.post("/phone/files")
    async def workstation_phone_file(request: Request, name: str = ""):
        """Selected bytes only, into the caller's phone; never a host mount.

        An octet stream is a custom upload. JSON names one owned document to
        export as its current text. Neither form accepts an owner or a path.
        """
        client, account = _phone_mine(request)
        try:
            if not getattr(client, "native_android", False):
                await wa.sync_config(client)
            status = await client.phone(account, "status", holder="person")
            if status.get("isolation") != "per_user_vm":
                raise HTTPException(409, "File transfer requires the per-user VM Android runtime.")
            if status.get("mode") != "android" or status.get("state") != "on":
                raise HTTPException(409, "Turn on Android before transferring files. Browser preview has no Android storage.")
            content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if content_type not in ("application/json", "application/octet-stream"):
                raise HTTPException(415, "Send a file as application/octet-stream or a document selection as JSON.")
            limit = 4096 if content_type == "application/json" else P.MAX_FILE_BYTES
            raw = bytearray()
            async for chunk in request.stream():
                if len(raw) + len(chunk) > limit:
                    raise HTTPException(413, f"This transfer exceeds {limit} bytes.")
                raw.extend(chunk)
            if content_type == "application/json":
                import json
                try:
                    selection = json.loads(raw)
                except (ValueError, UnicodeError):
                    raise HTTPException(400, "Select one document by document_id.")
                if (not isinstance(selection, dict) or set(selection) != {"document_id"}
                        or not isinstance(selection["document_id"], str) or not selection["document_id"]):
                    raise HTTPException(400, "Select one document by document_id.")
                from src.auth_helpers import require_privilege
                from src.feature_gate import require_feature
                require_feature("document_editor", label="The document editor")()
                owner = require_privilege(request, "can_use_documents")
                data, name = await asyncio.to_thread(_phone_document, selection["document_id"], owner)
            else:
                data = bytes(raw)
            if len(data) > P.MAX_FILE_BYTES:
                raise HTTPException(413, f"Each transfer is at most {P.MAX_FILE_BYTES} bytes.")
            from src import phone_usb
            if phone_usb.status(require_user(request)).get('connected'):
                try:answer = await phone_usb.upload(require_user(request), name, data)
                except (RuntimeError, ValueError, OSError) as error:raise HTTPException(409, str(error))
            else:
                answer = await client.phone(account, "transfer", holder="person", name=name,
                                            data_b64=base64.b64encode(data).decode("ascii"))
        except WorkstationError as e:
            raise _http_error(e)
        return JSONResponse({"ok": answer.get("ok") is True, "name": str(answer.get("name") or "")[:180],
                             "queued": answer.get("queued") is True,
                             "bytes": answer.get("bytes"), "sha256": str(answer.get("sha256") or "")[:64],
                             "destination": str(answer.get("destination") or "")[:500]}, headers=_NO_STORE)

    @router.websocket("/phone/websockify")
    async def workstation_phone_stream(websocket: WebSocket):
        """The phone screen's stream, relayed as the browser's is: the
        caller's own phone only, as `person`, who drives exactly while they
        hold the screens."""
        if _socket_person(websocket) is None:
            await websocket.close(code=4401)
            return
        try:
            client, account = _phone_mine(websocket)  # type: ignore[arg-type]
        except HTTPException as e:
            await websocket.close(code=4403, reason=_close_reason(str(e.detail)))
            return
        if P.DESKTOP_SUBPROTOCOL not in (websocket.scope.get("subprotocols") or []):
            await websocket.close(code=1002)
            return
        try:
            async with client.phone_screen_stream(account, "person") as upstream:
                await websocket.accept(subprotocol=P.DESKTOP_SUBPROTOCOL)
                logger.info("phone screen of %s: viewer connected", account)
                ended = await _relay(websocket, upstream, _still_theirs(
                    websocket, lambda: _phone_mine(websocket)[1], account))  # type: ignore[arg-type]
        except WorkstationError as e:
            logger.info("phone screen of %s: %s", account, e.message)
            await _close_quietly(websocket, 1011, e.message)
            return
        await _close_quietly(websocket, *(ended or (1000, "")))
        logger.info("phone screen of %s: viewer gone", account)

    return router


async def _relay(websocket: WebSocket, upstream: Any, still: Any) -> Optional[tuple]:
    """`D-2026-10-31-01`. Messages both ways between the person's browser and
    the workstation's stream until either side ends; whichever ends first ends
    the other. Bytes are passed as they came — RFB is the client's and the
    display's business, and the workstation already decided who may drive.

    `still` (`_still_theirs`) is asked every `VIEW_CHECK_S`, off the loop; the
    `(code, reason)` it ends the stream with is what this answers."""

    async def down() -> None:
        async for message in upstream:
            if isinstance(message, (bytes, bytearray)):
                await websocket.send_bytes(bytes(message))
            else:
                await websocket.send_text(message)

    async def up() -> None:
        while True:
            message = await websocket.receive()
            if message.get("type") == "websocket.disconnect":
                return
            if message.get("bytes") is not None:
                await upstream.send(message["bytes"])
            elif message.get("text") is not None:
                await upstream.send(message["text"])

    from src.jitter import sleep_jittered

    async def check() -> tuple:
        while True:
            await sleep_jittered(VIEW_CHECK_S)
            try:
                over = await asyncio.to_thread(still)
            except Exception:  # noqa: BLE001 — not an answer: asked again next time
                logger.warning("A live view's access could not be checked", exc_info=True)
                continue
            if over:
                return over

    checking = asyncio.create_task(check())
    tasks = [asyncio.create_task(down()), asyncio.create_task(up()), checking]
    try:
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        results = await asyncio.gather(*tasks, return_exceptions=True)
    for result in results:
        if isinstance(result, Exception) and not isinstance(result, asyncio.CancelledError):
            logger.debug("workstation desktop relay ended: %s", type(result).__name__)
    return None if checking.cancelled() else checking.result()


def _close_reason(text: str) -> str:
    """A close frame's reason is at most 123 bytes of UTF-8 (RFC 6455 §5.5)."""
    raw = (text or "").encode("utf-8")[:120]
    return raw.decode("utf-8", "ignore")


async def _close_quietly(websocket: WebSocket, code: int, reason: str) -> None:
    """Close a desktop websocket that may already be closed, or never accepted."""
    from starlette.websockets import WebSocketDisconnect, WebSocketState
    try:
        if websocket.application_state != WebSocketState.DISCONNECTED:
            await websocket.close(code=code, reason=_close_reason(reason))
    except (RuntimeError, OSError, WebSocketDisconnect):
        pass


def _browser_state(answer: Dict[str, Any]) -> Dict[str, Any]:
    """The page's address, title and tabs, what the browser did, and
    (`D-2026-11-01-01`) where the page sits on its own screen — as the window
    is given them, each its own type."""
    tabs = [{"tab": n, "url": str(t.get("url") or "")[:2000], "current": bool(t.get("current"))}
            for n, t in enumerate(answer.get("tabs") or [], start=1) if isinstance(t, dict)]
    activity = [_activity(a) for a in (answer.get("activity") or []) if isinstance(a, dict)]
    seq = answer.get("seq") if isinstance(answer.get("seq"), int) and not isinstance(answer.get("seq"), bool) else 0
    return {"url": str(answer.get("url") or "")[:4000], "title": str(answer.get("title") or "")[:300],
            "tabs": tabs, "activity": activity, "seq": seq, "view": _view(answer.get("view"))}


def _view(v: Any) -> Optional[Dict[str, int]]:
    """`D-2026-11-01-01`. Where the page sits on the browser's screen, in its
    pixels, or None (a headless browser: the picture is the page)."""
    if not isinstance(v, dict):
        return None
    out = {}
    for key, limit in (("x", P.SCREEN_WIDTH), ("y", P.SCREEN_HEIGHT), ("w", P.SCREEN_WIDTH),
                       ("h", P.SCREEN_HEIGHT)):
        n = v.get(key)
        if not isinstance(n, int) or isinstance(n, bool) or not 0 <= n <= limit:
            return None
        out[key] = n
    return out if out["w"] > 0 and out["h"] > 0 else None


def _activity(a: Dict[str, Any]) -> Dict[str, Any]:
    """`P25-07`. One thing the browser did, as the window is given it: only the
    fields it draws, each its own type."""
    def _int(v):
        return v if isinstance(v, int) and not isinstance(v, bool) else None
    out = {"id": _int(a.get("id")) or 0, "seq": _int(a.get("seq")) or 0,
           "who": "person" if a.get("who") == "person" else "agent",
           "action": str(a.get("action") or "")[:20], "label": str(a.get("label") or "")[:160],
           "phase": a.get("phase") if a.get("phase") in ("doing", "done", "failed") else "done"}
    x, y = _int(a.get("x")), _int(a.get("y"))
    if x is not None and y is not None:
        out["x"], out["y"] = x, y
    # `P25-12`: the agent's sentence for why. `P25-11`: what it looked at.
    if isinstance(a.get("why"), str) and a["why"].strip():
        out["why"] = a["why"][:200]
    box = a.get("box")
    if isinstance(box, list) and len(box) == 4 and all(_int(v) is not None for v in box):
        out["box"] = list(box)
    return out


def _pointed(p: Dict[str, Any]) -> Dict[str, Any]:
    """`P25-10`. What the person pointed at, as their window is given it: enough
    to say it in the message and crop the picture — the facts stay with the
    daemon for the agent's `inspect`."""
    a = p.get("anchor") if isinstance(p.get("anchor"), dict) else None
    facts = p.get("facts") if isinstance(p.get("facts"), dict) else {}
    out = {"url": str(p.get("url") or "")[:2000], "title": str(p.get("title") or "")[:300],
           "page": a is None}
    if a is not None:
        out["tag"] = str(a.get("tag") or "")[:40]
        out["text"] = str(a.get("text") or "")[:80]
        box = facts.get("box")
        if isinstance(box, list) and len(box) == 4 and all(isinstance(v, int) and not isinstance(v, bool) for v in box):
            out["box"] = box
    return out


# `P25-06`. What a person's window may ask of their browser, and the fields it
# may carry; the daemon validates every one (`workstation/browser.py`).
_BROWSER_PERSON_ACTIONS = ("open", "click", "type", "press", "scroll", "back", "forward",
                           "reload", "tab_new", "tab_switch", "tab_close",
                           # `P26-01` … `P26-03`: the person's notes on the page.
                           "note_add", "note_edit", "note_remove", "notes", "note_done", "notes_sent",
                           # `P25-10`: "this is the page I mean".
                           "point")
_BROWSER_FIELDS = ("url", "x", "y", "text", "submit", "keys", "dx", "dy", "tab", "double",
                   "note", "notes", "shapes", "said", "status", "all", "page")


# `B1751`. What a person's phone window may ask, and the fields it may carry;
# the daemon validates every one (`workstation/phone.py`). Touch is not here:
# it is the stream's, while the person holds the screens.
_PHONE_PERSON_ACTIONS = ("start", "stop", "device", "button", "posture", "rotate", "open_url",
                         "install", "preview", "edition")
_PHONE_FIELDS = ("device", "button", "posture", "url", "accept_license", "edition")


def _phone_document(document_id: str, owner: str):
    """The existing document ownership check, also for session-backed legacy rows."""
    from core.database import SessionLocal, Document
    from routes.document_helpers import _verify_doc_owner
    from src.file_names import display_name
    db = SessionLocal()
    try:
        doc = db.query(Document).filter(Document.id == document_id).first()
        if doc is None:
            raise HTTPException(404, "Document not found")
        _verify_doc_owner(db, doc, owner)
        # This exports the current editable text. Binary originals can be
        # selected in Upload file; no PDF/source marker grants file access.
        title = display_name(doc.title or "document")
        title = title.encode("utf-8")[:150].decode("utf-8", "ignore").strip(" .-") or "document"
        extension = ".md" if doc.language == "markdown" else ".txt"
        return (doc.current_content or "").encode("utf-8"), title + extension
    finally:
        db.close()


_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")


def _phone_look(look: Any) -> Dict[str, Any]:
    """`B1757`. How a device is drawn, each field shaped: a finish the page
    can put in a style, two shares, a camera from the protocol's list, and side
    keys that are the protocol's keys on its sides."""
    look = look if isinstance(look, dict) else {}

    def share(key, low, high, default):
        v = look.get(key)
        return min(high, max(low, float(v))) if isinstance(v, (int, float)) and not isinstance(v, bool) else default

    keys = {}
    raw = look.get("keys") if isinstance(look.get("keys"), dict) else {}
    for side in P.PHONE_KEY_SIDES:
        ids = [k for k in (raw.get(side) or []) if k in P.PHONE_BUTTONS][:4]
        if ids:
            keys[side] = ids
    finish = look.get("finish")
    return {"finish": finish if isinstance(finish, str) and _HEX.match(finish) else "",
            "finish_name": str(look.get("finish_name") or "")[:40],
            "corner": share("corner", 0.0, 0.2, 0.1), "bezel": share("bezel", 0.0, 0.1, 0.03),
            "cutout": look.get("cutout") if look.get("cutout") in P.PHONE_CUTOUTS else "punch-center",
            "keys": keys}


def _phone_state(answer: Dict[str, Any]) -> Dict[str, Any]:
    """`B1751`. The phone's state as the window is given it: only what it
    draws, each field shaped."""
    devices = []
    for d in answer.get("devices") or []:
        if isinstance(d, dict) and d.get("id") in P.PHONE_DEVICES:
            devices.append({"id": d["id"], "name": str(d.get("name") or "")[:80],
                            "maker": str(d.get("maker") or "")[:40],
                            "kind": d.get("kind") if d.get("kind") in ("phone", "foldable", "tablet") else "phone",
                            "foldable": bool(d.get("foldable")),
                            # `B1756`: whether picking it boots it now or installs it first.
                            "installed": d.get("installed") is True,
                            "android": str(d.get("android") or "")[:40],
                            "width": P.PHONE_DEVICES[d["id"]]["width"],
                            "height": P.PHONE_DEVICES[d["id"]]["height"],
                            "density": P.PHONE_DEVICES[d["id"]]["density"],
                            "cover_width": P.PHONE_DEVICES[d["id"]].get("cover_width"),
                            "cover_height": P.PHONE_DEVICES[d["id"]].get("cover_height"),
                            "fold_axis": P.PHONE_DEVICES[d["id"]].get("fold_axis", "vertical"),
                            "look": _phone_look(d.get("look"))})
    if not devices:
        devices = [{"id": k, "name": v["name"], "maker": v["maker"], "kind": v["kind"],
                    "foldable": v["kind"] == "foldable", "look": _phone_look(P.PHONE_LOOKS.get(k))}
                   for k, v in P.PHONE_DEVICES.items()]
    device = answer.get("device") if answer.get("device") in P.PHONE_DEVICES else P.PHONE_DEFAULT_DEVICE
    screen = answer.get("screen")
    if not (isinstance(screen, list) and len(screen) == 2
            and all(isinstance(v, int) and not isinstance(v, bool) and v > 0 for v in screen)):
        screen = list(P.phone_screen_size(device))
    state = answer.get("state") if answer.get("state") in P.PHONE_STATES else "unavailable"
    out: Dict[str, Any] = {
        "available": bool(answer.get("available")), "state": state, "device": device,
        "devices": devices, "screen": screen,
        "posture": answer.get("posture") if answer.get("posture") in P.PHONE_POSTURES else None,
        "rotation": answer.get("rotation") if answer.get("rotation") in (0, 1, 2, 3) else 0,
        "android": str(answer.get("android") or "")[:120],
        "buttons": list(P.PHONE_BUTTONS),
        "stream_ready": answer.get("stream_ready") is True,
        "preview_available": answer.get("preview_available") is True,
        "can_start": answer.get("can_start") is True,
        "edition": answer.get("edition") if answer.get("edition") in P.PHONE_EDITIONS else "standard",
        "image_kind": answer.get("image_kind") if answer.get("image_kind") in
                      ("google_apis", "google_play", "aosp", "custom") else "custom",
        "standard_image_kind": answer.get("standard_image_kind") if answer.get("standard_image_kind") in
                               ("google_apis", "google_play", "aosp", "custom") else "custom",
        "google_play": answer.get("google_play") is True,
        "isolation": "per_user_vm" if answer.get("isolation") == "per_user_vm" else "shared",
        "transfer_max_bytes": P.MAX_FILE_BYTES,
        "screen_is_active": answer.get("screen_is_active") is True,
        "boot_phase": answer.get("boot_phase") if answer.get("boot_phase") in
                      ("off", "emulator", "android", "browser", "ready") else "off",
    }
    # `B1753`: Android, or the mobile view where there is no KVM, and why.
    out["mode"] = answer.get("mode") if answer.get("mode") in P.PHONE_MODES else None
    if out["mode"] == "mobile_view":
        out["why_not_android"] = str(answer.get("why_not_android") or "")[:500]
        out["user_agent"] = str(answer.get("user_agent") or "")[:200]
    # `B1756`: the install a pick starts, and the licence it needs once.
    out["installed"] = answer.get("installed") is True
    lic = answer.get("license") if isinstance(answer.get("license"), dict) else {}
    out["license"] = {"accepted": bool(lic.get("accepted")),
                      "url": "https://developer.android.com/studio/terms"}
    inst = answer.get("install") if isinstance(answer.get("install"), dict) else {}
    shaped: Dict[str, Any] = {"state": inst.get("state") if inst.get("state") in
                              ("idle", "running", "done", "failed") else "idle"}
    for key, limit in (("step", 20), ("step_label", 80), ("said", 160), ("why", 400), ("android", 40)):
        if inst.get(key):
            shaped[key] = str(inst[key])[:limit]
    pct = inst.get("percent")
    if isinstance(pct, int) and not isinstance(pct, bool):
        shaped["percent"] = max(0, min(100, pct))
    out["install"] = shaped
    if "can_install" in answer:
        out["can_install"] = bool(answer.get("can_install"))
    if answer.get("why"):
        out["why"] = str(answer["why"])[:500]
    return out


def _note(n: Dict[str, Any]) -> Dict[str, Any]:
    """`P26-01`. One note, as the window is given it: only what it draws."""
    def _ints(v, k):
        return [int(x) for x in v][:k] if isinstance(v, list) and all(
            isinstance(x, int) and not isinstance(x, bool) for x in v) else None
    a = n.get("anchor") if isinstance(n.get("anchor"), dict) else {}
    out = {"id": str(n.get("id") or "")[:80], "n": n.get("n") if isinstance(n.get("n"), int) else 0,
           "page": str(n.get("page") or "")[:2000], "text": str(n.get("text") or "")[:2000],
           "status": n.get("status") if n.get("status") in ("open", "sent", "done", "declined") else "open",
           "said": str(n.get("said") or "")[:600], "lost": bool(n.get("lost")),
           "anchor": {"tag": str(a.get("tag") or "")[:40], "role": str(a.get("role") or "")[:40],
                      "text": str(a.get("text") or "")[:80]},
           "at": _ints(n.get("at"), 2) or [0, 0],
           "shapes": [{"kind": s.get("kind"), "points": [p for p in (s.get("points") or []) if _ints(p, 2)][:200]}
                      for s in (n.get("shapes") or []) if isinstance(s, dict)
                      and s.get("kind") in ("arrow", "circle", "box", "line")][:12]}
    box = _ints(n.get("box"), 4)
    if box and len(box) == 4:
        out["box"] = box
        out["where"] = n.get("where") if n.get("where") in ("here", "above", "below") else "here"
    return out


__all__ = ["setup_workstation_routes"]
