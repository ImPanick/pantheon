# SPDX-License-Identifier: AGPL-3.0-or-later
# src/research_retrieval.py
"""What Deep Research reads, and in what order (`DR-2`).

`DR-1` made the run keep what it read as evidence. This module decides what it
reads in the first place, which is where most of a report's quality is won or
lost:

- ``rerank`` — a search result list ordered by what the result says about the
  question (the embedding lane, when one is running), blended with the lexical
  rank the product already had, how credible the site is, and how recent the
  result is when the question is about now. No embedding client means the
  lexical order, unchanged in kind.
- ``credibility`` — a prior per site: primary and scholarly sources and
  official sites up, content farms, SEO listicles and social posts down.
- ``fan_out_providers`` — which of the person's OWN configured search
  providers a query goes to at once. Only providers that need no key are added
  beside the primary, so a fan-out never spends a paid quota the person did not
  pick as primary (`Law 16`: nothing new leaves the machine either; every
  provider here is one the person configured).
- ``academic_search`` — arXiv, Semantic Scholar and PubMed. Each is a third
  party, so each is off until the operator ticks it in Settings → Research
  (`research_academic_sources` ships empty, `Law 16`). Paced through
  `src/paced_http.py` with the hosts' own published limits.
- ``library_search`` — the person's own indexed documents, owner-scoped the way
  chat retrieval is, as a source beside the web when a run asks for it.
- ``site_query`` / ``site_allowed`` — a run held to the sites the person named.
- ``Embedder.passage_scorer`` — the hook `research_evidence.select_passages`
  takes, so a long page is cut down to the passages that MEAN what the question
  asks, not only the ones that share its words.

Every function here is best effort: a failure falls back to the behaviour the
run had before, and never stops the run.
"""

from __future__ import annotations

import logging
import math
import re
import threading
from datetime import datetime, timezone
from typing import Callable, Dict, Iterable, List, Optional, Sequence

from src.research_evidence import bm25_scores, canonical_url, domain_of, tokens

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Credibility
# ---------------------------------------------------------------------------

# Hosts that publish primary or reviewed material: papers, standards, official
# documentation, statistics. A suffix match, so `docs.python.org` and
# `www.nature.com` both count.
_PRIMARY_HOSTS = (
    "arxiv.org", "semanticscholar.org", "pubmed.ncbi.nlm.nih.gov", "ncbi.nlm.nih.gov",
    "nih.gov", "nature.com", "science.org", "sciencedirect.com", "springer.com",
    "link.springer.com", "wiley.com", "acm.org", "ieee.org", "ieeexplore.ieee.org",
    "plos.org", "biorxiv.org", "medrxiv.org", "ssrn.com", "jstor.org", "who.int",
    "europa.eu", "oecd.org", "worldbank.org", "imf.org", "un.org", "w3.org",
    "ietf.org", "rfc-editor.org", "iso.org", "nist.gov", "python.org",
    "developer.mozilla.org", "kernel.org", "postgresql.org", "rust-lang.org",
    "openreview.net", "aclanthology.org", "proceedings.mlr.press", "neurips.cc",
    "sec.gov", "census.gov", "bls.gov", "data.gov",
)
# Reference works and established news: good, not primary.
_REFERENCE_HOSTS = (
    "wikipedia.org", "britannica.com", "reuters.com", "apnews.com", "bbc.com",
    "bbc.co.uk", "theguardian.com", "nytimes.com", "ft.com", "economist.com",
    "wsj.com", "bloomberg.com", "arstechnica.com", "lwn.net", "github.com",
    "stackoverflow.com", "smashingmagazine.com", "nngroup.com", "web.dev",
    "css-tricks.com", "a11yproject.com",
)
# Content farms, aggregators, social posts and SEO pages: read last.
_LOW_HOSTS = (
    "pinterest.com", "quora.com", "facebook.com", "instagram.com", "tiktok.com",
    "x.com", "twitter.com", "linkedin.com", "reddit.com", "medium.com",
    "ehow.com", "answers.com", "wikihow.com", "slideshare.net", "scribd.com",
    "coursehero.com", "chegg.com", "brainly.com", "msn.com", "yahoo.com",
)
_SEO_TITLE_RE = re.compile(
    r"\b(top \d+|\d+ best|best \d+|you won'?t believe|ultimate guide|"
    r"\(updated\b|\bin 20\d\d\b.*\bbest\b|\bbest\b.*\bin 20\d\d\b|"
    r"coupon|promo code|sponsored)\b", re.I)


