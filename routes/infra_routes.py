# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → My infrastructure: a person's own map, over HTTP. `B2721`,
`B2723` (`src/infra.py`).

    GET    /api/infrastructure                  my map, what waits for my yes, what
                                                changed, my logins' names, my networks
    POST   /api/infrastructure                  add an entry
    PUT    /api/infrastructure/{id}             change one
    DELETE /api/infrastructure/{id}             take one off, and what is inside it
    POST   /api/infrastructure/check            {id?} is it up (or everything)
    PUT    /api/infrastructure/{id}/login       {item} a login of my vault, "" for none,
                                                or {username, secret, totp?} a new one
    PUT    /api/infrastructure/{id}/links/{to}  {label} draw a line; DELETE takes it off
    PUT    /api/infrastructure/positions        {positions} where things stand in the drawing
    POST   /api/infrastructure/changes/{id}/{undo|accept|dismiss}
    POST   /api/infrastructure/{id}/way-in/look {port?} its SSH keys, to compare, and what it may
                                                run as root now (`B2729`)
    POST   /api/infrastructure/{id}/way-in      {key, port, item | username + secret, elevate?}
                                                let Apollo in: set it up for host access
    GET    /api/infrastructure/plans            the plans alone, while one runs (`B2727`)
    POST   /api/infrastructure/plans/{id}/back  put back what a plan changed (`B2727`)

Every answer after a change is the whole map again, so the list and the
drawing never disagree with what is stored. **Only a person** changes it
(`request_is_a_person`): a login linked here is what an agent signs in with,
and a token choosing that would be a credential choosing its own reach. An
admin reads everyone's in `GET /api/networks/people`.

A password arrives here once, goes to the vault and is not in any answer.
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Dict

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from core.database import SessionLocal
from core.middleware import require_admin
from routes.person_network_routes import _body, _refused
from src.auth_helpers import only_a_person_can, request_is_a_person, require_user

ONLY_A_PERSON = only_a_person_can("change their infrastructure map")
_ENTRY = ("name", "address", "port", "scheme", "path", "inside", "kind", "notes")


def _as_admin(request: Request) -> bool:
    from fastapi import HTTPException
    try:
        require_admin(request)
        return True
    except HTTPException:
        return False


def _whole(db, user: str, admin: bool) -> Dict[str, Any]:
    from src import infra as I
    from src import networks as N
    from src import vault as V
    from src import infra_plan as P
    from src.infra_words import learns
    entries = I.entries(db, user, admin=admin)
    return {
        "entries": entries,
        # What waits for a yes, drawn before it runs, and what ran.
        "plans": P.waiting(user) + P.listing(db, user),
        "suggestions": I.changes(db, user, state="proposed"),
        "changes": I.changes(db, user),
        "logins": [{"id": r.id, "label": r.label} for r in V._rows(db, V.account(user)) if r.kind != "note"],
        "vault_locked": V.is_locked(db, user),
        "networks": [{"name": n.name, "trust": n.trust, "cidrs": [str(c) for c in n.cidrs], "mine": bool(n.person)}
                     for n in N.declared_networks(owner=user)],
        "learn": learns(user),
    }


def _new_login(db, user: str, entry: Dict[str, Any], body: Dict[str, Any]) -> str:
    """A login made here is one item in the vault, named after the entry and
    kept for its address."""
    from src import vault as V
    names = {r.label.lower() for r in V._rows(db, V.account(user))}
    label, n = entry["name"][:V.LABEL_MAX - 4], 2
    while label.lower() in names:
        label, n = f"{entry['name'][:V.LABEL_MAX - 4]} {n}", n + 1
    item = {"label": label, "username": body.get("username"), "secret": body.get("secret"),
            "kind": "login" if entry["url"] else "key", "addresses": [entry["url"]] if entry["url"] else []}
    if body.get("totp"):
        item["totp"] = body["totp"]
    return V.create(db, user, item)["id"]


def _allow_here(db, user: str, entry: Dict[str, Any], item_id: str) -> str:
    """A login linked to an entry is for the entry's address too: the vault
    fills a page only at the addresses its item names."""
    from src import vault as V
    row = next((r for r in V._rows(db, V.account(user)) if r.id == item_id), None)
    if row is None or row.kind != "login" or not entry["url"]:
        return ""
    origin = V.origin_of(entry["url"])
    have = V.public(row)["addresses"]
    if origin in have:
        return ""
    V.update(db, user, item_id, {"addresses": have + [origin]})
    return f"“{row.label}” is now for {origin} as well."


