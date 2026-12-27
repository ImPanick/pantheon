# SPDX-License-Identifier: AGPL-3.0-or-later
import asyncio
import inspect
import json
import time
from typing import Dict, Any

from src.constants import MAX_FETCH_OUTPUT_CHARS, MAX_OUTPUT_CHARS

class WebSearchTool:
    async def execute(self, content: str, ctx: dict) -> dict:
        from src.search import comprehensive_web_search
        progress_cb = ctx.get("progress_cb") if isinstance(ctx, dict) else None
        raw = content.strip()
        query = raw
        time_filter = None
        max_pages = 5
        if raw.startswith("{"):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict) and "query" in parsed:
                    query = str(parsed.get("query", "")).strip()
                    tf = parsed.get("time_filter") or parsed.get("freshness")
                    if isinstance(tf, str) and tf.lower() in ("day", "week", "month", "year"):
                        time_filter = tf.lower()
                    mp = parsed.get("max_pages")
                    if isinstance(mp, int) and 1 <= mp <= 10:
                        max_pages = mp
            except json.JSONDecodeError:
                pass
        if not query:
            query = raw.split("\n")[0].strip()
        if time_filter is None:
            # `B1335`. The ladder lives beside the shared news vocabulary it
            # cites, whole-token (`services/search/query.freshness_for`). These
            # were this module's own substring lists — a fourth vocabulary, and
            # one that reached the SearXNG category, because any `time_filter`
            # sends a query to the news index.
            from services.search.query import freshness_for
            time_filter = freshness_for(query)
        # `B3081`. A model writes the query from the whole conversation, private
        # parts included; those stay here.
        from src import search_subject
        owner = ctx.get("owner") if isinstance(ctx, dict) else None
        asked = query
        query = await asyncio.to_thread(search_subject.for_outside, query, owner)
        if not query:
            return {"error": "web_search: that query was only a private address or name, and it was not sent to "
                             "a search engine. Search for the subject instead.", "exit_code": 1}
        loop = asyncio.get_running_loop()
        started = time.monotonic()
        # `B1806`. Whether this request is capped is asked here, before the
        # search: the search runs in a worker thread, which does not carry the
        # local-endpoint flag `unlimited()` reads, and would answer "capped"
        # for every local model. A capped search is handed the budget so it
        # shares it across every page it fetched; this tool's prefix cut below
        # kept the first page or two and dropped the rest, and the closing
        # instructions with them. Passed only to a search that takes it.
        try:
            from src.runtime_limits import unlimited as _unlimited
            _no_cap = _unlimited()
        except Exception:
            _no_cap = False
        search_kwargs = {"max_pages": max_pages, "time_filter": time_filter,
                         "return_sources": True}
        # A shim that takes no budget is sent none; the hard cut below still
        # bounds what it returns.
        if not _no_cap and search_subject.takes(comprehensive_web_search, "budget"):
            search_kwargs["budget"] = MAX_OUTPUT_CHARS
        if search_subject.takes(comprehensive_web_search, "context"):
            search_kwargs["context"] = search_subject.conversation()
        if progress_cb:
            await progress_cb({
                "elapsed_s": 0,
                "tail": f"Searching web for: {query[:160]}",
            })
        try:
            text, sources = await asyncio.wait_for(
                loop.run_in_executor(
                    None,
                    lambda: comprehensive_web_search(query, **search_kwargs),
                ),
                timeout=30,
            )
        except asyncio.TimeoutError:
            return {
                "error": f"web_search timed out after 30s: {query[:200]}",
                "exit_code": 1,
            }
        except Exception as e:
            return {
                "error": f"web_search failed: {type(e).__name__}: {str(e) or 'no details'}",
                "exit_code": 1,
                "untrusted_content": True,
            }
        if progress_cb:
            # `B904`. The time the search took, measured. This said `30` — the
            # timeout above, not a measurement — on every search, and nothing
            # noticed because the route dropped `tool_progress` in agent mode.
            # Once it arrives, `P4-02` re-anchors the card's clock on
            # `elapsed_s`, and a two-second search would read as thirty.
            await progress_cb({
                "elapsed_s": round(time.monotonic() - started, 1),
                "tail": "Search completed; preparing sources.",
            })
        # The last guard, for a block whose kept lines alone are over budget.
        output = text if _no_cap else (text[:MAX_OUTPUT_CHARS] if len(text) > MAX_OUTPUT_CHARS else text)
        if query != " ".join(asked.split()):
            output = "A private address or name was taken out of the query before it was sent.\n" + output
        if sources:
            output += "\n\n<!-- SOURCES:" + json.dumps(sources) + " -->"
        return {"output": output, "exit_code": 0}