def _host_matches(host: str, suffixes: Iterable[str]) -> bool:
    return any(host == s or host.endswith("." + s) for s in suffixes)


def credibility(url: str, title: str = "") -> float:
    """A prior in [0, 1] for how much a page from ``url`` is worth reading."""
    if (url or "").startswith("library://"):
        return 0.9
    host = domain_of(url or "")
    if not host:
        return 0.3
    if _host_matches(host, _PRIMARY_HOSTS):
        score = 0.95
    elif host.endswith((".gov", ".mil", ".edu", ".ac.uk", ".gov.uk", ".gc.ca",
                        ".gov.au", ".europa.eu", ".int")):
        score = 0.9
    elif _host_matches(host, _REFERENCE_HOSTS):
        score = 0.75
    elif _host_matches(host, _LOW_HOSTS):
        score = 0.15
    elif host.startswith(("docs.", "developer.", "developers.", "learn.", "spec.")):
        score = 0.8
    elif host.endswith(".org"):
        score = 0.6
    else:
        score = 0.5
    if title and _SEO_TITLE_RE.search(title):
        score -= 0.2
    return max(0.0, min(1.0, score))


# ---------------------------------------------------------------------------
# Recency
# ---------------------------------------------------------------------------

_YEAR_RE = re.compile(r"\b(19|20)\d{2}\b")


def _age_days(result: Dict) -> Optional[float]:
    """Days since the result was published, from its ``published``/``age``
    field. None when nothing says."""
    for key in ("published", "publishedDate", "age", "date"):
        raw = result.get(key)
        if not raw or not isinstance(raw, str):
            continue
        txt = raw.strip()
        dt = None
        try:
            dt = datetime.fromisoformat(txt.replace("Z", "+00:00"))
        except ValueError:
            for fmt in ("%Y %b %d", "%Y %b", "%Y/%m/%d", "%b %d, %Y", "%d %b %Y", "%Y"):
                try:
                    dt = datetime.strptime(txt, fmt)
                    break
                except ValueError:
                    continue
        if dt is None:
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return max(0.0, (datetime.now(timezone.utc) - dt).total_seconds() / 86400)
    return None


def recency(result: Dict) -> float:
    """1.0 for this month, decaying to about 0.1 over three years; 0.3 when
    nothing says when it was published."""
    days = _age_days(result)
    if days is None:
        years = [int(m.group(0)) for m in _YEAR_RE.finditer(
            f"{result.get('title', '')} {result.get('snippet', '')}")]
        if not years:
            return 0.3
        days = max(0.0, (datetime.now(timezone.utc).year - max(years)) * 365.0)
    return math.exp(-days / 400.0)


# ---------------------------------------------------------------------------
# Embeddings
# ---------------------------------------------------------------------------

class Embedder:
    """The embedding client Pantheon already runs, asked for once per run and
    dropped at its first failure (the run then ranks lexically). Blocking:
    call it off the event loop. Nothing here downloads a model — the client
    factory holds that behind the operator's `Law 16` switch."""

    def __init__(self, client_factory: Optional[Callable] = None):
        self._factory = client_factory
        self._client = None
        self._tried = False
        self._dead = False
        self._lock = threading.Lock()

    def _get(self):
        with self._lock:
            if self._dead:
                return None
            if not self._tried:
                self._tried = True
                try:
                    if self._factory is not None:
                        self._client = self._factory()
                    else:
                        from src import embeddings
                        self._client = embeddings.get_embedding_client()
                except Exception as exc:  # noqa: BLE001 — ranking falls back
                    logger.info("research: no embedding client (%s)", exc)
                    self._client = None
                if not self._client:
                    self._dead = True
            return self._client

    @property
    def available(self) -> bool:
        return self._get() is not None

    def vectors(self, texts: Sequence[str]):
        """Unit vectors for ``texts`` (rows), or None."""
        client = self._get()
        if client is None or not texts:
            return None
        try:
            vecs = client.encode([t[:2000] for t in texts], normalize_embeddings=True)
            if vecs is None or len(vecs) != len(texts):
                return None
            return vecs
        except Exception as exc:  # noqa: BLE001
            logger.info("research: embedding failed, ranking lexically (%s)", exc)
            with self._lock:
                self._dead = True
            return None

    def similarities(self, query: str, texts: Sequence[str]) -> Optional[List[float]]:
        vecs = self.vectors([query] + list(texts))
        if vecs is None:
            return None
        q = vecs[0]
        return [float(sum(float(a) * float(b) for a, b in zip(q, row))) for row in vecs[1:]]

    def passage_scorer(self, max_embedded: int = 48) -> Callable[[str, List[str]], List[float]]:
        """A ``select_passages`` scorer: BM25 picks the candidates, the
        embedding lane orders them by meaning. A passage BM25 gives nothing can
        still be chosen when it means what the question asks — the case BM25
        misses (a paraphrase, a synonym, a table caption)."""

        def score(query: str, passages: List[str]) -> List[float]:
            lex = bm25_scores(tokens(query), passages)
            top = max(lex) if lex else 0.0
            lex_n = [s / top if top > 0 else 0.0 for s in lex]
            order = sorted(range(len(passages)), key=lambda i: -lex[i])
            # Every passage up to the cap is embedded; past it the BM25 leaders.
            pick = order[:max_embedded] if len(passages) > max_embedded else list(range(len(passages)))
            sims = self.similarities(query, [passages[i] for i in pick])
            if sims is None:
                return lex
            out = [0.4 * v for v in lex_n]
            for i, sim in zip(pick, sims):
                out[i] = 0.6 * max(0.0, sim) + 0.4 * lex_n[i]
            return out

        return score


