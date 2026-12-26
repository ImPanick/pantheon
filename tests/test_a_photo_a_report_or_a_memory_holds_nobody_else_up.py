# SPDX-License-Identifier: AGPL-3.0-or-later
"""One process serves everyone, so what takes a good part of a second (a
photograph decoded, every report or memory read) is worked on a thread, not on
the event loop every other request waits for."""
import asyncio
import io
import json
import threading
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from PIL import Image


@pytest.fixture
def worked(monkeypatch):
    """Record the thread each named function runs on."""
    where = {}

    def note(owner, name, key=None):
        real = getattr(owner, name)

        def on(*args, **kwargs):
            where[key or name] = threading.current_thread()
            return real(*args, **kwargs)
        monkeypatch.setattr(owner, name, on)
    note.where = where
    return note


def ask(app, *requests):
    """Send each request to the app on one event loop; answers, and its thread."""
    async def run():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as client:
            return [await client.request(method, path, **kwargs) for method, path, kwargs in requests]
    return asyncio.run(run()), threading.current_thread()


def photo(size=(900, 600), orientation=6):
    exif = Image.Exif()
    exif[0x0112] = orientation
    out = io.BytesIO()
    Image.new("RGB", size, "teal").save(out, "JPEG", exif=exif)
    return out.getvalue()


def test_a_photo_is_saved_and_previewed_off_the_loop(tmp_path, monkeypatch, worked):
    import routes.upload_routes as uploads
    from src.upload_handler import UploadHandler
    handler = UploadHandler(str(tmp_path), str(tmp_path / "uploads"))
    worked(handler, "save_upload")
    worked(Image.Image, "thumbnail")
    app = FastAPI()
    app.state.auth_manager = SimpleNamespace(is_configured=False)
    app.include_router(uploads.setup_upload_routes(handler)[0])
    [saved], loop = ask(app, ("POST", "/api/upload", {"files": {"files": ("p.jpg", photo(), "image/jpeg")},
                                                       "data": {"incognito": "true"}}))
    assert saved.status_code == 200, saved.text
    row = saved.json()["files"][0]
    [shown, again], loop = ask(app, *[("GET", f"/api/upload/{row['id']}?thumb=1", {})] * 2)
    assert worked.where["save_upload"] is not loop
    assert worked.where["thumbnail"] is not loop
    # Turned the way the camera was held, in the row and in the preview.
    kept = next(iter(handler._load_upload_index().values()))
    assert (kept["width"], kept["height"]) == (600, 900)
    preview = Image.open(io.BytesIO(shown.content))
    assert preview.height == 320 and preview.width < 320
    assert again.content == shown.content


def test_the_library_reads_the_reports_off_the_loop(tmp_path, monkeypatch, worked):
    import routes.research.research_routes as research
    monkeypatch.setattr(research, "DEEP_RESEARCH_DIR", str(tmp_path))
    monkeypatch.setattr(research, "_require_user", lambda request: "ada", raising=False)
    (tmp_path / "r1.json").write_text(json.dumps({"owner": "ada", "query": "q", "sources": []}), encoding="utf-8")
    worked(research, "_research_thumbnail")
    app = FastAPI()
    app.state.auth_manager = SimpleNamespace(is_configured=True)
    monkeypatch.setattr(research, "get_current_user", lambda request: "ada")
    app.include_router(research.setup_research_routes(SimpleNamespace()))
    [got], loop = ask(app, ("GET", "/api/research/library", {}))
    assert [r["id"] for r in got.json()["research"]] == ["r1"]
    assert worked.where["_research_thumbnail"] is not loop


def test_a_memory_is_added_off_the_loop(tmp_path, monkeypatch, worked):
    import routes.memory.memory_routes as memory_routes
    from src.memory import MemoryManager
    from tests.helpers.signed_in import as_person, signed_in
    signed = signed_in(monkeypatch, tmp_path / "auth", admin="ada", members=())
    manager = MemoryManager(str(tmp_path))
    worked(manager, "save")
    app = FastAPI()
    app.include_router(memory_routes.setup_memory_routes(manager, SimpleNamespace()))
    app = as_person(app, "ada", auth_manager=signed)
    [got], loop = ask(app, ("POST", "/api/memory/add", {"json": {"text": "likes tea"}}))
    assert got.status_code == 200, got.text
    assert worked.where["save"] is not loop
    assert [m["text"] for m in manager.load("ada")] == ["likes tea"]


def test_an_outside_agents_door_works_a_plain_handler_off_the_loop():
    from routes.codex_routes import _as_owner
    where = []

    def reads_everything(request):
        where.append(threading.current_thread())
        return request.state.current_user

    async def awaits(request):
        where.append(threading.current_thread())
        return request.state.current_user

    async def run():
        request = SimpleNamespace(state=SimpleNamespace(current_user="api", api_token=True))
        got = [await _as_owner(request, "ada", fn, request) for fn in (reads_everything, awaits)]
        return got, request.state.current_user
    assert asyncio.run(run()) == (["ada", "ada"], "api")
    assert where[0] is not threading.current_thread() and where[1] is threading.current_thread()
