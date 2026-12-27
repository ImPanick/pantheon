# SPDX-License-Identifier: AGPL-3.0-or-later
"""A Code project shared with people, for a test (`B2564`, `B2565`).

A real workstation daemon (`tests/helpers/workstation_daemon.py`) with its
projects folder mounted, a real auth manager with ada (admin), bob, carol and
dave, a real database, and the Code routes:

    from tests.helpers.shared_code_project import world, shared, give, as_   # noqa: F401

`world` is the fixture; `shared(w)` makes ada's project "shop" and shares it
(the move into its shared folder); `give(w, id, name=..., role=...)` shares
it on.
"""
from __future__ import annotations

import asyncio
import os
import pathlib
from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers.signed_in import signed_in
from tests.helpers.sqlite_db import make_temp_sqlite
from tests.helpers.workstation_daemon import running_workstation


@pytest.fixture
def world(tmp_path, monkeypatch):
    import core.database as cdb
    import routes.code_routes as code_routes
    import src.settings as S
    from src import code_hot_exit, code_term_keep, web_push
    from workstation import protocol as P

    SessionLocal, engine, _ = make_temp_sqlite(cdb.Base.metadata)
    monkeypatch.setattr(cdb, "SessionLocal", SessionLocal)
    manager = signed_in(monkeypatch, tmp_path / "auth", admin="ada", members=("bob", "carol", "dave"))
    for name in ("bob", "carol", "dave"):
        assert manager.set_privileges(name, {"can_use_workstation": True})
    monkeypatch.setattr(web_push, "has_devices", lambda owner: False)
    monkeypatch.setattr(web_push, "_run_soon", lambda coro: coro.close())
    monkeypatch.delenv(P.URL_ENV, raising=False)
    monkeypatch.delenv(P.TOKEN_ENV, raising=False)
    for kept in (code_hot_exit, code_term_keep):   # nothing left behind in the real data folder
        monkeypatch.setattr(kept, "_folder_for_tests", str(tmp_path / kept.FOLDER))
    values: Dict[str, Any] = {}
    real = S.get_setting
    monkeypatch.setattr(S, "get_setting",
                        lambda key, default=None: values[key] if key in values else real(key, default))
    code_routes._vetted.clear()
    with running_workstation(tmp_path) as ws:
        mount = tmp_path / "projects-mount"
        mount.mkdir()
        ws.system.shared_roots = [mount]
        values.update({"workstation_enabled": True, "workstation_url": ws.url,
                       "workstation_token": ws.token, "workstation_sudo": False})
        app = FastAPI()
        app.state.auth_manager = manager

        @app.middleware("http")
        async def _who(request, call_next):
            request.state.current_user = request.headers.get("x-test-user")
            return await call_next(request)

        app.include_router(code_routes.setup_code_routes())
        with TestClient(app) as client:
            yield type("World", (), {"client": client, "ws": ws, "am": manager, "db": SessionLocal,
                                     "mount": pathlib.Path(os.path.realpath(mount)), "cdb": cdb})
    code_routes._vetted.clear()
    engine.dispose()


def as_(who):
    return {"x-test-user": who}


def own_project(w, who: str, files: Dict[str, str]) -> str:
    """A project in the person's own projects folder in the workstation."""
    from src.workstation_access import workstation_for
    from workstation import protocol as P
    client, account = workstation_for(who, auth_manager=w.am)

    async def make():
        await client.ensure(account)
        root = str(w.mount / P.project_folder(who) / "shop")
        await client.write(account, f"{root}/.keep", b"", make_dirs=True)
        for rel, text in files.items():
            await client.write(account, f"{root}/{rel}", text.encode(), make_dirs=True)
        return root
    return asyncio.run(make())


def shared(w, who="ada", files=None) -> Dict[str, Any]:
    root = own_project(w, who, files or {"app.py": "print('hi')\n"})
    got = w.client.post("/api/code/projects/share", headers=as_(who), json={"project": root})
    assert got.status_code == 200, got.text
    return {**got.json(), "was": root}


def give(w, project_id, who="ada", **body):
    got = w.client.post(f"/api/code/projects/{project_id}/shares", headers=as_(who), json=body)
    assert got.status_code == 200, got.text
    return got.json()["shares"]


def read_file(w, who, project, rel):
    return w.client.get("/api/code/file", headers=as_(who), params={"project": project, "path": rel})


def write_file(w, who, project, rel, text):
    return w.client.post("/api/code/file", headers=as_(who),
                         json={"project": project, "path": rel, "text": text, "base": None})
