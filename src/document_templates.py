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
    never asked for and never typed over: the kit is the one source;
  * `B2560`: typed and required fields, `{{seq:invoice}}` numbers, the
    writer's own `{{me.name}}`, a signature line, line items and worked-out
    totals, each read in `src/template_fields.py`.

The same name twice is one field, asked once and filled everywhere. A field
inside a fenced code block is code (Jinja, Handlebars and Mustache all use
`{{ }}`), so it is left as written.

Pure: no I/O, no app imports. The routes in
`routes/document/document_template_routes.py` read and write the rows.
"""
from __future__ import annotations

import re
from decimal import Decimal
from typing import Any, Dict, List, Optional

from src import template_fields as tf

MAX_NAME = 80
MAX_DESCRIPTION = 200
MAX_CONTENT = 500_000
MAX_FIELDS = 60
MAX_VALUE = 20_000

# The field's name: anything but braces, a bar or a line break, 1-60
# characters. Its default: anything but braces or a line break.
FIELD = re.compile(r"\{\{\s*([^{}|\n]{1,60}?)\s*(?:\|([^{}\n]{0,200}))?\}\}")
# `B2560`. Any `{{…}}` on one line; `tf.parse` says what, if anything, it is.
TOKEN = re.compile(r"\{\{([^{}\n]{1,400}?)\}\}")
BUILT_IN = {"today", "brand.logo", "brand.name", "brand.address", *tf.ME, *tf.ALIASES}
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


def _tokens(text: str, *, strict: bool = False):
    """Each field in `text` outside code, as `(match, spec)`. A `{{…}}` whose
    type is written wrong is a plain field, as it was before types, unless
    `strict` (a template being saved), which says what is wrong."""
    spans = _code_spans(text)
    for m in TOKEN.finditer(text):
        if any(m.start() in r for r in spans):
            continue
        try:
            spec = tf.parse(m.group(1), FIELD)
        except tf.FieldError as e:
            if strict:
                raise TemplateError(str(e)) from None
            plain = FIELD.fullmatch(m.group(0))
            spec = tf.Spec("field", " ".join(plain.group(1).split()), default=(plain.group(2) or "").strip()) \
                if plain else None
        if spec is not None:
            yield m, spec


def _built_in(spec: tf.Spec) -> bool:
    return spec.kind != "field" or spec.type == "signature" or _key(spec.name) in BUILT_IN


def _specs(texts: List[str], *, strict: bool = False) -> Dict[str, Dict[str, Any]]:
    """Every field of `texts` by its key, in the order they first appear,
    with what it is: `{name, default, built_in, type, required, choices,
    currency, rows, formula, series}`. `rows` names the line items a field
    is a column of (`B2560`)."""
    found: List[tuple] = []
    for text in texts:
        for m, spec in _tokens(text or "", strict=strict):
            found.append((text, m, spec))
    contacts = {_key(s.name) for _, _, s in found if s.type == "contact"}
    groups = set()
    for text, m, spec in found:
        g = tf.group_of(spec.name)
        if g and g not in contacts and tf.on_table_row(text, m.start()):
            groups.add(g)
    seen: Dict[str, Dict[str, Any]] = {}
    for text, m, spec in found:
        k = _key(spec.name)
        g = tf.group_of(spec.name)
        rows = g if g in groups else None
        if rows and not tf.on_table_row(text, m.start()):
            raise TemplateError(f"{{{{{spec.name}}}}} is a line item's: put it in its table row, "
                                f"or add it up with sum({spec.name}).")
        if k in seen:
            have = seen[k]
            if spec.default and not have["default"]:
                have["default"] = spec.default
            have["required"] = have["required"] or spec.required
            if spec.type != "text" and have["type"] in ("text",) and have["kind"] == "field":
                have.update(type=spec.type, choices=spec.choices, currency=spec.currency)
            elif strict and spec.type not in ("text", have["type"]):
                raise TemplateError(f"{{{{{spec.name}}}}} is a {have['type']} in one place and a "
                                    f"{spec.type} in another.")
            continue
        if len([f for f in seen.values() if not f["built_in"]]) >= MAX_FIELDS and not _built_in(spec):
            raise TemplateError(f"A template can have up to {MAX_FIELDS} different fields.")
        seen[k] = {"name": spec.name, "default": spec.default, "built_in": _built_in(spec),
                   "type": spec.type, "kind": spec.kind, "required": spec.required,
                   "choices": list(spec.choices), "currency": spec.currency, "rows": rows,
                   "formula": spec.formula, "series": spec.series}
    codes = {f["currency"] for f in seen.values() if f["currency"]}
    if len(codes) > 1:
        if strict:
            raise TemplateError("A template's money is in one currency: it names " + ", ".join(sorted(codes)) + ".")
    code = sorted(codes)[0] if codes else ""
    for f in seen.values():
        if f["type"] == "currency":
            f["currency"] = code
    _check_sums(seen, strict=strict)
    return seen


def _check_sums(seen: Dict[str, Dict[str, Any]], *, strict: bool) -> None:
    """Each worked-out field names fields that hold numbers, and none works
    itself out from itself; one that does is a currency where it adds up
    money."""
    formulas = {k: tf.Formula(f["formula"]) for k, f in seen.items() if f["kind"] == "computed"}

    wrong: List[str] = []

    def refuse(sentence: str):
        if strict:
            raise TemplateError(sentence)
        wrong.append(k)

    for k, formula in formulas.items():
        f = seen[k]
        for name in formula.names:
            other = seen.get(name)
            if other is None or not (other["type"] in tf.NUMERIC or other["kind"] == "computed"):
                refuse(f"{{{{{f['name']} = …}}}} uses “{name}”, which is no number or currency field in the template.")
            elif other["rows"] and other["rows"] != f["rows"]:
                refuse(f"{{{{{f['name']} = …}}}} uses the line item {other['name']}: add it up with sum({other['name']}).")
        for name in formula.sums:
            other = seen.get(name)
            if other is None or not other["rows"]:
                refuse(f"sum({name}) in {{{{{f['name']} = …}}}} adds up a line item's field, like sum(Items.Amount).")
            elif not (other["type"] in tf.NUMERIC or other["kind"] == "computed"):
                refuse(f"sum({name}) in {{{{{f['name']} = …}}}} adds up {name}, which is no number or currency field.")
    if wrong:
        # A template kept before sums (`{{x=y}}`): what does not add up is a
        # plain field again, asked for as it was.
        for k in set(wrong):
            seen[k].update(kind="field", type="text", built_in=False, formula="",
                           name=f"{seen[k]['name']}={formulas[k].text}")
        return _check_sums(seen, strict=strict)
    # A circle, and which worked-out fields are money.
    state: Dict[str, int] = {}
    money: Dict[str, bool] = {}

    def visit(k: str) -> bool:
        if state.get(k) == 2:
            return money[k]
        if state.get(k) == 1:
            raise _Circle(k)
        state[k] = 1
        formula = formulas[k]
        is_money = False
        for name in list(formula.names) + list(formula.sums):
            other = seen.get(name)
            if other is None:
                continue
            if other["kind"] == "computed":
                is_money = visit(name) or is_money
            elif other["type"] == "currency":
                is_money = True
        state[k], money[k] = 2, is_money
        return is_money

    code = next((f["currency"] for f in seen.values() if f["type"] == "currency"), "")
    for k in list(formulas):
        try:
            is_money = visit(k)
        except _Circle as circle:
            if strict:
                raise TemplateError(f"{{{{{seen[circle.key]['name']} = …}}}} works itself out "
                                    "from itself.") from None
            # A template kept before sums (`{{a=a}}`): its circle is a plain
            # field again, asked for as it was.
            seen[circle.key].update(kind="field", type="text", built_in=False, formula="",
                                    name=f"{seen[circle.key]['name']}={formulas[circle.key].text}")
            return _check_sums(seen, strict=strict)
        if is_money:
            seen[k]["type"], seen[k]["currency"] = "currency", code


class _Circle(Exception):
    def __init__(self, key: str):
        super().__init__(key)
        self.key = key


def fields_in(content: str) -> List[Dict[str, object]]:
    """The fields of a template, in the order they first appear:
    `{name, default, built_in, …}`. The first default given for a name wins.
    A built-in field (`{{today}}`, the brand kit's, the writer's own, a
    number, a signature line, a worked-out sum) is never asked for."""
    return list(_specs([content or ""]).values())


class Filled:
    """What every field of a template fills with (`B2560`): `plain` by key,
    `rows` by line item (one dict per row), the numbers given, the
    worked-out values for a preview."""

    def __init__(self, specs, plain, rows, numbers, year, shown):
        self.specs, self.plain, self.rows = specs, plain, rows
        self.numbers, self.year, self.shown = numbers, year, shown

    def computed(self) -> Dict[str, str]:
        return {f["name"]: self.plain.get(k, "") for k, f in self.specs.items()
                if f["kind"] == "computed" and not f["rows"]}

    def row_values(self) -> Dict[str, List[Dict[str, str]]]:
        out: Dict[str, List[Dict[str, str]]] = {}
        for g, rows in self.rows.items():
            names = {k: f["name"] for k, f in self.specs.items() if f["rows"] == g and f["kind"] == "computed"}
            out[g] = [{names[k]: row["text"].get(k, "") for k in names} for row in rows]
        return out


def resolve(texts: List[str], values: Dict[str, str], *, today: str = "",
            built: Optional[Dict[str, str]] = None, rows: Optional[Dict[str, List[Dict[str, str]]]] = None,
            shown: Optional[Dict[str, str]] = None, numbers: Optional[Dict[str, int]] = None,
            year: int = 2000, check_required: bool = True) -> Filled:
    """Work out what each field of `texts` fills with: the writer's
    `values` (and `rows`, one dict per line item), else the field's default;
    `{{today}}` from `today`, the brand kit's and the writer's own from
    `built`, numbered series from `numbers`. A typed field is checked; a
    required one left blank is refused."""
    specs = _specs(texts)
    given = {_key(k): str(v) for k, v in (values or {}).items() if isinstance(k, str)}
    for v in given.values():
        if len(v) > MAX_VALUE:
            raise TemplateError("One of the answers is too long.")
    said = {_key(k): " ".join(str(v).split())[:60] for k, v in (shown or {}).items() if isinstance(k, str)}
    built = {_key(k): str(v) for k, v in (built or {}).items()}
    plain: Dict[str, str] = {}
    nums: Dict[str, Optional[Decimal]] = {}
    try:
        for k, f in specs.items():
            if f["rows"] or f["kind"] != "field":
                continue
            if k == "today":
                plain[k] = given.get(k) or today
            elif k in BUILT_IN and k not in _TYPED_OVER:
                src = tf.ALIASES.get(k, k)
                plain[k] = built.get(src) or f["default"]
            elif f["type"] == "signature":
                plain[k] = tf.signature_line(f["name"])
            else:
                asked = _key(f["name"])   # a kept `{{x=y}}` is asked for as "x=y"
                plain[k], nums[k] = _one(f, given.get(asked, given.get(k, "")), said.get(asked), check_required)
        line_rows = _rows(specs, rows, given, said, check_required)
        _work_out(specs, plain, nums, line_rows)
    except tf.FieldError as e:
        raise TemplateError(str(e)) from None
    return Filled(specs, plain, line_rows, dict(numbers or {}), year, said)


def _one(f: Dict[str, Any], raw: str, said: Optional[str], check_required: bool):
    """One typed field's words and, for a number or money, its value."""
    label = f["name"]
    raw = raw if str(raw).strip() else f["default"]
    if not str(raw).strip():
        if f["required"] and check_required:
            raise tf.FieldError(f"Fill in {label}: it's required.")
        return "", None
    kind = f["type"]
    if kind in tf.NUMERIC:
        value = tf.read_number(raw, label)
        text = tf.money(value, f["currency"]) if kind == "currency" else tf.number(value)
        return text, value
    if kind == "date":
        day = tf.read_date(raw, label)
        return (said if said and str(day.year) in said else day.isoformat()), None
    if kind == "choice":
        pick = next((c for c in f["choices"] if _key(c) == _key(raw)), None)
        if pick is None:
            raise tf.FieldError(f"{label} is one of: {', '.join(f['choices'])}.")
        return pick, None
    return str(raw), None


