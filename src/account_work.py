# SPDX-License-Identifier: AGPL-3.0-or-later
"""What Pantheon is doing and holding in memory for one account, ended with it.

Rows and files are filed under a person's name, and `src/account_data.py`
erases them when the account goes. Two things were not in either place:

* **work in progress**: a chat's agent, a scheduled job, a research run, the
  titles and memories written after a reply. Each kept going to its end and
  wrote under the name it started with, whoever had that name by then;
* **what is kept in memory under the name**, or under the workstation account
  made from it: models to pick, zones, open documents, notifications waiting to
  be collected. Most of it goes stale in half a minute, and a name can be taken
  again sooner than that.

`stop` ends the first and `forget` the second, on every copy of Pantheon
(`src/bus.py`). A run also asks for itself, before every step and every tool,
whether its person is still the one it started for (`src.owner_ids.RunsFor`),
so work this module does not know about still ends.

A module that keeps something under a person's name adds itself to `_UNDER_A_NAME`.
"""
from __future__ import annotations

import asyncio
import logging
import sys
from typing import Any, Callable, Iterable, List, Set, Tuple

from src.event_bus import get_task_scheduler

logger = logging.getLogger(__name__)

TOPIC = "account-work"
#: How long a stopped run is given to put down what it was holding.
STOP_WAIT_S = 5.0

#: `(module, name of its dictionary)`: keyed by the person's name or their
#: workstation account, alone or as one part of a tuple. A module that was
#: never loaded holds nothing.
_UNDER_A_NAME: Tuple[Tuple[str, str], ...] = (
    ("routes.code_routes", "_vetted"),
    ("routes.skills_routes", "_skill_audit_jobs"),
    ("routes.skills_routes", "_skill_test_jobs"),
    ("src.agent_tools.workstation_tools", "_HOMES"),
    ("src.code_acp", "_FOUND"),
    ("src.code_dap", "_BREAKPOINTS"),
    ("src.code_dap", "_FOUND"),
    ("src.code_design", "_tailwind"),
    ("src.code_focus", "_latest"),
    ("src.code_live", "_docs"),
    ("src.code_lsp", "_FOUND"),
    ("src.code_lsp", "_STARTING"),
    ("src.code_packs", "_JOBS"),
    ("src.code_pending", "_locks"),
    ("src.code_pending", "_loops"),
    ("src.code_repomap", "_focus"),
    ("src.code_repomap", "_maps"),
    ("src.code_term_keep", "_live"),
    ("src.code_tests", "_LAST"),
    ("src.code_try", "_RUNNING"),
    ("src.desktop_activity", "_feeds"),
    ("src.event_bus", "_document_updated_at"),
    ("src.infra", "_cache"),
    ("src.person_networks", "_cache"),
    ("src.screen_marks", "_store"),
    ("src.vault", "_chat_uses"),
    ("src.vault", "_unlocked_until"),
    ("src.vault_names", "_sent"),
    ("src.workstation_mcp", "_LAST_CHECK"),
    ("src.workstation_pairs", "_marked"),
    ("src.workstation_power", "_seen_up"),
    ("src.workstation_power", "_switches"),
    ("src.workstation_power", "_used"),
)

#: Sessions with a program of the person's at the other end: closed, not dropped.
_SESSIONS: Tuple[str, ...] = ("src.code_acp", "src.code_dap", "src.code_lsp")


def _names(names: Iterable[Any]) -> Set[str]:
    return {str(n).strip().lower() for n in names if str(n or "").strip()}


def _with_accounts(names: Set[str]) -> Set[str]:
    try:
        from src.workstation_access import account_of
        return names | {account_of(n) for n in names}
    except Exception:  # noqa: BLE001 — no workstation set up: only names are used
        return names


def _held_for(key: Any, names: Set[str]) -> bool:
    parts = key if isinstance(key, tuple) else (key,)
    return any(isinstance(p, str) and p.lower() in names for p in parts)


# ── work in progress ────────────────────────────────────────────────────────

def _rows_of(names: Set[str]) -> Tuple[List[str], List[str]]:
    from core.database import ScheduledTask, Session as Chat, SessionLocal
    from sqlalchemy import func
    db = SessionLocal()
    try:
        return tuple([r[0] for r in db.query(m.id).filter(func.lower(m.owner).in_(names)).all()]
                     for m in (Chat, ScheduledTask))
    finally:
        db.close()


