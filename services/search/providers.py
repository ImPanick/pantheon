# SPDX-License-Identifier: AGPL-3.0-or-later
"""Search provider implementations: SearXNG, Brave, DuckDuckGo, Google PSE, Tavily, Serper, You.com."""

import json
import logging
import os
from typing import List, Optional
from urllib.parse import urljoin, urlparse, parse_qs

import httpx
from bs4 import BeautifulSoup

from src import paced_http
from src.constants import SEARXNG_INSTANCE, REQUEST_TIMEOUT, WEB_FETCH_USER_AGENT
from . import engines as search_engines
from .analytics import RateLimitError, SearchDownError, error_logger
from .query import NEWS_TERMS, is_news_query

logger = logging.getLogger(__name__)

# Provider registry — maps setting value to (label, needs_key, needs_url)
PROVIDER_INFO = {
    "searxng":  ("SearXNG",           False, True),
    "brave":    ("Brave Search",      True,  False),
    "duckduckgo": ("DuckDuckGo",      False, False),
    "google_pse": ("Google PSE",      True,  False),
    "tavily":   ("Tavily",            True,  False),
    "serper":   ("Serper",            True,  False),
    "you_com":  ("You.com",           True,  False),   # `B2473`
    "disabled": ("Disabled",          False, False),
}


# ── `B1533` · every provider through the outbound limiter ──
#
# Brave, Google PSE, Tavily and Serper were called through module-level
# `httpx.get`/`post`, outside `FORBIDDEN.md` Part 2's limiter — no pacing, and
# a host in cooldown called anyway. And a 429 was counted twice where it was
# counted at all: `paced_http` observed it on the way back, then
# `core._note_provider_rate_limited` observed it again, so a 60 s first
# cooldown became 120 s. Now each request goes through `paced_http`, which
# paces it, refuses a host still in cooldown before anything is sent, and
# observes the answer once; the provider only says what happened, as a
# `RateLimitError` the chain moves past without retrying.
def _paced_request(method: str, url: str, label: str, **kwargs):
    """One paced request to a search provider. Raises `RateLimitError` for a
    429 and for a host the limiter is holding; anything else is the caller's."""
    from src.rate_limiter import OutboundRateLimited, host_of, outbound
    send = paced_http.get_sync if method == "GET" else paced_http.post_sync
    try:
        response = send(url, **kwargs)
    except OutboundRateLimited as e:
        # `B492`: with the host and the wait, so the feature can say when.
        raise RateLimitError(f"{label} is not being called: {e}",
                             host=e.host, retry_in=e.retry_after) from e
    if response.status_code == 429:
        host = host_of(url)
        raise RateLimitError(f"{label} rate limit hit", host=host,
                             retry_in=outbound.blocked_for(host) or None)
    return response


# ── Settings helpers ──

def _get_search_settings() -> dict:
    """Return search settings from admin config, falling back to env defaults."""
    try:
        from src.settings import load_settings
        return load_settings()
    except Exception:
        return {}


def _get_search_instance() -> str:
    """Return the active search API URL from admin settings, falling back to env var."""
    settings = _get_search_settings()
    url = (settings.get("search_url") or "").strip()
    if url:
        return url.rstrip("/")
    return SEARXNG_INSTANCE


def _get_provider_key(provider: str) -> str:
    """Return the API key for a specific provider, with legacy fallback."""
    settings = _get_search_settings()
    key_map = {
        "brave": "brave_api_key",
        "google_pse": "google_pse_key",
        "tavily": "tavily_api_key",
        "serper": "serper_api_key",
        "you_com": "you_com_api_key",
    }
    field = key_map.get(provider, "")
    if field:
        val = (settings.get(field) or "").strip()
        if val:
            return val
    # Legacy fallback: old shared search_api_key field
    legacy = (settings.get("search_api_key") or "").strip()
    if legacy:
        return legacy
    env_map = {
        "brave": "DATA_BRAVE_API_KEY",
        "google_pse": "GOOGLE_API_KEY",
        "tavily": "TAVILY_API_KEY",
        "serper": "SERPER_API_KEY",
        "you_com": "YDC_API_KEY",
    }
    env_name = env_map.get(provider, "")
    return (os.environ.get(env_name) or "").strip() if env_name else ""


def _get_result_count() -> int:
    """Return configured result count, default 5."""
    settings = _get_search_settings()
    try:
        return int(settings.get("search_result_count", 5))
    except (ValueError, TypeError):
        return 5


