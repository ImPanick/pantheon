# SPDX-License-Identifier: AGPL-3.0-or-later
"""A picture is opened beside the server's other work, not in place of it.

A small file can be a very large picture. Making its thumbnail, checking a
drawing before it is previewed, reading a drawing's caption and opening the
picture an editor sent all ran on the event loop, so everyone waited for one
person's file. Each runs here made slow, beside a clock on the same loop.
"""

from __future__ import annotations

import asyncio
import base64
import io
import threading
import time
from types import SimpleNamespace

import pytest
from PIL import Image

import routes.gallery.gallery_routes as gallery_routes
import routes.upload_routes as upload_routes
import src.svg_runtime as svg_runtime
from src.upload_handler import UploadHandler
from tests.test_a_slow_outside_server_holds_up_only_who_asked_it import HELD, SLOW, _app, _beside_a_clock
from tests.test_svg_preview_explains_refusals import _Request

SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><title>Harbour</title></svg>'


def _png(size=(900, 700)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, (20, 90, 160)).save(out, "PNG")
    return out.getvalue()


def _slowly(call):
    def slow(*args, **kwargs):
        time.sleep(SLOW)
        return call(*args, **kwargs)
    return slow


@pytest.fixture
def uploaded(tmp_path, monkeypatch):
    import fastapi.dependencies.utils as dependency_utils
    monkeypatch.setattr(dependency_utils, "ensure_multipart_is_installed", lambda: None)

    def keep(body: bytes, suffix: str, mime: str):
        handler = UploadHandler(str(tmp_path), str(tmp_path / "uploads"))
        name = "a" * 32 + suffix
        path = tmp_path / "uploads" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        index = {"k": {"id": name, "path": str(path), "mime": mime, "size": len(body),
                       "name": "picture" + suffix, "original_name": "picture" + suffix, "owner": "owner"}}
        monkeypatch.setattr(handler, "_load_upload_index", lambda: index)
        router, _ = upload_routes.setup_upload_routes(handler)
        return {r.endpoint.__name__: r.endpoint for r in router.routes}, name
    return keep


def test_a_thumbnail_is_made_beside_other_work(uploaded, monkeypatch, tmp_path):
    ends, name = uploaded(_png(), ".png", "image/png")
    monkeypatch.setattr(Image, "open", _slowly(Image.open))
    response, longest = _beside_a_clock(lambda: ends["download_file"](_Request(), name, thumb=1))
    assert response.media_type == "image/jpeg"
    assert longest < HELD
    made = tmp_path / "uploads" / ".thumbs"
    assert [p.name for p in made.iterdir()] == [name + ".jpg"]


def test_a_drawing_is_checked_beside_other_work(uploaded, monkeypatch):
    ends, name = uploaded(SVG, ".svg", "image/svg+xml")
    monkeypatch.setattr(svg_runtime, "svg_refusal_reason", _slowly(svg_runtime.svg_refusal_reason))
    response, longest = _beside_a_clock(lambda: ends["download_file"](_Request(), name, thumb=1))
    assert response.body == SVG
    assert longest < HELD


def test_a_drawing_is_captioned_beside_other_work(uploaded, monkeypatch):
    ends, name = uploaded(SVG, ".svg", "image/svg+xml")
    monkeypatch.setattr(upload_routes, "svg_caption_text", _slowly(upload_routes.svg_caption_text))
    answer, longest = _beside_a_clock(lambda: ends["get_vision_text"](_Request(), name))
    assert answer["text"] == "Harbour"
    assert longest < HELD


def test_an_editors_picture_is_opened_beside_other_work(monkeypatch):
    monkeypatch.setattr(gallery_routes, "require_privilege", lambda *_a: "ana")
    monkeypatch.setattr(Image, "open", _slowly(Image.open))
    body = {"image": base64.b64encode(_png()).decode()}

    async def ask():
        async with _app(gallery_routes.setup_gallery_routes()) as client:
            return await client.post("/api/image/sharpen", json=body)

    response, longest = _beside_a_clock(ask)
    assert response.status_code == 200, response.text
    assert longest < HELD