async def _stop_here(app_state: Any, names: Set[str], chats: Iterable[str], tasks: Iterable[str]) -> None:
    from src import agent_runs, background_tasks, bg_jobs
    ending = agent_runs.stop_all(chats)
    ending += background_tasks.cancel_for(names)
    handler = getattr(app_state, "research_handler", None)
    for sid, entry in list(getattr(handler, "_active_tasks", {}).items()):
        if isinstance(entry, dict) and str(entry.get("owner") or "").lower() in names:
            handler.cancel_research(sid)
    scheduler = get_task_scheduler()
    if scheduler is not None:
        for task_id in tasks:
            await scheduler.stop_task(task_id)
    for name in ("_skill_audit_jobs", "_skill_test_jobs"):
        held = getattr(sys.modules.get("routes.skills_routes"), name, {})
        for key, jobs in list(held.items()):
            if _held_for(key, names):
                for job in jobs if isinstance(jobs, list) else [jobs]:
                    task = job.get("task") if isinstance(job, dict) else None
                    if isinstance(task, asyncio.Task) and not task.done():
                        task.cancel()
                        ending.append(task)
    mine = set(chats)
    for job in await asyncio.to_thread(bg_jobs.running_in, mine) if mine else []:
        await asyncio.to_thread(bg_jobs.kill, job)
    for module in _SESSIONS:
        found = sys.modules.get(module)
        for account in _with_accounts(names) - names if found is not None else ():
            await found.stop_all(account)
    ending = [t for t in ending if t is not asyncio.current_task()]
    if ending:
        await asyncio.wait(ending, timeout=STOP_WAIT_S)


async def stop(app_state: Any, names: Iterable[Any], *, chats: Iterable[str] = (),
               tasks: Iterable[str] = ()) -> Tuple[List[str], List[str]]:
    """End what is running for the accounts named *names*. Answers their chats
    and scheduled jobs, so work that began while they were being erased can be
    ended once more after the rows that name it are gone."""
    wanted = _names(names)
    chats, tasks = list(chats), list(tasks)
    if not wanted:
        return chats, tasks
    try:
        found = await asyncio.to_thread(_rows_of, wanted)
        chats, tasks = [*chats, *found[0]], [*tasks, *found[1]]
        await _stop_here(app_state, wanted, chats, tasks)
    except Exception:  # noqa: BLE001 — erasing goes on; each run still asks for itself
        logger.warning("Not everything running for %s could be stopped", sorted(wanted), exc_info=True)
    return chats, tasks


# ── what is kept in memory ──────────────────────────────────────────────────

def _forget_here(app_state: Any, names: Set[str]) -> None:
    either = _with_accounts(names)
    for module, name in _UNDER_A_NAME:
        held = getattr(sys.modules.get(module), name, None)
        if isinstance(held, dict):
            for key in [k for k in list(held) if _held_for(k, either)]:
                gone = held.pop(key, None)
                if module == "src.code_live" and gone is not None:
                    gone.gone = True   # whoever still holds it writes nothing more
    people = getattr(sys.modules.get("src.design_access"), "_seen", {})
    for seen in list(people.values()):
        for name in names & set(seen):
            seen.pop(name, None)
    models = getattr(sys.modules.get("routes.model_routes"), "_invalidate_models_cache", None)
    friends = getattr(sys.modules.get("src.phone_a_friend"), "forget_picks", None)
    drops: List[Callable[[], Any]] = [f for f in (models, friends) if callable(f)]
    scheduler = get_task_scheduler()
    if scheduler is not None:
        drops += [lambda n=n: scheduler.forget_owner(n) for n in names]
    for drop in drops:
        try:
            drop()
        except Exception:  # noqa: BLE001 — one that fails goes stale by itself
            logger.warning("Something held in memory for %s stays until it is stale", sorted(names),
                           exc_info=True)


def _renamed_here(app_state: Any, old: str, new: str) -> None:
    scheduler = get_task_scheduler()
    if scheduler is not None:
        scheduler.rename_notifications(old, new)
    _forget_here(app_state, _names([old]))


def renamed(app_state: Any, old: str, new: str) -> None:
    """The person at *old* is at *new* now, on every copy: what waits for them
    to collect goes along, and the rest is looked up again. Their running
    research went along here before its files did (`rename_user`), and does on
    the other copies when they hear of it (`listen`).
    Other work that runs under the old name ends at its next step
    (`src.owner_ids.RunsFor`)."""
    _renamed_here(app_state, old, new)
    from src import bus
    bus.publish(TOPIC, {"names": [old], "now": new})


def forget(app_state: Any, names: Iterable[Any]) -> None:
    """Drop what is held in memory under *names*, here and on other copies."""
    wanted = _names(names)
    if not wanted:
        return
    _forget_here(app_state, wanted)
    from src import bus
    bus.publish(TOPIC, {"names": sorted(wanted)})


def listen(app_state: Any) -> None:
    """Hear another copy say that an account ended or changed its name."""
    from src import bus

    async def _heard(body: Any, _origin: str) -> None:
        names, now = _names((body or {}).get("names") or ()), (body or {}).get("now")
        if now:
            handler = getattr(app_state, "research_handler", None)
            for old in names:
                if handler is not None:
                    await asyncio.to_thread(handler.rename_owner, old, now)
                await asyncio.to_thread(_renamed_here, app_state, old, now)
        elif names:
            await _stop_here(app_state, names, (), ())
            _forget_here(app_state, names)
    bus.on(TOPIC, _heard)