# Canonical SafeSearch levels: "strict" (default), "moderate", "off".
# Each provider has its own knob name and value space -- see _safesearch_for(...).
_SAFESEARCH_LEVELS = ("strict", "moderate", "off")


def _get_safesearch_level() -> str:
    """Return configured SafeSearch level normalized to a canonical value."""
    settings = _get_search_settings()
    raw = (settings.get("search_safesearch") or "strict").strip().lower()
    if raw in _SAFESEARCH_LEVELS:
        return raw
    aliases = {
        "on": "strict", "high": "strict", "2": "strict",
        "medium": "moderate", "1": "moderate", "default": "moderate",
        "none": "off", "disabled": "off", "0": "off",
    }
    return aliases.get(raw, "strict")


def _safesearch_for(provider: str) -> Optional[str]:
    """Translate the canonical SafeSearch level into provider-specific values."""
    level = _get_safesearch_level()
    if provider == "searxng":
        return {"strict": "2", "moderate": "1", "off": "0"}[level]
    if provider == "brave":
        return level
    if provider == "duckduckgo_lib":
        return {"strict": "on", "moderate": "moderate", "off": "off"}[level]
    if provider == "duckduckgo_html":
        return {"strict": "1", "moderate": "-1", "off": "-2"}[level]
    if provider == "google_pse":
        return None if level == "off" else "active"
    if provider == "serper":
        return None if level == "off" else "active"
    if provider == "you_com":
        return level   # `B2473`: You.com takes off / moderate / strict as they are
    return None


# ── SearXNG ──

# One definition of "this is a news query", in `services/search/query.py`
# (`Law 7`). This module held the same seven terms as a tuple and matched them
# as a **substring** of the lowered query, so the SearXNG *category* a person's
# search went to was decided by the letters `news` inside `Newsom`,
# `newsletter` and `newsprint`, and `today` inside `todays`. Measured over a
# 27-query corpus, that mis-fired on 4 of them and disagreed with
# `ranking.py`'s byte-identical set on every one, because that one matched
# whole tokens. The name stays bound here (`Law 1`) and now points at the set
# every consumer reads.
_NEWS_HINTS = NEWS_TERMS

# The engines a general search names when neither Settings nor the environment
# does (`services/search/engines.py`). Naming them is a choice about who sees
# the query, so a search with none that this SearXNG has is refused in words
# rather than sent to all of its engines.
_GENERAL_ENGINES = os.environ.get("SEARXNG_GENERAL_ENGINES", "google cse,duckduckgo")


def _general_engines() -> List[str]:
    """The engines a general search goes to: Settings, the environment, stock."""
    return search_engines.chosen(_get_search_settings(), _GENERAL_ENGINES)


def searxng_engines() -> dict:
    """What Settings → Search shows of the engines: the choice, the layer that
    made it, and each engine's last answer (`B3080`)."""
    settings = _get_search_settings()
    names = _general_engines()
    stored = str(settings.get(search_engines.SETTING) or "").strip()
    instance = _get_search_instance()
    return {"chosen": names, "set_here": bool(stored),
            "reachable": search_engines.roster(instance) is not None,
            "engines": search_engines.listing(instance, names)}


def _widen_engines_allowed() -> bool:
    """May a failed search fall back to this instance's default engine set?

    Ships **off** (`P16-10`). Pinning engines is a choice about who sees the
    query, and a retry that discards the pin discards the choice — on the third
    attempt, silently, in a product whose entire premise is that nothing reaches
    a third party the operator did not pick.

    Reachable through the env because the default is falsy. Beneath a truthy
    default this function would be dead code, which is `H06`/`B20` and is the
    same distinction `P16-05` turned on.

    `B90`. Reachable was never the problem; **unbeatable** was. This read
    `bool(get_setting(K, False)) or <env truthy>`, and measured 2026-09-15 with
    the setting stored `False` and `SEARXNG_WIDEN_ENGINES=1` it answered True —
    so the pin an operator had just re-asserted was still being dropped on the
    third attempt, which is the whole reason this switch exists.
    """
    try:
        from src.settings import env_backed_flag, load_settings
        return env_backed_flag(
            load_settings(), "searxng_widen_engines", "SEARXNG_WIDEN_ENGINES")
    except Exception:
        # Settings unreadable is not permission to widen. The `except` is here
        # because this runs inside a search path that must not die on a config
        # error, and the fallback is the shipped answer, which is off.
        from src.env_flags import env_flag
        return env_flag("SEARXNG_WIDEN_ENGINES", False)