# ---------------------------------------------------------------------------
# Reranking
# ---------------------------------------------------------------------------

def rerank(question: str, query: str, results: List[Dict],
           embedder: Optional[Embedder] = None,
           time_sensitive: bool = False) -> List[Dict]:
    """``results`` best first, by what each says about the question.

    The lexical rank the search layer already computes stays one term, so a
    run with no embedding client gets that order nudged by credibility and
    nothing worse. With one, the result's title and snippet are compared with
    the question itself (not only the query that found it: a follow-up query
    is narrow, the question is what the report answers)."""
    if not results:
        return []
    try:
        from services.search.ranking import rank_search_results
        lexical = rank_search_results(query or question, list(results))
    except Exception:  # noqa: BLE001
        lexical = list(results)
    n = len(lexical)
    lex_rank = {id(r): 1.0 - (i / max(1, n - 1)) if n > 1 else 1.0 for i, r in enumerate(lexical)}
    sims = None
    if embedder is not None:
        texts = [f"{r.get('title', '')}. {r.get('snippet', '')}" for r in lexical]
        sims = embedder.similarities(question or query, texts)
    w_rec = 0.2 if time_sensitive else 0.05
    scored = []
    for i, r in enumerate(lexical):
        cred = credibility(r.get("url", ""), r.get("title", ""))
        rec = recency(r)
        if sims is not None:
            score = 0.5 * max(0.0, sims[i]) + 0.2 * lex_rank[id(r)] + 0.25 * cred + w_rec * rec
        else:
            score = 0.6 * lex_rank[id(r)] + 0.35 * cred + w_rec * rec
        scored.append((score, i, r))
    scored.sort(key=lambda t: (-t[0], t[1]))
    return [r for _, _, r in scored]


def merge_results(batches: Iterable[Sequence[Dict]]) -> List[Dict]:
    """Interleave result lists from several providers, one page once, keeping
    the longest snippet any of them gave. A single list comes back as it was."""
    merged: Dict[str, Dict] = {}
    order: List[str] = []
    lists = [list(b or []) for b in batches]
    for depth in range(max((len(b) for b in lists), default=0)):
        for b in lists:
            if depth >= len(b):
                continue
            r = b[depth]
            url = (r or {}).get("url") or ""
            key = canonical_url(url)
            if not key:
                continue
            if key in merged:
                seen = merged[key]
                if len(seen.get("snippet", "") or "") < len(r.get("snippet", "") or ""):
                    seen["snippet"] = r.get("snippet")
                continue
            merged[key] = dict(r) if len(lists) > 1 else r
            order.append(key)
    return [merged[k] for k in order]


# ---------------------------------------------------------------------------
# Providers
# ---------------------------------------------------------------------------

def fan_out_providers(chain: Sequence[str], enabled: bool = True, limit: int = 3) -> List[str]:
    """The providers a query goes to together: the primary, and — when
    fan-out is on — the other providers in the person's own chain that need no
    key. A keyed provider past the primary stays a fallback, because each call
    to it spends the person's paid quota."""
    chain = [p for p in chain if p and p != "disabled"]
    if not chain:
        return []
    if not enabled:
        return chain[:1]
    try:
        from services.search.providers import PROVIDER_INFO
    except Exception:  # noqa: BLE001
        PROVIDER_INFO = {}
    out = [chain[0]]
    for p in chain[1:]:
        info = PROVIDER_INFO.get(p)
        if info and not info[1] and p not in out:
            out.append(p)
        if len(out) >= limit:
            break
    return out


