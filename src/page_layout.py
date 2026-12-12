# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2558` · How a written document is laid out on paper.

Team collaboration plan, phase 6b (the owner, 2026-12-11: *"A user (or group)
should be able to create templates as well for themselves or their group, or
organization to use as a whole… Be it invoice templates, letterheads etc.."*).
A letterhead or an invoice needs what the editor had no word for: a page
header and footer (a different one on the first page), the paper, its
margins and which way round it is, and page numbers. Word export took the
paper from the locale, fixed the margins at an inch and wrote no header,
footer or page number; *Print as PDF* had a fixed 14 mm margin and nothing
else.

A layout is a small dict, stored as JSON on a document and on a template
(`documents.layout`, `document_templates.layout`), and read by both exports
(`static/js/pageLayout.js` draws the print page, `static/js/mdDocx.js` the
Word sections). No layout is the old behaviour: the paper from the locale,
the old margins, nothing in the header or footer.

    {"size": "letter" | "a4" | "legal",
     "orientation": "portrait" | "landscape",
     "margins": {"top": mm, "right": mm, "bottom": mm, "left": mm},
     "header": markdown, "footer": markdown,
     "different_first": bool, "first_header": markdown, "first_footer": markdown,
     "page_numbers": "none" | "n" | "n_of_m",
     "number_at": "header-left" | ... | "footer-right",
     "style": {"font": name, "heading_font": name, "color": "#rrggbb",
               "accent": "#rrggbb"}}            # `B2559`: a brand kit's look

`style` is there only when something in it is set. A template published to a
group or to everyone can lock parts of the page (`PARTS`): its header, its
footer, and the rest of the layout. A copy keeps a locked part as the
template has it (`locked_changes`).

A header or footer is a few lines of Markdown: words, `{{Field}}`s a template
fills, a picture such as a logo. Pure: no I/O, no app imports.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Optional

SIZES = ("letter", "a4", "legal")
ORIENTATIONS = ("portrait", "landscape")
PAGE_NUMBERS = ("none", "n", "n_of_m")
PLACES = ("header-left", "header-center", "header-right", "footer-left", "footer-center", "footer-right")
REGIONS = ("header", "footer", "first_header", "first_footer")
MARGIN_MIN, MARGIN_MAX = 5, 60          # millimetres
MAX_REGION = 2000                       # characters of Markdown in one header or footer
DEFAULT_MARGIN = 25                     # an inch, near enough, as Word export always used
#: `B2559`. The parts of a page a published template can lock.
PARTS = ("header", "footer", "layout")
_PART_KEYS = {"header": ("header", "first_header"), "footer": ("footer", "first_footer")}
_FONT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 \-]{0,59}$")
_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
STYLE_KEYS = ("font", "heading_font", "color", "accent")


class LayoutError(ValueError):
    """A layout that cannot be kept, said in words a writer reads."""


def _choice(raw: Any, allowed, default: str, what: str) -> str:
    if raw in (None, ""):
        return default
    value = str(raw).strip().lower()
    if value not in allowed:
        raise LayoutError(f"{what} is one of: {', '.join(allowed)}.")
    return value


def _margin(raw: Any, side: str) -> int:
    if raw in (None, ""):
        return DEFAULT_MARGIN
    try:
        value = round(float(raw))
    except (TypeError, ValueError):
        raise LayoutError(f"The {side} margin is a number of millimetres.")
    if not MARGIN_MIN <= value <= MARGIN_MAX:
        raise LayoutError(f"Keep the {side} margin between {MARGIN_MIN} and {MARGIN_MAX} mm.")
    return value


def _region(raw: Any, name: str) -> str:
    if raw in (None, ""):
        return ""
    if not isinstance(raw, str):
        raise LayoutError(f"The {name.replace('_', ' ')} is text.")
    text = raw.replace("\r\n", "\n").strip("\n")
    if len(text) > MAX_REGION:
        raise LayoutError(f"Keep the {name.replace('_', ' ')} to {MAX_REGION} characters.")
    return text