def _rows(specs, rows, given, said, check_required) -> Dict[str, List[Dict[str, Any]]]:
    """Each line item's rows, checked as fields are. With no rows sent for a
    line item, its one row takes the plain answers (as before line items)."""
    groups = sorted({f["rows"] for f in specs.values() if f["rows"]})
    sent = {_key(k): v for k, v in (rows or {}).items() if isinstance(k, str)}
    out: Dict[str, List[Dict[str, Any]]] = {}
    for g in groups:
        raw = sent.get(g)
        if raw is None:
            raw = [{k: v for k, v in given.items() if specs.get(k, {}).get("rows") == g}]
        if not isinstance(raw, list):
            raise tf.FieldError("Line items come as a list of rows.")
        if len(raw) > tf.MAX_ROWS:
            raise tf.FieldError(f"A table takes up to {tf.MAX_ROWS} line items.")
        made = []
        for row in raw:
            row = {_key(k): str(v) for k, v in (row or {}).items() if isinstance(k, str)}                 if isinstance(row, dict) else {}
            if not any(v.strip() for v in row.values()) and len(raw) > 1:
                continue            # an empty row the writer added and left
            texts, values = {}, {}
            for k, f in specs.items():
                if f["rows"] != g or f["kind"] != "field":
                    continue
                if len(row.get(k, "")) > MAX_VALUE:
                    raise tf.FieldError("One of the answers is too long.")
                texts[k], values[k] = _one(f, row.get(k, ""), None, check_required)
            made.append({"text": texts, "value": values})
        out[g] = made
    return out


