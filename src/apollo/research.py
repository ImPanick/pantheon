# SPDX-License-Identifier: AGPL-3.0-or-later
"""`DR-4`. A lead researches the outside world itself (`fleet` action `research`).

The owner, 2026-12-10: Apollo should "spawn a deep research state when it needs
ideas or inspiration etc... and it needs to research sources to gather a lot of
context/information externally without talking to the user about the task if it
can source the info itself", for things like "modern UI/UX design, and other
extravagant and elaborate design inspiration".

So a lead that needs prior art, design references or outside facts runs a
focused Deep Research run and waits for it, inside its own run, and gets back
the claims with their quotes and pages to build on. What it can source it does
not ask the person; what only the person can decide still goes to them
(`fleet` `escalate`).

The run is held to the goal's own rules:

* it runs on the model the lead runs on, so a local goal researches locally
  and a space kept local never reaches a paid model (`spaces.LOCAL_ONLY`);
* a paid model's tokens are charged to the task and its goal (`budget.charge`),
  and a goal whose paid budget is spent does not start one (`budget.may_spend`);
  a local model is never counted;
* it reads the public web only: never the person's library, mail or files, and
  nothing is written to their Research library (the report comes back to the
  lead, and the run shows while it goes in the research panel and in Apollo's
  pane, marked as Apollo's);
* the pages it read are outside content, and reach the lead as such;
* it reads the web as `web_search` does, so a lead that doesn't hold
  `web_search` (a teammate cut to its parent's kit) can't research either,
  and one task runs one research run at a time.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from src.apollo.errors import ApolloRefused

logger = logging.getLogger(__name__)

QUESTION_MAX = 600
MINUTES_DEFAULT = 5
MINUTES_RANGE = (1, 10)
ROUNDS_MAX = 4
CLAIMS_BACK = 40
REPORT_BACK = 6000
NO_QUESTION = "research needs a question: what you want to find out, in a sentence."
NO_WEB = "Research reads the web, and this run holds no web_search. Ask a teammate that does, or carry on."
ONE_AT_A_TIME = "A research run for this task is still going. Wait for it, or carry on with web_search."
KEEP_SECONDS = 600     # a finished run stays in the panel this long, then goes


def _minutes(raw: Any) -> int:
    try:
        n = int(raw)
    except (TypeError, ValueError):
        return MINUTES_DEFAULT
    return max(MINUTES_RANGE[0], min(MINUTES_RANGE[1], n))


def _sites(raw: Any) -> Optional[List[str]]:
    if not raw:
        return None
    from src import research_retrieval as rr
    text = ", ".join(str(x) for x in raw) if isinstance(raw, list) else str(raw)
    return rr.parse_sites(text[:500]) or None


def running_for(task_id: str) -> bool:
    from src.research_handler import live
    return any(isinstance(e, dict) and e.get("apollo_task") == task_id and e.get("status") == "running"
               for e in list(live()._active_tasks.values()))


def where(owner: str, session_id: Any) -> Dict[str, Any]:
    """The lead's task and the model it runs on, or `ApolloRefused` with the
    sentence the lead reads: not a lead, a space kept local on a paid model,
    or a goal whose paid budget is spent."""
    from core.database import SessionLocal, ScheduledTask
    from src.apollo import budget as B
    from src.apollo.fleet import root_of
    from src.apollo.fleet_tool import NOT_A_LEAD, task_of_run
    from src.apollo.runs import goal_model
    db = SessionLocal()
    try:
        task = task_of_run(db, owner, session_id)
        if task is None:
            raise ApolloRefused(NOT_A_LEAD)
        from src.apollo.fleet import _held
        if "web_search" not in _held(db, owner, task)["tools"]:
            raise ApolloRefused(NO_WEB)
        if running_for(task.id):
            raise ApolloRefused(ONE_AT_A_TIME)
        st = (db.query(ScheduledTask).filter(ScheduledTask.session_id == str(session_id),
                                             ScheduledTask.owner == owner).first())
        url = getattr(st, "endpoint_url", None)
        model = getattr(st, "model", None)
        if not (url and model):
            g_url, g_model, _picked = goal_model(db, owner, task)
            url, model = url or g_url, model or g_model
        if not (url and model):
            from src.task_endpoint import resolve_task_endpoint
            t_url, t_model, _h = resolve_task_endpoint(owner=owner)
            url, model = url or t_url, model or t_model
        if not (url and model):
            raise ApolloRefused("There's no model to research with. Carry on with web_search.")
        if task.space_id:
            from src.apollo import spaces as S
            sc = S.scope(db, owner, task.space_id, "memory")
            if sc.local_only and B.billed(url):
                raise ApolloRefused(S.LOCAL_ONLY.format(name=sc.names.get(sc.edge, "This space")))
        root = root_of(db, task)
        for t in {id(task): task, id(root): root}.values():
            ok, sentence = B.may_spend(t, url)
            if not ok:
                raise ApolloRefused(sentence)
        from src.task_scheduler import _registered_endpoint_headers
        headers = _registered_endpoint_headers(url, owner, db=db) or {}
        return {"task_id": task.id, "title": task.title, "url": url, "model": model,
                "headers": headers}
    finally:
        db.close()


def charge(task_id: str, tokens: int, endpoint_url: Optional[str]) -> int:
    """The research run's paid tokens, on the task and on its goal. A local
    model charges nothing (`budget.charge`)."""
    if not tokens:
        return 0
    from core.database import ApolloTask, SessionLocal
    from src.apollo import budget as B
    from src.apollo.fleet import root_of
    db = SessionLocal()
    try:
        task = db.query(ApolloTask).filter(ApolloTask.id == task_id).first()
        if task is None:
            return 0
        n = B.charge(task, tokens, endpoint_url)
        root = root_of(db, task)
        if root is not task:
            B.charge(root, tokens, endpoint_url)
        db.commit()
        return n
    finally:
        db.close()


def back_to_lead(question: str, researcher, report: str) -> str:
    """What the lead reads: the claims with their quotes and pages first, so
    it builds on sources and not on a summary, then the report, cut."""
    ledger = getattr(researcher, "ledger", None)
    entries = list(getattr(ledger, "entries", None) or [])
    lines = [f"Research on: {question}"]
    if entries:
        lines.append(f"{len(entries)} claims from {len({e.get('url') for e in entries})} pages "
                     f"(newest {min(len(entries), CLAIMS_BACK)} below). Cite the page when you use one.")
        for e in entries[-CLAIMS_BACK:]:
            quote = str(e.get("quote") or "").strip()
            quote = f' "{quote[:240]}"' if quote else ""
            lines.append(f"- [{e.get('id')}] {str(e.get('claim') or '')[:300]}.{quote} ({e.get('url')})")
    else:
        lines.append("It found no claims it could tie to a page.")
    text = (report or "").strip()
    if text:
        lines.append("")
        lines.append("Report:")
        lines.append(text[:REPORT_BACK] + (" [cut]" if len(text) > REPORT_BACK else ""))
    return "\n".join(lines)


async def research(owner: str, session_id: Any, args: Dict[str, Any]) -> Dict[str, Any]:
    """Run a focused Deep Research run for the lead of `session_id` and hand
    its findings back. Shows in the research panel and Apollo's pane while it
    runs; nothing is saved to the person's library."""
    question = " ".join(str(args.get("question") or args.get("topic") or "").split())[:QUESTION_MAX]
    # `B3081`. A lead writes the question; what is private in it stays here.
    from src import search_subject
    question = await asyncio.to_thread(search_subject.for_outside, question, owner)
    if not question:
        return {"error": NO_QUESTION, "exit_code": 1}
    try:
        spot = await asyncio.to_thread(where, owner, session_id)
    except ApolloRefused as refused:
        return {"error": refused.sentence, "exit_code": 1}

    from src.deep_research import DeepResearcher
    from src.research_handler import live, research_light_llm, research_run_settings
    from src.research_retrieval import enabled_academic_sources
    from src.settings import get_setting

    minutes = _minutes(args.get("minutes"))
    research_handler = live()
    max_tokens, ex_timeout, ex_conc = research_run_settings(get_setting)
    rid = f"ap-{uuid.uuid4().hex[:12]}"
    entry = {"task": None, "researcher": None, "query": question, "status": "running",
             "progress": {}, "result": None, "started_at": time.time(),
             "category": args.get("category") or None, "owner": owner,
             # `DR-4`. Whose run this is, for the research panel and Apollo's pane.
             "by": "apollo", "apollo_task": spot["task_id"]}

    def on_progress(event):
        entry["progress"] = event

    researcher = DeepResearcher(
        llm_endpoint=spot["url"], llm_model=spot["model"], llm_headers=spot["headers"],
        max_rounds=ROUNDS_MAX, min_rounds=2, max_time=minutes * 60,
        max_report_tokens=max_tokens, extraction_timeout=ex_timeout,
        extraction_concurrency=ex_conc, progress_callback=on_progress,
        category=args.get("category") or None,
        verify_report=bool(get_setting("research_verify_report", True)),
        # The public web only: never the person's own documents.
        owner=owner, use_library=False, sites=_sites(args.get("sites")),
        semantic_rerank=bool(get_setting("research_semantic_rerank", True)),
        search_fanout=bool(get_setting("research_search_fanout", True)),
        academic_sources=enabled_academic_sources(),
        parallel=get_setting("research_parallel", "auto"),
        # Charged in full to the goal below, so the run counts every paid
        # token, not only a team's.
        count_tokens=True,
        # `DR-5`. The person's light work model, held to the same rule: it
        # never moves work from a model that costs nothing to one billed.
        light_llm=await asyncio.to_thread(research_light_llm, spot["url"], spot["model"], owner),
    )
    entry["researcher"] = researcher
    research_handler.track(rid, entry)
    started = time.time()
    report, status = "", "done"
    try:
        # The run's own clock stops it; this is the backstop for a model call
        # that never returns.
        report = await asyncio.wait_for(researcher.research(question),
                                        timeout=minutes * 60 + 300)
        if researcher._cancelled:
            status = "cancelled"
    except asyncio.TimeoutError:
        researcher.cancel()
        report = researcher.evolving_report or ""
        status = "done" if report else "error"
    except asyncio.CancelledError:
        researcher.cancel()
        entry["status"] = "cancelled"
        research_handler.forget(rid)
        raise
    except Exception as exc:
        logger.warning("Apollo research run %s failed: %s", rid, exc, exc_info=True)
        report = researcher.evolving_report or ""
        status = "done" if report else "error"
        if not report:
            entry["result"] = str(exc)
    finally:
        used = researcher._meter.used if researcher._meter.billed else 0
        await asyncio.to_thread(charge, spot["task_id"], used, spot["url"])

    if status != "error":
        entry["result"] = research_handler._format_research_report(
            question, report, researcher.get_stats(), time.time() - started)
    entry["status"] = status
    if status != "error":
        # Kept in the person's research Library like any run they started,
        # labelled as Apollo's, so its report and evidence stay openable
        # after the live entry goes.
        await asyncio.to_thread(research_handler._save_result, rid, entry)
    asyncio.get_running_loop().call_later(KEEP_SECONDS, research_handler.forget, rid)
    if status == "error":
        return {"error": f"The research run failed: {entry.get('result') or 'no report'}. "
                         "Carry on with web_search.", "exit_code": 1}
    said = back_to_lead(question, researcher, report)
    if status == "cancelled":
        said = "The person stopped this research run; here is what it had.\n" + said
    return {"output": said, "exit_code": 0, "untrusted_content": True,
            "research_session_id": rid}
