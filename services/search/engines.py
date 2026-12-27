# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which outside engines a SearXNG search is sent to, and what they said back
(`B3080`).

SearXNG has no index: it forwards a query to other people's engines, and
which ones is the operator's choice (`P16-10`). Three things about that
choice were not true, each measured against the pinned image:

- **It did not hold.** SearXNG adds the engines named in ``engines=`` to every
  engine of the category named in ``categories=`` (`webadapter.parse_generic`),
  and both were sent, so a search pinned to three engines also went to Google,
  Brave, DuckDuckGo, Startpage and Wikipedia. Only the engines are named now.
- **A name the instance does not have was worse than useless.** SearXNG drops
  an unknown name, and with none left it searches the whole category. An
  engine upstream removes took the pin with it. The names are checked against
  what the instance says it has (``/config``), and a search with none left is
  refused here, in words, rather than sent everywhere.
- **What the engines answered was logged and dropped.** SearXNG reports the
  ones that did not answer with their reason (``unresponsive_engines``); a
  search every engine refused came back as an empty list, which is what "no
  such page" looks like.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Dict, List, Optional, Sequence, Tuple

from .analytics import SearchDownError

logger = logging.getLogger(__name__)

SETTING = "searxng_engines"
ENV = "SEARXNG_GENERAL_ENGINES"

_ROSTER_SECONDS = 300.0
_roster_lock = threading.Lock()
_rosters: Dict[str, Tuple[float, Optional[Dict[str, dict]]]] = {}

# The last thing each engine said, for Settings: ``{name: (state, words, at)}``.
_answers_lock = threading.Lock()
_answers: Dict[str, Tuple[str, str, float]] = {}

FIX = ("Open Settings → Search to pick other engines for SearXNG, or a provider with a key, "
       "and press Test.")


def parse(raw) -> List[str]:
    """``"bing, google cse"`` or a list, as names, once each."""
    items = raw if isinstance(raw, (list, tuple)) else str(raw or "").split(",")
    out = []
    for item in items:
        name = " ".join(str(item).split()).lower()
        if name and name not in out:
            out.append(name)
    return out


def chosen(settings: Optional[dict], stock: str) -> List[str]:
    """The operator's engines: Settings, then the environment, then stock."""
    from src.settings import env_backed
    return parse(env_backed(settings or {}, SETTING, ENV, stock))


def roster(instance: str, get=None) -> Optional[Dict[str, dict]]:
    """``{engine: its row}`` as the instance's own ``/config`` lists them, kept
    a few minutes; None when it does not say (an older or locked instance), and
    then the names are sent as they are."""
    now = time.monotonic()
    with _roster_lock:
        hit = _rosters.get(instance)
        if hit and now - hit[0] < _ROSTER_SECONDS:
            return hit[1]
    got: Optional[Dict[str, dict]] = None
    try:
        if get is None:
            from src import paced_http
            get = paced_http.get_sync
        r = get(f"{instance}/config", timeout=5)
        if getattr(r, "status_code", 0) == 200:
            rows = (r.json() or {}).get("engines")
            if isinstance(rows, list):
                got = {str(e.get("name", "")).lower(): e for e in rows
                       if isinstance(e, dict) and e.get("name")} or None
    except Exception as e:  # noqa: BLE001 — not saying is an answer: send the names
        logger.debug("SearXNG /config was not read: %s", e)
        got = None
    with _roster_lock:
        # One that did not answer is asked again soon: it may be starting.
        _rosters[instance] = (now if got else now - _ROSTER_SECONDS + 20, got)
    return got


def forget(instance: Optional[str] = None) -> None:
    with _roster_lock:
        if instance is None:
            _rosters.clear()
        else:
            _rosters.pop(instance, None)


def usable(names: Sequence[str], here: Optional[Dict[str, dict]]) -> List[str]:
    """The chosen engines this instance has. All of them when it does not say."""
    if here is None:
        return list(names)
    return [n for n in names if n in here]


def dated(names: Sequence[str], here: Optional[Dict[str, dict]]) -> List[str]:
    """The ones of ``names`` that can search by date. SearXNG passes over an
    engine that cannot, without a word, when a search names a date range."""
    if here is None:
        return list(names)
    return [n for n in names if here.get(n, {}).get("time_range_support")]


# ----------------------------------------------------------------------
# What an engine's answer means
# ----------------------------------------------------------------------