ACADEMIC_SOURCES = ("arxiv", "semantic_scholar", "pubmed")

_ARXIV_API = "https://export.arxiv.org/api/query"
_S2_API = "https://api.semanticscholar.org/graph/v1/paper/search"
_PUBMED_SEARCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
_PUBMED_SUMMARY = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi"
_HEADERS = {"User-Agent": "Pantheon-DeepResearch/1.0 (self-hosted research assistant)"}


def _get(url: str, params: Dict, timeout: float = 20.0):
    from src import paced_http
    response = paced_http.get_sync(url, params=params, headers=_HEADERS, timeout=timeout)
    if response.status_code != 200:
        raise RuntimeError(f"{url.split('/')[2]} answered {response.status_code}")
    return response


def arxiv_search(query: str, count: int = 5) -> List[Dict]:
    """arXiv's Atom API. Each result is the paper's PDF, which the fetch layer
    reads in full (`B1946`), with the abstract as the snippet."""
    from defusedxml import ElementTree as ET
    r = _get(_ARXIV_API, {"search_query": f"all:{query}", "start": 0,
                          "max_results": max(1, min(20, count)), "sortBy": "relevance"})
    ns = {"a": "http://www.w3.org/2005/Atom"}
    root = ET.fromstring(r.content)
    out = []
    for entry in root.findall("a:entry", ns):
        abs_url = (entry.findtext("a:id", default="", namespaces=ns) or "").strip()
        title = re.sub(r"\s+", " ", entry.findtext("a:title", default="", namespaces=ns) or "").strip()
        summary = re.sub(r"\s+", " ", entry.findtext("a:summary", default="", namespaces=ns) or "").strip()
        published = (entry.findtext("a:published", default="", namespaces=ns) or "").strip()
        pdf = ""
        for link in entry.findall("a:link", ns):
            if link.get("title") == "pdf" or link.get("type") == "application/pdf":
                pdf = link.get("href", "")
        url = pdf or abs_url
        if url.startswith("http://"):
            url = "https://" + url[len("http://"):]
        if url and title:
            out.append({"title": title, "url": url, "snippet": summary[:600],
                        "published": published[:10], "provider": "arxiv"})
    return out


def semantic_scholar_search(query: str, count: int = 5) -> List[Dict]:
    """Semantic Scholar's paper search, keyless. An open-access PDF is read
    when the paper has one; otherwise its landing page."""
    r = _get(_S2_API, {"query": query, "limit": max(1, min(20, count)),
                       "fields": "title,url,abstract,year,publicationDate,openAccessPdf,venue"})
    data = r.json() or {}
    out = []
    for p in data.get("data") or []:
        pdf = ((p.get("openAccessPdf") or {}).get("url") or "").strip()
        url = pdf or (p.get("url") or "").strip()
        if not url or not p.get("title"):
            continue
        snippet = (p.get("abstract") or "")[:600]
        if p.get("venue"):
            snippet = f"{p['venue']}. {snippet}".strip()
        out.append({"title": p["title"], "url": url, "snippet": snippet,
                    "published": p.get("publicationDate") or (str(p["year"]) if p.get("year") else ""),
                    "provider": "semantic_scholar"})
    return out


def pubmed_search(query: str, count: int = 5) -> List[Dict]:
    """NCBI E-utilities: the search, then one summary call for the titles."""
    r = _get(_PUBMED_SEARCH, {"db": "pubmed", "term": query, "retmode": "json",
                              "retmax": max(1, min(20, count)), "sort": "relevance"})
    ids = ((r.json() or {}).get("esearchresult") or {}).get("idlist") or []
    ids = [i for i in ids if str(i).isdigit()]
    if not ids:
        return []
    s = _get(_PUBMED_SUMMARY, {"db": "pubmed", "id": ",".join(ids), "retmode": "json"})
    result = (s.json() or {}).get("result") or {}
    out = []
    for pid in ids:
        doc = result.get(pid) or {}
        title = (doc.get("title") or "").strip()
        if not title:
            continue
        journal = doc.get("fulljournalname") or doc.get("source") or ""
        out.append({"title": title, "url": f"https://pubmed.ncbi.nlm.nih.gov/{pid}/",
                    "snippet": f"{journal}. {doc.get('pubdate', '')}".strip(". "),
                    "published": doc.get("sortpubdate", "")[:10].replace("/", "-"),
                    "provider": "pubmed"})
    return out