def setup_infra_routes() -> APIRouter:
    router = APIRouter(prefix="/api/infrastructure", tags=["infrastructure"])

    async def _do(request: Request, work: Callable[[Any, str], Any], *, person: bool = True):
        """`work(db, user)` in a thread, then the whole map; `done` is the
        sentence it returned, when it returned one."""
        from src.infra import InfraRefused
        from src.vault import VaultRefused
        user = require_user(request)
        if person and not request_is_a_person(request):
            return _refused(ONLY_A_PERSON, 403)
        admin = _as_admin(request)

        def _db_work():
            db = SessionLocal()
            try:
                said = work(db, user)
                return {**_whole(db, user, admin), **(said if isinstance(said, dict) else {"done": said or ""})}
            except (InfraRefused, VaultRefused) as r:
                db.rollback()
                return _refused(r.sentence, r.status)
            finally:
                db.close()
        return await asyncio.to_thread(_db_work)

    async def _read(request: Request) -> Any:
        try:
            return await _body(request)
        except ValueError as e:
            if "64 KiB" in str(e):
                return _refused("The request is larger than 64 KiB, so it was not read.", 413)
            return _refused("The request body must be a JSON object.")

    @router.get("")
    async def my_map(request: Request):
        return await _do(request, lambda db, user: None, person=False)

    @router.post("")
    async def add_entry(request: Request):
        from src import infra as I
        body = await _read(request)
        if isinstance(body, JSONResponse):
            return body

        def _work(db, user):
            entry, change = I.add(db, user, {k: body[k] for k in _ENTRY if k in body})
            at = body.get("at")
            if at is not None:      # drawn in the map: it stays where it was put
                I.place(db, user, {entry: at})
            return {"done": "", "entry": entry, "change": change}
        return await _do(request, _work)

    @router.post("/check")
    async def check_entries(request: Request):
        from src import infra as I
        from src.infra_check import check
        user = require_user(request)
        if not request_is_a_person(request):
            return _refused(ONLY_A_PERSON, 403)
        body = await _read(request)
        if isinstance(body, JSONResponse):
            return body
        try:
            got = await check(user, body.get("id"), admin=_as_admin(request))
        except I.InfraRefused as r:
            return _refused(r.sentence, r.status)
        return await _do(request, lambda db, who: {"found": got["found"], "from": got["from"], "left": got["left"]})

    @router.put("/positions")
    async def move_entries(request: Request):
        """Only how many were kept: a drag asks for no redraw."""
        from src import infra as I
        user = require_user(request)
        if not request_is_a_person(request):
            return _refused(ONLY_A_PERSON, 403)
        body = await _read(request)
        if isinstance(body, JSONResponse):
            return body

        def _db_work():
            db = SessionLocal()
            try:
                return {"kept": I.place(db, user, body.get("positions"))}
            except I.InfraRefused as r:
                db.rollback()
                return _refused(r.sentence, r.status)
            finally:
                db.close()
        return await asyncio.to_thread(_db_work)

    @router.post("/changes/{change_id}/{answer}")
    async def answer_change(change_id: str, answer: str, request: Request):
        from src import infra as I
        verbs = {"undo": I.undo, "accept": I.accept, "dismiss": I.dismiss}
        if answer not in verbs:
            return _refused("A change is undone, and a suggestion is accepted or dismissed.", 404)
        return await _do(request, lambda db, user: verbs[answer](db, user, change_id))

    async def _machine(request: Request, entry_id: str):
        """`(person, whether an admin, the thing, what was sent)` for *Let
        Apollo in* (`B2729`), or the refusal: a signed-in person who may set
        hosts up, as Settings → Host access asks."""
        from src import hosts as H
        from src import infra as I
        user = require_user(request)
        if not request_is_a_person(request):
            return _refused(ONLY_A_PERSON, 403)
        if not await asyncio.to_thread(H.may_use, user):
            return _refused("This account may not reach hosts. An admin allows it in Settings → Users (“Reach hosts”).", 403)
        body = await _read(request)
        if isinstance(body, JSONResponse):
            return body
        admin = _as_admin(request)

        def _entry():
            db = SessionLocal()
            try:
                return next((e for e in I.entries(db, user, admin=admin) if e["id"] == entry_id), None)
            finally:
                db.close()
        entry = await asyncio.to_thread(_entry)
        if entry is None:
            return _refused("That is not on the map any more.", 404)
        if not entry["at"]:
            return _refused(f"“{entry['name']}” has no address yet. Give it one first.")
        return user, admin, entry, body

    @router.post("/{entry_id}/way-in/look")
    async def look_at_machine(entry_id: str, request: Request):
        """The machine's SSH keys, for the person to compare. Trusts none."""
        from src import host_way_in as W
        got = await _machine(request, entry_id)
        if isinstance(got, JSONResponse):
            return got
        user, admin, entry, body = got
        try:
            return await W.look(user, entry, body.get("port") or 22, admin=admin)
        except W.WayInRefused as r:
            return _refused(r.sentence)

    @router.post("/{entry_id}/way-in")
    async def let_apollo_in(entry_id: str, request: Request):
        """Set the machine up for host access, signed in once with a login of
        the person's vault or one typed here, which is not kept."""
        from src import host_way_in as W
        from src import vault as V
        from src.public_origin import public_origin
        got = await _machine(request, entry_id)
        if isinstance(got, JSONResponse):
            return got
        user, admin, entry, body = got
        login = {"username": str(body.get("username") or "").strip(), "secret": str(body.get("secret") or "")}
        if body.get("item"):
            by = "you (let Apollo in)"

            def _mine():
                db = SessionLocal()
                try:
                    item = V.for_use(db, user, str(body["item"]), by=by)
                finally:
                    db.close()
                V.record_use(user, item, by=by)
                return item
            try:
                item = await asyncio.to_thread(_mine)
            except V.VaultRefused as r:
                return _refused(r.sentence, r.status)
            login = {"username": login["username"] or item["username"], "secret": item["secret"]}
        try:
            done = await W.open_up(user, entry, key=str(body.get("key") or ""), port=body.get("port") or 22, login=login,
                                   elevate=[str(x) for x in body.get("elevate") or []], origin=public_origin(request),
                                   admin=admin, any_root=body.get("any_root") is True,
                                   root_reads=body.get("root_reads") is True)
        except W.WayInRefused as r:
            return _refused(r.sentence)
        return await _do(request, lambda db, who: done["sentence"])

    @router.get("/plans")
    async def my_plans(request: Request):
        """Only the plans: what the page asks for while one runs."""
        user = require_user(request)

        def _db_work():
            from src import infra_plan as P
            db = SessionLocal()
            try:
                return {"plans": P.waiting(user) + P.listing(db, user)}
            finally:
                db.close()
        return await asyncio.to_thread(_db_work)

    @router.post("/plans/{plan_id}/back")
    async def put_plan_back(plan_id: str, request: Request):
        from src import infra as I
        from src import infra_plan as P
        user = require_user(request)
        if not request_is_a_person(request):
            return _refused(ONLY_A_PERSON, 403)
        try:
            said = await P.put_back(user, plan_id)
        except I.InfraRefused as r:
            return _refused(r.sentence, r.status)
        return await _do(request, lambda db, who: said)

    @router.put("/{entry_id}")
    async def change_entry(entry_id: str, request: Request):
        from src import infra as I
        body = await _read(request)
        if isinstance(body, JSONResponse):
            return body

        def _work(db, user):
            entry, change = I.update(db, user, entry_id, {k: body[k] for k in _ENTRY if k in body})
            return {"done": "", "entry": entry, "change": change}
        return await _do(request, _work)

    @router.delete("/{entry_id}")
    async def remove_entry(entry_id: str, request: Request):
        from src import infra as I

        def _work(db, user):
            names, change = I.remove(db, user, entry_id)
            also = f" and {len(names) - 1} inside it" if len(names) > 1 else ""
            return {"done": f"Took “{names[0]}”{also} off the map.", "change": change}
        return await _do(request, _work)

    @router.put("/{entry_id}/login")
    async def link_login(entry_id: str, request: Request):
        from src import infra as I
        body = await _read(request)
        if isinstance(body, JSONResponse):
            return body
        admin = _as_admin(request)

        def _work(db, user):
            entry = next((e for e in I.entries(db, user, admin=admin) if e["id"] == entry_id), None)
            if entry is None:
                raise I.InfraRefused("That is not on the map any more.", 404)
            item = _new_login(db, user, entry, body) if "secret" in body else str(body.get("item") or "")
            I.set_login(db, user, entry_id, item)
            if not item:
                return "No login is linked to it now. The login is still in your vault."
            return _allow_here(db, user, entry, item) or "Linked."
        return await _do(request, _work)

    @router.put("/{entry_id}/links/{other_id}")
    async def draw_link(entry_id: str, other_id: str, request: Request):
        from src import infra as I
        body = await _read(request)
        if isinstance(body, JSONResponse):
            return body
        return await _do(request, lambda db, user: {
            "done": "", "change": I.connect(db, user, entry_id, other_id, body.get("label") or "")})

    @router.delete("/{entry_id}/links/{other_id}")
    async def drop_link(entry_id: str, other_id: str, request: Request):
        from src import infra as I
        return await _do(request, lambda db, user: {
            "done": "The line is gone.", "change": I.disconnect(db, user, entry_id, other_id)})

    return router


__all__ = ["setup_infra_routes"]
