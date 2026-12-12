# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2560` — what a template field is and what it fills with: typed fields,
numbering, line items and totals.

Team collaboration plan, phase 6b, part 3 (the owner, 2026-12-11: *"A user
(or group) should be able to create templates as well for themselves or
their group, or organization to use as a whole… Be it invoice templates,
letterheads etc.."*). Until now every field was plain text. A field can now
say what it takes, before a colon:

  * `{{date: Due date}}`, `{{number: Hours}}`, `{{currency: Rate}}` or
    `{{currency(EUR): Rate}}`, `{{choice(Net 15, Net 30): Terms}}`,
    `{{person: Prepared for}}` (someone in the people directory) and
    `{{contact: Client}}` (someone in Contacts, whose `{{Client.address}}`,
    `{{Client.email}}` and `{{Client.phone}}` fill from the pick);
  * a name ending in `*` must be filled: `{{Client name*}}`;
  * `{{seq:invoice}}` or `{{seq:invoice|INV-YYYY-####}}` is the next number
    of a series that never repeats or goes back (`src/template_numbers.py`
    keeps the series and logs each number given);
  * `{{me.name}}`, `{{me.title}}`, `{{me.email}}`, `{{me.department}}` are
    the writer's own profile; `{{group.name}}` and `{{group.address}}` are the
    brand kit's `{{brand.name}}` and `{{brand.address}}`;
  * `{{signature: Client}}` is a labelled line to sign on: signing stays with
    the person, so it is never filled;
  * a table row whose fields are named `Items.Something` is a line item: the
    copy has one row per item given. `{{Items.Amount = Items.Qty * Items.Rate}}`
    works a row's sum out, and `{{Subtotal = sum(Items.Amount)}}`,
    `{{Tax = Subtotal * 8%}}`, `{{Total = Subtotal + Tax}}` work out totals.

A sum is read by a parser of its own (numbers, field names, `+ - * / ( )`,
`%`, `sum`, `round`, `min`, `max`), never by `eval`, and worked in decimal, so
`0.1 + 0.2` is `0.30`. A template's money is in one currency. A row's money
is rounded to the cent before it is added up, as on an invoice.

Pure: no I/O, no app imports. `src/document_templates.py` finds the fields
and fills them through this module.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Dict, List, Optional, Tuple

TYPES = ("text", "date", "number", "currency", "choice", "person", "contact", "signature")
#: Field types that hold a number a sum can use.
NUMERIC = ("number", "currency")
#: The writer's own profile fields a template can name.
ME = ("me.name", "me.title", "me.email", "me.department")
#: `{{group.name}}` is the brand kit's name, `{{group.address}}` its address.
ALIASES = {"group.name": "brand.name", "group.address": "brand.address"}
#: The parts of a contact a template can name after its field.
CONTACT_PARTS = ("address", "email", "phone")
#: A dotted name with one of these in front is never a line item's.
RESERVED = ("brand", "me", "group", "seq")
MAX_ROWS = 200
MAX_CHOICES = 30
MAX_FORMULA = 300
SIGN_LINE = "_" * 30

#: Symbol and decimal places of the currencies people name most; any other
#: three-letter code is written before the amount, as `CHF 12.00`.
CURRENCIES = {
    "USD": ("$", 2), "EUR": ("€", 2), "GBP": ("£", 2), "JPY": ("¥", 0), "CAD": ("CA$", 2),
    "AUD": ("A$", 2), "NZD": ("NZ$", 2), "INR": ("₹", 2), "CNY": ("CN¥", 2), "KRW": ("₩", 0),
    "MXN": ("MX$", 2), "BRL": ("R$", 2),
}

_TYPED = re.compile(r"^(date|number|currency|choice|person|contact|signature)\s*(?:\(([^()]{0,400})\))?\s*:\s*(.+)$",
                    re.IGNORECASE | re.DOTALL)
_SEQ = re.compile(r"^seq\s*:\s*([A-Za-z0-9][A-Za-z0-9 _-]{0,39}?)\s*(?:\|([^|]{0,60}))?$", re.IGNORECASE)
_NAME = re.compile(r"^[^{}|\n=*]{1,60}$")
_TABLE_ROW = re.compile(r" {0,3}\|")


class FieldError(ValueError):
    """A field that cannot be read or filled, said in words a writer reads."""


def key(name: str) -> str:
    return " ".join(str(name).split()).lower()


def group_of(name: str) -> Optional[str]:
    """The line-item group a dotted name belongs to, before its first dot:
    `Items.Qty` is `items`'s. Built-in prefixes belong to none."""
    if "." not in name:
        return None
    head = key(name.split(".", 1)[0])
    if not head or head in RESERVED:
        return None
    return head


def on_table_row(text: str, at: int) -> bool:
    """Whether the character at `at` sits on a Markdown table row."""
    start = text.rfind("\n", 0, at) + 1
    return bool(_TABLE_ROW.match(text, start))


# ── one `{{…}}` ──────────────────────────────────────────────────────────────

@dataclass
class Spec:
    """What one `{{…}}` asks for. `kind` is `field`, `computed` or `seq`."""
    kind: str
    name: str
    default: str = ""
    type: str = "text"
    required: bool = False
    choices: List[str] = field(default_factory=list)
    currency: str = ""
    formula: str = ""
    series: str = ""
    shape: str = ""


def parse(inner: str, plain) -> Optional[Spec]:
    """Read what is between `{{` and `}}`. `plain` is the plain field
    pattern (`src/document_templates.FIELD`); text it would not take, and no
    typed, numbered or worked-out field either, is no field at all."""
    s = inner.strip()
    m = _SEQ.match(s)
    if m:
        series = key(m.group(1)).replace(" ", "-")
        return Spec("seq", f"seq:{series}", series=series, shape=(m.group(2) or "").strip(), type="seq")
    if "=" in s and ("|" not in s or s.index("=") < s.index("|")):
        left, right = s.split("=", 1)
        name = " ".join(left.split())
        if _NAME.match(name) and "|" not in right and right.strip() and len(right) <= MAX_FORMULA:
            try:
                Formula(right)
            except FieldError:
                pass                  # an old template's `{{a=b}}`: a plain field, as it was
            else:
                return Spec("computed", name, formula=right.strip(), type="number")
    m = _TYPED.match(s)
    if m:
        kind, params, rest = m.group(1).lower(), m.group(2), m.group(3)
        base = plain.fullmatch("{{" + rest + "}}")
        if not base:
            return None
        spec = _named(base, kind)
        if kind == "choice":
            spec.choices = _choices(params)
        elif kind == "currency" and params is not None:
            code = params.strip().upper()
            if not re.fullmatch(r"[A-Z]{3}", code):
                raise FieldError(f"A currency is named by its three letters, like USD or EUR: not “{params.strip()}”.")
            spec.currency = code
        elif params is not None:
            raise FieldError(f"{kind.capitalize()} fields take nothing in brackets.")
        return spec
    base = plain.fullmatch("{{" + inner + "}}")
    return _named(base, "text") if base else None


def _named(m, kind: str) -> Spec:
    name = " ".join(m.group(1).split())
    required = name.endswith("*")
    if required:
        name = name[:-1].rstrip()
        if not name:
            raise FieldError("A field needs a name before its *.")
    return Spec("field", name, default=(m.group(2) or "").strip(), type=kind, required=required)


def _choices(params: Optional[str]) -> List[str]:
    out: List[str] = []
    for part in (params or "").split(","):
        word = " ".join(part.split())
        if word and key(word) not in {key(c) for c in out}:
            out.append(word[:80])
    if len(out) < 2:
        raise FieldError("A choice field lists at least two choices, like choice(Paid, Unpaid).")
    if len(out) > MAX_CHOICES:
        raise FieldError(f"A choice field lists up to {MAX_CHOICES} choices.")
    return out


# ── sums ─────────────────────────────────────────────────────────────────────

_FUNCS = ("sum", "round", "min", "max")
_TOKEN = re.compile(r"\s*(?:(\d+(?:\.\d+)?|\.\d+)|([A-Za-z_][A-Za-z0-9_ .]*)|([-+*/(),%]))")


class Formula:
    """A sum, parsed once: `+ - * /`, brackets, `n%`, numbers, field names
    (spaces allowed, `Tax rate`), `sum(Items.Amount)`, `round(x, 2)`,
    `min(…)`, `max(…)`."""

    def __init__(self, text: str):
        self.text = text
        self._toks = self._lex(text)
        self._at = 0
        self.tree = self._expr()
        if self._at != len(self._toks):
            raise FieldError(f"“{text.strip()}” has something after its end.")
        self.names = sorted({n for n in _walk(self.tree, "name")})
        self.sums = sorted({n for n in _walk(self.tree, "sum")})

    @staticmethod
    def _lex(text: str) -> List[Tuple[str, str]]:
        out: List[Tuple[str, str]] = []
        at = 0
        text = text.rstrip()
        while at < len(text):
            m = _TOKEN.match(text, at)
            if not m or m.end() == at:
                raise FieldError(f"“{text.strip()}” is not a sum I can work out.")
            if m.group(1):
                out.append(("num", m.group(1)))
            elif m.group(2):
                word = " ".join(m.group(2).split())
                out.append(("fn" if key(word) in _FUNCS and text[m.end():].lstrip().startswith("(") else "name",
                            word))
            else:
                out.append(("op", m.group(3)))
            at = m.end()
        if not out:
            raise FieldError("A worked-out field needs a sum after its =.")
        return out

    def _peek(self) -> Optional[Tuple[str, str]]:
        return self._toks[self._at] if self._at < len(self._toks) else None

    def _eat(self, value: str) -> bool:
        tok = self._peek()
        if tok and tok[0] == "op" and tok[1] == value:
            self._at += 1
            return True
        return False

    def _expr(self):
        node = self._term()
        while True:
            if self._eat("+"):
                node = ("+", node, self._term())
            elif self._eat("-"):
                node = ("-", node, self._term())
            else:
                return node

    def _term(self):
        node = self._factor()
        while True:
            if self._eat("*"):
                node = ("*", node, self._factor())
            elif self._eat("/"):
                node = ("/", node, self._factor())
            else:
                return node

    def _factor(self):
        if self._eat("-"):
            return ("neg", self._factor())
        if self._eat("+"):
            return self._factor()
        node = self._primary()
        while self._eat("%"):
            node = ("pct", node)
        return node

    def _primary(self):
        tok = self._peek()
        if tok is None:
            raise FieldError(f"“{self.text.strip()}” ends too soon.")
        self._at += 1
        kind, value = tok
        if kind == "num":
            return ("num", Decimal(value))
        if kind == "name":
            return ("name", key(value))
        if kind == "fn":
            fn = key(value)
            if not self._eat("("):
                raise FieldError(f"{fn}( needs its brackets.")
            if fn == "sum":
                inner = self._peek()
                if not inner or inner[0] != "name":
                    raise FieldError("sum( takes one line item's field, like sum(Items.Amount).")
                self._at += 1
                if not self._eat(")"):
                    raise FieldError("sum( takes one field and a closing bracket.")
                return ("sum", key(inner[1]))
            args = [self._expr()]
            while self._eat(","):
                args.append(self._expr())
            if not self._eat(")"):
                raise FieldError(f"{fn}( is missing its closing bracket.")
            if fn == "round" and len(args) > 2:
                raise FieldError("round( takes a number and how many places.")
            return (fn, *args)
        if value == "(":
            node = self._expr()
            if not self._eat(")"):
                raise FieldError(f"“{self.text.strip()}” is missing a closing bracket.")
            return node
        raise FieldError(f"“{self.text.strip()}” is not a sum I can work out.")

    def run(self, look, total) -> Decimal:
        """Work it out. `look(name)` answers a field's number, `total(name)`
        a line item's sum."""
        return _run(self.tree, look, total, self.text)


def _walk(node, kind: str):
    if isinstance(node, tuple):
        if node[0] == kind:
            yield node[1]
        for part in node[1:]:
            yield from _walk(part, kind)


def _run(node, look, total, text: str) -> Decimal:
    op = node[0]
    if op == "num":
        return node[1]
    if op == "name":
        return look(node[1])
    if op == "sum":
        return total(node[1])
    if op == "neg":
        return -_run(node[1], look, total, text)
    if op == "pct":
        return _run(node[1], look, total, text) / Decimal(100)
    if op in ("min", "max"):
        values = [_run(a, look, total, text) for a in node[1:]]
        return min(values) if op == "min" else max(values)
    if op == "round":
        value = _run(node[1], look, total, text)
        places = int(_run(node[2], look, total, text)) if len(node) > 2 else 0
        places = max(0, min(places, 6))
        return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    a, b = _run(node[1], look, total, text), _run(node[2], look, total, text)
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if b == 0:
        raise FieldError(f"“{text.strip()}” divides by nothing: fill in the number it divides by.")
    return a / b


# ── reading and writing values ──────────────────────────────────────────────

def read_number(raw: str, label: str) -> Optional[Decimal]:
    """A typed number: `12`, `1,250.50`, `$1,250.50`, `12,5`, `-3`. Blank is
    none."""
    typed = re.sub(r"[\s '’]", "", str(raw or ""))
    if not typed:
        return None
    text = re.sub(r"^[^\d.,+-]+|[^\d.,]+$", "", typed)   # a symbol or code before or after
    if not re.search(r"\d", text):
        raise FieldError(f"{label} takes a number, like 12 or 1,250.50.")
    if "," in text and "." in text:
        text = text.replace(",", "")
    elif "," in text:
        text = text.replace(",", "") if re.fullmatch(r"[+-]?\d{1,3}(,\d{3})+", text) else text.replace(",", ".")
    if not re.fullmatch(r"[+-]?(\d+(\.\d*)?|\.\d+)", text):
        raise FieldError(f"{label} takes a number, like 12 or 1,250.50.")
    try:
        return Decimal(text)
    except InvalidOperation:
        raise FieldError(f"{label} takes a number, like 12 or 1,250.50.") from None


def places_of(code: str) -> int:
    return CURRENCIES.get(code, ("", 2))[1]


def money(value: Decimal, code: str = "") -> str:
    """An amount as an invoice writes it: `$1,250.50`, `€12.00`, `CHF 3.00`,
    or `1,250.50` with no currency named."""
    places = places_of(code)
    value = value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    sign = "-" if value < 0 else ""
    body = f"{abs(value):,.{places}f}"
    if not code:
        return sign + body
    symbol = CURRENCIES.get(code, (None, 2))[0]
    return f"{sign}{symbol}{body}" if symbol else f"{sign}{code} {body}"


def number(value: Decimal) -> str:
    """A plain number, to two places at most and no trailing zeros."""
    value = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    text = f"{value:f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def numbered(n: int, shape: str, year: int) -> str:
    """A series' number in its shape: `INV-YYYY-####` with 42 in 2026 is
    `INV-2026-0042`. `YYYY` is the year, `YY` its last two digits, a run of
    `#` the number padded to that width; with no `#` the number goes last."""
    if not shape:
        return str(n)
    out = shape.replace("YYYY", f"{year:04d}").replace("YY", f"{year % 100:02d}")
    m = re.search(r"#+", out)
    if not m:
        return out + str(n)
    return out[:m.start()] + str(n).zfill(len(m.group(0))) + out[m.end():]


def read_date(raw: str, label: str) -> Optional[date]:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        raise FieldError(f"{label} takes a date.") from None


def signature_line(label: str) -> str:
    return f"{label}: {SIGN_LINE}" if label else SIGN_LINE
