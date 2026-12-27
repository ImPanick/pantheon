# SPDX-License-Identifier: AGPL-3.0-or-later
# src/research_evidence.py
"""The evidence core of Deep Research (`DR-1`).

A research run used to keep what it learned only as an evolving report that
the model rewrote every round: early detail eroded, the window dropped pages,
and the final writer cited whatever URL it liked. This module holds what the
run reads as data instead:

- ``canonical_url`` — one key per page, so the same article behind tracking
  parameters, a fragment, ``www.`` or an AMP path is read once.
- ``select_passages`` — the parts of a long page or PDF that bear on the
  question, in page order, within the character budget (not its first 15k).
- ``EvidenceLedger`` — every claim once, with the verbatim quote it rests on,
  the page, the sub-question it answers and when it was read. A quote that is
  not on the page is matched to the page sentence it paraphrases, or dropped.
- ``bind_citations`` / ``guard_links`` — the writer cites ``[E12]``; the ledger
  turns that into a numbered link to a page that was read, and drops an id or a
  link it does not know.

Nothing here calls a model; every function is deterministic.
"""
from __future__ import annotations

import html
import logging
import math
import re
import time
import unicodedata
from collections import Counter
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# URLs
# ---------------------------------------------------------------------------

_TRACKING_PARAMS = {
    "fbclid", "gclid", "dclid", "msclkid", "yclid", "igshid", "mc_cid", "mc_eid",
    "ref", "ref_src", "ref_url", "referrer", "source", "spm", "_hsenc", "_hsmi",
    "mkt_tok", "cmpid", "s_cid", "share", "si", "amp", "outputtype",
}
_TRACKING_PREFIXES = ("utm_", "pk_", "hsa_", "oly_", "vero_")


def canonical_url(url: str) -> str:
    """A dedupe key for ``url``: scheme-less, ``www.``-less, lower-case host,
    no fragment, no tracking parameters, no AMP or mobile variant, no trailing
    slash, and one spelling of a letter however the address encodes it.
    Not an address to fetch — the original stays the one that is read."""
    if not isinstance(url, str) or not url.strip():
        return ""
    raw = url.strip()
    try:
        parts = urlsplit(raw if "://" in raw else "http://" + raw)
    except ValueError:
        return raw.lower()
    host = unicodedata.normalize("NFKC", parts.hostname or "").lower().rstrip(".")
    for front in ("www.", "amp.", "m.", "mobile."):
        if host.startswith(front) and "." in host[len(front):]:
            host = host[len(front):]
    host = re.sub(r"^([a-z]{2,3}(?:-[a-z]+)?)\.m\.(?=[^.]+\.)", r"\1.", host)     # en.m.wikipedia.org
    if not host.isascii():
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError:
            logger.debug("No ASCII form for the host %r", host)
    try:
        port = parts.port
    except ValueError:         # not a number a port can be: no page has that address
        port = parts.netloc.rpartition(":")[2]
    if port and port not in (80, 443):
        host = f"{host}:{port}"
    path = quote(unicodedata.normalize("NFC", unquote(parts.path)), safe="/:@!$&'()*+,;=~-._") or "/"
    if host in ("doi.org", "dx.doi.org"):       # one register under two names, and it doesn't tell letters' case apart
        host, path = "doi.org", path.lower()
    path = re.sub(r"/+", "/", path)
    path = re.sub(r"/amp/?$", "/", path)
    path = re.sub(r"\.amp(\.html)?$", r"\1", path)
    if path != "/" and path.endswith("/"):
        path = path.rstrip("/")
    query = [
        (k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() not in _TRACKING_PARAMS
        and not k.lower().startswith(_TRACKING_PREFIXES)
    ]
    query.sort()
    return urlunsplit(("", host, path, urlencode(query), ""))[2:]


def domain_of(url: str) -> str:
    key = canonical_url(url)
    return key.split("/", 1)[0] if key else ""


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

_WORD_RE = re.compile(r"[\w][\w'\-.]*", re.UNICODE)
_STOP = frozenset("""
a an and are as at be been being but by can could did do does for from had has
have how i if in into is it its may more most no not of on or our should so
than that the their them then there these they this those to was were what
when where which who whom why will with would you your about over also any
""".split())


def tokens(text: str) -> List[str]:
    if not isinstance(text, str):
        return []
    out = []
    # A script written without spaces is matched by its pairs of characters.
    low = _WIDE_RE.sub(lambda m: " " + " ".join(
        m.group(0)[i:i + 2] for i in range(max(1, len(m.group(0)) - 1))) + " ", text.lower())
    for w in _WORD_RE.findall(low):
        w = w.strip(".-'")
        if w and w not in _STOP and len(w) > 1:
            out.append(w)
    return out


def _norm(text: str) -> str:
    text = text.replace("’", "'").replace("‘", "'")
    text = text.replace("“", '"').replace("”", '"')
    text = text.replace("–", "-").replace("—", "-")
    return re.sub(r"\s+", " ", text).strip().lower()


# A sentence ends at its stop where the next opens with anything but a small
# letter, in any script; a script that puts no space after its stop ends there.
_SENTENCE_RE = re.compile(
    r"(?<=[.!?؟।])\s+(?=[\"'“‘«„¿¡(\[]*(?![a-zß-öø-ÿа-яёα-ω])\w)|(?<=[。！？])(?![。！？”’」』）\])]|\s*\[E\d)")
_WIDE_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af\uf900-\ufaff\u0e00-\u0e7f]+")