@pytest.mark.parametrize("route,extra", [
    ("sharpen", {}), ("enhance-face", {}), ("remove-bg", {"hint_mask": base64.b64encode(_png()).decode()}),
])
def test_an_editors_picture_is_worked_on_and_saved_beside_other_work(monkeypatch, route, extra):
    """The filter, the cut and the save, two at a time, as pictures are opened."""
    import sys
    from PIL.Image import Image as Picture
    monkeypatch.setattr(gallery_routes, "require_privilege", lambda *_a: "ana")
    monkeypatch.setitem(sys.modules, "rembg", SimpleNamespace(remove=lambda im: im.convert("RGBA")))
    monkeypatch.setitem(sys.modules, "gfpgan", None)
    body = {"image": base64.b64encode(_png()).decode(), **extra}
    now, most, guard, real = 0, 0, threading.Lock(), Picture.save

    def slow(*args, **kwargs):
        nonlocal now, most
        with guard:
            now += 1
            most = max(most, now)
        time.sleep(SLOW)
        try:
            return real(*args, **kwargs)
        finally:
            with guard:
                now -= 1

    async def ask():
        async with _app(gallery_routes.setup_gallery_routes()) as client:
            return await asyncio.gather(*(client.post(f"/api/image/{route}", json=body) for _ in range(4)))

    monkeypatch.setattr(Picture, "save", slow)
    monkeypatch.setattr(Picture, "getbbox", _slowly(Picture.getbbox))
    monkeypatch.setattr(Picture, "filter", _slowly(Picture.filter))
    answers, longest = _beside_a_clock(ask)
    assert [a.status_code for a in answers] == [200] * 4, answers[0].text
    made = Image.open(io.BytesIO(base64.b64decode(answers[0].json()["image"])))
    assert made.size == (900, 700)
    assert longest < HELD
    assert most == 2


def test_pictures_are_opened_two_at_a_time(uploaded, monkeypatch, tmp_path):
    ends, name = uploaded(_png(), ".png", "image/png")
    now, most, guard, real = 0, 0, threading.Lock(), Image.open

    def counted(*args, **kwargs):
        nonlocal now, most
        with guard:
            now += 1
            most = max(most, now)
        time.sleep(0.1)
        try:
            return real(*args, **kwargs)
        finally:
            with guard:
                now -= 1

    monkeypatch.setattr(Image, "open", counted)

    async def all_at_once():
        return await asyncio.gather(*(ends["download_file"](_Request(), name, thumb=1) for _ in range(8)))

    answers = asyncio.run(all_at_once())
    assert {a.media_type for a in answers} == {"image/jpeg"}
    assert most == 2


@pytest.mark.parametrize("fmt,mode", [("PNG", "RGB"), ("JPEG", "RGB"), ("TIFF", "RGB"), ("WEBP", "RGB"), ("GIF", "P")])
@pytest.mark.parametrize("orientation", [None, 3, 6])
def test_a_pictures_size_is_read_without_its_pixels(tmp_path, monkeypatch, fmt, mode, orientation):
    """As it is shown, turned the way it was held, in Files and in the gallery."""
    from PIL import ImageFile, ImageOps
    from routes.gallery.gallery_helpers import _extract_exif
    from src.upload_handler import UploadHandler
    extra = {}
    if orientation and fmt != "GIF":
        extra["exif"] = Image.Exif()
        extra["exif"][0x0112] = orientation
    out = io.BytesIO()
    Image.new(mode, (90, 60)).save(out, fmt, **extra)
    with Image.open(io.BytesIO(out.getvalue())) as picture:
        shown = ImageOps.exif_transpose(picture).size
    handler = UploadHandler(str(tmp_path), str(tmp_path / "uploads"))

    def no_pixels(*a, **k):
        raise AssertionError("the pixels were decoded")
    monkeypatch.setattr(ImageFile.ImageFile, "load", no_pixels)
    name = f"p.{fmt.lower()}"
    kept = handler.save_upload(SimpleNamespace(file=io.BytesIO(out.getvalue()), filename=name,
                                               content_type=f"image/{fmt.lower()}"), "1.1.1.1", owner="ann")
    assert (kept.get("width"), kept.get("height")) == shown
    got = _extract_exif(out.getvalue())
    assert (got["width"], got["height"]) == shown
