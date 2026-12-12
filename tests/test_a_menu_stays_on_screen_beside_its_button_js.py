# SPDX-License-Identifier: AGPL-3.0-or-later
"""A menu, popover or tooltip sits beside the button that opened it and
inside the window, driven under node: the real `static/js/floatPlace.js`.

The owner, 2026-12-11: "UI/UX Alignment pass. All menues, etc.. Need to be
checked and verified", with two pictures. Apollo's space menu hung off the
right edge of its button and, with the sidebar folded to the icon rail, its
left third (All spaces, New space, Airgapped) went under the rail; the
workspace's "Open Apollo" tooltip was centred under its icon and cut in half
by the workspace column. `placeFloat` is the one rule every floating surface
now goes by: the side it prefers unless the other side has the room, the
alignment toward the room, a slide to stay `margin` from each edge, and a cap
(so it scrolls) when it is bigger than the room.

The rule is held over a sweep of phone, tablet and desktop windows and
anchors along every edge: the box is always inside the window, never over
its anchor, and touching the anchor's side by exactly the gap when it fits.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "static" / "js" / "floatPlace.js"

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


def _place(cases: list) -> list:
    script = (
        f"import {{ placeFloat }} from {json.dumps(MODULE.as_uri())};\n"
        f"const cases = {json.dumps(cases)};\n"
        "process.stdout.write(JSON.stringify(cases.map(([a, s, v, o]) => placeFloat(a, s, v, o))));\n"
    )
    proc = subprocess.run(["node", "--input-type=module"], input=script,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _rect(left, top, w, h):
    return {"left": left, "top": top, "right": left + w, "bottom": top + h}


VIEW = {"width": 1440, "height": 900}


def test_the_space_menu_opens_from_its_button_toward_the_room():
    # The picture: the button at x 168..252 in the header, the rail at 0..58.
    button = _rect(168, 10, 84, 32)
    (p,) = _place([[button, {"width": 220, "height": 130}, VIEW, {"gap": 4}]])
    assert p["side"] == "bottom" and p["top"] == 46
    assert p["left"] == 168, "it hangs from the button's left edge, clear of the rail"
    assert p["align"] == "start"


def test_a_menu_at_the_right_edge_hangs_leftward_from_its_button():
    button = _rect(1360, 10, 70, 30)
    (p,) = _place([[button, {"width": 260, "height": 200}, VIEW, {}]])
    assert p["left"] + 260 == 1430, "its right edge is the button's"
    assert p["align"] == "end"


def test_the_open_apollo_tooltip_slides_inside_the_window_not_off_it():
    # An icon 30px from the window's left edge, a 90px tooltip centred on it
    # would start at -15.
    icon = _rect(0, 8, 30, 30)
    (p,) = _place([[icon, {"width": 90, "height": 24}, VIEW, {"side": "bottom", "align": "center", "gap": 8}]])
    assert p["left"] == 8 and p["top"] == 46
    assert p["align"] == "shifted"


def test_no_room_below_opens_above():
    button = _rect(400, 860, 80, 30)
    (p,) = _place([[button, {"width": 200, "height": 300}, VIEW, {}]])
    assert p["side"] == "top"
    assert p["top"] + 300 == 860 - 6
    assert p["maxHeight"] is None


def test_a_menu_taller_than_both_sides_scrolls_inside_the_window():
    button = _rect(400, 400, 80, 30)
    (p,) = _place([[button, {"width": 200, "height": 2000}, VIEW, {}]])
    assert p["side"] == "bottom", "below has the more room"
    assert p["top"] == 436
    assert p["maxHeight"] == 900 - 8 - 436


def test_a_menu_wider_than_the_window_fits_it():
    button = _rect(100, 10, 80, 30)
    (p,) = _place([[button, {"width": 500, "height": 100}, {"width": 360, "height": 700}, {}]])
    assert p["left"] == 8 and p["maxWidth"] == 360 - 16


def test_a_tooltip_beside_the_right_edge_flips_to_the_left():
    key = _rect(1410, 300, 24, 60)
    (p,) = _place([[key, {"width": 120, "height": 24}, VIEW, {"side": "right", "align": "center", "gap": 10}]])
    assert p["side"] == "left"
    assert p["left"] + 120 == 1410 - 10
    assert p["top"] == 300 + 30 - 12


def test_every_box_stays_inside_every_window_and_off_its_anchor():
    cases, meta = [], []
    for vw, vh in [(360, 740), (768, 1024), (1280, 720), (1440, 900), (2560, 1440)]:
        for fx in (0.0, 0.02, 0.3, 0.5, 0.7, 0.97):
            for fy in (0.0, 0.03, 0.5, 0.96):
                for side in ("bottom", "top", "right", "left"):
                    for size in ((90, 24), (240, 180), (320, 480)):
                        aw, ah = 40, 28
                        left = max(0, min(vw - aw, round(fx * vw)))
                        top = max(0, min(vh - ah, round(fy * vh)))
                        a = _rect(left, top, aw, ah)
                        v = {"width": vw, "height": vh}
                        cases.append([a, {"width": size[0], "height": size[1]}, v, {"side": side}])
                        meta.append((a, size, v))
    for p, (a, size, v) in zip(_place(cases), meta):
        w = p["maxWidth"] if p["maxWidth"] is not None and p["maxWidth"] < size[0] else size[0]
        h = p["maxHeight"] if p["maxHeight"] is not None and p["maxHeight"] < size[1] else size[1]
        assert p["left"] >= 8 and p["top"] >= 8, (a, size, v, p)
        assert p["left"] + w <= v["width"] - 8 + 0.5, (a, size, v, p)
        assert p["top"] + h <= v["height"] - 8 + 0.5, (a, size, v, p)
        overlaps = (p["left"] < a["right"] and p["left"] + w > a["left"]
                    and p["top"] < a["bottom"] and p["top"] + h > a["top"])
        assert not overlaps, ("the box covers its own button", a, size, v, p)
