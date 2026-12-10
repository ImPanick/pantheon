# SPDX-License-Identifier: AGPL-3.0-or-later
"""Medium priority is gold, and an urgent card glows faintly round its border.

The owner, 2026-12-10, with a picture of two cards: "Medium and Urgent flags are
same colors (or extremely close) - Fix it. Urgent should "faintly" glow around
the borders. Medium should be gold/yellow"

The cause: Medium wore `--ck-accent-2`, the accent a step lighter, and on a red
accent that is red, the same as Urgent's `--ck-danger`. Medium now wears its
own `--ck-gold` on the card's edge, the chip and the drawer. Checked here:
  * no priority rule colours Medium with the accent;
  * on every palette, in its own tone (dark, or light glass), the gold's hue
    sits apart from High's orange and Urgent's red, its label clears 4.5:1 on
    the card and its edge clears 3:1;
  * an urgent card has a soft ring and glow round its whole border, and keeps
    it when hovered or open.
"""
from __future__ import annotations

import importlib.util
import math
import re
from pathlib import Path

from tests.helpers.source_text import blank_text  # B290: not a hand-written regex

ROOT = Path(__file__).resolve().parents[1]
CSS = blank_text((ROOT / "static" / "cockpit.css").read_text(encoding="utf-8"), mode="css")

_spec = importlib.util.spec_from_file_location("check_contrast", ROOT / ".pantheon" / "check-contrast.py")
cc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cc)


def _rule(selector: str) -> str:
    """Every declaration that `selector` gets, from all its rules."""
    found = [m.group(2) for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", CSS)
             if selector in [s.strip() for s in m.group(1).split(",")]]
    assert found, f"no rule for {selector}"
    return " ".join(found)


def _hex(h: str) -> str:
    h = h.lstrip("#")
    return "#" + ("".join(c * 2 for c in h) if len(h) == 3 else h[:6])


def _mix(a: str, b: str, t: float) -> str:
    """`color-mix(in oklab, a t, b)`, as the browser does it."""
    A, B = cc._oklab(_hex(a)), cc._oklab(_hex(b))
    return cc._from_oklab(tuple(x * t + y * (1 - t) for x, y in zip(A, B)))


def _hue(h: str) -> float:
    _, a, b = cc._oklab(h)
    return math.degrees(math.atan2(b, a)) % 360


def _tokens(pal: dict) -> dict:
    """The tokens as `cockpit.css` derives them, in the palette's own tone."""
    fg, panel = _hex(pal["fg"]), _hex(pal["panel"])
    light = cc.luminance(_hex(pal["bg"])) > 0.5
    gold = _mix("#e6c229", fg, 0.82)
    if light:
        gold = _mix(gold, "#000000", 0.80)
        text, surface = _mix(gold, "#000000", 0.70), _mix(panel, "#ffffff", 0.78)
    else:
        text, surface = _mix(gold, "#ffffff", 0.85), panel
    return {
        "gold": gold, "gold_text": text, "surface": surface,
        "warn": _mix("#d08a2c", fg, 0.80), "danger": _mix("#d24f45", fg, 0.82),
    }


def test_the_tokens_are_the_ones_measured_here():
    assert "--ck-gold: color-mix(in oklab, #e6c229 82%, var(--fg));" in CSS
    assert "--ck-gold-text: color-mix(in oklab, var(--ck-gold) 85%, #fff);" in CSS
    assert "--ck-gold: color-mix(in oklab, color-mix(in oklab, #e6c229 82%, var(--fg)) 80%, #000);" in CSS
    assert "--ck-gold-text: color-mix(in oklab, var(--ck-gold) 70%, #000);" in CSS
    assert "--ck-warn: color-mix(in oklab, #d08a2c 80%, var(--fg));" in CSS
    assert "--ck-danger: color-mix(in oklab, #d24f45 82%, var(--fg));" in CSS


def test_medium_wears_gold_not_the_accent():
    card = _rule('html.cockpit .bd-card[data-priority="medium"]')
    chip = _rule("html.cockpit .bd-pri.is-medium")
    drawer = _rule('html.cockpit .bd-drawer[data-priority="medium"]::before')
    for decls in (card, chip, drawer):
        assert "--ck-gold" in decls
        assert "accent" not in decls
    assert "color: var(--ck-gold-text)" in chip


def test_gold_stands_apart_and_reads_on_every_palette():
    palettes = cc.themes()
    assert len(palettes) >= 16
    for name, pal in palettes.items():
        t = _tokens(pal)
        gold = _hue(t["gold"])
        assert abs(gold - _hue(t["warn"])) >= 20, name
        assert abs(gold - _hue(t["danger"])) >= 50, name
        assert cc.contrast(t["gold_text"], t["surface"]) >= 4.5, name
        assert cc.contrast(t["gold"], t["surface"]) >= 3.0, name


def test_an_urgent_card_glows_round_its_border_and_keeps_it():
    rest = _rule('html.cockpit .bd-card[data-priority="urgent"]')
    assert "--bd-urgent-glow:" in rest and "0 0 0 1px" in rest and "--ck-danger" in rest
    assert "border-color:" in rest and "var(--bd-urgent-glow)" in rest
    for state in (":hover", ".is-open"):
        assert "var(--bd-urgent-glow)" in _rule(f'html.cockpit .bd-card[data-priority="urgent"]{state}')
    # faint: the glow is a soft wash of the red, never the full colour
    pcts = [int(p) for p in re.findall(r"var\(--ck-danger\) (\d+)%", rest)]
    assert pcts and max(pcts) <= 45
