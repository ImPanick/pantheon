# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2485` — document templates: write a document once, start others from it.

The owner, 2026-12-09: *"a user creates an initial template, and then that
template can be saved and reused in the future infinitely."*

A template is a document's text with fields in it:

  * `{{Client name}}` — a field; each new copy asks for its words;
  * `{{Due date|in 30 days}}` — a field with the words it takes when left
    blank;
  * `{{today}}` — filled with the writer's own date, never asked for;
  * `{{brand.logo}}`, `{{brand.name}}`, `{{brand.address}}` (`B2559`) —
    filled from the brand kit the copy is made with (`src/brand_kits.py`),
    never asked for and never typed over: the kit is the one source.

The same name twice is one field, asked once and filled everywhere. A field
inside a fenced code block is code (Jinja, Handlebars and Mustache all use
`{{ }}`), so it is left as written.

Pure: no I/O, no app imports. The routes in
`routes/document/document_template_routes.py` read and write the rows.
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional

MAX_NAME = 80
MAX_DESCRIPTION = 200
MAX_CONTENT = 500_000
MAX_FIELDS = 60
MAX_VALUE = 20_000

# The field's name: anything but braces, a bar or a line break, 1-60
# characters. Its default: anything but braces or a line break.
FIELD = re.compile(r"\{\{\s*([^{}|\n]{1,60}?)\s*(?:\|([^{}\n]{0,200}))?\}\}")
BUILT_IN = {"today", "brand.logo", "brand.name", "brand.address"}
#: The built-in fields a writer's answer may stand in for. A brand field takes
#: only the kit's words, so a copy of a group's letterhead keeps its branding.
_TYPED_OVER = {"today"}
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


class TemplateError(ValueError):
    """A template request that cannot go ahead, said in words a writer reads."""


def _key(name: str) -> str:
    return " ".join(name.split()).lower()


def _code_spans(text: str) -> List[range]:
    """Where the fenced code blocks are, as character ranges."""
    spans: List[range] = []
    at = 0
    open_at: Optional[int] = None
    marker = ""
    for line in text.splitlines(keepends=True):
        m = _FENCE.match(line)
        if m:
            if open_at is None:
                open_at, marker = at, m.group(1)[0] * 3
            elif m.group(1).startswith(marker):
                spans.append(range(open_at, at + len(line)))
                open_at = None
        at += len(line)
    if open_at is not None:
        spans.append(range(open_at, len(text)))
    return spans


def _matches(text: str):
    spans = _code_spans(text)
    for m in FIELD.finditer(text):
        if any(m.start() in r for r in spans):
            continue
        yield m


def fields_in(content: str) -> List[Dict[str, object]]:
    """The fields a new copy asks for, in the order they first appear:
    `{name, default, built_in}`. The first default given for a name wins."""
    seen: Dict[str, Dict[str, object]] = {}
    for m in _matches(content or ""):
        name = " ".join(m.group(1).split())
        key = _key(name)
        default = (m.group(2) or "").strip()
        if key in seen:
            if default and not seen[key]["default"]:
                seen[key]["default"] = default
            continue
        if len(seen) >= MAX_FIELDS:
            raise TemplateError(f"A template can have up to {MAX_FIELDS} different fields.")
        seen[key] = {"name": name, "default": default, "built_in": key in BUILT_IN}
    return list(seen.values())


def fill(content: str, values: Dict[str, str], *, today: str = "",
         built: Optional[Dict[str, str]] = None) -> str:
    """The template's text with every field filled: the writer's words, else
    the field's default, else nothing. `{{today}}` takes `today`; a brand
    field takes `built` (`B2559`), else its default."""
    given = {_key(k): str(v) for k, v in (values or {}).items() if isinstance(k, str)}
    for k, v in given.items():
        if len(v) > MAX_VALUE:
            raise TemplateError("One of the answers is too long.")
    defaults = {_key(f["name"]): f["default"] for f in fields_in(content)}
    text = content or ""
    out: List[str] = []
    last = 0
    for m in _matches(text):
        key = _key(m.group(1))
        if key == "today" and not given.get(key):
            word = today
        elif key in BUILT_IN and key not in _TYPED_OVER:
            word = str((built or {}).get(key) or defaults.get(key, "") or "")
        else:
            word = given.get(key, "") or str(defaults.get(key, "") or "")
        out.append(text[last:m.start()])
        out.append(word)
        last = m.end()
    out.append(text[last:])
    return "".join(out)


def title_for(name: str, content: str, values: Dict[str, str], *, today: str = "",
              built: Optional[Dict[str, str]] = None) -> str:
    """The new document's title: what was typed for a `Title` field, else the
    template's name, filled the same way (a name may hold fields too)."""
    for k, v in (values or {}).items():
        if isinstance(k, str) and _key(k) == "title" and str(v).strip():
            return " ".join(str(v).split())[:200]
    return " ".join(fill(name, values, today=today, built=built).split())[:200] or "Untitled"


def clean_name(name: object) -> str:
    """A template's name, checked: one line, 1 to 80 characters."""
    text = " ".join(str(name or "").split())
    if not text:
        raise TemplateError("Give the template a name.")
    if len(text) > MAX_NAME:
        raise TemplateError(f"Keep the name to {MAX_NAME} characters.")
    return text


def clean_description(text: object) -> str:
    return " ".join(str(text or "").split())[:MAX_DESCRIPTION]


def clean_content(content: object) -> str:
    if not isinstance(content, str):
        raise TemplateError("The template has no text.")
    if not content.strip():
        raise TemplateError("Write the template first: it has no text yet.")
    if len(content) > MAX_CONTENT:
        raise TemplateError("That document is too long to keep as a template.")
    fields_in(content)   # raises when there are too many fields
    return content


def same_name(a: str, b: str) -> bool:
    """Whether two names are the same template's, ignoring case and spacing."""
    return _key(a) == _key(b)
