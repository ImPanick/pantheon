# SPDX-License-Identifier: AGPL-3.0-or-later
# Apache-2.0 §4(b) change notice. This file is part of the Deep Research
# pipeline adapted from Tongyi DeepResearch (Alibaba-NLP / Tongyi Lab),
# licensed Apache-2.0. It is NOT Tongyi's original: it has been changed.
# Changed by Odysseus, and further by Pantheon: the warning when a result
# cannot be marked consumed (`P3-17`), the `research_completed` event (`P8-23`),
# the removal of an unused `generate_plan` (`B1470`), one reading of a research
# run's numbers for the panel and the scheduler (`B1796`), thinking off on the
# query rewrite and the reachability probe (`B2129`), no legacy research_engine
# fallback (`B2150`), why a run stopped as a sentence (`B3080`) and the SPDX line above (`P0-18`).
#
# Upstream licence text (Tongyi DeepResearch): licenses/DeepResearch-Apache-2.0.txt
# Attribution: CREDITS.md
# This file as distributed in Pantheon: AGPL-3.0-or-later, see LICENSE.

# src/research_handler.py
"""Handler for research service integration with expandable UI support.

Uses the IterResearch-style DeepResearcher (LLM-in-the-loop) as the engine,
falling back to a basic web search if it fails.

Includes a task registry so research survives page refreshes and can be cancelled.
"""
import asyncio
import json
import logging
import re
import time
from pathlib import Path
from typing import Optional, Dict

from src.research_utils import strip_thinking, is_low_quality
from src.constants import DEEP_RESEARCH_DIR

logger = logging.getLogger(__name__)

RESEARCH_DATA_DIR = Path(DEEP_RESEARCH_DIR)
_RESEARCH_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9-]{1,128}$")


def _bounded_int(value, *, default: int, minimum: int, maximum: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError, OverflowError):   # `B1796`: `1e309` is infinity
        return default
    return max(minimum, min(maximum, n))


def research_run_settings(get_setting, *, extraction_timeout=None, extraction_concurrency=None):
    """``(max_report_tokens, extraction_timeout, extraction_concurrency)`` for
    a research run, read one way by the research panel and by a scheduled or
    workflow research (`B1796`, where a bare ``int()`` stopped every run on
    one stored value that was not a number). A value that is not a usable
    number is its default, as ``DEFAULT_SETTINGS`` has it, and a number
    outside the Settings page's own range is held to it. A timeout or
    concurrency the caller passes is used in place of the stored one."""
    return (
        _bounded_int(get_setting("research_max_tokens", 16384),
                     default=16384, minimum=1024, maximum=10_000_000),
        _bounded_int(extraction_timeout if extraction_timeout is not None
                     else get_setting("research_extraction_timeout_seconds", 90),
                     default=90, minimum=15, maximum=3600),
        _bounded_int(extraction_concurrency if extraction_concurrency is not None
                     else get_setting("research_extraction_concurrency", 3),
                     default=3, minimum=1, maximum=12),
    )


LIGHT_PREFIX = "research_light"


def research_light_llm(main_url: Optional[str], main_model: Optional[str] = None,
                       owner: Optional[str] = None):
    """`DR-5`. ``(url, model, headers)`` for a run's light work (the category,
    its searches and reading pages), from the Deep Research card's Light work
    model, or None when the run's own model does it all.

    None when the setting is empty (it never falls back to the Utility or chat
    model, as the main research model does), when it does not resolve to a
    model, when it is the run's own model, and when it would move work off a
    model that costs nothing onto one that is billed: a run on a local model
    stays local, so its pages are never sent to a paid model the person did
    not point this run at."""
    try:
        from src.settings import get_user_setting_pair, load_settings
        ep_id, _model = get_user_setting_pair(f"{LIGHT_PREFIX}_endpoint_id", f"{LIGHT_PREFIX}_model",
                                              owner or "", load_settings())
    except Exception:  # noqa: BLE001
        return None
    if not ep_id:
        return None
    try:
        from src.endpoint_resolver import resolve_endpoint
        url, model, headers = resolve_endpoint(LIGHT_PREFIX, owner=owner)
    except Exception as exc:  # noqa: BLE001
        logger.info("research: light model did not resolve (%s)", exc)
        return None
    if not url or not model:
        return None
    from src import research_workers
    if research_workers.billed(url) and not research_workers.billed(main_url):
        logger.info("research: light model is billed and the run's model is not; not used")
        return None
    if url == main_url and model == main_model:
        return None
    return (url, model, headers)


def _format_probe_failure(model: str, exc: Exception) -> str:
    """Turn a failed research model probe into a user-facing message."""
    detail = getattr(exc, "detail", None)
    status = getattr(exc, "status_code", None)
    err = str(detail if detail is not None else exc).strip()

    if status in {401, 403} or "401" in err or "API key" in err or "Unauthorized" in err:
        return f"Model '{model}' requires an API key. Check your endpoint configuration."

    if status and err:
        return f"Model '{model}' probe failed: {err}"

    if err:
        return f"Cannot reach model '{model}' — {err}"

    return f"Cannot reach model '{model}' — check that the endpoint is running and accessible."