def letters(text: str) -> int:
    """How long ``text`` is in Latin letters: a character that stands for a
    syllable or a word counts as three, so a rule about length means the same
    in Chinese, Japanese, Korean or Thai."""
    return len(text) + 2 * sum(len(run) for run in _WIDE_RE.findall(text))


def sentences(text: str) -> List[str]:
    out: List[str] = []
    for block in re.split(r"\n\s*\n|\n(?=[-*•]\s|\d+[.)]\s|#)", text or ""):
        block = re.sub(r"\s+", " ", block).strip()
        if not block:
            continue
        out.extend(s.strip() for s in _SENTENCE_RE.split(block) if s.strip())
    return out


# ---------------------------------------------------------------------------
# Passage selection
# ---------------------------------------------------------------------------

def split_passages(text: str, target: int = 1200) -> List[str]:
    """Paragraph-respecting chunks of about ``target`` characters."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", text or "") if p.strip()]
    chunks: List[str] = []
    buf = ""
    for p in paras:
        while len(p) > target * 2:
            cut = p.rfind(". ", 0, target * 2)
            cut = cut + 1 if cut > target // 2 else target * 2
            if buf:
                chunks.append(buf)
                buf = ""
            chunks.append(p[:cut].strip())
            p = p[cut:].strip()
        if buf and len(buf) + len(p) + 2 > target:
            chunks.append(buf)
            buf = p
        else:
            buf = f"{buf}\n\n{p}" if buf else p
    if buf:
        chunks.append(buf)
    return chunks


def bm25_scores(query_terms: Sequence[str], docs: Sequence[str],
                k1: float = 1.4, b: float = 0.75) -> List[float]:
    doc_toks = [tokens(d) for d in docs]
    n = len(doc_toks) or 1
    avg = (sum(len(d) for d in doc_toks) / n) or 1.0
    df: Counter = Counter()
    for d in doc_toks:
        df.update(set(d))
    q = [t for t in dict.fromkeys(query_terms) if t]
    scores = []
    for d in doc_toks:
        tf = Counter(d)
        s = 0.0
        for t in q:
            if t not in tf:
                continue
            idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
            s += idf * tf[t] * (k1 + 1) / (tf[t] + k1 * (1 - b + b * len(d) / avg))
        scores.append(s)
    return scores


def select_passages(content: str, query: str, budget: int,
                    scorer=None) -> str:
    """The parts of ``content`` that bear on ``query``, within ``budget``
    characters, in page order. A page within budget comes back whole. The
    page's opening passage is kept for context; the rest go by relevance —
    ``scorer(query, passages) -> scores`` when one is given (Phase 2 hands in
    the embedding lane), else BM25 over the passages."""
    if not isinstance(content, str):
        return ""
    if len(content) <= budget:
        return content
    passages = split_passages(content)
    if len(passages) <= 1:
        return content[:budget]
    scores: Optional[List[float]] = None
    if scorer is not None:
        try:
            scores = list(scorer(query, passages))
            if len(scores) != len(passages):
                scores = None
        except Exception:
            scores = None
    if scores is None:
        scores = bm25_scores(tokens(query), passages)
    keep: Set[int] = {0}
    used = len(passages[0])
    for i in sorted(range(1, len(passages)), key=lambda j: -scores[j]):
        if scores[i] <= 0 and len(keep) > 1:
            break
        if used + len(passages[i]) + 6 > budget:
            continue
        keep.add(i)
        used += len(passages[i]) + 6
    out = []
    last = -1
    for i in sorted(keep):
        if last != -1 and i != last + 1:
            out.append("[...]")
        out.append(passages[i])
        last = i
    return "\n\n".join(out)[:budget]


# ---------------------------------------------------------------------------
# Quotes
# ---------------------------------------------------------------------------

def locate_quote(quote: str, page: str, min_overlap: float = 0.75) -> str:
    """The quote as it stands on ``page``: the quote itself when the page has
    it (ignoring case, spacing and curly quotes), else the page sentence it
    paraphrases closest when at least ``min_overlap`` of its words are there,
    else ""."""
    if not isinstance(quote, str) or not isinstance(page, str):
        return ""
    q = quote.strip().strip('"').strip()
    if letters(q) < 12:
        return ""
    if _norm(q) in _norm(page):
        return q
    qt = set(tokens(q))
    if len(qt) < 3:
        return ""
    best, best_score = "", 0.0
    for s in sentences(page):
        st = set(tokens(s))
        if not st:
            continue
        score = len(qt & st) / len(qt)
        if score > best_score:
            best, best_score = s, score
    return best if best_score >= min_overlap else ""


# ---------------------------------------------------------------------------
# Ledger
# ---------------------------------------------------------------------------

LIBRARY_SCHEME = "library://"


def source_label(e: dict) -> str:
    """How the writer sees a claim's source: its site, said to be the
    person's own document or a primary or weak source when it is one
    (`DR-2`: the writer weighs sources, it does not count them)."""
    url = e.get("url") or ""
    if url.startswith(LIBRARY_SCHEME):
        return f"your document: {e.get('title') or url[len(LIBRARY_SCHEME):]}"
    label = domain_of(url)
    cred = e.get("cred")
    if isinstance(cred, (int, float)):
        if cred >= 0.9:
            label += ", primary source"
        elif cred < 0.3:
            label += ", weak source"
    return label


def _source_link(e: dict) -> str:
    url = e.get("url") or ""
    title = md_label(e.get("title")) or domain_of(url)
    if url.startswith(LIBRARY_SCHEME):
        return f"{title} (your library)"
    return f"[{title}]({md_url(url)})"


class EvidenceLedger:
    """Every claim a run found, once, with the quote and page it rests on.

    Entries are plain dicts so a run's ledger saves into the research JSON and
    comes back for a follow-up run unchanged::

        {"id": "E3", "claim": ..., "quote": ..., "url": ..., "title": ...,
         "sq": 1, "round": 2, "retrieved_at": 1765400000.0}
    """

    def __init__(self, entries: Optional[Iterable[dict]] = None):
        self.entries: List[dict] = []
        self._by_id: Dict[str, dict] = {}
        self._seen: Set[Tuple[str, str]] = set()
        self._by_key: Dict[Tuple[str, str], dict] = {}
        self._next = 1
        for e in entries or []:
            self._restore(e)

    def _restore(self, e) -> None:
        if not isinstance(e, dict) or not e.get("claim") or not e.get("url"):
            return
        key = (canonical_url(e["url"]), _norm(str(e["claim"])))
        if key in self._seen:
            return
        eid = str(e.get("id") or "")
        if not re.fullmatch(r"E\d+", eid) or eid in self._by_id:
            eid = f"E{self._next}"
        self._next = max(self._next, int(eid[1:]) + 1)
        entry = dict(e)
        entry["id"] = eid
        entry.setdefault("quote", "")
        entry.setdefault("title", entry["url"])
        self.entries.append(entry)
        self._by_id[eid] = entry
        self._seen.add(key)
        self._by_key[key] = entry

    def __len__(self) -> int:
        return len(self.entries)

    def get(self, eid: str) -> Optional[dict]:
        return self._by_id.get(eid)

    def add(self, *, claim: str, quote: str, url: str, title: str = "",
            sq: Optional[int] = None, round_num: int = 0,
            cred: Optional[float] = None) -> Optional[dict]:
        claim = re.sub(r"\s+", " ", claim or "").strip()
        if letters(claim) < 8 or not url:
            return None
        key = (canonical_url(url), _norm(claim))
        if key in self._seen:
            return None
        self._seen.add(key)
        entry = {
            "id": f"E{self._next}", "claim": claim, "quote": quote.strip(),
            "url": url, "title": title or url,
            "sq": sq if isinstance(sq, int) else None,
            "round": round_num, "retrieved_at": time.time(),
        }
        if isinstance(cred, (int, float)):
            entry["cred"] = round(float(cred), 2)
        self._next += 1
        self.entries.append(entry)
        self._by_id[entry["id"]] = entry
        self._by_key[key] = entry
        return entry

    def merge(self, entries: Iterable[dict], run: int) -> int:
        """`DR-8`. Another run's claims into this ledger, renumbered. A claim
        another heavy run also found on the same page is kept once, with both
        runs named; claims this ledger held before the runs began are left as
        they were. Returns how many were new."""
        added = 0
        for e in entries:
            if not isinstance(e, dict) or not e.get("claim") or not e.get("url"):
                continue
            key = (canonical_url(e["url"]), _norm(str(e["claim"])))
            have = self._by_key.get(key)
            if have is not None:
                runs = have.get("runs")
                if isinstance(runs, list) and run not in runs:
                    runs.append(run)
                continue
            entry = dict(e)
            entry["id"] = f"E{self._next}"
            entry["runs"] = [run]
            entry.setdefault("quote", "")
            entry.setdefault("title", entry["url"])
            self._next += 1
            self.entries.append(entry)
            self._by_id[entry["id"]] = entry
            self._seen.add(key)
            self._by_key[key] = entry
            added += 1
        return added

    def coverage(self, n_sub_questions: int) -> List[Dict[str, int]]:
        """Per sub-question: how many claims, and from how many sites."""
        out = [{"claims": 0, "domains": 0} for _ in range(n_sub_questions)]
        doms: List[Set[str]] = [set() for _ in range(n_sub_questions)]
        for e in self.entries:
            sq = e.get("sq")
            if isinstance(sq, int) and 0 <= sq < n_sub_questions:
                out[sq]["claims"] += 1
                doms[sq].add(domain_of(e["url"]))
        for i, d in enumerate(doms):
            out[i]["domains"] = len(d)
        return out

    def by_sub_question(self) -> Dict[Optional[int], List[dict]]:
        groups: Dict[Optional[int], List[dict]] = {}
        for e in self.entries:
            groups.setdefault(e.get("sq"), []).append(e)
        return groups

    def compact(self, entries: Optional[Iterable[dict]] = None,
                with_quote: bool = False, limit: int = 0) -> str:
        rows = []
        for e in (self.entries if entries is None else entries):
            line = f"[{e['id']}] {e['claim']} ({source_label(e)})"
            if len(e.get("runs") or []) > 1:   # `DR-8`: found by more than one heavy run
                line += f" [found by {len(e['runs'])} runs]"
            if with_quote:
                line += f'\n    quote: "{e["quote"][:600]}"'
            rows.append(line)
            if limit and len(rows) >= limit:
                break
        return "\n".join(rows)

    def as_notes(self, sub_questions: Sequence[str]) -> str:
        """A plain rendering grouped by sub-question, with links — the run's
        notes when no model writes over them, and the base of a follow-up."""
        groups = self.by_sub_question()
        parts = []
        for i, q in enumerate(sub_questions):
            items = groups.get(i) or []
            if not items:
                continue
            parts.append(f"## {q}")
            parts.extend(f"- {e['claim']} ({_source_link(e)})" for e in items)
        rest = [e for k, v in groups.items()
                if not (isinstance(k, int) and 0 <= k < len(sub_questions)) for e in v]
        if rest:
            parts.append("## Other findings")
            parts.extend(f"- {e['claim']} ({_source_link(e)})" for e in rest)
        return "\n".join(parts)


# ---------------------------------------------------------------------------
# Citations
# ---------------------------------------------------------------------------

# ``[E3]``, ``[E3, E7]``, and the ways a model writes the same: small letters,
# ``[E3-E5]``, ``[E3 and E7]``, ``【E3】``.
_CITE = r"[\[【]\s*[Ee]\d{1,5}(?:\s*(?:[,;、，&–—-]|and|to)\s*[Ee]?\d{1,5})*\s*[\]】]"
_CITE_RE = re.compile(_CITE)
_CITED_RE = re.compile(r"([–—-]|\bto\b)?\s*E?(\d{1,5})", re.I)
_CITED_LATE_RE = re.compile(
    rf"([.!?。！？])[ \t]*((?:{_CITE}[ \t]*)+)(?=(\n|\Z|[\"'“‘«(\[]*(?![a-zß-öø-ÿа-яёα-ω])\w))")
RANGE_MAX = 20


def _ids_in(cite: str) -> List[str]:
    out: List[int] = []
    for m in _CITED_RE.finditer(cite.strip("[]【】")):
        n = int(m.group(2))
        if m.group(1) and out and out[-1] < n <= out[-1] + RANGE_MAX:
            out.extend(range(out[-1] + 1, n + 1))
        else:
            out.append(n)
    return [f"E{n}" for n in out]


def cited_ids(text: str) -> List[str]:
    return [eid for m in _CITE_RE.finditer(text or "") for eid in _ids_in(m.group(0))]


def cites_inside(text: str) -> str:
    """``A claim. [E3] Next.`` as ``A claim [E3]. Next.``: a citation after the
    full stop read as the next sentence's, so the claim it was for was never
    checked and the next one was checked against the wrong quote."""
    def _sub(m):
        stop = m.group(1)
        spaced = stop in ".!?" and m.group(3).strip()
        return f" {m.group(2).strip()}{stop}{' ' if spaced else ''}"
    return _CITED_LATE_RE.sub(_sub, text or "")


#: A reference number a model wrote itself. The report's numbers are given out
#: here, one per page read, so one that isn't a link points at nothing.
_OWN_NUMBER_RE = re.compile(r"(?<![\w\])\\`])[ \t]*\[\^?\d{1,3}(?:\s*[,;–-]\s*\d{1,3})*\](?![(:\[])")


#: `[0, 1]`, or two numbers after a word for a range: numbers, and no citation.
_RANGE_RE = re.compile(r"\[0+(?:\s*[,;–-]\s*\d+)?\]\Z|(?:\b(?:scale|range|interval|between|bounds?|set|vector|list|array)(?: of| from| is)?|[∈=])"
                       r"[ \t]*\[\d+(?:\s*[,;–-]\s*\d+)+\]\Z", re.I)
_AS_WRITTEN_RE = re.compile(
    r"(^[ \t]{0,3}(?:```[^\n]*\n(?:(?![ \t]{0,3}```).*(?:\n|\Z))*|~~~[^\n]*\n(?:(?![ \t]{0,3}~~~).*(?:\n|\Z))*)(?:[ \t]{0,3}(?:```|~~~)[^\n]*)?"
    r"|(?<!`)`[^`\n]+`(?!`)|\$\$[^$]+\$\$|(?<![\\$\w])\$(?=\S)[^$\n]*\\[^$\n]*(?<=\S)\$(?!\d))", re.M)


def bind_citations(text: str, ledger: EvidenceLedger,
                   numbering: Dict[str, int]) -> str:
    """Replace ``[E3, E7]`` with numbered links to the pages those claims came
    from. An id the ledger does not hold is dropped. ``numbering`` maps a
    canonical URL to its reference number and grows as new pages are cited. A
    number the writer put there itself is dropped: it points at no page. Code
    and formulas are left as written: a list or a range there cites nothing."""
    return "".join(piece if n % 2 else _bind(piece, ledger, numbering)
                   for n, piece in enumerate(_AS_WRITTEN_RE.split(text or "")))


def _bind(text: str, ledger: EvidenceLedger, numbering: Dict[str, int]) -> str:
    def _sub(m):
        links = []
        done: Set[int] = set()
        for eid in _ids_in(m.group(0)):
            e = ledger.get(eid)
            if not e:
                continue
            key = canonical_url(e["url"])
            if key not in numbering:
                numbering[key] = len(numbering) + 1
            n = numbering[key]
            if n in done:
                continue
            done.add(n)
            links.append(f"[{n}]({md_url(e['url'])})")
        return (" " + "".join(links)) if links else ""
    out = _CITE_RE.sub(_sub, _OWN_NUMBER_RE.sub(lambda m: m.group(0) if _RANGE_RE.search(text[:m.end()]) else "", text))
    return re.sub(r"\s+([.,;:])", r"\1", re.sub(r" {2,}", " ", out))


# What a report can send a reader to a page with. One pass over the text, each
# shape read as a renderer reads it, so none is a way past the check. Every
# repeat is over characters its neighbour can't take, which keeps it linear.
_LABEL = r"(?:\\.|[^\[\]\\]|\[(?:\\.|[^\[\]\\]){0,300}\]){0,600}"
_DEST = r"(?:<[^<>\n]*>|(?:\\.|[^\s()<>\\]|\((?:[^\s()]|\([^\s()]*\))*\))+)"
_TITLE = r"(?:\s+(?:\"[^\"\n]*\"|'[^'\n]*'|\([^()\n]*\)))?"
_LINKS_RE = re.compile(
    r"(?P<fence>^[ \t]{0,3}(?P<tick>`{3,}|~{3,})[^\n]*\n(?:(?![ \t]{0,3}(?P=tick)).*(?:\n|\Z))*(?:[ \t]{0,3}(?P=tick)[^\n]*)?)"
    r"|(?P<code>(?<!`)`[^`\n]+`(?!`))"
    r"|(?P<ref>^[ \t]{0,3}\[(?P<reflabel>(?!\^)[^\[\]\n]+)\]:[ \t]*(?P<refdest><[^<>\n]*>|\S+)[^\n]*(?:\n|\Z))"
    rf"|(?P<md>(?P<bang>!?)\[(?P<label>{_LABEL})\]\(\s*(?P<dest>{_DEST}){_TITLE}\s*\))"
    r"|(?P<tag></?[A-Za-z][A-Za-z0-9]*(?:\s[^<>]*)?/?>)"
    r"|(?P<auto><[A-Za-z][A-Za-z0-9+.\-]*:[^<>\s]+>)"
    r"|(?P<bare>(?<![A-Za-z0-9/@._\-])(?:https?://|www\.(?=[^\s.]))[^\s<>\"`|\[\]，。；：！？、（）「」『』【】《》〈〉“”‘’…]+)",
    re.I | re.M)
_ATTR_RE = re.compile(r"\b(href|src|srcset|cite|data|action|poster)\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s\"'>]+)", re.I)
_NUMBER_RE = re.compile(r"[\s\[\]^\\]*\d+[\s\[\]\\]*")


def _address(dest: str) -> str:
    """A link's destination as a browser would follow it."""
    dest = html.unescape(re.sub(r"\\([!-/:-@\[-`{-~])", r"\1", (dest or "").strip().strip("<>").strip()))
    return "https:" + dest if dest.startswith("//") else dest


