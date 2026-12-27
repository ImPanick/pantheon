# SPDX-License-Identifier: AGPL-3.0-or-later
"""Run a few real searches and print what each engine said (`B3080`, `B3081`).

    python scripts/try_search.py                      # two that used to fail
    python scripts/try_search.py "your own question"

The engines cannot be reached from CI, so this is the check that needs a
machine on the internet. It searches as chat does, through the SearXNG in
SEARXNG_INSTANCE and the engines Pantheon ships with, opens no page, and
writes nothing but the search cache. `scripts/try-search.ps1` runs it beside a
fresh SearXNG without touching a running Pantheon.
"""
import logging
import os
import re
import sys
import time
import urllib.request
from urllib.parse import urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

#: The query, and what the conversation was about when it was asked.
STOCK = (
    ("G292-Z20 max GPU power per slot", ""),
    ("server", "I am fitting a rack server with two EPYC CPUs and want to know about cooling and power supplies."),
)


def wait_for(instance: str, seconds: int = 90) -> bool:
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        try:
            with urllib.request.urlopen(f"{instance}/healthz", timeout=3) as r:
                if r.status == 200:
                    return True
        except OSError:
            time.sleep(1)
    return False


def main(argv) -> int:
    logging.disable(logging.CRITICAL)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    from services.search import comprehensive_web_search
    from services.search import engines
    from services.search.providers import _get_search_instance, searxng_engines

    instance = _get_search_instance()
    if not wait_for(instance):
        print("SearXNG did not start, so nothing was searched.")
        return 1
    good = True
    for query, about in ([(q, "") for q in argv] or STOCK):
        with engines._answers_lock:
            engines._answers.clear()
        report = {}
        block, sources = comprehensive_web_search(
            query, return_sources=True, fetch_content=False, report=report, context=about)
        print(f"\nSearch: {query}" + ("   (in a chat about a rack server)" if about else ""))
        for row in searxng_engines()["engines"]:
            if row["chosen"]:
                print(f"  {row['label']}: {row['words'] or 'was not asked'}")
        if report.get("down"):
            print(f"  Search is down: {report['down']['reason']}")
        print(f"  Pages kept: {len(sources)}")
        for s in sources[:6]:
            site = urlparse(str(s.get("url") or "")).hostname or ""
            print(f"    - {str(s.get('title') or site)[:70]}  ({site})")
        for line in re.findall(r"^(?:Left out|Not read and not listed).*$", block, re.M):
            print("  " + line.strip()[:400])
        good = good and bool(sources)
    print("\nEvery search found pages." if good
          else "\nAt least one search came back with no page; the engines' answers above say why.")
    return 0 if good else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