def _work_out(specs, plain, nums, line_rows) -> None:
    """Every worked-out field: a line item's in each row, then the totals."""
    def zero(v):
        return v if v is not None else Decimal(0)

    def rounded(k, value):
        f = specs[k]
        if f["type"] == "currency":
            return value.quantize(Decimal(1).scaleb(-tf.places_of(f["currency"])))
        return value

    def show(k, value):
        f = specs[k]
        return tf.money(value, f["currency"]) if f["type"] == "currency" else tf.number(value)

    for g, rows in line_rows.items():
        mine = [k for k, f in specs.items() if f["rows"] == g and f["kind"] == "computed"]
        for row in rows:
            done: Dict[str, Decimal] = {}

            def look(name, row=row, done=done, mine=mine):
                if name in row["value"]:
                    return zero(row["value"][name])
                if name in mine:
                    return cell(name)
                return zero(nums.get(name))

            def cell(k, row=row, done=done):
                if k not in done:
                    done[k] = rounded(k, tf.Formula(specs[k]["formula"]).run(look, lambda n: Decimal(0)))
                return done[k]

            for k in mine:
                row["value"][k] = cell(k)
                row["text"][k] = show(k, row["value"][k])

    totals: Dict[str, Decimal] = {}

    def total(name):
        g = specs.get(name, {}).get("rows")
        return sum((zero(r["value"].get(name)) for r in line_rows.get(g, [])), Decimal(0))

    def look(name):
        f = specs.get(name)
        if f is not None and f["kind"] == "computed" and not f["rows"]:
            return worked(name)
        return zero(nums.get(name))

    def worked(k):
        if k not in totals:
            totals[k] = rounded(k, tf.Formula(specs[k]["formula"]).run(look, total))
        return totals[k]

    for k, f in specs.items():
        if f["kind"] == "computed" and not f["rows"]:
            plain[k] = show(k, worked(k))