def _bare_address(found: str) -> Tuple[str, str]:
    """A bare address and what follows it: the full stop, the emphasis marks
    or the bracket that closes the sentence around it, not the page's own."""
    url = found
    while url:
        if url[-1] in ".,;:!?'*_~" or (url[-1] == ")" and url.count(")") > url.count("(")):
            url = url[:-1]
        else:
            break
    return url, found[len(url):]


#: Where something was taken out, until the words around it are closed up.
_GONE = "\x00"


def _close_up(text: str) -> str:
    """Take out what stood only around a thing that is gone: its brackets,
    quotes or emphasis, the space before it, a list line that held nothing else."""
    if _GONE not in text:
        return text
    before = None
    while before != text:
        before = text
        text = re.sub(r"\(\s*\x00\s*\)|\[\s*\x00\s*\]|\"\x00\"|“\x00”|\x00(?:[ \t]*\x00)+", _GONE, text)
        text = re.sub(r"(\*\*|__|\*|_)\x00\1", _GONE, text)
    text = re.sub(r"([,;])[ \t]*\x00[ \t]*(?=\1)", "", text)
    text = re.sub(r"(?m)^[ \t]*(?:(?:[-*+]|\d+[.)])[ \t]*)?\x00[ \t]*(?:\n|\Z)", "", text)
    return re.sub(r"[ \t]*\x00(?=[ \t]|[.,;:!?)]|$)|\x00", "", text, flags=re.M)