_ACADEMIC = {
    "arxiv": arxiv_search,
    "semantic_scholar": semantic_scholar_search,
    "pubmed": pubmed_search,
}


def enabled_academic_sources(settings: Optional[Dict] = None) -> List[str]:
    """The academic sources the operator switched on. Ships empty (`Law 16`)."""
    if settings is None:
        try:
            from src.settings import get_setting
            raw = get_setting("research_academic_sources", [])
        except Exception:  # noqa: BLE001
            raw = []
    else:
        raw = settings.get("research_academic_sources", [])
    if isinstance(raw, str):
        raw = [s.strip() for s in raw.split(",")]
    return [s for s in (raw or []) if s in _ACADEMIC]


def academic_search(query: str, sources: Sequence[str], count: int = 4) -> List[Dict]:
    """Each named source, one after another (they are slow hosts with strict
    published limits, and the pacer holds each to its own). Blocking."""
    batches = []
    for name in sources:
        fn = _ACADEMIC.get(name)
        if not fn:
            continue
        try:
            batches.append(fn(query, count))
        except Exception as exc:  # noqa: BLE001 — one source down is not the run down
            logger.info("research: %s search failed: %s", name, exc)
    return merge_results(batches)


# ---------------------------------------------------------------------------
# The person's own documents
# ---------------------------------------------------------------------------

LIBRARY_SCHEME = "library://"


def library_search(query: str, owner: Optional[str], k: int = 6,
                   min_similarity: float = 0.3, manager=None) -> List[Dict]:
    """The person's own indexed documents that bear on ``query``, grouped per
    document: ``[{url: library://<file>, title, content}]``. Owner-scoped
    exactly as chat retrieval is (`chat_processor`), and honours the `rag`
    feature switch. With no owner it reads nothing: an unscoped search would
    read every account's documents. Blocking."""
    if not owner:
        return []
    try:
        from src.feature_gate import feature_enabled
        if not feature_enabled("rag"):
            return []
    except Exception:  # noqa: BLE001 — no flag module means no switch to honour
        pass
    if manager is None:
        try:
            from src.rag_singleton import get_rag_manager
            manager = get_rag_manager()
        except Exception as exc:  # noqa: BLE001
            logger.info("research: no document index (%s)", exc)
            return []
    if manager is None:
        return []
    try:
        hits = manager.search(query, k=k, owner=owner) or []
    except Exception as exc:  # noqa: BLE001
        logger.info("research: library search failed (%s)", exc)
        return []
    docs: Dict[str, Dict] = {}
    for h in hits:
        if (h.get("similarity") or 0) < min_similarity:
            continue
        meta = h.get("metadata") or {}
        name = meta.get("filename") or meta.get("source") or "document"
        name = str(name).replace("\\", "/").rsplit("/", 1)[-1] or "document"
        d = docs.setdefault(name, {"url": LIBRARY_SCHEME + name, "title": name, "parts": []})
        d["parts"].append(h.get("document") or "")
    return [{"url": d["url"], "title": d["title"], "content": "\n\n".join(p for p in d["parts"] if p)}
            for d in docs.values() if any(d["parts"])]


# ---------------------------------------------------------------------------
# Site limits
# ---------------------------------------------------------------------------

_SITE_RE = re.compile(r"^[a-z0-9.-]+\.[a-z]{2,}$")


def parse_sites(raw) -> List[str]:
    """``"nature.com, https://www.arxiv.org/"`` -> ``["nature.com", "arxiv.org"]``."""
    if not raw:
        return []
    items = raw if isinstance(raw, (list, tuple)) else re.split(r"[,\s]+", str(raw))
    out = []
    for item in items:
        host = domain_of(str(item).strip())
        host = host.split("/", 1)[0].split(":", 1)[0]
        if host and _SITE_RE.match(host) and host not in out:
            out.append(host)
    return out[:10]


def site_query(query: str, sites: Sequence[str]) -> str:
    """The query held to ``sites`` with the `site:` operator every provider
    here understands."""
    if not sites:
        return query
    if len(sites) == 1:
        return f"{query} site:{sites[0]}"
    return f"{query} (" + " OR ".join(f"site:{s}" for s in sites) + ")"


def site_allowed(url: str, sites: Sequence[str]) -> bool:
    if not sites:
        return True
    host = domain_of(url or "")
    return any(host == s or host.endswith("." + s) for s in sites)