def render(text: str, filled: Filled) -> str:
    """`text` with every field filled from `filled`; a line item's table row
    once for each of its rows, and not at all with none."""
    text = text or ""
    tokens = list(_tokens(text))
    if not tokens:
        return text
    out: List[str] = []
    last = 0
    by_line: Dict[int, List[tuple]] = {}
    for m, spec in tokens:
        by_line.setdefault(text.rfind("\n", 0, m.start()) + 1, []).append((m, spec))
    for start in sorted(by_line):
        items = by_line[start]
        end = text.find("\n", start)
        end = len(text) if end == -1 else end
        group = next((filled.specs.get(_key(s.name), {}).get("rows") for _, s in items
                      if filled.specs.get(_key(s.name), {}).get("rows")), None)
        out.append(text[last:start])
        if group:
            lines = [_fill_line(text, start, end, items, filled, row) for row in filled.rows.get(group, [])]
            if lines:
                out.append("\n".join(lines))
            else:
                end = min(len(text), end + 1)     # the row's line break goes with it
        else:
            out.append(_fill_line(text, start, end, items, filled, None))
        last = end
    out.append(text[last:])
    return "".join(out)


def _fill_line(text, start, end, items, filled, row) -> str:
    parts: List[str] = []
    at = start
    for m, spec in items:
        parts.append(text[at:m.start()])
        k = _key(spec.name)
        if spec.kind == "seq":
            n = filled.numbers.get(spec.series)
            parts.append(tf.numbered(n, spec.shape, filled.year) if n else "")
        elif row is not None and k in row["text"]:
            parts.append(row["text"][k])
        else:
            parts.append(filled.plain.get(k, ""))
        at = m.end()
    parts.append(text[at:end])
    return "".join(parts)