def clean_style(raw: Any) -> Dict[str, str]:
    """`B2559`. A look for the page: two font names and two colours, each
    optional. A font is a family name (letters, digits, spaces, hyphens), a
    colour is `#rrggbb`; anything else is refused, as it goes into CSS."""
    if raw in (None, "", {}):
        return {}
    if not isinstance(raw, dict):
        raise LayoutError("The look of the page could not be read.")
    out: Dict[str, str] = {}
    for key in ("font", "heading_font"):
        value = " ".join(str(raw.get(key) or "").split())
        if value:
            if not _FONT.match(value):
                raise LayoutError("A font is named in letters, digits, spaces and hyphens, up to 60.")
            out[key] = value
    for key in ("color", "accent"):
        value = str(raw.get(key) or "").strip()
        if value:
            if not _COLOR.match(value):
                raise LayoutError("A colour is written as #rrggbb.")
            out[key] = value.lower()
    return out


def clean(raw: Any) -> Optional[Dict[str, Any]]:
    """A layout checked and filled in, or None for no layout at all. Raises
    `LayoutError` for anything a page cannot be."""
    if raw in (None, "", {}):
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise LayoutError("The page setup could not be read.")
    if not isinstance(raw, dict):
        raise LayoutError("The page setup could not be read.")
    margins = raw.get("margins") if isinstance(raw.get("margins"), dict) else {}
    out: Dict[str, Any] = {
        "size": _choice(raw.get("size"), SIZES, "", "The paper"),   # "" is the locale's paper
        "orientation": _choice(raw.get("orientation"), ORIENTATIONS, "portrait", "Which way round the page is"),
        "margins": {side: _margin(margins.get(side), side) for side in ("top", "right", "bottom", "left")},
        "different_first": bool(raw.get("different_first")),
        "page_numbers": _choice(raw.get("page_numbers"), PAGE_NUMBERS, "none", "Page numbers"),
        "number_at": _choice(raw.get("number_at"), PLACES, "footer-center", "Where the page number goes"),
    }
    for name in REGIONS:
        out[name] = _region(raw.get(name), name)
    if not out["different_first"]:
        out["first_header"] = out["first_footer"] = ""
    style = clean_style(raw.get("style"))
    if style:
        out["style"] = style
    return out


def clean_parts(raw: Any) -> List[str]:
    """`B2559`. Which parts a template locks, in `PARTS` order."""
    if raw in (None, "", []):
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return []
    if not isinstance(raw, (list, tuple)):
        raise LayoutError("Name the parts of the page to lock.")
    wanted = {str(p).strip().lower() for p in raw}
    unknown = wanted - set(PARTS)
    if unknown:
        raise LayoutError(f"A part of the page is one of: {', '.join(PARTS)}.")
    return [p for p in PARTS if p in wanted]


def _part(layout: Optional[Dict[str, Any]], part: str) -> Dict[str, Any]:
    """The slice of a layout one part covers; no layout is the defaults'."""
    whole = layout or clean({"size": ""}) or {}
    if part in _PART_KEYS:
        return {k: whole.get(k) or "" for k in _PART_KEYS[part]}
    taken = {k for keys in _PART_KEYS.values() for k in keys}
    return {k: v for k, v in whole.items() if k not in taken and not (k == "style" and not v)}


def locked_changes(old: Optional[Dict[str, Any]], new: Optional[Dict[str, Any]],
                   parts: Iterable[str]) -> List[str]:
    """The locked parts `new` would change, in `PARTS` order."""
    return [p for p in PARTS if p in set(parts or ()) and _part(old, p) != _part(new, p)]


def dumps(layout: Optional[Dict[str, Any]]) -> Optional[str]:
    return json.dumps(layout, sort_keys=True) if layout else None


def loads(stored: Optional[str]) -> Optional[Dict[str, Any]]:
    """A stored layout, or None. A row a later version cannot read is no
    layout rather than an error: the document still opens."""
    if not stored:
        return None
    try:
        return clean(stored)
    except LayoutError:
        return None


def regions(layout: Optional[Dict[str, Any]]) -> List[str]:
    """The header and footer texts, for whatever reads a document's words as
    a whole: template fields, upload references."""
    if not layout:
        return []
    return [layout.get(name) or "" for name in REGIONS if layout.get(name)]


def map_regions(layout: Optional[Dict[str, Any]], fn) -> Optional[Dict[str, Any]]:
    """The layout with `fn` applied to each header and footer, e.g. a
    template's fields filled in."""
    if not layout:
        return None
    out = dict(layout)
    for name in REGIONS:
        if out.get(name):
            out[name] = fn(out[name])
    return out
