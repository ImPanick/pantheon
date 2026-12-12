# SPDX-License-Identifier: AGPL-3.0-or-later
r"""`P3-18` — a popover opened from inside a modal has to be visible.

`static/js/toolWindowZOrder.js` already says what goes wrong and why::

    Tool modals get a monotonically increasing z from the bring-to-front
    counter (modalManager), which climbs unbounded over a long session — so the
    hardcoded `z-index: 10001` these dropdowns historically used eventually
    rendered them BEHIND their own modal (#4720).

`topPortalZ()` is the answer: `max(topToolWindowZ(), 10030) + 1`, read live. A
literal cannot keep up with a counter, and 10030 is not arbitrary — it is where
a long-pressed dock chip sits (`.minimized-dock-chip.chip-long-press`).

`tests/test_portal_dropdown_z_js.py` pins that helper's arithmetic, and pins two
named files as having been converted. Two named files is a list, not a rule: it
says nothing about the next dropdown somebody writes. This is the rule. It finds
every element that is portaled to `document.body`, positioned `fixed`, and given
a z-index as a literal, and requires that literal to clear the floor — or to be
named below with the reason it belongs underneath.

`P3-18` found eight that did not, including one sitting on **10001 exactly**,
the value the comment above calls out by name.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parent.parent

# `DOCK_OVERLAY_FLOOR` in static/js/toolWindowZOrder.js. Read from the source
# rather than copied, so the two cannot drift apart silently.
_FLOOR_RE = re.compile(r"const DOCK_OVERLAY_FLOOR = (\d+);")

# Elements that are portaled and fixed but are NOT popovers, or are popovers
# that belong *underneath* the window they decorate. Keyed by file and variable.
BELOW_THE_FLOOR_ON_PURPOSE = {
    ("static/js/modalSnap.js", "hint"):
        "the snap-zone hint decorates the window being dragged and must not cover it",
    ("static/js/modalSnap.js", "stripe"):
        "the edge-dock stripe sits just above the modal base layer, by design",
    ("static/js/editor/ai-inpaint.js", "canvasWpEl"):
        "a canvas wrapper inside the editor, not a popover",
    # `static/js/fileHandler.js` / `t` — "the fallback toast" — was exempt here
    # until `B03` deleted it. It was the second toast implementation in the
    # tree, reached whenever `window.showToast` was missing, which nothing ever
    # assigned; `_showToast` calls `ui.js` now, so there is no private div left
    # to pin a z-index on. `test_the_scan_finds_something` is what caught the
    # stale entry — leaving it would have failed that test, which is the point
    # of it.
}


def _floor() -> int:
    src = (_REPO / "static" / "js" / "toolWindowZOrder.js").read_text(encoding="utf-8")
    match = _FLOOR_RE.search(src)
    assert match, "DOCK_OVERLAY_FLOOR is gone from toolWindowZOrder.js"
    return int(match.group(1))


def _js_files() -> list:
    out = subprocess.run(["git", "ls-files", "static/**/*.js", "static/*.js"],
                         cwd=_REPO, capture_output=True, text=True, check=True).stdout
    return [f for f in out.split() if "/lib/" not in f]


_CSSTEXT = re.compile(r"([A-Za-z_$][\w$.]*)\.style\.cssText\s*\+?=\s*(['\"`])([^'\"`]*)\2")
_ZINDEX = re.compile(r"([A-Za-z_$][\w$.]*)\.style\.zIndex\s*=\s*['\"](\d+)['\"]")
_ZVALUE = re.compile(r"z-index:\s*(\d+)")


def _pinned_portal_zs() -> list:
    """(file, line, variable, z) for body-portaled fixed elements with a literal z."""
    found = []
    for rel in _js_files():
        text = (_REPO / rel).read_text(encoding="utf-8")
        lines = text.splitlines()
        portaled = set(re.findall(
            r"document\.body\.appendChild\(\s*([A-Za-z_$][\w$]*)\s*\)", text))
        for i, line in enumerate(lines, 1):
            css = _CSSTEXT.search(line)
            if css and "position:fixed" in css.group(3).replace(" ", ""):
                z = _ZVALUE.search(css.group(3))
                var = css.group(1).split(".")[0]
                if z and var in portaled:
                    found.append((rel, i, var, int(z.group(1))))
                continue
            zi = _ZINDEX.search(line)
            if not zi:
                continue
            var = zi.group(1).split(".")[0]
            if var not in portaled:
                continue
            # `position: fixed` (or a `.modal` class, which the stylesheet fixes
            # for it) set nearby on the same element.
            window_ = "\n".join(lines[max(0, i - 13):i + 12])
            fixed = (
                re.search(rf"{re.escape(var)}\.style\.position\s*=\s*['\"]fixed", window_)
                or re.search(rf"{re.escape(var)}\.className\s*=\s*['\"][^'\"]*\bmodal\b", window_)
                or re.search(rf"{re.escape(var)}\.style\.cssText[^\n]*position:\s*fixed", window_)
            )
            if fixed:
                found.append((rel, i, var, int(zi.group(2))))
    return found


# ── the CSS half, added by `B65` ──────────────────────────────────────────────
#
# The scan above reads **JavaScript**. `B65` slipped through it for months
# because `.cp-popover` pins its z-index in **style.css** — the JS only appends
# the element to `document.body` and sets `left`/`top`. A rule that looks in one
# language cannot see a defect that lives in the other, and this is the same
# lesson as `Law 20` pointed sideways: the test was reading the wrong file.

_CLASS_ASSIGN = re.compile(
    r"([A-Za-z_$][\w$]*)\.className\s*=\s*['\"]([^'\"]+)['\"]")


def _css_pinned_portal_zs() -> list:
    """(file, class, z) for classes JS portals to body whose z is pinned in CSS.

    Only flags a class when the JS **never** sets `.style.zIndex` on that
    element: a stylesheet fallback beneath a live reading is fine, and is what
    `.cp-popover` does now.
    """
    css = (_REPO / "static" / "style.css").read_text(encoding="utf-8")
    found = []
    for rel in _js_files():
        text = (_REPO / rel).read_text(encoding="utf-8")
        portaled = set(re.findall(
            r"document\.body\.appendChild\(\s*([A-Za-z_$][\w$]*)\s*\)", text))
        for var, classes in _CLASS_ASSIGN.findall(text):
            if var not in portaled:
                continue
            if re.search(rf"{re.escape(var)}\.style\.zIndex\s*=", text):
                continue  # JS sets it live; the stylesheet value is a fallback
            if re.search(rf"{re.escape(var)}\.style\.setProperty\(\s*['\"]z-index['\"]",
                         text):
                continue  # the other spelling of the same thing (notes.js uses it)
            for cls in classes.split():
                rule = re.search(rf"\.{re.escape(cls)}\s*\{{([^}}]*)\}}", css)
                if not rule:
                    continue
                body = rule.group(1)
                if "position: fixed" not in body.replace(";", "; "):
                    continue
                z = _ZVALUE.search(body)
                if z:
                    found.append((rel, cls, int(z.group(1))))
    return found


# The CSS half of `BELOW_THE_FLOOR_ON_PURPOSE`, keyed the same way: file and
# name, with the reason it belongs underneath. `B65` opened this list with nine
# names it had not yet converted; `P3-24` converted eight of them and this is the
# one that is genuinely meant to sit low.
#
# It is a reasoned exemption, not a ratchet, because a ratchet with one entry is
# a place to hide the tenth. A name may only be added here with a reason someone
# can argue with.
CSS_BELOW_THE_FLOOR_ON_PURPOSE = {
    ("static/js/theme.js", "theme-zone-highlight"):
        "it outlines page elements to show where a theme colour lands, and "
        "skips anything inside #theme-modal on purpose — drawn over the modal "
        "it was opened from, the highlight would be noise rather than a guide",
}


def test_no_portaled_popover_pins_its_z_in_the_stylesheet_either():
    """`B65`. `.cp-popover` was `position: fixed; z-index: 10000` in style.css
    and portaled to `document.body` by `colorPicker.js`, which set no z at all.

    `ui.js` promotes every visible `.modal` with an `!important` z from a
    counter that only climbs, and `#styled-confirm-overlay` is a `.modal` at
    99999 — so the first styled confirm of a session latches that counter to
    100000, and every modal after it outranks a literal 10000 for the rest of
    the page's life. The colour picker opened behind the card it was opened
    from, on every row, permanently."""
    floor = _floor()
    offenders = [(rel, cls, z) for rel, cls, z in _css_pinned_portal_zs()
                 if z <= floor and (rel, cls) not in CSS_BELOW_THE_FLOOR_ON_PURPOSE]
    assert offenders == [], (
        "these are portaled to document.body by JS and given a fixed position "
        "and a literal z-index by the stylesheet, so they compete with a "
        "counter that climbs past them. Set the z from topPortalZ() when the "
        f"element is shown: {offenders}"
    )


def test_the_css_scan_can_actually_see_the_shape_it_looks_for():
    """An empty result would make the test above pass forever. `.cp-popover` is
    still portaled and still styled `position: fixed` in CSS — what changed is
    that JS now sets its z live, which is exactly the exemption being asserted."""
    css = (_REPO / "static" / "style.css").read_text(encoding="utf-8")
    rule = re.search(r"\.cp-popover\s*\{([^}]*)\}", css)
    assert rule and "position: fixed" in rule.group(1), (
        ".cp-popover is no longer a fixed-position rule; this scan has lost its anchor")
    picker = (_REPO / "static" / "js" / "colorPicker.js").read_text(encoding="utf-8")
    assert "document.body.appendChild(p)" in picker, "the popover is no longer portaled"
    assert re.search(r"p\.className\s*=\s*'cp-popover'", picker), (
        "the popover no longer takes its class the way the scan detects")


def test_the_colour_picker_reads_the_live_stack():
    """The import is asserted as a real `import` statement, not as a substring.

    The fix's own comment names both `topPortalZ` and `toolWindowZOrder.js` while
    explaining why they are there, so a substring test passes with the import
    deleted — and a deleted import is a `ReferenceError` on the first open that
    `node --check` cannot see. Mutation testing caught exactly that (`Law 20`,
    and my own trap for the fourth time this week)."""
    picker = (_REPO / "static" / "js" / "colorPicker.js").read_text(encoding="utf-8")
    code = "\n".join(ln for ln in picker.splitlines() if not ln.lstrip().startswith("//"))
    assert re.search(
        r"^import\s*\{[^}]*\btopPortalZ\b[^}]*\}\s*from\s*['\"]\./toolWindowZOrder\.js['\"]",
        code, re.M), "colorPicker.js no longer imports topPortalZ"
    assert re.search(r"_popover\.style\.zIndex\s*=\s*String\(topPortalZ\(\)\)", code)


def test_the_stylesheet_fallback_clears_the_dock_floor():
    """It only applies between append and open, but if it is below the floor it
    is below a dragged dock chip — and the whole point is that a literal under
    the floor is never right for a portaled popover."""
    css = (_REPO / "static" / "style.css").read_text(encoding="utf-8")
    rule = re.search(r"\.cp-popover\s*\{([^}]*)\}", css)
    z = _ZVALUE.search(rule.group(1))
    assert z and int(z.group(1)) > _floor()


def test_a_modal_pinned_at_99999_is_what_latches_the_counter():
    """The mechanism, named so nobody re-derives it. `#styled-confirm-overlay`
    is created with `className = 'modal'`, appended to body, and styled
    `z-index: 99999 !important` — so `ui.js`'s promote counter, which takes a
    max over every visible `body > .modal`, jumps to six figures the first time
    a styled confirm is shown and never comes back down."""
    ui = (_REPO / "static" / "js" / "ui.js").read_text(encoding="utf-8")
    assert "overlay.id = 'styled-confirm-overlay'" in ui
    assert re.search(r"overlay\.className\s*=\s*'modal'", ui)
    assert "document.body.appendChild(overlay)" in ui
    css = (_REPO / "static" / "style.css").read_text(encoding="utf-8")
    rule = re.search(r"#styled-confirm-overlay\s*\{([^}]*)\}", css)
    assert rule and re.search(r"z-index:\s*99999", rule.group(1))


def test_the_floor_is_where_the_dock_chips_are():
    # If the chip layer moves and this does not, every dropdown in the product
    # goes under a dragged chip and nothing says so.
    css = (_REPO / "static" / "style.css").read_text(encoding="utf-8")
    match = re.search(r"\.minimized-dock-chip\.chip-long-press\s*\{[^}]*z-index:\s*(\d+)", css)
    assert match, "the long-press dock chip rule is gone; DOCK_OVERLAY_FLOOR has no anchor"
    assert int(match.group(1)) == _floor()


def test_no_portaled_popover_pins_a_z_below_the_stack_it_competes_with():
    floor = _floor()
    offenders = [
        (rel, line, var, z)
        for rel, line, var, z in _pinned_portal_zs()
        if z <= floor and (rel, var) not in BELOW_THE_FLOOR_ON_PURPOSE
    ]
    assert offenders == [], (
        "these are portaled to document.body and positioned fixed, so they "
        "compete with the tool-window stack directly — and a literal cannot "
        "keep up with a counter that climbs. Use topPortalZ() (a menu) or "
        "nextToolWindowZ() (a window), or name it in "
        f"BELOW_THE_FLOOR_ON_PURPOSE with why it belongs underneath: {offenders}"
    )


def test_the_scan_finds_something(monkeypatch):
    # An empty result would make the test above pass forever. The exemptions are
    # real sites, so finding them proves the scanner still resolves portaled
    # elements, `position: fixed`, and both spellings of setting a z-index.
    found = {(rel, var) for rel, _line, var, _z in _pinned_portal_zs()}
    missing = set(BELOW_THE_FLOOR_ON_PURPOSE) - found
    assert missing == set(), (
        f"the scan no longer finds {missing} — either they were fixed (remove "
        "the exemption) or the scanner stopped seeing this shape"
    )


def test_the_sites_p3_18_converted_read_the_live_stack():
    # Named because each was a specific defect, not because a name is a rule —
    # the rule is the test above. `compare/scoreboard.js` is the one that sat on
    # 10001, the literal `toolWindowZOrder.js` calls out by name.
    converted = {
        "static/js/calendar.js": "nextToolWindowZ()",
        "static/js/compare/scoreboard.js": "nextToolWindowZ()",
        "static/js/compare/index.js": "topPortalZ()",
        "static/js/document.js": "topPortalZ()",
        "static/js/sessions.js": "topPortalZ()",
        "static/js/editor/wire-import.js": "topPortalZ()",
        "static/js/editor/fx/adj-popup.js": "topPortalZ()",
    }
    for rel, call in converted.items():
        src = (_REPO / rel).read_text(encoding="utf-8")
        assert call in src, f"{rel} no longer reads the live stack"
        assert "toolWindowZOrder.js" in src, f"{rel} does not import the helper"


def test_the_fx_menu_and_its_backdrop_take_one_reading():
    # `topPortalZ()` is a live max over what is currently in the document, so
    # calling it twice with an append in between returns two different numbers —
    # and the backdrop, appended first, would come back *above* the menu it is
    # supposed to sit under and dismiss.
    src = (_REPO / "static" / "js" / "editor" / "fx" / "adj-popup.js").read_text(encoding="utf-8")
    body = src[src.index("const _fxZ = topPortalZ();"):]
    body = body[:body.index("const items = [")]
    assert body.count("topPortalZ()") == 1, "the pair must share one reading"
    assert "z-index:' + _fxZ + ';" in body
    assert "String(_fxZ + 1)" in body


def test_every_css_exemption_is_still_a_real_site():
    """The counterpart to `test_the_scan_finds_something`, for the CSS half.

    An exemption that no longer names anything the scan finds makes the test
    above pass forever — either the site was fixed (delete the entry) or the
    scanner stopped seeing the shape, and those must not look the same. `B65`
    got through for months precisely because the JS-side rule was reading a
    population that did not include it."""
    floor = _floor()
    found = {(rel, cls) for rel, cls, z in _css_pinned_portal_zs() if z <= floor}
    missing = set(CSS_BELOW_THE_FLOOR_ON_PURPOSE) - found
    assert missing == set(), (
        f"{missing} is exempted from the stylesheet rule but the scan no longer "
        "finds it below the floor — remove the entry, or find out why the scan "
        "went blind")


def test_p3_24_converted_the_population_b65_found():
    """`P3-24`. Named because each was a specific site, not because a name is a
    rule — the rule is `test_no_portaled_popover_pins_its_z_in_the_stylesheet_either`.

    `sessions.js` is the one worth remembering: it already imported the helper
    and set the z on the *mobile long-press* path, so a file-level "this file
    reads the live stack" skip in the scanner marked it clean while the desktop
    open path — the one nearly everybody uses — set no z at all. A scan that
    exempts a whole file exempts the bug in it."""
    converted = {
        "static/js/chatRenderer.js": ("attach-lightbox, vision-editor-overlay, ctx-detail-popup", 3),
        "static/js/cookbookRunning.js": ("cookbook-edit-overlay", 2),
        "static/js/cookbookServe.js": ("cookbook-gpu-popup", 5),
        "static/js/document.js": ("doc-suggestion-card", 5),
        "static/js/notes.js": ("tour-hint", 3),
        "static/js/sessions.js": ("session-dropdown-menu, session-folder-submenu", 3),
        "static/js/slashAutocomplete.js": ("slash-autocomplete-popup", 1),
        # `B1537`: twelve tour-halo copies are one, in the one step runner.
        "static/js/slashCommands.js": ("tour-halo", 1),
        "static/js/tourHints.js": ("tour-hint", 1),
        "static/js/compare/selector.js": ("compare-probe-overlay", 1),
        "static/js/editor/slider-ux.js": ("ge-slider-bubble", 1),
    }
    for rel, (what, sites) in converted.items():
        src = (_REPO / rel).read_text(encoding="utf-8")
        code = "\n".join(ln for ln in src.splitlines() if not ln.lstrip().startswith("//"))
        helper = "./toolWindowZOrder.js" if rel.count("/") == 2 else "../toolWindowZOrder.js"
        assert re.search(
            r"^import\s*\{[^}]*\btopPortalZ\b[^}]*\}\s*from\s*['\"]"
            + re.escape(helper) + r"['\"]", code, re.M), (
            f"{rel} no longer imports topPortalZ ({what})")
        assert code.count("topPortalZ()") >= sites, (
            f"{rel} reads the live stack fewer than {sites} times ({what})")


def test_the_submenu_outranks_the_dropdown_it_flies_out_of():
    """`topPortalZ()` counts only `body > .modal / .research-overlay /
    .notes-pane-backdrop`, so a portaled dropdown does not raise the number the
    next call returns. The session folder submenu and the session dropdown would
    take the *same* z, and the submenu — appended first — would lose on DOM
    order and open behind the menu it flew out of."""
    src = (_REPO / "static" / "js" / "sessions.js").read_text(encoding="utf-8")
    code = "\n".join(ln for ln in src.splitlines() if not ln.lstrip().startswith("//"))
    assert "sub.style.zIndex = String(topPortalZ() + 1);" in code
    assert "dropdown.style.zIndex = String(topPortalZ());" in code
    assert code.index("document.body.appendChild(sub)") < code.index(
        "document.body.appendChild(dropdown)"), (
        "the submenu is no longer appended first, so the tie this guards "
        "against may now break the other way — re-derive the +1")


# ── placed beside its button, inside the window ─────────────────────────────
# A z-index that clears the stack is half of being visible; the other half is
# being inside the window and not under a clipping parent. `floatPlace.js`
# lifts a menu into the browser's top layer, so no stack or parent can bury
# it, and places it there by `placeFloat`, driven here under node.
#
# A menu, popover or tooltip sits beside the button that opened it and
# inside the window, driven under node: the real `static/js/floatPlace.js`.
#
# The owner, 2026-12-11: "UI/UX Alignment pass. All menues, etc.. Need to be
# checked and verified", with two pictures. Apollo's space menu hung off the
# right edge of its button and, with the sidebar folded to the icon rail, its
# left third (All spaces, New space, Airgapped) went under the rail; the
# workspace's "Open Apollo" tooltip was centred under its icon and cut in half
# by the workspace column. `placeFloat` is the one rule every floating surface
# now goes by: the side it prefers unless the other side has the room, the
# alignment toward the room, a slide to stay `margin` from each edge, and a cap
# (so it scrolls) when it is bigger than the room.
#
# The rule is held over a sweep of phone, tablet and desktop windows and
# anchors along every edge: the box is always inside the window, never over
# its anchor, and touching the anchor's side by exactly the gap when it fits.

_FLOAT_MODULE = _REPO / "static" / "js" / "floatPlace.js"
_needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


def _float_place(cases: list) -> list:
    script = (
        f"import {{ placeFloat }} from {json.dumps(_FLOAT_MODULE.as_uri())};\n"
        f"const cases = {json.dumps(cases)};\n"
        "process.stdout.write(JSON.stringify(cases.map(([a, s, v, o]) => placeFloat(a, s, v, o))));\n"
    )
    proc = subprocess.run(["node", "--input-type=module"], input=script,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def _float_rect(left, top, w, h):
    return {"left": left, "top": top, "right": left + w, "bottom": top + h}


_FLOAT_VIEW = {"width": 1440, "height": 900}


@_needs_node
def test_the_space_menu_opens_from_its_button_toward_the_room():
    # The picture: the button at x 168..252 in the header, the rail at 0..58.
    button = _float_rect(168, 10, 84, 32)
    (p,) = _float_place([[button, {"width": 220, "height": 130}, _FLOAT_VIEW, {"gap": 4}]])
    assert p["side"] == "bottom" and p["top"] == 46
    assert p["left"] == 168, "it hangs from the button's left edge, clear of the rail"
    assert p["align"] == "start"


@_needs_node
def test_a_menu_at_the_right_edge_hangs_leftward_from_its_button():
    button = _float_rect(1360, 10, 70, 30)
    (p,) = _float_place([[button, {"width": 260, "height": 200}, _FLOAT_VIEW, {}]])
    assert p["left"] + 260 == 1430, "its right edge is the button's"
    assert p["align"] == "end"


@_needs_node
def test_the_open_apollo_tooltip_slides_inside_the_window_not_off_it():
    # An icon 30px from the window's left edge, a 90px tooltip centred on it
    # would start at -15.
    icon = _float_rect(0, 8, 30, 30)
    (p,) = _float_place([[icon, {"width": 90, "height": 24}, _FLOAT_VIEW, {"side": "bottom", "align": "center", "gap": 8}]])
    assert p["left"] == 8 and p["top"] == 46
    assert p["align"] == "shifted"


@_needs_node
def test_no_room_below_opens_above():
    button = _float_rect(400, 860, 80, 30)
    (p,) = _float_place([[button, {"width": 200, "height": 300}, _FLOAT_VIEW, {}]])
    assert p["side"] == "top"
    assert p["top"] + 300 == 860 - 6
    assert p["maxHeight"] is None


@_needs_node
def test_a_menu_taller_than_both_sides_scrolls_inside_the_window():
    button = _float_rect(400, 400, 80, 30)
    (p,) = _float_place([[button, {"width": 200, "height": 2000}, _FLOAT_VIEW, {}]])
    assert p["side"] == "bottom", "below has the more room"
    assert p["top"] == 436
    assert p["maxHeight"] == 900 - 8 - 436


@_needs_node
def test_a_menu_wider_than_the_window_fits_it():
    button = _float_rect(100, 10, 80, 30)
    (p,) = _float_place([[button, {"width": 500, "height": 100}, {"width": 360, "height": 700}, {}]])
    assert p["left"] == 8 and p["maxWidth"] == 360 - 16


@_needs_node
def test_a_tooltip_beside_the_right_edge_flips_to_the_left():
    key = _float_rect(1410, 300, 24, 60)
    (p,) = _float_place([[key, {"width": 120, "height": 24}, _FLOAT_VIEW, {"side": "right", "align": "center", "gap": 10}]])
    assert p["side"] == "left"
    assert p["left"] + 120 == 1410 - 10
    assert p["top"] == 300 + 30 - 12


@_needs_node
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
                        a = _float_rect(left, top, aw, ah)
                        v = {"width": vw, "height": vh}
                        cases.append([a, {"width": size[0], "height": size[1]}, v, {"side": side}])
                        meta.append((a, size, v))
    for p, (a, size, v) in zip(_float_place(cases), meta):
        w = p["maxWidth"] if p["maxWidth"] is not None and p["maxWidth"] < size[0] else size[0]
        h = p["maxHeight"] if p["maxHeight"] is not None and p["maxHeight"] < size[1] else size[1]
        assert p["left"] >= 8 and p["top"] >= 8, (a, size, v, p)
        assert p["left"] + w <= v["width"] - 8 + 0.5, (a, size, v, p)
        assert p["top"] + h <= v["height"] - 8 + 0.5, (a, size, v, p)
        overlaps = (p["left"] < a["right"] and p["left"] + w > a["left"]
                    and p["top"] < a["bottom"] and p["top"] + h > a["top"])
        assert not overlaps, ("the box covers its own button", a, size, v, p)