def _searxng_params(query: str, time_filter: Optional[str] = None,
                    categories: str = "general") -> dict:
    """The query parameters a SearXNG search is sent with.

    Pulled out of `searxng_search_api` so "which category does this query go
    to" can be asked without a network call — it is the most consequential
    decision in this module and it had no test, which is how the substring
    news match survived (`Law 20`: call the thing).

    News/fresh queries do badly in the 'general' category — it favours
    encyclopedic/tourism pages, ignores recency, and (with no language pin)
    bleeds in foreign-language results. When the agent layer detected freshness
    (``time_filter``) or the query reads like a news lookup, switch to the
    'news' category, constrain recency, and pin language to English so a search
    like "Canada latest news" returns actual news instead of Wikipedia.

    English is pinned for ALL searches — without it, SearXNG geolocates / mixes
    languages and brand-ambiguous terms bleed in foreign SEO pages (e.g.
    "Odyssey" → Honda Japan, "Trojan" → Japanese malware blogs, "Polyphemus"
    → Chinese math forums). The news path already did this; general didn't.
    """
    params = {
        "q": query,
        "format": "json",
        "language": "en",
        "safesearch": _safesearch_for("searxng"),
    }
    # `B3080`: a year is not news. Deep Research asks for the last year when an
    # answer depends on current prices or releases, and that sent every one of
    # its searches to the news engines: none of them knows a part number, and
    # none of them is an engine the operator named.
    is_news = time_filter in ("day", "week", "month") or is_news_query(query)
    if is_news and categories == "general":
        params["categories"] = "news"
        if time_filter in ("day", "week", "month", "year"):
            # 'day' is too sparse on most SearXNG news engines — widen to a week
            # so there's enough volume; the news category already biases recent.
            params["time_range"] = "week" if time_filter in ("day", "week") else time_filter
    else:
        params["categories"] = categories
        names = _general_engines() if categories == "general" else []
        if names:
            params["engines"] = ",".join(names)
            if time_filter == "year":
                params["time_range"] = time_filter
    return params


def _as_sent(params: dict) -> dict:
    """``params`` as SearXNG has to be given them. `B3080`: it searches the
    engines named AND every engine of the category named, so a search that
    names its engines names no category."""
    if params.get("engines"):
        return {k: v for k, v in params.items() if k != "categories"}
    return params