def guard_links(text: str, allowed_urls: Iterable[str]) -> Tuple[str, List[str]]:
    """Unlink every link to a page not in ``allowed_urls`` (its words stay) and
    take out a bare address that is not. Every form a report's renderers make a
    link of is read: Markdown links and images, reference links, HTML,
    ``<address>`` and bare ones. Code is not a link and stays as written, but
    for an address set as code on its own. Returns the text and what was cut."""
    allowed = {canonical_url(u) for u in allowed_urls if u}
    cut: List[str] = []
    gone_labels: Set[str] = set()
    open_cuts = 0         # `<a>` tags taken out whose `</a>` is still to come

    def _read(address: str) -> bool:
        return canonical_url(address) in allowed

    def _bare(found: str) -> str:
        url, tail = _bare_address(found)
        address = html.unescape(url)
        if _read(address):
            return found
        # Where a script writes no spaces, the sentence runs on from the address.
        m = re.match(r"(?:https?://|www\.)[!-~]+", url, re.I)
        ascii_part = _bare_address(m.group(0))[0] if m else ""
        host_only = re.fullmatch(r"(?:https?://|www\.)[^/?#]*", ascii_part, re.I)
        if ascii_part and ascii_part != url and not (host_only and url[len(ascii_part)] not in "/?#"
                                                      and "." not in ascii_part.split("://")[-1]):
            if _read(html.unescape(ascii_part)):
                return found
            cut.append(ascii_part)
            return _GONE + url[len(ascii_part):] + tail
        cut.append(address)
        return _GONE + tail

    def _sub(m) -> str:
        nonlocal open_cuts
        whole = m.group(0)
        if m.group("fence"):
            return whole
        if m.group("code"):
            inner = whole.strip("`").strip()
            if re.fullmatch(r"(?:https?://|www\.)\S+", inner, re.I) and not _read(inner):
                cut.append(inner)
                return _GONE
            return whole
        if m.group("ref"):
            address = _address(m.group("refdest"))
            if not re.match(r"[A-Za-z][A-Za-z0-9+.\-]*:|www\.|#|/", address):
                return whole                      # words, not an address
            if address.startswith("#") or _read(address):
                return whole
            cut.append(address)
            gone_labels.add(_norm(m.group("reflabel")))
            return ""             # the whole line, which showed nothing
        if m.group("md"):
            address = _address(m.group("dest"))
            label = _LINKS_RE.sub(_sub, m.group("label"))
            if address.startswith("#") or _read(address):
                if label == m.group("label"):
                    return whole
                at, end = m.start("label") - m.start(), m.end("label") - m.start()
                return whole[:at] + (label if label.replace(_GONE, "").strip() else domain_of(address)) + whole[end:]
            cut.append(address)
            return _GONE if m.group("bang") or _NUMBER_RE.fullmatch(label) else label
        if m.group("tag"):
            if re.match(r"</a\b", whole, re.I):
                if open_cuts:
                    open_cuts -= 1
                    return ""
                return whole
            far = [_address(v.strip("\"'").split(" ")[0]) for _k, v in _ATTR_RE.findall(whole)]
            far = [a for a in far if a and not a.startswith("#") and not _read(a)]
            if not far:
                return whole
            cut.extend(far)
            if re.match(r"<a\b", whole, re.I) and not whole.endswith("/>"):
                open_cuts += 1
                return ""
            return _GONE
        if m.group("auto"):
            address = _address(whole)
            if _read(address):
                return whole
            cut.append(address)
            return _GONE
        return _bare(m.group("bare"))

    out = _LINKS_RE.sub(_sub, (text or "").replace(_GONE, ""))
    if gone_labels:
        # `[the study][3]` and `[3]` lean on a definition that is gone.
        def _use(m):
            label, name = m.group(1), m.group(2)
            if _norm(name or label) not in gone_labels:
                return m.group(0)
            return _GONE if _NUMBER_RE.fullmatch(label) else label
        out = re.sub(r"(?<!\\)\[([^\[\]\n]+)\](?:\[([^\[\]\n]*)\])?(?![(:])", _use, out)
    return _close_up(out), cut