def plain(reason: str) -> str:
    """An engine's reason as SearXNG words it, in plain words."""
    low = str(reason or "").lower()
    held = ", and SearXNG is leaving it alone for a while" if "suspended" in low else ""
    if "captcha" in low:
        return "asked for a CAPTCHA" + held
    if "too many" in low or "429" in low:
        return "says it is getting too many requests" + held
    if "denied" in low or "403" in low:
        return "refused the request" + held
    if "timeout" in low or "timed out" in low:
        return "took too long to answer"
    if any(w in low for w in ("connection", "network", "proxy", "ssl", "http")):
        return "could not be reached" + held
    if any(w in low for w in ("parsing", "crash", "unexpected", "api")):
        return "answered in a way SearXNG could not read"
    return f"did not answer ({str(reason).strip()[:80]})" if str(reason or "").strip() else "did not answer"


def shown(name: str) -> str:
    known = {"duckduckgo": "DuckDuckGo", "google cse": "Google", "google": "Google (direct)", "bing": "Bing", "searxng": "SearXNG"}
    return known.get(name, name[:1].upper() + name[1:])


def unanswered(data) -> List[Tuple[str, str]]:
    """``[(engine, reason)]`` from SearXNG's ``unresponsive_engines``."""
    rows = data.get("unresponsive_engines") if isinstance(data, dict) else None
    out = []
    for row in rows or []:
        if isinstance(row, (list, tuple)) and row:
            out.append((str(row[0]).lower(), str(row[1]) if len(row) > 1 else ""))
    return out


#: General web engines a person may pick, best known first. What this SearXNG
#: has is read from it; this only keeps its currency and translation helpers,
#: and its several hundred single-site engines, out of the list.
WEB_ENGINES = ("google cse", "duckduckgo", "bing", "brave", "startpage", "google", "mojeek", "qwant", "yahoo",
               "yep", "yandex", "marginalia", "mwmbl", "wiby", "presearch", "wikipedia")


def listing(instance: str, names: Sequence[str]) -> List[dict]:
    """The engines to choose from, for Settings: the chosen ones first, each
    with whether this instance has it and what it said last."""
    here = roster(instance)
    said = last_answers()
    offered = list(names) + [n for n in WEB_ENGINES if n not in names and here is not None and n in here]
    out = []
    for n in offered:
        have = here is None or n in here
        last = said.get(n) if have else None
        out.append({"name": n, "label": shown(n), "chosen": n in names, "here": have,
                    "state": last["state"] if last else ("" if have else "gone"),
                    "words": last["words"] if last else ("" if have else "is not in this SearXNG any more"),
                    "at": last["at"] if last else None})
    return out


def note(asked: Sequence[str], data, found: int) -> None:
    """Keep what each engine that was asked just said, for Settings."""
    bad = dict(unanswered(data))
    gave = set()
    for r in (data.get("results") if isinstance(data, dict) else None) or []:
        if isinstance(r, dict):
            gave.update(str(e).lower() for e in (r.get("engines") or [r.get("engine")]) if e)
    now = time.time()
    with _answers_lock:
        for n in asked:
            if n in bad:
                _answers[n] = ("blocked", plain(bad[n]), now)
            elif n in gave:
                _answers[n] = ("answered", "answered", now)
            else:
                _answers[n] = ("empty", "answered with nothing", now)


def last_answers() -> Dict[str, dict]:
    with _answers_lock:
        return {n: {"state": s, "words": w, "at": at} for n, (s, w, at) in _answers.items()}


def _listed(parts: Sequence[str]) -> str:
    parts = list(parts)
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def blocked(bad: Sequence[Tuple[str, str]]) -> SearchDownError:
    """Every engine that was asked refused: search is down, not empty."""
    said = _listed([f"{shown(n)} {plain(r)}" for n, r in bad])
    return SearchDownError(f"No search engine answered: {said}.", fix=FIX, engines=bad)


def none_here(names: Sequence[str]) -> SearchDownError:
    said = _listed([shown(n) for n in names]) or "none"
    return SearchDownError(
        f"This SearXNG has none of the engines Pantheon is set to ask ({said}).",
        fix=FIX, engines=[(n, "not in this SearXNG") for n in names])


def unreachable(instance: str, error: Exception) -> SearchDownError:
    import httpx
    if isinstance(error, httpx.HTTPStatusError):
        why = f"it answered HTTP {error.response.status_code}"
    elif isinstance(error, httpx.TimeoutException):
        why = "it took too long to answer"
    elif isinstance(error, httpx.TransportError):
        why = "nothing answered there"
    else:
        why = "its answer could not be read"
    from core.log_safety import redact_url
    where = redact_url(instance) or "its address"
    return SearchDownError(
        f"SearXNG, the search service, is not working at {where}: {why}.",
        fix="Check that its container is running (docker compose ps searxng), or set its address in Settings → Search.")