def searxng_search_api(query: str, count: Optional[int] = None, categories: str = "general",
                       time_filter: Optional[str] = None) -> List[dict]:
    """Search using SearXNG JSON API. Returns list of {title, url, snippet}."""
    count = count if count is not None else _get_result_count()
    instance = _get_search_instance()
    api_key = ""
    headers = {"User-Agent": WEB_FETCH_USER_AGENT}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    params = _searxng_params(query, time_filter=time_filter, categories=categories)
    is_news = params.get("categories") == "news" and categories == "general"
    # `B1809`. Bound before the `try`: the parameters of the request that
    # failed are what the HTML fallback below is sent with.
    active_params = params
    here = search_engines.roster(instance) if _general_engines() else None
    # Every engine asked, and the ones that did not answer, over the whole call.
    asked: List[str] = []
    refused: dict = {}

    def _parse_results(results):
        return [
            {
                "title": r.get("title", ""),
                "url": r.get("url", ""),
                "snippet": r.get("content", ""),
            }
            for r in results[:count]
            if r.get("url")
        ]

    def _pinned(search_params):
        """The search with its engines checked against this instance's."""
        names = search_engines.parse(search_params.get("engines"))
        if not names:
            return search_params
        able = search_engines.usable(names, here)
        if not able:
            raise search_engines.none_here(names)
        out = {**search_params, "engines": ",".join(able)}
        if out.get("time_range"):
            dated = search_engines.dated(able, here)
            if dated:
                out["engines"] = ",".join(dated)
            else:
                out.pop("time_range")
        return out

    def _run(search_params):
        search_params = _pinned(search_params)
        response = paced_http.get_sync(   # `B1533`
            f"{instance}/search",
            params=_as_sent(search_params),
            headers=headers or None,
            timeout=15,
        )
        response.raise_for_status()
        data = response.json()
        names = search_engines.parse(search_params.get("engines"))
        found = data.get("results", []) if isinstance(data, dict) else []
        search_engines.note(names, data, len(found))
        bad = dict(search_engines.unanswered(data))
        asked.extend(n for n in (names or bad) if n not in asked)
        for n in asked:
            if n in bad:
                refused.setdefault(n, bad[n])
            elif n in names:
                refused.pop(n, None)
        return _parse_results(found), data

    def _all_refused(search_params, data) -> bool:
        """Did every engine this one search named refuse? Asking again, in
        another language or for no date, only makes the refusal last longer."""
        names = search_engines.parse(_pinned(search_params).get("engines"))
        bad = dict(search_engines.unanswered(data))
        return bool(names) and all(n in bad for n in names)

    try:
        parsed, data = _run(active_params)
        if not parsed and is_news and categories == "general":
            # Some self-hosted SearXNG configs have no working news engines.
            # Fall back to the known-good general engines before reporting an
            # empty search, otherwise common queries like "Canada news" fail.
            fallback = {
                "q": query,
                "format": "json",
                "language": "en",
                "categories": "general",
                "safesearch": _safesearch_for("searxng"),
            }
            if _general_engines():
                fallback["engines"] = ",".join(_general_engines())
            logger.info(
                "SearXNG news search returned 0 results for %r; retrying general engines",
                query,
            )
            active_params = fallback
            parsed, data = _run(active_params)
        if not parsed and active_params.get("time_range") and not is_news and not _all_refused(active_params, data):
            active_params = {k: v for k, v in active_params.items() if k != "time_range"}
            parsed, data = _run(active_params)
        if not parsed and active_params.get("language") and not _all_refused(active_params, data):
            fallback = dict(active_params)
            fallback.pop("language", None)
            logger.info(
                "SearXNG language-pinned search returned 0 results for %r; retrying without language",
                query,
            )
            active_params = fallback
            parsed, data = _run(active_params)
        if not parsed and active_params.get("engines"):
            # `P16-10`. Dropping `engines` does not "retry harder" — it hands the
            # query to whatever `use_default_settings: true` enables, which is
            # the instance's own default set: Google, DuckDuckGo and the rest.
            # Those are exactly the engines an operator excluded by pinning
            # `SEARXNG_GENERAL_ENGINES` in the first place, and the widening
            # happened silently, on the third try, with an INFO line that read
            # like a detail.
            #
            # Metasearch queries other people's engines by definition and that
            # is not the defect. The defect is that "self-hosted search"
            # quietly became "Google" without the person who chose it being
            # told, or asked.
            #
            # So it is default-off rather than removed — the same shape as
            # `P16-01`'s inverted opt-out and `P16-02`'s empty fallback chain.
            # The capability is one setting away and the setting says what it
            # does.
            if _widen_engines_allowed():
                fallback = dict(active_params)
                fallback.pop("engines", None)
                logger.info(
                    "SearXNG pinned engines returned 0 results for %r; retrying "
                    "with this instance's default engines (searxng_widen_engines "
                    "is on)",
                    query,
                )
                parsed, data = _run(fallback)
            else:
                logger.info(
                    "SearXNG returned 0 results for %r on engines=%s. Not retrying "
                    "with default engines: that would query whatever this instance "
                    "enables by default (typically Google, DuckDuckGo, Brave), "
                    "which pinning excluded. Set searxng_widen_engines to allow it.",
                    query, active_params.get("engines"),
                )
        logger.info(f"SearXNG JSON API returned {len(parsed)} results for: {query}")
        if not parsed and refused:
            logger.warning("SearXNG engines that did not answer: %s", search_engines.unanswered(data))
            if all(n in refused for n in asked):
                # `B3080`: nobody searched, so "nothing matched" would be untrue.
                raise search_engines.blocked([(n, refused[n]) for n in asked])
        return parsed
    except SearchDownError:
        raise
    except Exception as e:
        logger.warning(f"SearXNG JSON API search failed: {e}")
        search_engines.forget(instance)
        html_results = searxng_search(query, max_results=count, search_params=active_params)
        if html_results:
            logger.info(f"SearXNG HTML fallback returned {len(html_results)} results for: {query}")
            return html_results
        raise search_engines.unreachable(instance, e) from e