def series_in(texts: List[str]) -> List[str]:
    """The numbered series a template draws from (`{{seq:invoice}}`)."""
    out: List[str] = []
    for text in texts:
        for _, spec in _tokens(text or ""):
            if spec.kind == "seq" and spec.series not in out:
                out.append(spec.series)
    return out


def numbers_given(texts: List[str], filled: Filled) -> Dict[str, str]:
    """Each series' number as the template first writes it (`INV-2026-0042`)."""
    out: Dict[str, str] = {}
    for text in texts:
        for _, spec in _tokens(text or ""):
            n = filled.numbers.get(spec.series)
            if spec.kind == "seq" and n and spec.series not in out:
                out[spec.series] = tf.numbered(n, spec.shape, filled.year)
    return out


def fill(content: str, values: Dict[str, str], *, today: str = "",
         built: Optional[Dict[str, str]] = None, **more: Any) -> str:
    """The template's text with every field filled: the writer's words, else
    the field's default, else nothing. `{{today}}` takes `today`; a brand
    field takes `built` (`B2559`), else its default. `more` is `resolve`'s
    (`B2560`)."""
    return render(content or "", resolve([content or ""], values, today=today, built=built, **more))


def title_for(name: str, content: str, values: Dict[str, str], *, today: str = "",
              built: Optional[Dict[str, str]] = None, filled: Optional[Filled] = None) -> str:
    """The new document's title: what was typed for a `Title` field, else the
    template's name, filled the same way (a name may hold fields too)."""
    for k, v in (values or {}).items():
        if isinstance(k, str) and _key(k) == "title" and str(v).strip():
            return " ".join(str(v).split())[:200]
    words = render(name, filled) if filled is not None else fill(name, values, today=today, built=built)
    return " ".join(words.split())[:200] or "Untitled"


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
    specs = _specs([content], strict=True)   # raises on too many fields or a field written wrong
    if specs:
        resolve([content], {}, check_required=False)   # every sum works out
    return content


def same_name(a: str, b: str) -> bool:
    """Whether two names are the same template's, ignoring case and spacing."""
    return _key(a) == _key(b)