def link_bare(text: str) -> str:
    """Every bare address in ``text`` as a Markdown link to itself, for a
    renderer that makes none: the address alone, without the full stop after
    it, and none that already is a link, a tag's or code."""
    def _sub(m):
        if not m.group("bare") or not m.group("bare").lower().startswith("http"):
            return m.group(0)
        url, tail = _bare_address(m.group("bare"))
        return f"[{url}]({md_url(url)}){tail}"
    return _LINKS_RE.sub(_sub, text or "")


def md_url(url: str) -> str:
    """``url`` as a Markdown link's destination: a bracket or a space in it
    would end the link early."""
    return re.sub(r"[\s()<>\\]", lambda m: f"%{ord(m.group(0)):02X}", str(url or "").strip())


def md_label(text: str) -> str:
    """A page's title as a link's words: one line, and its own brackets don't
    close the link."""
    return re.sub(r"([\[\]\\])", r"\\\1", re.sub(r"\s+", " ", str(text or "")).strip())


def references_section(ledger: EvidenceLedger, numbering: Dict[str, int]) -> str:
    if not numbering:
        return ""
    first: Dict[str, dict] = {}
    for e in ledger.entries:
        first.setdefault(canonical_url(e["url"]), e)
    rows = []
    for key, n in sorted(numbering.items(), key=lambda kv: kv[1]):
        e = first.get(key)
        if e:
            rows.append(f"{n}. {_source_link(e)}")
    return "## References\n\n" + "\n".join(rows) if rows else ""