def searxng_search(query, max_results=10, *, search_params=None):
    """Search using SearXNG instance - parsing HTML.

    ``search_params`` are the parameters of the JSON request this one stands
    in for, when it is `searxng_search_api`'s fallback.
    """
    instance = _get_search_instance()
    api_key = ""
    req_headers = {"User-Agent": WEB_FETCH_USER_AGENT}
    if api_key:
        req_headers["Authorization"] = f"Bearer {api_key}"
    try:
        # `B1809`. The fallback changes how the answer comes back, not what is
        # searched: it keeps the JSON request's category, date range, language
        # and engines and leaves out `format` alone. It sent the query by
        # itself, so a news search came back undated from the general index,
        # in any language, from engines other than the ones pinned because
        # they answer.
        params = {key: value for key, value in (search_params or {}).items()
                  if key in ("categories", "engines", "language", "time_range")}
        params = _as_sent(params)
        params.update(q=query, safesearch=_safesearch_for("searxng"))
        response = paced_http.get_sync(   # `B1533`
            f"{instance}/search",
            params=params,
            headers=req_headers,
            timeout=10,
        )
        if response.is_success:
            soup = BeautifulSoup(response.text, "html.parser")
            results = []
            for article in soup.select("article.result")[:max_results]:
                title_elem = article.select_one("h3 a")
                if not title_elem:
                    continue
                title = title_elem.get_text(strip=True)
                url = title_elem.get("href", "")
                snippet_elem = article.select_one("p.content")
                snippet = snippet_elem.get_text(strip=True) if snippet_elem else ""
                results.append({"title": title, "url": url, "snippet": snippet})
            logger.info(f"SearXNG search (HTML) returned {len(results)} results")
            return results
    except Exception as e:
        logger.error(f"SearXNG search failed: {e}")
    return []


# ── Brave ──

def brave_search(query: str, count: Optional[int] = None, time_filter: Optional[str] = None) -> List[dict]:
    """Search using Brave API with key from admin settings or env var."""
    count = count if count is not None else _get_result_count()
    api_key = _get_provider_key("brave") or os.environ.get("DATA_BRAVE_API_KEY") or ""
    return _brave_search_impl(query, count, time_filter, search_config={"brave_api_key": api_key})