def _research_json_path(session_id: str) -> Optional[Path]:
    if not isinstance(session_id, str) or not _RESEARCH_SESSION_ID_RE.fullmatch(session_id):
        return None
    root = RESEARCH_DATA_DIR.resolve()
    path = (RESEARCH_DATA_DIR / f"{session_id}.json").resolve()
    try:
        path.relative_to(root)
    except ValueError:
        return None
    return path


class ResearchHandler:
    """Handles research service operations with iterative deep research."""

    def __init__(self):
        # `B2150`. A legacy `ResearchOrchestrator` was tried here first, by a
        # bare `from research_engine import ...`. No such module is in the tree,
        # the requirements or the image, so every boot logged that it was not
        # found; and a bare top-level import runs whatever file of that name
        # sits first on `sys.path`. DeepResearcher replaced it; a failed run
        # falls back to `_handle_research_failure`'s basic search.
        self._active_tasks: Dict[str, dict] = {}
        RESEARCH_DATA_DIR.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # Query synthesis & planning
    # ------------------------------------------------------------------

    async def synthesize_query(
        self, sess, latest_message: str,
        llm_endpoint: str, llm_model: str, llm_headers: dict = None,
    ) -> str:
        """Synthesize the conversation into a single focused research query.

        Reads the session history and latest message to produce a clear,
        specific research question that captures the user's full intent.
        Falls back to the latest message if synthesis fails.
        """
        # Build conversation context from history
        history = getattr(sess, 'history', [])

        # A bare affirmation ("yes", "ok", "go ahead") is the user accepting the
        # clarifying-question round, NOT a research topic — researching the word
        # "yes" is the classic failure here. When synthesis can't run or fails,
        # fall back to the earliest substantive user message (the original ask)
        # rather than the literal follow-up.
        #
        # Match on an explicit affirmation/continuation phrase only (plus the
        # empty/punctuation-only case). We deliberately do NOT use a length
        # heuristic: a short answer like "UK", "C++", or "Rust" is a real topic
        # in a clarification flow and must be left untouched.
        _AFFIRMATIONS = {
            "yes", "y", "yeah", "yep", "yup", "sure", "sure thing", "ok", "okay",
            "k", "kk", "go", "go ahead", "go for it", "do it", "please",
            "yes please", "sounds good", "continue", "proceed", "lets go",
            "let's go", "yes go ahead",
        }

        def _normalize(text: str) -> str:
            return (text or "").strip().lower().strip("!.? ")

        def _fallback() -> str:
            normalized = _normalize(latest_message)
            if normalized and normalized not in _AFFIRMATIONS:
                return latest_message  # short or long, it's a real topic
            # Affirmation, or empty/punctuation-only: use the original ask.
            for m in history:
                c = (m.content or "").strip()
                if m.role == "user" and c and _normalize(c) not in _AFFIRMATIONS:
                    return c
            return latest_message

        if len(history) <= 1:
            return _fallback()  # No conversation to synthesize

        # Take last 6 messages max for context
        recent = history[-6:]
        convo = "\n".join(
            f"{'User' if m.role == 'user' else 'Assistant'}: {m.content[:500]}"
            for m in recent if m.content
        )
        convo += f"\nUser: {latest_message}"

        try:
            from src.llm_core import llm_call_async

            response = await llm_call_async(
                url=llm_endpoint,
                model=llm_model,
                messages=[{"role": "user", "content":
                    "Read this conversation and write a single, specific research query that captures "
                    "what the user wants to know. Include all relevant context, constraints, and preferences "
                    "they mentioned. Output ONLY the research query — nothing else.\n\n"
                    f"Conversation:\n{convo}"
                }],
                temperature=0.1,
                max_tokens=200,
                headers=llm_headers,
                timeout=15,
                max_retries=1,
                # `B2129`. One line in 200 tokens: a thinking model spent them
                # on reasoning and the rewrite fell back to the raw message.
                thinking=False,
            )
            query = strip_thinking(response).strip().strip('"\'')
            if query and len(query) > 5:
                return query
        except Exception as e:
            logger.warning(f"Query synthesis failed: {e}")

        return _fallback()

    # (`B1470`: `generate_plan` — a plan "for user review before starting research" —
    # was here with no caller; `deep_research._create_plan` makes the plan.)

    # ------------------------------------------------------------------
    # Task registry — background research with persistence
    # ------------------------------------------------------------------

    def rename_owner(self, old_owner: str, new_owner: str) -> int:
        """Move in-flight research tasks from one owner key to another."""
        old_key = str(old_owner or "").strip().lower()
        new_key = str(new_owner or "").strip().lower()
        if not old_key or not new_key:
            return 0

        changed = 0
        for entry in list(self._active_tasks.values()):
            if not isinstance(entry, dict):
                continue
            if str(entry.get("owner", "")).strip().lower() == old_key:
                entry["owner"] = new_key
                changed += 1
        return changed

    def track(self, session_id: str, entry: dict) -> None:
        """`DR-4`. Show a run that someone else drives, such as an Apollo
        lead's own research (`src/apollo/research.py`), in the research panel
        and Apollo's pane, and let the person stop it there. The entry has the
        same keys a panel run's has; its id is held to the same pattern."""
        if not _RESEARCH_SESSION_ID_RE.fullmatch(str(session_id or "")):
            raise ValueError(f"not a research session id: {session_id!r}")
        self._active_tasks[session_id] = entry

    def forget(self, session_id: str) -> None:
        """`DR-4`. Drop a tracked run that saves nothing to disk."""
        self._active_tasks.pop(session_id, None)

    def start_research(
        self,
        session_id: str,
        query: str,
        llm_endpoint: str,
        llm_model: str,
        max_time: int = 300,
        hard_timeout: int = None,
        llm_headers: dict = None,
        on_complete: callable = None,
        prior_report: str = "",
        prior_findings: list = None,
        prior_urls: set = None,
        max_rounds: int = 20,
        search_provider: str = None,
        category: str = None,
        extraction_timeout: int = None,
        extraction_concurrency: int = None,
        owner: str = "",
        prior_evidence: list = None,
        use_library: bool = None,
        sites: list = None,
        parallel: str = None,
        review_plan: bool = False,
        resume_state: dict = None,
        options: dict = None,
        heavy: int = 1,
    ) -> dict:
        """Start research as a background task. Returns task info dict.

        `DR-7`: ``review_plan`` shows the plan before any search;
        ``resume_state`` carries on a stopped run; ``options`` are the run's
        own settings (no key, no URL), saved with its checkpoint so it can be
        carried on.

        max_rounds is the safety cap; the AI's _should_stop decision (after
        min_rounds) terminates the loop earlier in normal operation.
        """
        if _research_json_path(session_id) is None:
            raise ValueError("Invalid research session_id")

        # Resolve the hard wall-clock timeout from settings when the caller
        # didn't pin one. Local / edge models routinely need more than the
        # old 600s default to finish a deep-research synthesis. A setting of
        # 0 disables the cap entirely (unlimited run); any other value is
        # bounded to [60, 86400] so a misconfigured settings.json can't
        # explode into a multi-day hang.
        if hard_timeout is None:
            from src.settings import get_setting
            try:
                raw_timeout = int(get_setting("research_run_timeout_seconds", 1800))
            except (TypeError, ValueError):
                raw_timeout = 1800
            if raw_timeout <= 0:
                hard_timeout = None  # 0 = no wall-clock cap (asyncio.wait_for timeout=None)
            else:
                hard_timeout = _bounded_int(
                    raw_timeout,
                    default=1800,
                    minimum=60,
                    maximum=86400,
                )

        # Cancel any existing research for this session
        if session_id in self._active_tasks:
            existing = self._active_tasks[session_id]
            if existing.get("status") == "running":
                self.cancel_research(session_id)

        entry = {
            "task": None,
            "researcher": None,
            "query": query,
            "status": "running",
            "progress": {},
            "result": None,
            "started_at": time.time(),
            "category": category,
            # SECURITY: track ownership so all reads / saves can filter by user.
            "owner": owner or "",
        }
        self._active_tasks[session_id] = entry

        def on_checkpoint(state):   # `DR-7`
            self._write_checkpoint(session_id, {
                "query": query, "owner": owner or "", "by": entry.get("by") or "you",
                "options": dict(options or {}), "state": state, "saved_at": time.time(),
            })

        def on_progress(event):
            entry["progress"] = event

        _completed = False

        def _guarded_complete(*args, **kwargs):
            nonlocal _completed
            if _completed:
                return
            _completed = True
            if on_complete:
                on_complete(*args, **kwargs)

        async def _run():
            # Hard wall-clock timeout — saves partial results if an LLM call hangs
            # hard_timeout passed from start_research()
            try:
                result = await asyncio.wait_for(
                    self.call_research_service(
                        query, llm_endpoint, llm_model,
                        max_time=max_time,
                        progress_callback=on_progress,
                        _task_entry=entry,
                        llm_headers=llm_headers,
                        prior_report=prior_report,
                        prior_findings=prior_findings,
                        prior_urls=prior_urls,
                        max_rounds=max_rounds,
                        search_provider=search_provider,
                        category=category,
                        extraction_timeout=extraction_timeout,
                        extraction_concurrency=extraction_concurrency,
                        prior_evidence=prior_evidence,
                        owner=owner,
                        use_library=use_library,
                        sites=sites,
                        parallel=parallel,
                        review_plan=review_plan,
                        resume_state=resume_state,
                        checkpoint=on_checkpoint,
                        heavy=heavy,
                    ),
                    timeout=hard_timeout,
                )
                entry["result"] = result
                entry["status"] = "done"
                self._save_result(session_id, entry)
                self.drop_checkpoint(session_id)   # `DR-7`: finished, nothing to carry on
                # Persist to DB via callback (ensures result survives even if SSE disconnected)
                try:
                    sources = entry.get("sources", [])
                    researcher = entry.get("researcher")
                    findings = self._extract_raw_findings(researcher.findings) if researcher and researcher.findings else []
                    _guarded_complete(session_id, result, sources, findings)
                except Exception as cb_err:
                    logger.error(f"on_complete callback failed: {cb_err}")
            except asyncio.TimeoutError:
                logger.error(f"Research hard timeout ({hard_timeout}s) for session {session_id}")
                entry["status"] = "error"
                # If we have partial results, save what we have
                researcher = entry.get("researcher")
                if researcher and researcher.evolving_report:
                    entry["result"] = self._format_research_report(
                        query, researcher.evolving_report,
                        researcher.get_stats(), hard_timeout,
                    )
                    entry["status"] = "done"
                    self._save_result(session_id, entry)
                    try:
                        sources = self._extract_sources(researcher.findings) if researcher.findings else []
                        findings = self._extract_raw_findings(researcher.findings) if researcher.findings else []
                        _guarded_complete(session_id, entry["result"], sources, findings)
                    except Exception as e:
                        logger.warning(f"on_complete callback failed in timeout branch: {e}")
                else:
                    entry["result"] = f"Research timed out after {hard_timeout}s. The model may be too slow for deep research."
                on_progress({"phase": "error", "message": f"Research timed out after {hard_timeout}s"})
            except asyncio.CancelledError:
                entry["status"] = "cancelled"
                raise
            except Exception as e:
                logger.error(f"Background research failed: {e}", exc_info=True)
                # Preserve partial findings if available (mirrors timeout branch)
                researcher = entry.get("researcher")
                if researcher and researcher.evolving_report:
                    _elapsed = time.time() - entry["started_at"]
                    entry["result"] = self._format_research_report(
                        query, researcher.evolving_report,
                        researcher.get_stats(), _elapsed,
                    )
                    entry["status"] = "done"
                    self._save_result(session_id, entry)
                    try:
                        sources = self._extract_sources(researcher.findings) if researcher.findings else []
                        findings = self._extract_raw_findings(researcher.findings) if researcher.findings else []
                        _guarded_complete(session_id, entry["result"], sources, findings)
                    except Exception as cb_err:
                        logger.warning(f"on_complete callback failed in error branch: {cb_err}")
                    on_progress({"phase": "warning", "message": f"Research finished with errors — partial results saved ({_elapsed:.0f}s elapsed)"})
                else:
                    entry["result"] = str(e)
                    entry["status"] = "error"

        task = asyncio.create_task(_run())
        entry["task"] = task
        return {"session_id": session_id, "status": "running", "query": query}

    def get_status(self, session_id: str) -> Optional[dict]:
        """Get current research status for a session."""
        if session_id in self._active_tasks:
            entry = self._active_tasks[session_id]
            result = {
                "status": entry["status"],
                "progress": entry["progress"],
                "query": entry["query"],
                "started_at": entry["started_at"],
            }
            # avg_duration is a historical figure over completed reports on
            # disk; get_avg_duration() globs and JSON-parses the whole research
            # dir, so compute it at most once per active stream (memoized on the
            # entry) instead of on every ~1s SSE poll. The disk branch below
            # never used it, so it no longer pays that cost at all.
            if "_avg_duration" not in entry:
                entry["_avg_duration"] = self.get_avg_duration()
            avg = entry["_avg_duration"]
            if avg is not None:
                result["avg_duration"] = round(avg, 1)
            return result
        # Check disk for completed research (skip consumed results)
        path = _research_json_path(session_id)
        if path is None:
            return None
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("consumed"):
                    return None
                return {
                    "status": data.get("status", "done"),
                    "progress": {},
                    "query": data.get("query", ""),
                    "started_at": data.get("started_at", 0),
                }
            except Exception:
                pass
        return None

    def cancel_research(self, session_id: str) -> bool:
        """Cancel running research for a session."""
        if session_id not in self._active_tasks:
            return False
        entry = self._active_tasks[session_id]
        if entry["status"] != "running":
            return False
        researcher = entry.get("researcher")
        if researcher:
            researcher.cancel()
        task = entry.get("task")
        if task and not task.done():
            task.cancel()
        entry["status"] = "cancelled"
        return True

    # ------------------------------------------------------------------
    # `DR-7`. Steering a run, the plan review, and carrying on a stopped run
    # ------------------------------------------------------------------
    def _running_researcher(self, session_id: str, owner: str):
        entry = self._active_tasks.get(session_id)
        if not entry or entry.get("status") != "running" or entry.get("owner", "") != (owner or ""):
            return None
        return entry.get("researcher")

    def steer(self, session_id: str, note: str, owner: str) -> bool:
        researcher = self._running_researcher(session_id, owner)
        return bool(researcher is not None and researcher.steer(note))

    def confirm_plan(self, session_id: str, owner: str, sub_questions=None, note: str = "") -> bool:
        researcher = self._running_researcher(session_id, owner)
        return bool(researcher is not None and researcher.confirm_plan(sub_questions, note))

    @staticmethod
    def _checkpoint_path(session_id: str) -> Optional[Path]:
        path = _research_json_path(session_id)
        return path.with_suffix(".ckpt") if path is not None else None

    def _write_checkpoint(self, session_id: str, data: dict) -> None:
        path = self._checkpoint_path(session_id)
        if path is None:
            return
        try:
            tmp = path.with_suffix(".ckpt.tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            tmp.replace(path)
        except Exception as e:
            logger.warning("Could not save research checkpoint %s: %s", session_id, e)

    def load_checkpoint(self, session_id: str, owner: str) -> Optional[dict]:
        """The saved state of a stopped run, only to its owner."""
        path = self._checkpoint_path(session_id)
        if path is None or not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(data, dict) or data.get("owner", "") != (owner or ""):
            return None
        return data

    def drop_checkpoint(self, session_id: str) -> None:
        path = self._checkpoint_path(session_id)
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                # A checkpoint left behind only lists a finished run as one to
                # carry on; the next finish or a Delete removes it.
                pass

    def resumable(self, owner: str) -> list:
        """This person's runs that stopped before they finished (cancelled, out
        of time, failed, or cut off by a restart), newest first."""
        out = []
        try:
            files = list(Path(RESEARCH_DATA_DIR).glob("*.ckpt"))
        except Exception:
            return out
        for path in files:
            sid = path.stem
            entry = self._active_tasks.get(sid)
            if entry and entry.get("status") == "running":
                continue
            data = self.load_checkpoint(sid, owner)
            if not data:
                continue
            st = data.get("state") or {}
            out.append({
                "session_id": sid, "query": data.get("query", ""),
                "rounds": st.get("rounds", 0), "claims": len(st.get("evidence") or []),
                "saved_at": data.get("saved_at", 0), "by": data.get("by") or "you",
            })
        out.sort(key=lambda r: r["saved_at"], reverse=True)
        return out[:20]

    def get_result(self, session_id: str) -> Optional[str]:
        """Get the completed research result."""
        if session_id in self._active_tasks:
            entry = self._active_tasks[session_id]
            if entry["status"] in ("done", "error", "cancelled"):
                return entry.get("result")
        # Check disk (skip consumed results)
        path = _research_json_path(session_id)
        if path is None:
            return None
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if data.get("consumed"):
                    return None
                return data.get("result")
            except Exception:
                pass
        return None

    def get_stopped_why(self, session_id: str) -> str:
        """`B3080`: the same, as a sentence with the engine's own reason."""
        return self._stopped_field(session_id, "stopped_why")

    def get_stopped(self, session_id: str) -> str:
        """`BRAIN-M-6` (P23-02). Why a run that found nothing stopped — the
        researcher's `stopped` while it is in memory, else the saved one."""
        return self._stopped_field(session_id, "stopped")

    def _stopped_field(self, session_id: str, field: str) -> str:
        entry = self._active_tasks.get(session_id)
        researcher = entry.get("researcher") if entry else None
        if researcher is not None:
            return str(getattr(researcher, field, "") or "")
        path = _research_json_path(session_id)
        if path is None or not path.exists():
            return ""
        try:
            return str(json.loads(path.read_text(encoding="utf-8")).get(field) or "")
        except Exception:
            return ""

    def get_sources(self, session_id: str) -> Optional[list]:
        """Get deduplicated source list from research findings."""
        # Check in-memory first
        if session_id in self._active_tasks:
            entry = self._active_tasks[session_id]
            if entry.get("sources"):
                return entry["sources"]
            researcher = entry.get("researcher")
            if researcher and getattr(researcher, "findings", None):
                return self._extract_sources(researcher.findings)
        # Check disk
        path = _research_json_path(session_id)
        if path is None:
            return None
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                return data.get("sources")
            except Exception:
                pass
        return None

    def get_raw_findings(self, session_id: str) -> Optional[list]:
        """Get raw per-source findings for display."""
        if session_id in self._active_tasks:
            entry = self._active_tasks[session_id]
            researcher = entry.get("researcher")
            if researcher and getattr(researcher, "findings", None):
                return self._extract_raw_findings(researcher.findings)
        # Check disk
        path = _research_json_path(session_id)
        if path is None:
            return None
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                return data.get("raw_findings")
            except Exception as e:
                logger.warning(f"Failed to read raw findings for {session_id}: {e}")
        return None

    @staticmethod
    def evidence_of(researcher) -> list:
        """`DR-1`. The researcher's evidence ledger as plain dicts ([] when none)."""
        ledger = getattr(researcher, "ledger", None)
        entries = getattr(ledger, "entries", None)
        return [dict(e) for e in entries] if isinstance(entries, list) else []

    def get_evidence(self, session_id: str) -> list:
        """`DR-1`. A run's evidence ledger: live while it runs, else from disk."""
        entry = self._active_tasks.get(session_id)
        if entry and entry.get("researcher") is not None:
            ev = self.evidence_of(entry["researcher"])
            if ev:
                return ev
        path = _research_json_path(session_id)
        if path is None or not path.exists():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return []
        ev = data.get("evidence") if isinstance(data, dict) else None
        return [e for e in ev if isinstance(e, dict)] if isinstance(ev, list) else []

    @staticmethod
    def _extract_sources(findings: list) -> list:
        """Extract deduplicated [{url, title}] from findings, filtering low-quality ones."""
        seen = set()
        sources = []
        for f in findings:
            if not isinstance(f, dict):
                continue
            url = f.get("url", "")
            title = f.get("title", "") or url
            summary = f.get("summary", "") or f.get("evidence", "")
            if url and url not in seen and not is_low_quality(summary):
                seen.add(url)
                entry = {"url": url, "title": title}
                og_img = f.get("og_image", "")
                if og_img:
                    entry["image"] = og_img
                sources.append(entry)
        return sources

    @staticmethod
    def _extract_raw_findings(findings: list) -> list:
        """Extract [{url, title, summary}] for per-source findings display, filtering junk."""
        try:
            items = []
            for f in findings:
                if not isinstance(f, dict):
                    continue
                url = f.get("url", "")
                title = f.get("title", "") or "Untitled"
                summary = f.get("summary", "")
                evidence = f.get("evidence", "")
                content = summary if summary else (evidence[:2000] if evidence else "")
                if url and content and not is_low_quality(content):
                    items.append({"url": url, "title": title, "summary": content})
            return items
        except Exception as e:
            logger.warning(f"Failed to extract raw findings: {e}")
            return []

    def get_avg_duration(self) -> Optional[float]:
        """Compute average research duration from completed results on disk."""
        durations = []
        try:
            for p in RESEARCH_DATA_DIR.glob("*.json"):
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    if data.get("status") == "done":
                        started = data.get("started_at", 0)
                        completed = data.get("completed_at", 0)
                        if started and completed and completed > started:
                            durations.append(completed - started)
                except Exception:
                    continue
        except Exception:
            pass
        if durations:
            return sum(durations) / len(durations)
        return None

    def clear_result(self, session_id: str):
        """Mark result as consumed so it won't be re-rendered on refresh.

        Keeps the JSON on disk so visual reports can be generated later.
        """
        self._active_tasks.pop(session_id, None)
        path = _research_json_path(session_id)
        if path is None:
            return
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                data["consumed"] = True
                path.write_text(json.dumps(data), encoding="utf-8")
            except Exception as exc:
                # `P3-17`: this write is the only record that the result was
                # handed over. Swallowed, the same research result is consumed
                # again on the next pass.
                logger.warning("Failed to mark research result %s consumed: %s", path.name, exc)

    def _save_result(self, session_id: str, entry: dict):
        """Persist completed research result to disk."""
        try:
            path = _research_json_path(session_id)
            if path is None:
                logger.error("Refusing to save research result for invalid session_id: %r", session_id)
                return
            # Extract and cache sources + raw findings
            sources = []
            raw_findings = []
            researcher = entry.get("researcher")
            if researcher and getattr(researcher, "findings", None):
                sources = self._extract_sources(researcher.findings)
                raw_findings = self._extract_raw_findings(researcher.findings)
            entry["sources"] = sources

            data = {
                "query": entry["query"],
                "status": entry["status"],
                "result": entry["result"],
                "raw_report": entry.get("raw_report", ""),
                "sources": sources,
                "raw_findings": raw_findings,
                # `DR-1`. The evidence ledger the report was written from, so a
                # follow-up run keeps its claims and the Library can show them.
                "evidence": self.evidence_of(researcher),
                "sub_questions": list(getattr(researcher, "sub_questions", None) or []),
                "stats": entry.get("stats"),
                "category": entry.get("category"),
                # `BRAIN-M-6` (P23-02): why a run with nothing in it stopped.
                "stopped": getattr(researcher, "stopped", "") or "",
                "stopped_why": getattr(researcher, "stopped_why", "") or "",   # `B3080`
                "started_at": entry["started_at"],
                "completed_at": time.time(),
                # SECURITY: stamp owner so route handlers can filter by user.
                "owner": entry.get("owner", ""),
                # `DR-4`. Whose run it was: an Apollo lead's is labelled so.
                "by": entry.get("by") or "you",
            }
            path.write_text(json.dumps(data), encoding="utf-8")
            logger.info(f"Research result saved to {path}")
            try:
                from src.event_bus import fire_event
                # `P8-23`. Which report, so "when research finishes, email it"
                # can say which one finished.
                fire_event("research_completed", entry.get("owner") or None,
                           {"session_id": session_id,
                            "topic": entry.get("query")})
            except Exception:
                logger.debug("research_completed event dispatch failed", exc_info=True)
        except Exception as e:
            logger.error(f"Failed to save research result: {e}")

    def _get_session_json(self, session_id: str) -> Optional[dict]:
        """Load the saved research JSON for a session, if it exists."""
        path = _research_json_path(session_id)
        if path is None:
            return None
        if path.exists():
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                pass
        return None

    def get_report_html(self, session_id: str) -> Optional[str]:
        """Generate the visual HTML report for a session (always fresh from JSON)."""
        json_path = _research_json_path(session_id)
        if json_path is None:
            return None
        if not json_path.exists():
            logger.warning(f"No JSON found for visual report: {json_path}")
            return None

        try:
            from src.visual_report import generate_visual_report

            data = json.loads(json_path.read_text(encoding="utf-8"))
            report_md = data.get("raw_report") or data.get("result", "")
            html_content = generate_visual_report(
                question=data.get("query", ""),
                report_markdown=report_md,
                sources=data.get("sources"),
                stats=data.get("stats"),
                category=data.get("category"),
                session_id=session_id,
                hidden_images=data.get("hidden_images") or [],
                evidence=data.get("evidence") or [],  # `DR-1`
                sub_questions=data.get("sub_questions") or [],
            )
            logger.info(f"Visual report generated for {session_id}")
            return html_content
        except Exception as e:
            logger.error(f"Failed to generate visual report: {e}")
            return None

    def hide_image(self, session_id: str, image_url: str) -> bool:
        """Add image_url to the persisted hidden_images list for a research."""
        path = _research_json_path(session_id)
        if path is None:
            return False
        if not path.exists():
            return False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            hidden = data.get("hidden_images") or []
            if image_url not in hidden:
                hidden.append(image_url)
                data["hidden_images"] = hidden
                path.write_text(json.dumps(data), encoding="utf-8")
                logger.info(f"Hid image {image_url[:80]} for research {session_id}")
            return True
        except Exception as e:
            logger.error(f"Failed to hide image: {e}")
            return False

    def unhide_all_images(self, session_id: str) -> bool:
        """Clear the hidden_images list for a research."""
        path = _research_json_path(session_id)
        if path is None:
            return False
        if not path.exists():
            return False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            data["hidden_images"] = []
            path.write_text(json.dumps(data), encoding="utf-8")
            logger.info(f"Cleared hidden_images for research {session_id}")
            return True
        except Exception as e:
            logger.error(f"Failed to unhide images: {e}")
            return False

    @staticmethod
    async def _probe_endpoint(endpoint: str, model: str, headers: dict = None):
        """Quick probe to verify the LLM endpoint/model responds before research."""
        from src.llm_core import llm_call_async
        try:
            logger.info(f"Probing {model} at {endpoint} (has_auth={bool(headers and 'Authorization' in (headers or {}))})")
            await llm_call_async(
                url=endpoint,
                model=model,
                messages=[{"role": "user", "content": "hi"}],
                temperature=0,
                max_tokens=5,
                headers=headers,
                timeout=15,
                thinking=False,   # `B2129`: a reachability probe, five tokens
                max_retries=1,
            )
            logger.info(f"Endpoint probe OK: {model}")
        except Exception as e:
            logger.error(f"Probe failed for {model}: {e}")
            raise RuntimeError(_format_probe_failure(model, e)) from e

    async def call_research_service(
        self,
        query: str,
        llm_endpoint: str,
        llm_model: str,
        max_time: int = 300,
        progress_callback=None,
        _task_entry: dict = None,
        llm_headers: dict = None,
        prior_report: str = "",
        prior_findings: list = None,
        prior_urls: set = None,
        max_rounds: int = 20,
        search_provider: str = None,
        category: str = None,
        extraction_timeout: int = None,
        extraction_concurrency: int = None,
        prior_evidence: list = None,
        owner: str = None,
        use_library: bool = None,
        sites: list = None,
        parallel: str = None,
        review_plan: bool = False,
        resume_state: dict = None,
        checkpoint=None,
        heavy: int = 1,
    ) -> str:
        """
        Run iterative deep research using the LLM-in-the-loop DeepResearcher.

        Args:
            query: Research question
            llm_endpoint: LLM endpoint URL for chat completions
            llm_model: Model name/ID
            max_time: Maximum research time in seconds (default 5 minutes)
            _task_entry: Internal - registry entry to store researcher ref
            prior_report: Previous report to continue from.
            prior_findings: Previous findings to build on.
            prior_urls: URLs already visited (won't re-fetch).
            prior_evidence: The previous run's evidence ledger (`DR-1`).
            owner: Whose run it is; scopes the library search (`DR-2`).
            use_library: Read the person's own documents too (`DR-2`); None
                takes `research_use_library`.
            sites: Hold the web search to these sites (`DR-2`).
            parallel: Off, Auto or a team size for this run (`DR-3`); None
                takes `research_parallel`.

        Returns:
            Formatted research report with expandable section and summary
        """
        is_continuation = bool(prior_report)
        logger.info(f"{'Continuing' if is_continuation else 'Starting'} IterResearch Deep Research")
        logger.info(f"Query: {query}")
        logger.info(f"LLM: {llm_endpoint} / {llm_model}")
        logger.info(f"Max time: {max_time}s")
        if is_continuation:
            logger.info(f"Prior: {len(prior_findings or [])} findings, {len(prior_urls or set())} URLs")

        # Probe the endpoint before committing to a long research run
        if progress_callback:
            progress_callback({"phase": "probing", "model": llm_model})
        await self._probe_endpoint(llm_endpoint, llm_model, llm_headers)

        try:
            from src.deep_research import DeepResearcher
            from src.research_retrieval import enabled_academic_sources

            from src.settings import get_setting
            _max_report_tokens, _extraction_timeout, _extraction_concurrency = research_run_settings(
                get_setting, extraction_timeout=extraction_timeout,
                extraction_concurrency=extraction_concurrency)
            _planning_timeout = _bounded_int(
                get_setting("research_planning_timeout_seconds", _extraction_timeout),
                default=_extraction_timeout,
                minimum=15,
                maximum=3600,
            )
            _query_timeout = _bounded_int(
                get_setting("research_query_timeout_seconds", _extraction_timeout),
                default=_extraction_timeout,
                minimum=15,
                maximum=3600,
            )

            researcher = DeepResearcher(
                llm_endpoint=llm_endpoint,
                llm_model=llm_model,
                llm_headers=llm_headers,
                max_rounds=max_rounds,
                # `DR-1`. Was max(2, max_rounds - 2): Auto and chat pass 20,
                # so the stop decision was first asked in round 18 and every
                # run ended on the clock instead. Two rounds, then the
                # evidence coverage and the model decide.
                min_rounds=min(2, max(1, max_rounds)),
                max_time=max_time,
                max_report_tokens=_max_report_tokens,
                extraction_timeout=_extraction_timeout,
                planning_timeout=_planning_timeout,
                query_timeout=_query_timeout,
                extraction_concurrency=_extraction_concurrency,
                progress_callback=progress_callback,
                search_provider=search_provider,
                category=category,
                verify_report=bool(get_setting("research_verify_report", True)),
                # `DR-2`. What the run reads.
                owner=owner or None,
                use_library=(bool(get_setting("research_use_library", False))
                             if use_library is None else bool(use_library)),
                sites=sites,
                semantic_rerank=bool(get_setting("research_semantic_rerank", True)),
                search_fanout=bool(get_setting("research_search_fanout", True)),
                academic_sources=enabled_academic_sources(),
                # `DR-3`. Researchers at once, and the paid-token cap on them.
                parallel=(get_setting("research_parallel", "auto")
                          if parallel is None else parallel),
                # `DR-5`. The light work on the light model, when one is set.
                light_llm=await asyncio.to_thread(research_light_llm, llm_endpoint, llm_model, owner),
                # `DR-7`. The plan shown first, a stopped run carried on, and
                # its state saved each round.
                review_plan=bool(review_plan),
                resume_state=resume_state,
                checkpoint=checkpoint,
                # `DR-8`. k independent runs merged and verified, opt-in.
                heavy=heavy or 1,
            )
            if _task_entry is not None:
                _task_entry["researcher"] = researcher

            start_time = time.time()
            report = await researcher.research(
                query,
                prior_report=prior_report,
                prior_findings=prior_findings,
                prior_urls=prior_urls,
                prior_evidence=prior_evidence,
            )
            elapsed = time.time() - start_time

            stats = researcher.get_stats()
            logger.info("IterResearch completed successfully")
            for key, value in stats.items():
                logger.info(f"  {key}: {value}")

            # Store raw report and stats for visual report generation
            if _task_entry is not None:
                _task_entry["raw_report"] = strip_thinking(report)
                _task_entry["stats"] = stats

            return self._format_research_report(query, report, stats, elapsed)

        except Exception as e:
            logger.error(f"DeepResearcher failed: {e}", exc_info=True)
            return await self._fallback_research(query, llm_endpoint, llm_model, max_time, str(e))

    async def _fallback_research(
        self, query: str, llm_endpoint: str, llm_model: str,
        max_time: int, primary_error: str,
    ) -> str:
        """Fall back to a basic web search when DeepResearcher fails."""
        return self._handle_research_failure(query, primary_error)

    def _format_research_report(
        self, query: str, full_report: str, stats: dict, elapsed: float,
    ) -> str:
        """Format research report (markdown only — sources/findings handled by frontend)."""
        full_report = strip_thinking(full_report)
        summary_lines = [
            f"**Duration:** {elapsed:.1f}s",
            f"**Rounds:** {stats.get('Rounds', stats.get('Findings', '?'))}",
            f"**Queries:** {stats.get('Queries', stats.get('Searches', '?'))}",
            f"**URLs Analyzed:** {stats.get('URLs', '?')}",
        ]
        # `DR-1`. How many claims the report rests on, and how many of its
        # cited sentences held when checked against their quotes.
        if stats.get("Evidence"):
            summary_lines.append(f"**Evidence:** {stats['Evidence']} claims")
        if stats.get("Supported"):
            summary_lines.append(f"**Supported:** {stats['Supported']}")
        if stats.get("Library"):
            summary_lines.append(f"**Your library:** {stats['Library']} documents")
        if stats.get("Sites"):
            summary_lines.append(f"**Held to:** {stats['Sites']}")
        summary_text = " | ".join(summary_lines)

        formatted = f"""---

## Research Summary

{summary_text}

---

{full_report}
"""
        return formatted

    def _handle_research_failure(self, query: str, error: str) -> str:
        """Handle research failure with fallback to basic search."""
        try:
            logger.info("Attempting fallback to basic web search...")
            from src.search import comprehensive_web_search

            search_result = comprehensive_web_search(query)

            return f"""## Research Failed - Basic Search Fallback

**Query:** {query}

**Error:** {error}

**Note:** The deep research engine encountered an error. Here are basic search results instead:

---

### Basic Web Search Results

{search_result}

---

**To fix deep research:**
1. Check that your LLM endpoint and search provider are properly configured
2. Verify network connectivity
3. Review application logs for detailed error information

Try the web search toggle for simpler queries, or fix the research engine for comprehensive analysis.
"""

        except Exception as e2:
            logger.error(f"Fallback search also failed: {e2}", exc_info=True)
            return f"""## Complete Research Failure

**Primary Error:** {error}
**Fallback Error:** {str(e2)}

**Please check:**
1. Search provider configuration in Settings -> Search Settings
2. Network connectivity to search APIs
3. Application logs for detailed error information
4. That SearXNG is running (if using SearXNG)

**Debug Info:**
- Search config endpoint: `/api/search/config`
- Test basic search toggle with a simple query first
"""


# `DR-4`. The app's one research handler, for code that has no route or chat
# handler to be given it (an Apollo lead's own research, `src/apollo/research.py`):
# its runs must be in the same list the research panel reads. `app_initializer`
# sets it at boot; outside the app (a script, a test) one is made on first use.
_live: Optional["ResearchHandler"] = None


def set_live(handler: "ResearchHandler") -> None:
    global _live
    _live = handler


def live() -> "ResearchHandler":
    global _live
    if _live is None:
        _live = ResearchHandler()
    return _live