class WebFetchTool:
    async def execute(self, content: str, ctx: dict) -> dict:
        from src.search.content import fetch_webpage_content
        from src.constants import WEB_FETCH_HARD_MAX_BYTES
        raw = content.strip()
        url = ""
        max_bytes = None
        if raw.startswith("{"):
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    url = str(parsed.get("url") or "").strip()
                    # Download-budget override (#3812): "full": true raises the
                    # budget to the hard cap; an explicit max_bytes is clamped
                    # to the hard cap downstream. Default stays the soft cap.
                    if parsed.get("full") is True:
                        max_bytes = WEB_FETCH_HARD_MAX_BYTES
                    mb = parsed.get("max_bytes")
                    if isinstance(mb, int) and mb > 0:
                        max_bytes = mb
            except json.JSONDecodeError:
                url = ""
        if not url:
            url = raw.split("\n")[0].strip()
        if not url or url.startswith("{") or any(c in url for c in (" ", "\t", "\n")):
            return {"error": "web_fetch: provide a single URL or domain, e.g. example.com", "exit_code": 1}
        low = url.lower()
        if "://" in low and not low.startswith(("http://", "https://")):
            return {"error": f"web_fetch: unsupported URL scheme (only http/https): {url[:80]}", "exit_code": 1}
        if not low.startswith(("http://", "https://")):
            url = "https://" + url
        loop = asyncio.get_running_loop()
        try:
            _owner = (ctx or {}).get("owner")

            def _fetch():
                # `B1459`: the LAN is the agent's, for a person allowed the
                # workstation — granted here, in the thread that fetches.
                from src.outbound_fetch import lan_reach_for
                with lan_reach_for(_owner):
                    return _fetch_inner()

            def _fetch_inner():
                kwargs = {"timeout": 10}
                try:
                    sig = inspect.signature(fetch_webpage_content)
                    if "max_bytes" in sig.parameters:
                        kwargs["max_bytes"] = max_bytes
                except (TypeError, ValueError):
                    # Some deployed/test shims may not expose a signature.
                    # Prefer compatibility over failing the whole fetch.
                    pass
                return fetch_webpage_content(url, **kwargs)

            # `B1475`. In a copy of this context: a context variable does not
            # cross `run_in_executor` on its own, and the run's network scope
            # and the person its networks are read for are both ones.
            import contextvars
            ctx_copy = contextvars.copy_context()
            result = await asyncio.wait_for(
                loop.run_in_executor(None, ctx_copy.run, _fetch),
                timeout=30,
            )
        except asyncio.TimeoutError:
            return {"error": f"web_fetch: timed out fetching {url}", "exit_code": 1}
        except Exception as e:
            return {"error": f"web_fetch: {url}: {e}", "exit_code": 1}
        err = result.get("error")
        text = (result.get("content") or "").strip()
        title = result.get("title") or ""

        if not text:
            if err:
                return {
                    "error": f"web_fetch: {url}: {err}",
                    "exit_code": 1,
                    "untrusted_content": True,
                }
            return {"error": f"web_fetch: {url}: no readable text content (not HTML, or the page needs JS/login)", "exit_code": 1}

        # Tell the model when the download budget cut the body short and how
        # to get the rest, instead of silently presenting a partial page as
        # the whole thing.
        size_note = ""
        if result.get("truncated"):
            fetched = result.get("fetched_bytes") or 0
            total = result.get("total_bytes")
            total_txt = f" of {total:,} bytes" if total else ""
            size_note = (
                f"[partial content: download stopped at {fetched:,} bytes{total_txt}. "
                f'Re-call with {{"url": "{url}", "full": true}} to fetch up to '
                f"{WEB_FETCH_HARD_MAX_BYTES:,} bytes.]\n\n"
            )

        # The notice must lead the output so the MAX_OUTPUT_CHARS trim below can
        # never drop it. The title is untrusted, uncapped page content, so a
        # giant title ahead of the notice could push it out of range; keep the
        # notice first and cap the title as a second guard.
        if len(title) > 300:
            title = title[:300] + "..."
        header = (f"# {title}\n" if title else "") + f"Source: {url}\n\n"
        output = size_note + header + text
        try:
            from src.runtime_limits import unlimited as _unlimited
            _no_cap = _unlimited()
        except Exception:
            _no_cap = False
        # `B1403`. A fetched page gets its own, larger budget, and when it is
        # still too long the notice **leads** — the same reasoning the
        # `size_note` above already follows, for the same reason: a marker at
        # the end of 30,000 characters is a marker the model has long since
        # stopped reading, and the one thing it must not do is fill the missing
        # tail from memory. Measured: at the old shared 10,000 an official news
        # article arrived as its own table of contents plus release-date
        # preamble, with the `Loot` section the person asked about past the cut
        # and `[...truncated]` as the last four words. The model invented the
        # rest and said it was sourced.
        if not _no_cap and len(output) > MAX_FETCH_OUTPUT_CHARS:
            _kept = MAX_FETCH_OUTPUT_CHARS
            _total = len(output)
            _cut_note = (
                f"[TRUNCATED: this page is {_total:,} characters and you are "
                f"reading the first {_kept:,}. The rest is NOT below. If what "
                "you need is in a later section, say so and fetch that section "
                "directly — a URL with its anchor, or a narrower page. Do not "
                "fill in the missing part from memory, and do not describe "
                "anything you have not read here as sourced.]\n\n"
            )
            output = _cut_note + output[:_kept] + "\n\n[...truncated — see the notice at the top]"
        return {"output": output, "exit_code": 0}