def _brave_search_impl(query: str, count: int, time_filter: Optional[str] = None, search_config: dict = None) -> List[dict]:
    """Core Brave API call. Returns a list of result dicts or an empty list on failure.

    ``query`` is sent as given. It used to be re-derived here with
    ``build_enhanced_query`` — and this was that function's **only** production
    caller, so the same search meant one thing on Brave and another on the five
    other providers, and nothing recorded which string had gone out. The sent
    query is now derived once in ``services/search/core.py`` before the provider
    chain runs (`Law 7`), which is also what lets the result block state it.
    """
    config = search_config or {}

    brave_api_key = config.get("brave_api_key")
    if not brave_api_key:
        brave_api_key = os.environ.get("DATA_BRAVE_API_KEY")

    if not brave_api_key:
        logger.warning("Brave API key not found, returning empty results for fallback")
        return []

    headers = {"X-Subscription-Token": brave_api_key, "Accept": "application/json"}
    params = {
        "q": query,
        "count": count,
        "safesearch": _safesearch_for("brave"),
    }
    if time_filter:
        time_map = {"day": "day", "week": "week", "month": "month", "year": "year"}
        if time_filter in time_map:
            params["freshness"] = time_map[time_filter]

    logger.info(f"Executing Brave search with query: {query}")
    try:
        response = _paced_request(
            "GET", "https://api.search.brave.com/res/v1/web/search", "Brave",
            headers=headers,
            params=params,
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
    except httpx.RequestError as e:
        error_logger.error(f"NetworkError during Brave search: {e}")
        return []

    try:
        data = response.json()
    except json.JSONDecodeError as e:
        logger.error(f"Failed to parse Brave API response: {e}")
        return []

    results = []
    if "web" in data and "results" in data["web"]:
        for item in data["web"]["results"][:count]:
            url = item.get("url", "")
            if not url:
                continue
            results.append({
                "title": item.get("title", ""),
                "url": url,
                "snippet": item.get("description", "") or item.get("content", ""),
                "age": item.get("date", "") if item.get("date") else "",
            })

    logger.info(f"Brave search returned {len(results)} results")
    return results


# ── DuckDuckGo (free, no key) ──

# `B1541`. The limiter's name for DuckDuckGo: the host the HTML fallback calls
# and that carries the strict `HostPolicy`, under which the `ddgs` library's
# calls are paced and held too.
DDG_HOST = "html.duckduckgo.com"


def _is_duckduckgo_host(host: str) -> bool:
    """True only for duckduckgo.com and its subdomains."""
    host = (host or "").lower()
    return host == "duckduckgo.com" or host.endswith(".duckduckgo.com")


def _resolve_ddg_redirect(raw: str) -> str:
    """Resolve a DuckDuckGo /l/?uddg= redirect URL to its destination."""
    if not raw:
        return raw
    resolved = raw
    if resolved.startswith("//"):
        resolved = "https:" + resolved
    elif resolved.startswith("/"):
        resolved = urljoin("https://html.duckduckgo.com", resolved)
    try:
        parsed = urlparse(resolved)
        if _is_duckduckgo_host(parsed.hostname) and parsed.path.rstrip("/") == "/l":
            qs = parse_qs(parsed.query)
            if "uddg" in qs:
                return qs["uddg"][0]
    except Exception:
        pass
    return resolved


def duckduckgo_search(query: str, count: Optional[int] = None, time_filter: Optional[str] = None) -> List[dict]:
    """Search using DuckDuckGo via the duckduckgo-search library. No API key needed."""
    count = count if count is not None else _get_result_count()
    def _html_fallback() -> List[dict]:
        try:
            # `P15-06`. `html.duckduckgo.com` has the strictest policy in the
            # table — 2s between requests, one at a time — because this is the
            # keyless fallback every install shares, and it is the endpoint most
            # likely to be scraping-detected. `core.py` was already reporting a
            # 429 here; nothing was honouring the cooldown it recorded.
            response = paced_http.get_sync(
                "https://html.duckduckgo.com/html/",
                params={"q": query, "kp": _safesearch_for("duckduckgo_html")},
                headers={"User-Agent": WEB_FETCH_USER_AGENT},
                timeout=REQUEST_TIMEOUT,
            )
            response.raise_for_status()
            soup = BeautifulSoup(response.text, "html.parser")
            parsed = []
            for result in soup.select(".result")[:count]:
                link = result.select_one(".result__a")
                if not link:
                    continue
                url = _resolve_ddg_redirect(link.get("href", ""))
                if not url:
                    continue
                snippet_el = result.select_one(".result__snippet")
                parsed.append({
                    "title": link.get_text(" ", strip=True),
                    "url": url,
                    "snippet": snippet_el.get_text(" ", strip=True) if snippet_el else "",
                })
            logger.info(f"DuckDuckGo HTML search returned {len(parsed)} results")
            return parsed
        except Exception as e:
            logger.warning(f"DuckDuckGo HTML search failed: {e}")
            return []

    try:
        from ddgs import DDGS
    except ImportError:
        logger.warning("duckduckgo-search package not installed; using HTML fallback")
        return _html_fallback()
    try:
        from ddgs.exceptions import RatelimitException as _LibraryRateLimited
    except ImportError:          # a `ddgs` without it: no exception means "slow down"
        _LibraryRateLimited = ()

    timelimit = None
    if time_filter:
        time_map = {"day": "d", "week": "w", "month": "m", "year": "y"}
        timelimit = time_map.get(time_filter)

    from src.rate_limiter import OutboundRateLimited
    try:
        ddgs = DDGS()
        # `B1541`. The library speaks to DuckDuckGo through a client of its
        # own, so this call bypassed `paced_http` (and `check-outbound`): it
        # went out while the host cooled down, unpaced, and a rate limit it met
        # never reached the limiter. `paced_http.call_sync` gives it the ritual,
        # on the HTML fallback's host — one service, one cooldown, whichever
        # path met it. And `backend="duckduckgo"`: `ddgs` 9 is a metasearch
        # library whose default backend may ask other engines, and the person
        # chose DuckDuckGo (`Law 16`: the call nobody chose).
        raw = paced_http.call_sync(
            DDG_HOST, ddgs.text,
            query,
            max_results=count,
            timelimit=timelimit,
            safesearch=_safesearch_for("duckduckgo_lib"),
            backend="duckduckgo",
            rate_limited=_LibraryRateLimited,
        )
        results = []
        for item in raw:
            url = item.get("href", "")
            if not url:
                continue
            results.append({
                "title": item.get("title", ""),
                "url": url,
                "snippet": item.get("body", ""),
            })
        logger.info(f"DuckDuckGo search returned {len(results)} results")
        return results or _html_fallback()
    except OutboundRateLimited as e:
        # Held before anything was sent; the HTML fallback is the same service.
        raise RateLimitError(f"DuckDuckGo is not being called: {e}",
                             host=e.host, retry_in=e.retry_after) from e
    except _LibraryRateLimited as e:
        # Counted once by `call_sync`; the chain moves on without the fallback.
        from src.rate_limiter import outbound
        raise RateLimitError(f"DuckDuckGo rate limit hit: {e}", host=DDG_HOST,
                             retry_in=outbound.blocked_for(DDG_HOST) or None) from e
    except Exception as e:
        logger.warning(f"DuckDuckGo search failed: {e}")
        return _html_fallback()


# ── Google Programmable Search Engine ──

def google_pse_search(query: str, count: Optional[int] = None, time_filter: Optional[str] = None) -> List[dict]:
    """Search using Google PSE (Custom Search JSON API).

    Requires two keys in settings:
      - search_api_key: Google API key
      - google_pse_cx: Programmable Search Engine ID (cx)
    Or env vars GOOGLE_API_KEY and GOOGLE_PSE_CX.
    """
    count = count if count is not None else _get_result_count()
    settings = _get_search_settings()
    api_key = _get_provider_key("google_pse") or os.environ.get("GOOGLE_API_KEY", "")
    cx = (settings.get("google_pse_cx") or "").strip() or os.environ.get("GOOGLE_PSE_CX", "")

    if not api_key or not cx:
        logger.warning("Google PSE: missing API key or CX ID")
        return []

    params = {
        "key": api_key,
        "cx": cx,
        "q": query,
        "num": min(count, 10),  # Google PSE max is 10 per request
    }
    safe = _safesearch_for("google_pse")
    if safe:
        params["safe"] = safe
    if time_filter:
        # dateRestrict: d[number], w[number], m[number], y[number]
        time_map = {"day": "d1", "week": "w1", "month": "m1", "year": "y1"}
        if time_filter in time_map:
            params["dateRestrict"] = time_map[time_filter]

    try:
        response = _paced_request(
            "GET", "https://www.googleapis.com/customsearch/v1", "Google PSE",
            params=params,
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
    except httpx.RequestError as e:
        error_logger.error(f"Google PSE search failed: {e}")
        return []

    try:
        data = response.json()
    except json.JSONDecodeError as e:
        error_logger.error(f"Google PSE returned invalid JSON: {e}")
        return []

    results = []
    for item in data.get("items", [])[:count]:
        url = item.get("link", "")
        if not url:
            continue
        results.append({
            "title": item.get("title", ""),
            "url": url,
            "snippet": item.get("snippet", ""),
        })

    logger.info(f"Google PSE returned {len(results)} results")
    return results


# ── Tavily ──

def tavily_search(query: str, count: Optional[int] = None, time_filter: Optional[str] = None) -> List[dict]:
    """Search using Tavily API. Requires search_api_key or TAVILY_API_KEY env var."""
    count = count if count is not None else _get_result_count()
    api_key = _get_provider_key("tavily") or os.environ.get("TAVILY_API_KEY", "")
    if not api_key:
        logger.warning("Tavily: no API key configured")
        return []

    payload = {
        "query": query,
        "max_results": count,
        "include_answer": False,
    }
    if time_filter:
        time_map = {"day": "day", "week": "week", "month": "month", "year": "year"}
        if time_filter in time_map:
            payload["days"] = {"day": 1, "week": 7, "month": 30, "year": 365}[time_filter]

    try:
        response = _paced_request(
            "POST", "https://api.tavily.com/search", "Tavily",
            json=payload,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
    except httpx.RequestError as e:
        error_logger.error(f"Tavily search failed: {e}")
        return []

    try:
        data = response.json()
    except json.JSONDecodeError as e:
        error_logger.error(f"Tavily returned invalid JSON: {e}")
        return []

    results = []
    for item in data.get("results", [])[:count]:
        url = item.get("url", "")
        if not url:
            continue
        results.append({
            "title": item.get("title", ""),
            "url": url,
            "snippet": item.get("content", ""),
            "age": item.get("published_date", ""),
        })

    logger.info(f"Tavily returned {len(results)} results")
    return results


# ── Serper.dev ──

def serper_search(query: str, count: Optional[int] = None, time_filter: Optional[str] = None) -> List[dict]:
    """Search using Serper.dev API. Requires search_api_key or SERPER_API_KEY env var."""
    count = count if count is not None else _get_result_count()
    api_key = _get_provider_key("serper") or os.environ.get("SERPER_API_KEY", "")
    if not api_key:
        logger.warning("Serper: no API key configured")
        return []

    payload = {
        "q": query,
        "num": count,
    }
    safe = _safesearch_for("serper")
    if safe:
        payload["safe"] = safe
    if time_filter:
        time_map = {"day": "qdr:d", "week": "qdr:w", "month": "qdr:m", "year": "qdr:y"}
        if time_filter in time_map:
            payload["tbs"] = time_map[time_filter]

    try:
        response = _paced_request(
            "POST", "https://google.serper.dev/search", "Serper",
            json=payload,
            headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
    except httpx.RequestError as e:
        error_logger.error(f"Serper search failed: {e}")
        return []

    try:
        data = response.json()
    except json.JSONDecodeError as e:
        error_logger.error(f"Serper returned invalid JSON: {e}")
        return []

    results = []
    for item in data.get("organic", [])[:count]:
        url = item.get("link", "")
        if not url:
            continue
        results.append({
            "title": item.get("title", ""),
            "url": url,
            "snippet": item.get("snippet", ""),
            "age": item.get("date", ""),
        })

    logger.info(f"Serper returned {len(results)} results")
    return results


# ── You.com ──
#
# `B2473`. You.com's Web Search API (`POST https://ydc-index.io/v1/search`,
# `X-API-Key`, documented at you.com/docs/api-reference/search/v1-search).
# A key is required: no install reaches You.com until a person picks it and
# gives one (`Law 16`). Results are `results.web` (and `results.news`), each
# with `title`, `url`, `description`, `snippets` and `page_age`.

_YOU_COM_URL = "https://ydc-index.io/v1/search"


def _you_com_snippet(item: dict) -> str:
    parts = item.get("snippets")
    if isinstance(parts, list):
        joined = " ".join(p.strip() for p in parts[:2] if isinstance(p, str) and p.strip())
        if joined:
            return joined
    description = item.get("description")
    return description.strip() if isinstance(description, str) else ""


def you_com_results(data, count: int) -> List[dict]:
    """The `count` results of a You.com answer, web first, then news, each
    with a URL; anything else in the answer is ignored."""
    block = data.get("results") if isinstance(data, dict) else None
    if not isinstance(block, dict):
        return []
    items = []
    for kind in ("web", "news"):
        part = block.get(kind)
        if isinstance(part, list):
            items.extend(i for i in part if isinstance(i, dict))
    results: List[dict] = []
    seen = set()
    for item in items:
        url = item.get("url")
        if not isinstance(url, str) or not url.strip() or url in seen:
            continue
        seen.add(url)
        results.append({
            "title": str(item.get("title") or ""),
            "url": url.strip(),
            "snippet": _you_com_snippet(item),
            "age": str(item.get("page_age") or ""),
        })
        if len(results) >= count:
            break
    return results


def you_com_search(query: str, count: Optional[int] = None, time_filter: Optional[str] = None) -> List[dict]:
    """Search with You.com's Web Search API. Needs `you_com_api_key` or `YDC_API_KEY`."""
    count = count if count is not None else _get_result_count()
    api_key = _get_provider_key("you_com")
    if not api_key:
        logger.warning("You.com: no API key configured")
        return []
    payload = {"query": query, "count": max(1, min(int(count), 100)),
               "safesearch": _safesearch_for("you_com")}
    if time_filter in ("day", "week", "month", "year"):
        payload["freshness"] = time_filter
    try:
        response = _paced_request(
            "POST", _YOU_COM_URL, "You.com",
            json=payload,
            headers={"X-API-Key": api_key, "Content-Type": "application/json",
                     "Accept": "application/json"},
            timeout=REQUEST_TIMEOUT,
        )
        response.raise_for_status()
    except httpx.RequestError as e:
        error_logger.error(f"You.com search failed: {e}")
        return []
    try:
        data = response.json()
    except json.JSONDecodeError as e:
        error_logger.error(f"You.com returned invalid JSON: {e}")
        return []
    results = you_com_results(data, count)
    logger.info(f"You.com returned {len(results)} results")
    return results
