# SPDX-License-Identifier: AGPL-3.0-or-later
# Apache-2.0 §4(b) change notice. This file is part of the Deep Research
# pipeline adapted from Tongyi DeepResearch (Alibaba-NLP / Tongyi Lab),
# licensed Apache-2.0. It is NOT Tongyi's original: it has been changed.
# Changed by Odysseus, and further by Pantheon: the bound on concurrent
# searches (`P15-06`) and the SPDX line above (`P0-18`).
# Pantheon also searches the question when the model plans none (`B2029`),
# keeps an evidence ledger the report is written from (`DR-1`), reads by
# meaning, credibility and the person's own chain (`DR-2`), takes a tool's yes (`B97`), splits sub-questions
# (`DR-3`), runs light work light (`DR-5`), holds JSON (`DR-6`), is steered (`DR-7`), runs heavy (`DR-8`), and
# looks first, says when search is down (`B3080`, `B492`) and stays on the subject (`B3081`).
# Upstream licence text (Tongyi DeepResearch): licenses/DeepResearch-Apache-2.0.txt
# Attribution: CREDITS.md
# This file as distributed in Pantheon: AGPL-3.0-or-later, see LICENSE.
# src/deep_research.py
"""
IterResearch-style deep research engine.

Implements an iterative Think→Search→Extract→Synthesize loop where the LLM
drives every decision: what to search, what's relevant, what's missing, and
when to stop.  Inspired by Alibaba's IterResearch approach.
"""
import asyncio
import json
import logging
import re
import time
from datetime import datetime
from typing import Callable, Dict, List, Optional, Set, Tuple

from src.research_utils import strip_thinking, is_low_quality

from src.goal_based_extractor import EXTRACTOR_SYSTEM
from src.prompt_security import untrusted_context_message
from src.research_evidence import (
    EvidenceLedger, bind_citations, canonical_url, domain_of, guard_links, md_label, md_url,
    locate_quote, references_section, select_passages,
)
from src import research_writer
from src import research_retrieval
from src import research_workers

logger = logging.getLogger(__name__)


def current_date_context() -> str:
    """Preamble that grounds query-generation/planning LLMs in the real current
    date. Without it the model falls back to its training-cutoff year and emits
    queries like "best Python tutorials 2025" when the year is actually 2026.
    System TZ-local so it matches what the user sees. Portable strftime only."""
    now = datetime.now().astimezone()
    return (
        f"Today's date is {now.strftime('%B %d, %Y')} ({now.strftime('%Y-%m-%d')}). "
        f"When a search query needs a year or refers to 'latest'/'current'/"
        f"'this year', use {now.strftime('%Y')} or relative wording — never a "
        f"year inferred from training data.\n\n"
    )


_QUESTION_OPENER_RE = re.compile(
    r"^(?:please\s+)?(?:(?:what is|what are|where is|where are|who is|when was|when is|"
    r"how does|how do|can you explain)\s+)?",
    re.IGNORECASE,
)
_CLOSING_PUNCTUATION_RE = re.compile(r"[?!.,;:]+$")


def _question_as_query(question: str) -> str:
    """The research question as one search query, for a planner that gave none.

    `B2029`. Whitespace collapsed, a leading "please" and question opener
    ("what is", "how do", ...) dropped, closing punctuation stripped, at most
    200 characters cut at a word; "" when nothing is left.
    """
    topic = " ".join(str(question or "").split())
    topic = _CLOSING_PUNCTUATION_RE.sub("", _QUESTION_OPENER_RE.sub("", topic)).strip()
    if len(topic) > 200:
        topic = _CLOSING_PUNCTUATION_RE.sub("", topic[:200].rsplit(" ", 1)[0]).strip()
    return topic


def _why_down(failed: Dict[str, Exception]) -> str:
    """Why no provider could search, in plain words, and what to do; "" when
    one is only being held for a moment by the rate limiter (`B492`), which
    the next round may find free again."""
    from services.search.analytics import RateLimitError, SearchDownError
    if any(isinstance(e, RateLimitError) for e in failed.values()):
        return ""
    said, fix = [], ""
    for prov, e in failed.items():
        if isinstance(e, SearchDownError):
            said.append(e.reason)
            fix = fix or e.fix
        else:
            said.append(f"{prov} could not search: {str(e)[:160].rstrip('.')}.")
    return " ".join([*dict.fromkeys(said), fix or "Check the search provider in Settings \u2192 Search."])


# ---------------------------------------------------------------------------
# Prompts
# ---------------------------------------------------------------------------
def _truthy(value) -> bool:
    """A planner's yes, as JSON true or as the word: the model's answer is
    read as a tool argument is (`B97`)."""
    from src.env_flags import tool_arg_truthy
    return tool_arg_truthy(value)


RESEARCH_PLAN_PROMPT = """\
You are a research strategist. Before searching, analyze this question and create a research plan.

**Question:** {question}

Take every name in the question (a product, a model number, a person, a place) exactly as it is written. \
If you do not know what one is, say so in a sub-question ("What is X?"); never decide that it is made by, or is a \
version of, something the question and the first search below do not say.

Break this question down:
1. What are the key sub-topics that need to be covered for a comprehensive answer?
2. What specific data points, facts, or perspectives should we look for?
3. What would a complete, high-quality answer include?

Return a JSON object with:
- "sub_questions": Array of 3-6 specific sub-questions to investigate
- "key_topics": Array of key topics/angles to cover
- "success_criteria": One sentence describing what a complete answer looks like
- "perspectives": Array of 2-4 viewpoints a thorough researcher would read from (for example a practitioner, a critic, a researcher, a regulator, a buyer)
- "time_sensitive": true if the answer depends on recent events, prices, releases or current state; false if it is settled knowledge
- "needs_academic": true if papers or scholarly sources would materially improve the answer; false otherwise

Example:
{{
  "sub_questions": ["What is the cost of living in X?", "How is the healthcare system?"],
  "key_topics": ["economy", "healthcare", "safety", "culture"],
  "success_criteria": "A balanced comparison covering cost, quality of life, and practical considerations.",
  "perspectives": ["recent expat", "local resident", "economist"],
  "time_sensitive": true,
  "needs_academic": false
}}
"""

QUERY_GEN_PROMPT = """\
You are a research assistant planning web searches.

**Original question:** {question}

**Research plan:**
{research_plan}

**What we know so far:**
{report}

**Round:** {round_num}

Generate {num_queries} focused search queries that will help answer the question.
{round_instruction}
{query_rules}

Return ONLY a JSON array of query strings, nothing else.
Example: ["query one", "query two", "query three"]
"""

SYNTHESIZE_PROMPT = """\
You are updating an evolving research report.

**Original question:** {question}

**Current report:**
{report}

**New findings from this round:**
{new_findings}

Integrate the new findings into the existing report. Produce an updated, well-organized \
report that answers the original question as completely as possible given all evidence so far. \
Remove redundancy, resolve contradictions, and maintain logical flow. \
Keep source URLs as inline citations where relevant.

Write only the updated report — no preamble or meta-commentary.
"""

STOP_PROMPT = """\
You are deciding whether a research report is comprehensive enough.

**Original question:** {question}

**Current report:**
{report}

**Rounds completed:** {round_num} of {max_rounds}

Based on the report so far, do we have enough information to answer the question \
comprehensively?  Consider:
- Are the key aspects of the question addressed?
- Are there obvious gaps or unanswered sub-questions?
- Is the evidence sufficient and from multiple sources?

If rounds completed is well below the target, prefer continuing unless the \
report is already exhaustive.

Reply with ONLY "YES" or "NO" followed by a brief one-sentence reason.
Example: "YES — The report covers all major aspects with evidence from multiple sources."
Example: "NO — We still lack information about the economic impact."
"""

FINAL_REPORT_PROMPT = """\
Write a **long, detailed, comprehensive** research report answering this question:

**Question:** {question}

**All collected evidence and analysis:**
{report}

Requirements:
- Write at MINIMUM 1500 words — this should be a thorough, magazine-quality article
- Use clear ## headings and ### subheadings to organize into logical sections
- Each section should have multiple detailed paragraphs, not just bullet points
- Synthesize and analyze the information — explain WHY things matter, draw comparisons, provide context
- Include specific data points, numbers, and statistics from the evidence
- Include source URLs as inline citations [like this](url)
- Note where sources agree and where they disagree
- Add a brief executive summary at the top
- End with a clear conclusion that directly answers the question
- Write in an engaging, informative style — not dry or robotic
"""

# `DR-1`. The extractor asks for atomic claims, each with the sentence of the
# page it rests on and the sub-question it answers; the old three fields stay
# so a reply in the old shape is still read.
CLAIM_EXTRACTOR = EXTRACTOR_SYSTEM.replace(
    'Respond in JSON with exactly these fields: "rational", "evidence", "summary".',
    'Respond in JSON with the fields "rational", "evidence", "summary" and "claims".',
) + """
Also list the page's facts that bear on the goal as "claims": one fact each, with "quote" copied word for word from the page (one or two sentences) and "sq", the number of the sub-question it answers (0 if none fits).
{sub_questions}
Example claim: {{"claim": "X grew 12% in 2025", "quote": "Sales of X rose 12 percent in 2025.", "sq": 1}}
Return the JSON object with "rational", "evidence", "summary" and "claims" (at most 12 claims, an empty list if the page has nothing for the goal).
"""

# `DR-6`. The shapes the run's JSON steps ask for, held to by a local model's
# server; see `research_writer.json_reply`.
_STR = {"type": "string"}
PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "sub_questions": {"type": "array", "items": _STR},
        "key_topics": {"type": "array", "items": _STR},
        "success_criteria": _STR,
        "perspectives": {"type": "array", "items": _STR},
        "time_sensitive": {"type": "boolean"},
        "needs_academic": {"type": "boolean"},
    },
    "required": ["sub_questions", "key_topics", "success_criteria", "perspectives",
                 "time_sensitive", "needs_academic"],
}
QUERIES_SCHEMA = {"type": "array", "items": _STR, "minItems": 1}
CLAIMS_SCHEMA = {
    "type": "object",
    "properties": {
        "rational": _STR, "evidence": _STR, "summary": _STR,
        "claims": {"type": "array", "items": {"type": "object", "properties": {
            "claim": _STR, "quote": _STR, "sq": {"type": "integer"}},
            "required": ["claim", "quote", "sq"]}},
    },
    "required": ["rational", "evidence", "summary", "claims"],
}

# `DR-7`. The plan shown for review carries the one question the planner
# would put to the person, if the question is ambiguous in a way that changes
# the research.
CLARIFY_ASK = (
    '\n- "clarify": one short question to ask the person before researching, only if the '
    'question is ambiguous in a way that would change what to search for; "" otherwise'
)
PLAN_REVIEW_SCHEMA = {
    **PLAN_SCHEMA,
    "properties": {**PLAN_SCHEMA["properties"], "clarify": _STR},
    "required": PLAN_SCHEMA["required"] + ["clarify"],
}
STEER_NOTE_MAX = 500
STEER_NOTES_KEPT = 5

# `DR-8`. Heavy mode: k independent runs of the same question and plan, each
# searching from its own angle, their ledgers merged into one before a single
# verified report. Tongyi's Heavy mode (k trajectories aggregated) is where
# the plan's figure comes from. Opt-in: it costs about k times the work.
HEAVY_MAX = 4
HEAVY_ANGLES = (
    "official, primary and first-hand sources",
    "recent reporting, reviews and expert analysis",
    "critical, dissenting and independent views",
    "data, statistics, benchmarks and technical detail",
)


def _with_sub_questions(plan: str, sqs: List[str]) -> str:
    """The plan text with its sub-questions line replaced by the person's."""
    line = "Sub-questions: " + "; ".join(sqs)
    lines = [ln for ln in (plan or "").split("\n") if not ln.startswith("Sub-questions:")]
    return "\n".join([line] + [ln for ln in lines if ln.strip()])

QUERY_RULES = """\
Each query is 2 to 8 plain words that name the subject in full, so it means the same thing to someone who has not \
read the question ("rack server fan noise", not "server noise"). Write a product, model number or person's name \
exactly as the question or the findings write it. Do not add a maker, a model or a website that neither of them \
names: a wrong guess finds only the wrong thing. No operators (site:, quotes, OR) unless the question asks for them. \
Never put a private detail (an address, a hostname, a name of the person's own machine) in a query."""

COVERAGE_QUERY_PROMPT = """\
You are a research assistant planning web searches.

**Original question:** {question}

**Sub-questions and how well the evidence covers them:**
{coverage}

**Newest findings:**
{recent}

**Already searched:** {searched}

**Round:** {round_num}

Generate {num_queries} focused search queries. {round_instruction} \
Aim at the sub-questions with the least evidence first. Do not repeat a search already made.
{query_rules}

Return ONLY a JSON array of query strings, nothing else.
Example: ["query one", "query two", "query three"]
"""

COVERAGE_STOP_PROMPT = """\
You are deciding whether research can stop.

**Original question:** {question}

**Sub-questions and evidence found:**
{coverage}

**Rounds completed:** {round_num} of {max_rounds}

Is there enough evidence to answer the question well, with each important sub-question \
supported by more than one source? Reply with ONLY "YES" or "NO" followed by a brief reason.
"""

# A sub-question counts as covered with this many claims from this many sites.
COVERED_CLAIMS = 3
COVERED_DOMAINS = 2
# The report is written from the ledger once it holds this many claims; below
# that the old summarising writer runs (a model that gives no claims).
LEDGER_REPORT_MIN = 3

CATEGORY_PROMPTS = {
    "product": """IMPORTANT FORMAT OVERRIDE — this is a PRODUCT research report:
- Structure as a RANKED LIST of products/options (best first)
- For EACH product include: name as ### heading, approximate price, 2-3 sentence summary, **Pros:** bullet list, **Cons:** bullet list, **Where to buy:** URLs as links
- Start with a quick-compare markdown table of top picks (columns: Name, Price, Best For, Rating)
- End with a ## Verdict section picking Best Overall and Best Value
- Still include source citations inline""",

    "comparison": """IMPORTANT FORMAT OVERRIDE — this is a COMPARISON report:
- Create a ## Comparison Table as a markdown table comparing ALL options across key criteria (rows = criteria, columns = options)
- Use checkmarks, ratings, or short values in cells
- Write a ## section per option with its strengths, weaknesses, and ideal use case
- End with ## Best For verdicts (e.g., "**Best for small teams:** Option A because...")
- Include a ## Shared Considerations section for things that apply to all options""",

    "howto": """IMPORTANT FORMAT OVERRIDE — this is a HOW-TO guide:
- Start with ## Quick Guide — a super concise numbered list (one line per step, no details, just the action). Example: 1. Install X  2. Run Y  3. Configure Z
- Then ## Prerequisites listing what's needed before starting
- Then the detailed steps: ## Step 1: ..., ## Step 2: ...
- Each step should have a clear heading and detailed instructions
- Use blockquotes (> ) for tips and warnings: > **Tip:** ... or > **Warning:** ...
- End with ## Common Mistakes section
- Add estimated time and difficulty level near the top""",

    "factcheck": """IMPORTANT FORMAT OVERRIDE — this is a FACT-CHECK report:
- Start with ## The Claim restating what's being checked
- Create ## Evidence For and ## Evidence Against sections
- Each piece of evidence should be a ### with source name, what it found, and how strong the evidence is
- Include a ## Verdict section with one of: **Supported**, **Mixed Evidence**, or **Unsupported**
- End with ## Nuance & Caveats for important context and limitations
- Be balanced and cite sources for every claim""",
}

# ---------------------------------------------------------------------------
# DeepResearcher
# ---------------------------------------------------------------------------
class DeepResearcher:
    """
    Iterative research engine following the IterResearch pattern.

    Each round: LLM generates queries → SearXNG search → LLM extracts from
    top pages → LLM synthesizes into evolving report → LLM decides continue/stop.
    """

    def __init__(
        self,
        llm_endpoint: str,
        llm_model: str,
        llm_headers: Optional[Dict] = None,
        max_rounds: int = 8,
        max_time: int = 300,
        max_urls_per_round: int = 3,
        max_content_chars: int = 15000,
        max_report_tokens: int = 8192,
        extraction_timeout: int = 90,
        planning_timeout: int = 90,
        query_timeout: int = 120,
        extraction_concurrency: int = 3,
        search_concurrency: int = 4,
        min_rounds: int = 2,
        max_empty_rounds: int = 2,
        synthesis_window: int = 10,
        progress_callback: Optional[Callable] = None,
        search_provider: Optional[str] = None,
        category: Optional[str] = None,
        verify_report: bool = True,
        owner: Optional[str] = None,
        use_library: bool = False,
        sites: Optional[List[str]] = None,
        semantic_rerank: bool = True,
        search_fanout: bool = True,
        academic_sources: Optional[List[str]] = None,
        parallel: Optional[str] = "off",
        parallel_token_cap: Optional[int] = None,
        count_tokens: bool = False,
        light_llm: Optional[Tuple[str, str, Optional[Dict]]] = None,
        review_plan: bool = False,
        plan_review_timeout: int = 300,
        resume_state: Optional[Dict] = None,
        checkpoint: Optional[Callable[[Dict], None]] = None,
        heavy: int = 1,
    ):
        # `DR-8`. What this run was made with, for the runs a heavy run spawns.
        self._init_args = {k: v for k, v in locals().items() if k != "self"}
        # `DR-5`. ``(url, model, headers)`` for the light work of a run (the
        # category, the searches and reading pages), or None for the run's
        # own model; `research_handler.research_light_llm` chooses it.
        self.light_llm = tuple(light_llm) if light_llm and light_llm[0] and light_llm[1] else None
        self._light_billed = False
        # `DR-7`. The person's hand on a run: the plan shown before any search
        # (with the one question the planner would ask), notes added while it
        # runs, and a run carried on from its saved state.
        self.review_plan = bool(review_plan)
        self.plan_review_timeout = max(30, min(int(plan_review_timeout or 300), 900))
        self.resume_state = dict(resume_state) if resume_state else None
        self._checkpoint = checkpoint
        self.steering: List[str] = []
        self.clarify = ""
        self._plan_gate: Optional[asyncio.Event] = None
        # `DR-8`. Heavy mode: how many independent runs, what each is doing,
        # and, in a run spawned by one, its angle and that it writes nothing.
        try:
            self.heavy = max(1, min(int(heavy or 1), HEAVY_MAX))
        except (TypeError, ValueError):
            self.heavy = 1
        self.trajectories: List[Dict] = []
        self._children: List["DeepResearcher"] = []
        self.rounds_only = False
        self.angle = ""
        self._shared_meter = False
        # Count every paid token, team or not, for a caller that
        # charges the run to a budget (an Apollo lead's research).
        self.count_tokens = bool(count_tokens)
        self.llm_endpoint = llm_endpoint
        self.llm_model = llm_model
        self.llm_headers = llm_headers
        self.search_provider_override = search_provider
        self.category = category
        self.max_rounds = max_rounds
        self.max_time = max_time
        self.max_urls_per_round = max_urls_per_round
        self.max_content_chars = max_content_chars
        self.max_report_tokens = max_report_tokens
        self.extraction_timeout = min(3600, max(15, int(extraction_timeout or 90)))
        self.planning_timeout = min(3600, max(15, int(planning_timeout or 90)))
        self.query_timeout = min(3600, max(15, int(query_timeout or 120)))
        self.extraction_concurrency = min(12, max(1, int(extraction_concurrency or 3)))
        # `P15-06`. The searches had NO bound while the extractions ten lines
        # below had one — a round can generate up to 25 queries and every one of
        # them walks the whole provider chain, so an unbounded `gather` was the
        # single largest burst the product could produce, aimed at whichever
        # search provider happens to be configured. The pattern to copy was
        # already in the same function.
        self.search_concurrency = min(12, max(1, int(search_concurrency or 4)))
        self.min_rounds = min_rounds
        self.max_empty_rounds = max_empty_rounds
        self.synthesis_window = synthesis_window
        self._progress = progress_callback
        self._cancelled = False
        self._start_time: float = 0
        self.queries_used: Set[str] = set()
        # Every page picked to be read, so none is picked twice; and the ones
        # that were: fetched, and read by the model. A report links to these.
        self.urls_fetched: Set[str] = set()
        self.urls_read: Set[str] = set()
        self.analyzed_urls: List[Dict[str, str]] = []
        self.round_count: int = 0
        # Track which search providers actually returned results during the
        # run, in arrival order — surfaced in the visual report so users can
        # see whether searxng / brave / tavily etc. carried the work.
        self.providers_used: List[str] = []
        self.findings: List[Dict] = []
        self.evolving_report: str = ""
        self.research_plan: str = ""
        # `BRAIN-M-6` (P23-02). Why a run that found nothing stopped:
        # `no_queries` (the model planned no search), `no_search_provider`
        # (search is switched off), `no_results` (the searches came back
        # empty) — "" for a run that found something. A scripted model's "OK"
        # gave zero queries and the run "completed successfully" in 0.0 s, and
        # the card blamed the question or the search engine (measured).
        # `B3080`: `search_down` (no search could be made at all), and in
        # `stopped_why` the engine's own reason and what to do, in a sentence.
        self.stopped: str = ""
        self.stopped_why: str = ""
        self._search_disabled = False
        self._search_down = ""          # why no provider could search, when none could
        self._searches_answered = 0     # searches some provider did answer
        self._searches_empty: List[str] = []   # answered, and nothing on the subject
        # `B3080`. The first look: results for the question's own words, made
        # before any planning, and what they say, for the planner.
        self._first_rows: List[List[Dict]] = []
        self._first_text = ""
        # `DR-1`. The run's evidence: one entry per claim, with the quote and
        # page it rests on. The report is written from it and saved with it.
        self.sub_questions: List[str] = []
        self.ledger = EvidenceLedger()
        self.verify_report = bool(verify_report)
        self.verification: Dict[str, int] = {"checked": 0, "held": 0}
        self.links_cut: int = 0
        self._seen_pages: Set[str] = set()
        # `DR-2`. What the run reads: the planner's reading of the question,
        # the person's own documents and site limits, and the sources it may
        # search. Academic sources are the operator's to switch on (`Law 16`).
        self.owner = owner
        self.use_library = bool(use_library)
        self.sites = research_retrieval.parse_sites(sites)
        self.semantic_rerank = bool(semantic_rerank)
        self.search_fanout = bool(search_fanout)
        self.academic_sources = [s for s in (academic_sources or [])
                                 if s in research_retrieval.ACADEMIC_SOURCES]
        self.perspectives: List[str] = []
        self.time_sensitive = False
        self.needs_academic = False
        self.library_docs: int = 0
        self.academic_used: List[str] = []
        self._question = ""
        self._embedder: Optional[research_retrieval.Embedder] = None
        # `DR-3`. Parallel researchers: the switch (Off, Auto or a number), the
        # team the run settled on, what each one is doing, and the paid tokens
        # that stop it spawning more. Off is today's run, serially.
        self.parallel = parallel if parallel is not None else "off"
        self.parallel_token_cap = parallel_token_cap
        self.workers_planned: int = 1
        self.workers_why: str = "off"
        self.workers: List[Dict] = []
        self.parallel_stopped: bool = False
        self.worker_rounds: int = 0
        self._meter = research_workers.TokenMeter(False, 0)

    def cancel(self):
        """Request cooperative cancellation of the research loop."""
        self._cancelled = True
        gate = getattr(self, "_plan_gate", None)
        if gate is not None:
            gate.set()
        for child in getattr(self, "_children", None) or []:   # `DR-8`
            child.cancel()

    # `DR-7`. Steering, the plan review and the saved state.
    def steer(self, note: str) -> bool:
        """The person's direction for the rest of the run. Read by the query
        planner, the stop decision and the writer; the newest five are kept."""
        note = " ".join(str(note or "").split())[:STEER_NOTE_MAX]
        if not note:
            return False
        steering = getattr(self, "steering", None)
        if steering is None:
            steering = self.steering = []
        steering.append(note)
        del steering[:-STEER_NOTES_KEPT]
        self._emit(phase="steered", message=note, steering=list(steering))
        for child in getattr(self, "_children", None) or []:   # `DR-8`: every run hears it
            child.steer(note)
        return True

    def confirm_plan(self, sub_questions: Optional[List[str]] = None, note: str = "") -> bool:
        """The person's answer to the plan review: the sub-questions as they
        left them, and anything they added (the planner's question answered)."""
        gate = getattr(self, "_plan_gate", None)
        if gate is None or gate.is_set():
            return False
        if isinstance(sub_questions, list):
            sqs = [" ".join(str(q).split())[:300] for q in sub_questions]
            sqs = [q for q in sqs if q][:8]
            if sqs and sqs != list(self.sub_questions or []):
                self.sub_questions = sqs
                self.research_plan = _with_sub_questions(self.research_plan, sqs)
        if note:
            self.steer(note)
        gate.set()
        return True

    def _steering_text(self) -> str:
        notes = getattr(self, "steering", None) or []
        if not notes:
            return ""
        return ("\n\nThe person running this research added (follow it):\n"
                + "\n".join(f"- {n}" for n in notes) + "\n")

    async def _await_plan_review(self) -> None:
        """Show the plan and wait for the person, up to plan_review_timeout;
        then go on with the plan as it stands. The wait is not research time."""
        self._plan_gate = asyncio.Event()
        self._emit(phase="plan_review", sub_questions=list(self.sub_questions or []),
                   clarify=self.clarify, timeout=self.plan_review_timeout)
        waited = time.time()
        try:
            await asyncio.wait_for(self._plan_gate.wait(), timeout=self.plan_review_timeout)
        except asyncio.TimeoutError:
            logger.info("Plan review: no answer in %ss; going on with the plan", self.plan_review_timeout)
        finally:
            self._plan_gate.set()
            self._start_time += time.time() - waited

    def state(self) -> Dict:
        """What a stopped run needs to carry on (`DR-7`): its ledger, what it
        planned, searched and read. No model, key or endpoint."""
        ledger = getattr(self, "ledger", None)
        return {
            "sub_questions": list(getattr(self, "sub_questions", None) or []),
            "perspectives": list(getattr(self, "perspectives", None) or []),
            "research_plan": getattr(self, "research_plan", "") or "",
            "category": self.category or "",
            "time_sensitive": bool(getattr(self, "time_sensitive", False)),
            "needs_academic": bool(getattr(self, "needs_academic", False)),
            "queries_used": sorted(getattr(self, "queries_used", None) or [])[:400],
            "urls_fetched": sorted(getattr(self, "urls_fetched", None) or [])[:800],
            "urls_read": sorted(getattr(self, "urls_read", None) or [])[:800],
            "evidence": list(ledger.entries) if ledger is not None else [],
            "rounds": self.round_count,
            "steering": list(getattr(self, "steering", None) or []),
        }

    def _save_checkpoint(self) -> None:
        cb = getattr(self, "_checkpoint", None)
        if cb is None:
            return
        try:
            cb(self.state())
        except Exception as e:
            logger.warning("Research checkpoint failed: %s", e)

    def _restore(self, st: Dict) -> int:
        """Carry on a stopped run from its saved state. Returns the rounds it
        had done, so the round count goes on from there."""
        self.sub_questions = [str(q) for q in st.get("sub_questions") or []][:8]
        self.perspectives = [str(p) for p in st.get("perspectives") or []][:4]
        self.research_plan = str(st.get("research_plan") or "")
        self.category = self.category or (str(st.get("category") or "") or None)
        self.time_sensitive = bool(st.get("time_sensitive"))
        self.needs_academic = bool(st.get("needs_academic"))
        self.queries_used.update(str(q) for q in st.get("queries_used") or [])
        self.steering = [str(n) for n in st.get("steering") or []][-STEER_NOTES_KEPT:]
        try:
            return max(0, int(st.get("rounds") or 0))
        except (TypeError, ValueError):
            return 0

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    async def research(
        self,
        question: str,
        prior_report: str = "",
        prior_findings: Optional[List[Dict]] = None,
        prior_urls: Optional[Set[str]] = None,
        prior_evidence: Optional[List[Dict]] = None,
    ) -> str:
        """Run iterative research and return a final report.

        Args:
            question: The research question.
            prior_report: Previous report to continue from (for follow-up research).
            prior_findings: Previous findings to build on.
            prior_urls: URLs already visited (won't be re-fetched).
            prior_evidence: The previous run's evidence ledger (`DR-1`); the
                follow-up keeps its claims and their numbers.
        """
        self._start_time = time.time()
        self._question = question
        findings: List[Dict] = list(prior_findings) if prior_findings else []
        if prior_evidence:
            self.ledger = EvidenceLedger(prior_evidence)
        # What the earlier run read counts as read here. A stopped run's state
        # names that apart from what it had only picked (`state`); a finished
        # one hands over the pages its findings came from.
        resumed = getattr(self, "resume_state", None)
        read_before = (resumed.get("urls_read") if resumed else prior_urls) or ()
        self.urls_read.update(str(u) for u in read_before if u)
        self.urls_read.update(f["url"] for f in findings if isinstance(f, dict) and f.get("url"))
        report = self._guard(prior_report or "")

        if not getattr(self, "_shared_meter", False):   # `DR-8`: a heavy run's runs share its meter
            await self._start_meter()

        done_before = 0
        if getattr(self, "resume_state", None):
            # `DR-7`. A stopped run carried on: its plan, searches and claims
            # as they were, no second plan.
            done_before = self._restore(self.resume_state)
            self._emit(phase="resuming", evidence=len(self.ledger), round=done_before)
        else:
            # `B3080`. The question's own words are searched before a model
            # plans anything: the plan and the queries are then written from
            # what the thing is, and a search that is down is known now, not
            # after a plan, two rounds and seven minutes.
            await self._first_look(question)
            if not self._cancelled and self._cannot_search() and not getattr(self, "use_library", False):
                self.findings = findings
                return self._stop_search_down()

            # PLAN: Analyze the question and create a research strategy
            self._emit(phase="planning")
            self.research_plan = await self._create_plan(question)
            logger.info(f"{'Continuation' if prior_report else 'Research'} plan: {self.research_plan[:200]}")
            if not self.category and not prior_report:
                self.category = await self._classify_category(question)
                if self.category:
                    logger.info(f"Auto-detected category: {self.category}")
            if getattr(self, "review_plan", False) and not self._cancelled:
                await self._await_plan_review()   # `DR-7`

        if prior_urls:
            self.urls_fetched.update(prior_urls)
            self._seen_pages.update(canonical_url(u) for u in prior_urls if u)
        self.findings = findings  # expose for handler
        consecutive_empty_rounds = 0
        await self._plan_team()

        # `DR-2`. The person's own documents, read first when the run asks for
        # them: what they already hold frames what the web is searched for.
        if getattr(self, "use_library", False) and not self._cancelled:
            library_findings = await self._read_library(question)
            if library_findings:
                findings.extend(library_findings)
                if len(self.ledger):
                    report = self.ledger.as_notes(self.sub_questions)
                    self.evolving_report = report

        # `DR-8`. Heavy mode: k runs do the rounds, merged into this run's
        # ledger; this run then writes the one report.
        heavy_done = False
        if getattr(self, "heavy", 1) > 1 and not done_before and not self._cancelled:
            report = await self._run_heavy(question, findings, report)
            heavy_done = True

        for round_num in (() if heavy_done else range(done_before + 1, done_before + self.max_rounds + 1)):
            self.round_count = round_num
            if self._cancelled:
                logger.info(f"Research cancelled after {round_num - 1} rounds")
                break
            if self._time_exceeded():
                logger.info(f"Time limit reached after {round_num - 1} rounds")
                break

            logger.info(f"=== Research Round {round_num} ===")
            self._emit(phase="searching", round=round_num, total_sources=len(self.urls_fetched))

            # THINK + SEARCH + EXTRACT: one researcher, or several on their
            # own sub-questions at once (`DR-3`).
            claims_before = len(self.ledger)
            answered_before = getattr(self, "_searches_answered", 0)
            asked, round_findings = await self._run_round(question, report, round_num)
            if not asked:
                logger.warning(f"Round {round_num}: no queries generated, stopping")
                if not findings and not self.stopped:
                    self.stopped = "no_queries"
                break
            if round_findings:
                findings.extend(round_findings)
                consecutive_empty_rounds = 0
                logger.info(f"Round {round_num}: extracted {len(round_findings)} findings, "
                            f"{len(self.ledger) - claims_before} new claims")
                self._emit(phase="reading", round=round_num,
                           new_sources=len(round_findings),
                           total_sources=len(self.urls_fetched),
                           total_findings=len(findings),
                           evidence=len(self.ledger))
            else:
                if self._cannot_search() and getattr(self, "_searches_answered", 0) == answered_before:
                    # `B3080`: not one search of this round could be made. The
                    # next would be refused too, and keeps a blocked engine
                    # blocked. What was already found is still written up.
                    if not findings:
                        return self._stop_search_down()
                    self.stopped_why = self._search_down
                    self._emit(phase="warning", message=(
                        f"{self._search_down} Writing up what was found before that."))
                    break
                consecutive_empty_rounds += 1
                logger.info(f"Round {round_num}: no new findings ({consecutive_empty_rounds} consecutive empty)")
                if consecutive_empty_rounds >= self.max_empty_rounds:
                    logger.warning(f"{self.max_empty_rounds} rounds in a row found nothing")
                    why = self._nothing_found_why()
                    self._emit(phase="error" if not findings else "warning", message=why)
                    if not findings:
                        self.stopped = "no_search_provider" if self._search_disabled else "no_results"
                        self.stopped_why = why
                        return f"**Nothing was found.** {why}"
                    break

            # SYNTHESIZE. With claims in the ledger the notes are the ledger
            # itself, grouped by sub-question: no model call, nothing dropped,
            # and a run cut short by the clock still has them (`DR-1`). A model
            # that gives no claims keeps the old summarising path.
            if len(self.ledger):
                report = self.ledger.as_notes(self.sub_questions)
            elif round_findings:
                self._emit(phase="analyzing", round=round_num,
                           total_sources=len(self.urls_fetched),
                           total_findings=len(findings))
                report = self._guard(await self._synthesize(question, round_findings, report))
            self.evolving_report = report
            self._save_checkpoint()   # `DR-7`

            # DECIDE
            this_run = round_num - done_before   # `DR-7`: a carried-on run counts its own
            if this_run >= self.min_rounds and this_run < self.max_rounds:
                if self._covered():
                    logger.info(f"Every sub-question is covered after round {round_num}")
                    break
                if self._time_exceeded() or self._cancelled:
                    break
                should_stop = await self._should_stop(question, report, round_num)
                if should_stop:
                    logger.info(f"LLM decided to stop after round {round_num}")
                    break

        if getattr(self, "rounds_only", False):
            return report   # `DR-8`: a heavy run's run; the parent writes

        # FINAL REPORT
        self._emit(phase="writing", total_sources=len(self.urls_fetched),
                   total_findings=len(findings), evidence=len(self.ledger))
        if len(self.ledger) >= LEDGER_REPORT_MIN:
            final = await self._write_from_ledger(question)
            if final:
                self._log_done(findings)
                return final
        if not report:
            # Synthesis can fail (e.g. the LLM timed out) even though the search
            # rounds did gather findings. Don't throw that work away — return the
            # gathered findings as a basic compiled report instead of claiming
            # nothing was found (#1551).
            if findings:
                logger.warning(
                    "Synthesis produced no report; returning %d gathered "
                    "finding(s) as a fallback", len(findings)
                )
                return self._fallback_report(question, findings)
            if not self.stopped:
                self.stopped = "no_search_provider" if self._search_disabled else "no_results"
            if self.stopped == "search_down":
                return self._stop_search_down()   # a heavy run whose runs could not search
            return "No information could be gathered for this question."

        self.evolving_report = report  # preserve pre-synthesis report
        final = await self._final_report(question, report)
        self._log_done(findings)
        return final

    # ------------------------------------------------------------------
    # THE FIRST LOOK, AND A SEARCH THAT IS DOWN (`B3080`)
    # ------------------------------------------------------------------
    async def _first_look(self, question: str) -> None:
        """Search for the question in its own words. A model or part number in
        it is searched as written, with the words beside it, before any model
        has a chance to decide what it is."""
        from services.search import relevance
        asked = relevance.named_things(question)
        if not asked:
            topic = _question_as_query(question)
            asked = [topic] if topic else []
        asked = [q for q in asked if q not in self.queries_used]
        if not asked or self._cancelled:
            return
        self._emit(phase="searching", round=0, queries=len(asked), query_preview=asked[0],
                   total_sources=len(self.urls_fetched))
        self.queries_used.update(asked)
        rows = await asyncio.gather(*[self._search(q) for q in asked], return_exceptions=True)
        self._first_rows = [list(r) for r in rows if isinstance(r, list) and r]
        lines = []
        for batch in self._first_rows:
            for r in batch[:5]:
                line = f"- {str(r.get('title') or r.get('url') or '')[:120]}"
                snippet = " ".join(str(r.get("snippet") or "").split())[:240]
                lines.append(f"{line}: {snippet}" if snippet else line)
        self._first_text = "\n".join(lines[:8])

    def _first_messages(self) -> List[Dict]:
        """What the first look found, for a prompt: web text, marked as such."""
        text = getattr(self, "_first_text", "")
        return [untrusted_context_message("first search results", text)] if text else []

    def _cannot_search(self) -> bool:
        return bool(getattr(self, "_search_disabled", False) or getattr(self, "_search_down", ""))

    def _stop_search_down(self) -> str:
        """Record why no search could be made and say it: the reason the
        engine or service gave, and what to do about it."""
        if getattr(self, "_search_disabled", False):
            self.stopped = "no_search_provider"
            self.stopped_why = "Web search is switched off. Turn on a provider in Settings → Search."
        else:
            self.stopped = "search_down"
            self.stopped_why = getattr(self, "_search_down", "") or getattr(self, "stopped_why", "")
        self._emit(phase="error", message=self.stopped_why)
        return f"**Web search is not working, so nothing was researched.** {self.stopped_why}"

    def _nothing_found_why(self) -> str:
        """Why rounds that did search came to nothing, from what happened."""
        if getattr(self, "_search_disabled", False):
            return "Web search is switched off. Turn on a provider in Settings → Search."
        if getattr(self, "_search_down", ""):
            return self._search_down
        read = len(self.urls_fetched)
        if read:
            return (f"The searches worked and {read} page{'' if read == 1 else 's'} "
                    f"{'was' if read == 1 else 'were'} opened, but none could be read or held an answer.")
        tried = [q for q in getattr(self, "_searches_empty", None) or []][:3]
        said = ", ".join(f"\u201c{q}\u201d" for q in tried)
        err = getattr(self, "_last_search_error", "")
        return ("The searches ran and found nothing on this"
                + (f" (tried {said})." if said else f": {err}." if err else ".")
                + " Try naming the subject another way.")

    def _log_done(self, findings: List[Dict]) -> None:
        elapsed = time.time() - self._start_time
        logger.info(
            f"Research complete: {self.round_count} rounds, "
            f"{len(findings)} findings, {len(self.ledger)} claims, "
            f"{len(self.urls_fetched)} URLs, {elapsed:.1f}s"
        )

    def _covered(self) -> bool:
        """`DR-1`. Every sub-question has COVERED_CLAIMS claims from
        COVERED_DOMAINS sites. Without sub-questions the model decides."""
        sqs = getattr(self, "sub_questions", None) or []
        ledger = getattr(self, "ledger", None)
        if not sqs or ledger is None or not len(ledger):
            return False
        return all(c["claims"] >= COVERED_CLAIMS and c["domains"] >= COVERED_DOMAINS
                   for c in ledger.coverage(len(sqs)))

    def _coverage_table(self) -> str:
        sqs = getattr(self, "sub_questions", None) or []
        cov = self.ledger.coverage(len(sqs))
        rows = [f"{i + 1}. {q} — {c['claims']} claims from {c['domains']} sites"
                for i, (q, c) in enumerate(zip(sqs, cov))]
        other = sum(1 for e in self.ledger.entries
                    if not (isinstance(e.get("sq"), int) and 0 <= e["sq"] < len(sqs)))
        if other:
            rows.append(f"(other) — {other} claims not tied to a sub-question")
        return "\n".join(rows)

    # ------------------------------------------------------------------
    # WRITE FROM THE LEDGER (`DR-1`)
    # ------------------------------------------------------------------
    async def _write_from_ledger(self, question: str) -> str:
        """Outline, then one section at a time from its claims and quotes,
        each section checked against the quotes it cites, then the summary
        and conclusion. Citations become numbered links to pages read in this
        run, with a References list. "" if nothing could be written."""
        ledger = self.ledger
        fmt = CATEGORY_PROMPTS.get(self.category or "", "")
        fmt = (fmt + self._steering_text()).strip()   # `DR-7`: what the person asked for, in the report too

        async def llm(messages, temperature=0.3, max_tokens=2048, timeout=180):
            return await self._llm(messages, temperature=temperature,
                                   max_tokens=max_tokens, timeout=timeout)

        self._emit(phase="writing", message="Outlining the report", evidence=len(ledger))
        sections, disagreements = await research_writer.build_outline(
            llm, question, self.sub_questions, ledger, format_hint=fmt,
            timeout=getattr(self, "planning_timeout", 120))
        if not sections:
            return ""
        headings = [sec["heading"] for sec in sections]
        written: List[Tuple[str, str]] = []
        per_section = max(1024, min(self.max_report_tokens, 4096))
        for n, sec in enumerate(sections, 1):
            if self._cancelled:
                break
            self._emit(phase="writing", message=f"Writing section {n} of {len(sections)}: {sec['heading']}")
            text = await research_writer.write_section(
                llm, question, sec, headings, ledger, format_hint=fmt,
                max_tokens=per_section, timeout=180)
            if self.verify_report and not self._time_exceeded_by(1.5):
                self._emit(phase="verifying", message=f"Checking section {n} against its sources")
                cited = len(research_writer.cited_sentences(text))
                text, checked, held = await research_writer.verify_section(llm, text, ledger, timeout=180)
                self.verification["cited"] = self.verification.get("cited", 0) + cited
                self.verification["checked"] += checked
                self.verification["held"] += held
            if text.strip():
                written.append((sec["heading"], text))
        if not written:
            return ""

        frame = await research_writer.write_frame(llm, question, written, timeout=180)
        numbering: Dict[str, int] = {}
        parts = [f"# {frame.get('title') or question}"]
        if frame.get("summary"):
            parts.append("## Executive Summary\n\n" + bind_citations(frame["summary"], ledger, numbering))
        for heading, text in written:
            parts.append(f"## {heading}\n\n" + bind_citations(text, ledger, numbering))
        if disagreements:
            lines = []
            for d in disagreements:
                lines.append(f"- {d['topic']} " + "".join(f"[{i}]" for i in d["evidence"]))
            parts.append("## Where Sources Disagree\n\n"
                         + bind_citations("\n".join(lines).replace("][", ", "),
                                          ledger, numbering))
        if frame.get("conclusion"):
            parts.append("## Conclusion\n\n" + bind_citations(frame["conclusion"], ledger, numbering))
        refs = references_section(ledger, numbering)
        if refs:
            parts.append(refs)
        report = "\n\n".join(parts)
        report = self._guard(report)
        # What a cut link or a dropped id leaves behind: "a line ." -> "a line."
        report = re.sub(r"[ \t]+([.,;:])", r"\1", report)
        return report

    def _time_exceeded_by(self, factor: float) -> bool:
        """True once the run is ``factor`` times past its time budget — the
        report still gets written past the budget, verification does not."""
        if not getattr(self, "_start_time", 0):
            return False
        return (time.time() - self._start_time) > self.max_time * factor

    # ------------------------------------------------------------------
    # LLM helper
    # ------------------------------------------------------------------
    async def _llm(self, messages: List[Dict], temperature: float = 0.3,
                   max_tokens: int = 4096, timeout: int = 60,
                   thinking: Optional[bool] = None) -> str:
        """Call the LLM asynchronously and strip thinking tags."""
        return await self._call_model(
            (self.llm_endpoint, self.llm_model, self.llm_headers), messages,
            temperature=temperature, max_tokens=max_tokens, timeout=timeout,
            thinking=thinking, counted=True)

    async def _llm_light(self, messages: List[Dict], temperature: float = 0.3,
                         max_tokens: int = 4096, timeout: int = 60,
                         thinking: Optional[bool] = None) -> str:
        """`DR-5`. Light work (the category, the searches, reading a page): on
        the light model when the run has one, else exactly `_llm`. Its tokens
        are counted only when that model is billed."""
        lite = getattr(self, "light_llm", None)
        if not lite:
            kwargs = {"thinking": thinking} if thinking is not None else {}
            return await self._llm(messages, temperature=temperature,
                                   max_tokens=max_tokens, timeout=timeout, **kwargs)
        return await self._call_model(
            lite, messages, temperature=temperature, max_tokens=max_tokens,
            timeout=timeout, thinking=thinking,
            counted=bool(getattr(self, "_light_billed", False)))

    async def _call_model(self, target, messages: List[Dict], *, temperature: float,
                          max_tokens: int, timeout: int, thinking: Optional[bool],
                          counted: bool) -> str:
        from src.llm_core import llm_call_async
        url, model, headers = target
        kwargs = {"thinking": thinking} if thinking is not None else {}
        # `DR-6`. A local model's server holds the reply to the step's shape.
        # Paid APIs are left alone: not every one takes the field.
        schema = research_writer.JSON_SCHEMA.get()
        if schema is not None and research_workers.is_local(url):
            kwargs["json_schema"] = schema
        response = await llm_call_async(
            url=url,
            model=model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            headers=headers,
            timeout=timeout,
            **kwargs,
        )
        meter = getattr(self, "_meter", None)
        if meter is not None and counted:
            meter.add(messages, response)
        return strip_thinking(response)

    # ------------------------------------------------------------------
    # PLAN: create research strategy
    # ------------------------------------------------------------------
    async def _create_plan(self, question: str) -> str:
        """LLM analyzes the question and creates a research plan."""
        prompt = current_date_context() + RESEARCH_PLAN_PROMPT.format(question=question)
        reviewed = bool(getattr(self, "review_plan", False))
        if reviewed:   # `DR-7`: the person sees the plan, so the planner may ask
            prompt += "\nAlso include:" + CLARIFY_ASK + "\n"
        try:
            # `DR-6`: held to its shape, and asked once more if it is not JSON.
            response, parsed = await research_writer.json_reply(
                self._llm, [{"role": "user", "content": prompt}, *self._first_messages()],
                self._parse_json_object, PLAN_REVIEW_SCHEMA if reviewed else PLAN_SCHEMA,
                temperature=0.3,
                max_tokens=1024,
                timeout=getattr(self, "planning_timeout", 90),
            )
            if isinstance(parsed, dict):
                sqs = parsed.get("sub_questions")
                if isinstance(sqs, list):
                    # `DR-1`. Kept as a list too: the coverage the stop
                    # decision and the next round's searches go by.
                    self.sub_questions = [str(q).strip() for q in sqs if str(q).strip()][:8]
                # `DR-2`. How the question should be searched.
                persp = parsed.get("perspectives")
                if isinstance(persp, list):
                    self.perspectives = [str(p).strip()[:80] for p in persp if str(p).strip()][:4]
                self.time_sensitive = _truthy(parsed.get("time_sensitive"))
                self.needs_academic = _truthy(parsed.get("needs_academic"))
                if reviewed:
                    self.clarify = " ".join(str(parsed.get("clarify") or "").split())[:300]
            if parsed:
                parts = []
                if parsed.get("sub_questions"):
                    parts.append("Sub-questions: " + "; ".join(parsed["sub_questions"]))
                if parsed.get("key_topics"):
                    parts.append("Key topics: " + ", ".join(parsed["key_topics"]))
                if parsed.get("success_criteria"):
                    parts.append("Success: " + parsed["success_criteria"])
                if getattr(self, "perspectives", None):
                    parts.append("Perspectives: " + "; ".join(self.perspectives))
                return "\n".join(parts) if parts else response
            return response
        except Exception as e:
            logger.warning(f"Research planning failed: {e}")
            self._emit(phase="warning", message="Planning step failed, proceeding with direct search")
            return ""

    async def _classify_category(self, question: str) -> Optional[str]:
        """Fast LLM call to classify the research question into a category."""
        valid = ", ".join(CATEGORY_PROMPTS.keys())
        prompt = (
            f"Classify this research question into exactly ONE category.\n"
            f"Categories: {valid}\n"
            f"If none fit well, respond with: general\n\n"
            f"Question: {question}\n\n"
            f"Respond with ONLY the category name, nothing else."
        )
        try:
            result = await self._llm_light(
                [{"role": "user", "content": prompt}],
                temperature=0, max_tokens=20, timeout=15,
                thinking=False,   # upstream Odysseus e4cc8ef: one word needs no reasoning
            )
            cat = (result or "").strip().lower()
            # Clean one-word answer first.
            parts = cat.split()
            first = parts[0].strip(".,\"'*:") if parts else ""
            if first in CATEGORY_PROMPTS:
                return first
            # Weak local models often wrap the label in preamble ("the category
            # is product") — scan the whole reply for any known category word
            # before giving up (which would default to the generic format).
            for c in CATEGORY_PROMPTS:
                if c in cat:
                    return c
            return None
        except Exception as e:
            logger.warning(f"Category classification failed: {e}")
            return None

    # ------------------------------------------------------------------
    # THINK: generate search queries
    # ------------------------------------------------------------------
    async def _generate_queries(self, question: str, report: str,
                                round_num: int, focus: Optional[List[int]] = None,
                                perspectives: Optional[List[str]] = None) -> List[str]:
        if perspectives is None:
            perspectives = getattr(self, "perspectives", None) or []
        if round_num == 1:
            num_queries = 4
            round_instruction = (
                "This is the first round — generate broad, diverse queries "
                "that explore the key facets of the question."
            )
            if perspectives:
                # `DR-2`. STORM's lesson: a question read from several seats
                # finds what one seat's queries never ask.
                num_queries = min(6, max(4, len(perspectives) + 2))
                round_instruction += (
                    " Read it from each of these perspectives and include at "
                    "least one query per perspective: " + "; ".join(perspectives) + "."
                )
        else:
            num_queries = 3
            round_instruction = (
                "We already have partial findings.  Generate targeted follow-up "
                "queries to fill gaps, verify claims, or explore specific aspects "
                "that the report doesn't yet cover well."
            )
        if focus:
            # `DR-3`. One researcher of several: its own sub-questions only,
            # so the team does not search the same thing N times.
            sqs = getattr(self, "sub_questions", None) or []
            mine = [f"{i + 1}. {sqs[i]}" for i in focus if 0 <= i < len(sqs)]
            if mine:
                per = 2 if round_num > 1 else 3
                num_queries = min(num_queries, max(2, per * len(mine)))
                if perspectives and round_num == 1:
                    num_queries = max(num_queries, min(5, len(perspectives) + 1))
                round_instruction += (
                    f" You are one of {max(2, getattr(self, 'workers_planned', 2))} researchers "
                    "working on this question at once. Search only for these "
                    "sub-questions; the rest of the team covers the others: "
                    + "; ".join(mine) + "."
                )
        steer = self._steering_text()   # `DR-7`
        if steer:
            round_instruction += steer
        if getattr(self, "angle", ""):   # `DR-8`
            round_instruction += (
                f" You are one of several independent runs on this question; search "
                f"first from this angle: {self.angle}.")

        empty = getattr(self, "_searches_empty", None) or []
        if empty:
            # `B3080`. The next round changes what found nothing instead of
            # asking it again with a word more.
            round_instruction += (
                " These searches found nothing on the subject; do not repeat them or make them narrower, "
                "use fewer and plainer words, another name for the thing, or the wider subject: "
                + "; ".join(empty[-6:]) + ".")

        ledger = getattr(self, "ledger", None)
        if ledger is not None and len(ledger) and getattr(self, "sub_questions", None):
            # `DR-1`. Later rounds search where the evidence is thin, from a
            # coverage table and the newest claims, not from a report that
            # grows each round and crowds the model's context.
            # `DR-2`. What came from the person's own documents never goes
            # to the planner that writes web queries: a sentence from a
            # private file would leave the machine as a search term.
            web = [e for e in ledger.entries
                   if not str(e.get("url", "")).startswith(research_retrieval.LIBRARY_SCHEME)]
            recent = ledger.compact(web[-12:])
            prompt = current_date_context() + COVERAGE_QUERY_PROMPT.format(
                question=question,
                coverage=self._coverage_table(),
                recent=recent or "(none yet)",
                searched="; ".join(sorted(self.queries_used))[:1500] or "(nothing yet)",
                round_num=round_num,
                num_queries=num_queries,
                round_instruction=round_instruction,
                query_rules=QUERY_RULES,
            )
        else:
            prompt = current_date_context() + QUERY_GEN_PROMPT.format(
                question=question,
                research_plan=self.research_plan or "(No plan — search broadly.)",
                report=report or "(No findings yet.)",
                round_num=round_num,
                num_queries=num_queries,
                round_instruction=round_instruction,
                query_rules=QUERY_RULES,
            )

        try:
            response, queries = await research_writer.json_reply(
                self._llm_light, [{"role": "user", "content": prompt}, *self._first_messages()],
                lambda r: self._parse_json_array(r) or None, QUERIES_SCHEMA,   # `DR-6`
                temperature=0.5,
                max_tokens=4096,
                timeout=getattr(self, "query_timeout", 120),
            )
            queries = await self._own_words(queries or [], question)
            # Deduplicate
            new_queries = [q for q in queries if q not in self.queries_used]
            if not new_queries and round_num == 1 and not report:
                # `B2029`: a reply with no query list (empty, a numbered list,
                # prose) ended the run before any search. The question is a
                # fair first search. Only here: a later round, a follow-up
                # run and a failed call give none, so a planner that keeps
                # failing still stops as `no_queries` (P23-02).
                topic = _question_as_query(question)
                if topic and topic not in self.queries_used:
                    new_queries = [topic]
                    logger.warning("Round 1: the model gave no search queries; searching for the question")
                    self._emit(phase="warning",
                               message="The model gave no search queries; searching for the question itself.")
            self.queries_used.update(new_queries)
            logger.info(f"Round {round_num} queries: {new_queries}")
            return new_queries
        except Exception as e:
            logger.error(f"Query generation failed: {e}")
            self._emit(phase="warning", message=f"Query generation failed: {e}")
            return []

    async def _own_words(self, queries: List[str], question: str) -> List[str]:
        """The planner's queries without what it made up and without what must
        not leave the machine (`B3080`, `B3081`).

        A maker, model number or website that neither the question nor
        anything read so far names is a guess, and it goes. So does a private
        address, key or the name of a machine on the person's own map, unless
        they typed it in the question."""
        from services.search import relevance
        typed = " ".join([question, *(getattr(self, "steering", None) or [])])
        ledger = getattr(self, "ledger", None)
        read = [f"{e.get('claim', '')} {e.get('quote', '')} {e.get('title', '')} {e.get('url', '')}"
                for e in (ledger.entries if ledger is not None else [])
                if not str(e.get("url", "")).startswith(research_retrieval.LIBRARY_SCHEME)]
        known = " ".join([typed, getattr(self, "_first_text", ""),
                          " ".join(getattr(self, "sites", None) or []),
                          *(str(r.get("url") or "") for b in getattr(self, "_first_rows", None) or [] for r in b),
                          *read])
        # Only when the question itself names a thing is another one a wrong
        # guess: "the best rack servers" has to be answered with names.
        named = relevance.named_things(question)
        names = {relevance.key_of(w) for t in named for w in relevance.words_of(t) if any(c.isdigit() for c in w)}
        mine = await asyncio.to_thread(relevance.private_names, getattr(self, "owner", None))
        out: List[str] = []
        for q in queries:
            q = " ".join(str(q or "").split())
            if named:
                held = relevance.drop_guesses(q, known)
                if held != q and not any(relevance.key_of(w) in names for w in relevance.words_of(held)):
                    held = f"{named[0]} {held}".strip()     # it was about the guess: ask it of the thing itself
                q = held
            q = relevance.keep_private(q, typed=typed, names=mine)
            if q and relevance.query_words(q) and q not in out:
                out.append(q)
        if queries and not out:
            fallback = (relevance.named_things(question) or [_question_as_query(question)])[0]
            out = [fallback] if fallback else []
        return out

    # ------------------------------------------------------------------
    # SEARCH + EXTRACT
    # ------------------------------------------------------------------
    async def _search_and_extract(self, queries: List[str],
                                  question: str) -> List[Dict]:
        """Search each query and extract relevant info from top results."""
        all_findings: List[Dict] = []

        # Search all queries, with backpressure (`P15-06`).
        #
        # This used to be an unbounded `gather` over up to 25 queries. The
        # limiter would still have paced them per host, but 25 coroutines each
        # holding a connection and a DNS lookup while queued behind a 2s floor is
        # a burst at the socket layer even when it is polite at the HTTP one —
        # and if the provider chain falls through to a second provider, it is 25
        # more. The extraction path below has had this bound all along.
        # `DR-3`. One gate for the run, so parallel researchers share the
        # bound rather than each bringing their own.
        search_gate = getattr(self, "_search_gate", None)
        if search_gate is None:
            search_gate = asyncio.Semaphore(self.search_concurrency)
            self._search_gate = search_gate

        async def _bounded_search(query: str):
            async with search_gate:
                return await self._search(query)

        search_tasks = [_bounded_search(q) for q in queries]
        search_results = await asyncio.gather(*search_tasks, return_exceptions=True)

        per_query: List[List[Dict]] = []
        for result in search_results:
            if isinstance(result, Exception):
                logger.warning(f"Search error: {result}")
                continue
            if result:
                per_query.append(list(result))
        # `B3080`: the first look's pages are read first, once, by whichever
        # researcher gets here first.
        first, self._first_rows = getattr(self, "_first_rows", None) or [], []
        per_query = first + per_query
        urls_to_fetch = self._pick_pages(per_query, len(queries) + len(first))
        if self._cancelled or self._time_exceeded():
            return all_findings

        # Fetch and extract URLs with backpressure. Local model servers often
        # serialize requests behind one GPU; flooding them makes every request
        # slower and can trip the extraction timeout.
        semaphore = asyncio.Semaphore(self.extraction_concurrency)

        async def _bounded_extract(result: Dict) -> Optional[Dict]:
            async with semaphore:
                return await self._fetch_and_extract(result["url"], question, result.get("title", ""))

        extract_tasks = [_bounded_extract(r) for r in urls_to_fetch]
        results_gathered = await asyncio.gather(*extract_tasks, return_exceptions=True)

        for result in results_gathered:
            if isinstance(result, Exception):
                logger.warning(f"Extraction error: {result}")
                continue
            if result:
                all_findings.append(result)

        return all_findings

    # ------------------------------------------------------------------
    # PARALLEL RESEARCHERS (`DR-3`)
    # ------------------------------------------------------------------
    async def _start_meter(self) -> None:
        """Count this run's tokens when it is on an API-billed model and may
        run a team: the count stops the team at the cap. A local model counts
        nothing and is never capped. A caller that charges the run to a budget
        (`count_tokens`: an Apollo lead's research) has it counted with no team too; the cap only
        ever stops a team."""
        if getattr(self, "light_llm", None):
            self._light_billed = await asyncio.to_thread(research_workers.billed, self.light_llm[0])
        mode, _n = research_workers.parse(getattr(self, "parallel", "off"))
        if mode == "off" and not getattr(self, "count_tokens", False):
            self._meter = research_workers.TokenMeter(False, 0)
            return
        billed = await asyncio.to_thread(research_workers.billed, self.llm_endpoint)
        cap = self.parallel_token_cap
        if cap is None:
            cap = await asyncio.to_thread(research_workers.token_cap)
        self._meter = research_workers.TokenMeter(billed, cap)

    # ------------------------------------------------------------------
    # HEAVY MODE (`DR-8`)
    # ------------------------------------------------------------------
    async def _run_heavy(self, question: str, findings: List[Dict], report: str) -> str:
        """k independent runs from this run's plan, each from its own angle,
        merged into this run's ledger as each finishes. They run at once when
        the run may have a team (`DR-3`'s switch: Off, or a local model under
        Auto, runs them one after another in the time left). The report is
        then verified whatever the setting: the person asked for the most
        careful answer."""
        k = self.heavy
        at_once = getattr(self, "workers_planned", 1) > 1
        base = self.state()
        self.verify_report = True
        self.trajectories = [{"n": i + 1, "angle": HEAVY_ANGLES[i % len(HEAVY_ANGLES)],
                              "state": "waiting", "round": 0, "claims": 0}
                             for i in range(k)]
        self._emit_heavy()
        left = max(30.0, self.max_time - (time.time() - self._start_time))
        seconds = left if at_once else left / k
        logger.info(f"Heavy research: {k} runs, {'at once' if at_once else 'one after another'}, "
                    f"{seconds:.0f}s each")

        self._heavy_base_round = int(base.get("rounds") or 0)

        async def one(i: int):
            if self._cancelled:
                return i, None
            child = self._trajectory(i, base, seconds)
            self.trajectories[i]["state"] = "searching"
            self._emit_heavy()
            try:
                await child.research(question, prior_urls=set(base["urls_fetched"]),
                                     prior_evidence=base["evidence"])
            except Exception as e:  # noqa: BLE001 — the other runs still count
                logger.warning(f"Heavy run {i + 1} failed: {e}")
                self.trajectories[i]["state"] = "failed"
                self._emit_heavy()
                return i, None
            return i, child

        if at_once:
            for step in asyncio.as_completed([one(i) for i in range(k)]):
                i, child = await step
                if child is not None:
                    self._merge_run(child, i, findings)
                    self._save_checkpoint()
        else:
            for i in range(k):
                if self._cancelled or self._time_exceeded():
                    break
                i, child = await one(i)
                if child is not None:
                    self._merge_run(child, i, findings)
                    self._save_checkpoint()
                    if getattr(child, "stopped", "") in ("search_down", "no_search_provider"):
                        break   # `B3080`: the next run would be refused as well
        self._children = []
        if len(self.ledger):
            report = self.ledger.as_notes(self.sub_questions)
            self.evolving_report = report
        return report

    def _trajectory(self, i: int, base: Dict, seconds: float) -> "DeepResearcher":
        """Run i of a heavy run: this run's settings and plan, its own angle,
        searches and pages, no team, no checkpoint, no report."""
        args = dict(getattr(self, "_init_args", None) or {})
        args.update(
            max_time=int(max(30, seconds)), progress_callback=lambda ev, i=i: self._on_run_event(i, ev),
            review_plan=False, resume_state=base, checkpoint=None, heavy=1,
            parallel="off", use_library=False, verify_report=False, category=self.category,
        )
        child = DeepResearcher(**args)
        child.rounds_only = True
        child.angle = HEAVY_ANGLES[i % len(HEAVY_ANGLES)]
        child._meter = self._meter
        child._shared_meter = True
        child._light_billed = getattr(self, "_light_billed", False)
        # `B3080`: every run plans from the first look; the first one reads it.
        child._first_text = getattr(self, "_first_text", "")
        child._first_rows = (getattr(self, "_first_rows", None) or []) if i == 0 else []
        self._children.append(child)
        return child

    def _on_run_event(self, i: int, ev: Dict) -> None:
        t = self.trajectories[i] if i < len(self.trajectories) else None
        if t is None or t["state"] in ("done", "failed"):
            return
        phase = ev.get("phase")
        if phase in ("searching", "reading", "analyzing"):
            t["state"] = phase
        if isinstance(ev.get("round"), int):
            t["round"] = max(t["round"], ev["round"] - getattr(self, "_heavy_base_round", 0))
        if isinstance(ev.get("evidence"), int):
            t["claims"] = ev["evidence"]
        self._emit_heavy()

    def _merge_run(self, child: "DeepResearcher", i: int, findings: List[Dict]) -> None:
        """Run i's claims, pages and searches into this run."""
        added = self.ledger.merge(child.ledger.entries, run=i + 1)
        self.urls_fetched |= child.urls_fetched
        self.urls_read |= child.urls_read
        self._seen_pages |= child._seen_pages
        self.queries_used |= child.queries_used
        have = {u.get("url") for u in self.analyzed_urls}
        self.analyzed_urls.extend(u for u in child.analyzed_urls if u.get("url") not in have)
        self.providers_used.extend(p for p in child.providers_used if p not in self.providers_used)
        findings.extend(child.findings or [])
        self.round_count = max(int(self.round_count or 0), int(child.round_count or 0))
        if child._search_disabled:
            self._search_disabled = True
        self._searches_answered = getattr(self, "_searches_answered", 0) + getattr(child, "_searches_answered", 0)
        if getattr(child, "stopped", "") == "search_down" and not findings and not len(self.ledger):
            self.stopped, self.stopped_why = "search_down", child.stopped_why
            self._search_down = child.stopped_why
        elif findings or len(self.ledger):
            if self.stopped == "search_down":
                self.stopped, self.stopped_why = "", ""
        t = self.trajectories[i]
        t.update(state="done", claims=added)
        self._emit_heavy()

    def _emit_heavy(self) -> None:
        self._emit(phase="heavy", runs=[dict(t) for t in self.trajectories],
                   evidence=len(self.ledger), total_sources=len(self.urls_fetched))

    def agreed(self) -> int:
        """`DR-8`. Claims more than one heavy run found on the same page."""
        return sum(1 for e in self.ledger.entries if len(e.get("runs") or []) > 1)

    async def _plan_team(self) -> None:
        """How many researchers this run gets, once the plan has named its
        sub-questions. Off, a local model under Auto, one sub-question or no
        room under the agent limit give one: the serial run."""
        raw = getattr(self, "parallel", "off")
        if research_workers.parse(raw)[0] == "off":
            self.workers_planned, self.workers_why = 1, "off"
            return
        # `DR-5`. Researchers do the light work, so a light local model
        # decides Auto as the run's own model would.
        lite = getattr(self, "light_llm", None)
        n, why = await asyncio.to_thread(
            research_workers.resolve, raw, lite[0] if lite else self.llm_endpoint,
            len(self.sub_questions or []), self.category)
        self.workers_planned, self.workers_why = n, why
        if n > 1:
            logger.info(f"Research team: {n} researchers ({why})")
            self._emit(phase="planning", team=n)

    def _team_for_round(self) -> List[List[int]]:
        """The sub-questions each researcher takes this round: the ones not
        covered yet, dealt round-robin. One slice means a serial round."""
        if self.workers_planned <= 1 or self.parallel_stopped:
            return [[]]
        if self._meter.over():
            self.parallel_stopped = True
            logger.info(f"Research team stopped at {self._meter.used} paid tokens (cap {self._meter.cap})")
            self._emit(phase="warning", message=(
                f"Paid-model budget for parallel research reached "
                f"({self._meter.used:,} of {self._meter.cap:,} tokens): "
                "finishing with one researcher."))
            self.workers = []
            return [[]]
        cov = self.ledger.coverage(len(self.sub_questions))
        open_sqs = [i for i, c in enumerate(cov)
                    if not (c["claims"] >= COVERED_CLAIMS and c["domains"] >= COVERED_DOMAINS)]
        if len(open_sqs) <= 1:
            return [[]]
        return research_workers.split(open_sqs, self.workers_planned)

    async def _run_round(self, question: str, report: str,
                         round_num: int) -> Tuple[int, List[Dict]]:
        """One round's searching and reading: ``(queries asked, findings)``."""
        team = self._team_for_round()
        if len(team) <= 1:
            queries = await self._generate_queries(question, report, round_num)
            if not queries and getattr(self, "_first_rows", None):
                # `B3080`: the planner gave none, and the first look already
                # found pages. They are read.
                return 1, await self._search_and_extract([], question)
            if not queries:
                return 0, []
            self._emit(phase="searching", round=round_num, queries=len(queries),
                       query_preview=queries[0] if queries else "",
                       total_sources=len(self.urls_fetched))
            return len(queries), await self._search_and_extract(queries, question)

        persp = list(getattr(self, "perspectives", None) or []) if round_num == 1 else []
        dealt = research_workers.split(list(range(len(persp))), len(team)) if persp else []
        self.workers = [
            {"n": i + 1, "sq": sl, "focus": [self.sub_questions[j] for j in sl],
             "state": "planning", "found": 0,
             "perspectives": [persp[k] for k in dealt[i]] if i < len(dealt) else []}
            for i, sl in enumerate(team)
        ]
        self.worker_rounds += 1
        self._emit(phase="searching", round=round_num, total_sources=len(self.urls_fetched))
        results = await asyncio.gather(
            *(self._worker(w, question, report, round_num) for w in self.workers),
            return_exceptions=True)
        asked, found = 0, []
        for w, r in zip(self.workers, results):
            if isinstance(r, BaseException):
                logger.warning(f"Researcher {w['n']} failed: {r}")
                w["state"] = "failed"
                continue
            asked += r[0]
            found.extend(r[1])
        return asked, found

    async def _worker(self, w: Dict, question: str, report: str,
                      round_num: int) -> Tuple[int, List[Dict]]:
        """One researcher's round: queries for its own sub-questions, then
        search and read, into the run's one ledger."""
        if self._cancelled or self._time_exceeded():
            w["state"] = "done"
            return 0, []
        queries = await self._generate_queries(question, report, round_num,
                                               focus=w["sq"], perspectives=w.get("perspectives") or [])
        if not queries and not getattr(self, "_first_rows", None):
            w["state"] = "done"
            self._emit(phase="searching", round=round_num, total_sources=len(self.urls_fetched))
            return 0, []
        w["state"] = "searching"
        self._emit(phase="searching", round=round_num, queries=len(queries),
                   query_preview=(queries or [""])[0], total_sources=len(self.urls_fetched))
        found = await self._search_and_extract(queries, question)
        w["found"] += len(found)
        w["state"] = "done"
        self._emit(phase="reading", round=round_num, new_sources=len(found),
                   total_sources=len(self.urls_fetched), evidence=len(self.ledger))
        return max(1, len(queries)), found

    async def _read_library(self, question: str) -> List[Dict]:
        """`DR-2`. Claims from the person's own indexed documents that bear on
        the question and its sub-questions, owner-scoped as chat retrieval is."""
        self._emit(phase="reading", title="Your library", total_sources=len(self.urls_fetched))
        queries = [question] + list(self.sub_questions[:3])
        docs: Dict[str, Dict] = {}
        for q in queries:
            try:
                hits = await asyncio.to_thread(research_retrieval.library_search, q,
                                               getattr(self, "owner", None))
            except Exception as e:  # noqa: BLE001 — the web still runs
                logger.info(f"Library search failed: {e}")
                hits = []
            for d in hits:
                have = docs.get(d["url"])
                if have is None:
                    docs[d["url"]] = dict(d)
                elif d["content"] not in have["content"]:
                    have["content"] += "\n\n" + d["content"]
        found: List[Dict] = []
        semaphore = asyncio.Semaphore(self.extraction_concurrency)

        async def _one(d: Dict) -> Optional[Dict]:
            async with semaphore:
                return await self._extract(d["url"], d["title"], d["content"], question)

        picked = list(docs.values())[:4]
        for d in picked:
            self.urls_fetched.add(d["url"])
            self._seen_pages.add(canonical_url(d["url"]))
            self.analyzed_urls.append({"url": d["url"], "title": d["title"]})
        results = await asyncio.gather(*[_one(d) for d in picked], return_exceptions=True)
        for r in results:
            if isinstance(r, dict):
                found.append(r)
        self.library_docs = len(found)
        if found:
            logger.info(f"Library: {len(found)} of the person's documents bear on the question")
        return found

    def _pick_pages(self, per_query: List[List[Dict]], n_queries: int) -> List[Dict]:
        """`DR-2`. The pages to read this round: each query's best unseen
        results in turn, so every query is read and one query with many hits
        cannot take the whole round (it used to: the first list filled the
        round's budget before the second was looked at). Each list arrives
        ranked best first by `_search`."""
        seen_pages = getattr(self, "_seen_pages", None)
        if seen_pages is None:
            seen_pages = self._seen_pages = {canonical_url(u) for u in self.urls_fetched}
        sites = getattr(self, "sites", None) or []
        per_cap = max(1, self.max_urls_per_round)
        total_cap = per_cap * max(1, n_queries)
        taken = [0] * len(per_query)
        cursor = [0] * len(per_query)
        picked: List[Dict] = []
        progress = True
        while progress and len(picked) < total_cap:
            progress = False
            for qi, results in enumerate(per_query):
                if taken[qi] >= per_cap or len(picked) >= total_cap:
                    continue
                while cursor[qi] < len(results):
                    r = results[cursor[qi]]
                    cursor[qi] += 1
                    url = (r or {}).get("url", "")
                    # `DR-1`. The same page under another address (tracking
                    # parameters, AMP, www., a trailing slash) is read once.
                    page_key = canonical_url(url) if url else ""
                    if not url or url in self.urls_fetched or page_key in seen_pages:
                        continue
                    if sites and not research_retrieval.site_allowed(url, sites):
                        continue
                    picked.append(r)
                    taken[qi] += 1
                    progress = True
                    self.urls_fetched.add(url)
                    seen_pages.add(page_key)
                    self.analyzed_urls.append({"url": url, "title": r.get("title", "") or url})
                    break
        return picked

    def _get_embedder(self) -> Optional["research_retrieval.Embedder"]:
        if not getattr(self, "semantic_rerank", False):
            return None
        if getattr(self, "_embedder", None) is None:
            self._embedder = research_retrieval.Embedder()
        return self._embedder

    async def _search(self, query: str) -> List[Dict]:
        """One search, kept to the subject (`B3081`), and asked once more in
        better words when nothing on it came back (`B3080`).

        A model's query can carry a word too many or lead with the wrong one;
        a person would try again before giving up, and so does this."""
        from services.search import relevance
        question = getattr(self, "_question", "") or query
        asked, words, silent = [], query, []
        for turn in range(2):
            rows, answered = await self._search_words(words)
            if not answered:
                return []       # switched off, or no provider could search
            asked.append(words)
            found = relevance.judge(words, rows, also=question)
            # A paper index was asked for this subject and says little.
            kept = found.kept + found.unsure
            # `B3081`: ones whose title does not say are read, and judged on
            # the page before a model is (`_fetch_and_extract`).
            silent = (found.silent + silent)[:3]
            if kept or turn or (silent and not relevance.sharpen(words, found)):
                break
            words = (relevance.sharpen(words, found) if rows else "") or relevance.loosen(words)
            if not words or words.lower() == query.lower() or self._cancelled:
                break
        if silent:
            check = getattr(self, "_to_check", None)
            if check is None:
                check = self._to_check = {}
            check.update({r["url"]: (words, r) for r in silent if r.get("url")})
        if not kept and not silent:
            empty = getattr(self, "_searches_empty", None)
            if empty is None:
                empty = self._searches_empty = []
            empty.extend(q for q in asked if q not in empty)
            if rows:
                self._last_search_error = f"nothing on the subject in {len(rows)} results"
            return []
        ranked = await asyncio.to_thread(
            research_retrieval.rerank, question, query, kept,
            self._get_embedder(), getattr(self, "time_sensitive", False))
        return ranked + silent

    async def _search_words(self, query: str) -> Tuple[List[Dict], bool]:
        """Run a search query using the configured research search provider:
        ``(results, whether any provider could search at all)``.

        `DR-2`: the query goes at once to the primary and to the keyless
        providers in the person's own chain (fan-out), held to the run's sites,
        with a time filter when the question is about now, plus the academic
        sources the operator switched on when the question wants them. The
        merged list comes back ranked by what each result says about the
        question. With fan-out off and nothing else asked, this is the old
        primary-then-fallbacks walk."""
        try:
            from src.search.providers import _get_search_settings
            from src.search.core import _call_provider, _build_provider_chain

            settings = _get_search_settings()
            provider = (self.search_provider_override or "").strip()
            if not provider:
                provider = (settings.get("research_search_provider") or "").strip()
            if not provider:
                provider = settings.get("search_provider", "searxng")

            if provider == "disabled":
                logger.info("Search is disabled for research")
                self._search_disabled = True
                return [], False

            sites = getattr(self, "sites", None) or []
            q = research_retrieval.site_query(query, sites)
            time_filter = "year" if getattr(self, "time_sensitive", False) else None
            chain = _build_provider_chain(provider)
            lead = research_retrieval.fan_out_providers(
                chain, enabled=getattr(self, "search_fanout", False))
            errors: List[str] = []
            failed: Dict[str, Exception] = {}
            answered: Set[str] = set()

            async def _ask(prov: str, tf: Optional[str]) -> List[Dict]:
                try:
                    if tf:
                        results = await asyncio.to_thread(_call_provider, prov, q, 10, tf)
                    else:
                        results = await asyncio.to_thread(_call_provider, prov, q, 10)
                except Exception as e:
                    errors.append(f"{prov}: {e}")
                    failed[prov] = e
                    logger.warning(f"Research search: {prov} failed: {e}")
                    self._last_search_error = f"{prov}: {e}"
                    return []
                answered.add(prov)
                results = [r for r in (results or []) if isinstance(r, dict)]
                if results:
                    logger.info(f"Research search: {prov} returned {len(results)} results")
                    if prov not in self.providers_used:
                        self.providers_used.append(prov)
                return results

            batches = list(await asyncio.gather(*[_ask(p, time_filter) for p in lead]))
            if time_filter and not any(batches):
                # A year's filter that finds nothing is too narrow, not an answer.
                # A provider that could not search is not asked again for it.
                batches = list(await asyncio.gather(*[_ask(p, None) for p in lead if p in answered]))
            if not any(batches):
                # Try primary provider, then fallbacks
                for prov in chain:
                    if prov in lead:
                        continue
                    found = await _ask(prov, None)
                    if found:
                        batches.append(found)
                        break

            academic = getattr(self, "academic_sources", None) or []
            if academic and getattr(self, "needs_academic", False):
                found = await asyncio.to_thread(research_retrieval.academic_search, query, academic, 4)
                if found:
                    batches.append(found)
                    for r in found:
                        name = r.get("provider")
                        if name and name not in self.academic_used:
                            self.academic_used.append(name)
                            if name not in self.providers_used:
                                self.providers_used.append(name)

            merged = research_retrieval.merge_results(batches)
            if sites:
                merged = [r for r in merged if research_retrieval.site_allowed(r.get("url", ""), sites)]
            if not merged:
                # Every provider ran but none returned results. If none of them
                # raised, record an actionable reason here — otherwise this
                # empty path leaves `_last_search_error` unset and the caller
                # surfaces a bare "unknown error" (issue #344). This is exactly
                # the SearXNG case where the service is reachable but all its
                # engines fail, so each provider returns [] without throwing.
                if not errors:
                    self._last_search_error = (
                        f"no results from search provider(s): "
                        f"{', '.join(chain) if chain else provider}"
                    )
                if failed and not answered:
                    why = _why_down(failed)
                    if why:
                        self._search_down = why
                        return [], False
            self._search_down = ""
            self._searches_answered = getattr(self, "_searches_answered", 0) + 1
            return merged, True
        except Exception as e:
            logger.error(f"Search failed for '{query}': {e}")
            self._last_search_error = str(e)
            return [], True

    async def _fetch_and_extract(self, url: str, question: str,
                                 title: str) -> Optional[Dict]:
        """Fetch a URL's content and use LLM to extract relevant info."""
        display = title or url
        self._emit(phase="reading", url=url, title=display,
                   total_sources=len(self.urls_fetched))
        try:
            from src.search import fetch_webpage_content
            page = await asyncio.to_thread(fetch_webpage_content, url, 10)
        except Exception as e:
            logger.warning(f"Failed to fetch {url}: {e}")
            return None

        if not page.get("success") or not page.get("content"):
            return None

        doubt = getattr(self, "_to_check", {}).get(url)
        if doubt:
            from services.search import relevance
            words, row = doubt
            if relevance.judge(words, [row], also=question, pages={url: page["content"]}).dropped:
                logger.info(f"Read, and not about the question: {url}")
                return None

        return await self._extract(url, title or page.get("title", ""), page["content"],
                                   question, og_image=page.get("og_image", ""))

    async def _extract(self, url: str, title: str, full_content: str, question: str,
                       og_image: str = "") -> Optional[Dict]:
        """Claims from one source's text: a web page, a paper, or one of the
        person's own documents (`DR-2`)."""
        # `DR-1`. Past the budget, keep the passages that bear on the question
        # (with the page's opening), not the first max_content_chars: the
        # answer on page 9 of a paper used to be cut off. `DR-2`: by meaning
        # too, when the embedding lane is running.
        embedder = self._get_embedder() if len(full_content) > self.max_content_chars else None
        if embedder is not None:
            content = await asyncio.to_thread(
                select_passages, full_content, question, self.max_content_chars,
                embedder.passage_scorer())
        else:
            content = select_passages(full_content, question, self.max_content_chars)
        page = {"title": title, "og_image": og_image}

        sqs = getattr(self, "sub_questions", None) or []
        sq_text = ("Sub-questions:\n" + "\n".join(f"{i + 1}. {q}" for i, q in enumerate(sqs))
                   if sqs else "There are no sub-questions; use sq 0.")
        try:
            response, parsed = await research_writer.json_reply(
                self._llm_light,
                [
                    {"role": "user", "content": CLAIM_EXTRACTOR.format(goal=question, sub_questions=sq_text)},
                    untrusted_context_message(
                        "document" if url.startswith(research_retrieval.LIBRARY_SCHEME) else "webpage",
                        content),
                ],
                self._parse_json_object, CLAIMS_SCHEMA,   # `DR-6`
                temperature=0.2,
                max_tokens=3072,
                timeout=self.extraction_timeout,
            )
            if parsed:
                parsed["url"] = url
                parsed["title"] = title or page.get("title", "")
                parsed["og_image"] = page.get("og_image", "")
                parsed["credibility"] = research_retrieval.credibility(url, parsed["title"])
                # What a page says of another is not a page this run read: a
                # link a page (or the model) put here goes no further.
                for key in ("summary", "evidence", "rational"):
                    if isinstance(parsed.get(key), str):
                        parsed[key] = guard_links(parsed[key], [url])[0]
                added = self._ledger_claims(parsed, full_content, len(sqs))
                # Skip findings where the LLM says the page is useless
                if is_low_quality(parsed.get("summary", "")) and not added:
                    logger.info(f"Skipping low-quality extraction from {url}")
                    return None
                parsed["claims"] = added
                self._read_page(url)
                return parsed
            # If JSON parsing fails, treat entire response as evidence
            response = guard_links(response, [url])[0]
            if not response.strip():
                return None          # the model said nothing of it
            self._read_page(url)
            return {
                "url": url,
                "title": title or page.get("title", ""),
                "og_image": page.get("og_image", ""),
                "rational": "LLM extraction (raw)",
                "evidence": response[:3000],
                "summary": response[:500],
            }
        except Exception as e:
            logger.warning(f"LLM extraction failed for {url}: {e}")
            return None

    def _read_page(self, url: str) -> None:
        """A page was fetched and the model read it: a report may link to it.
        One that didn't load, came back empty, or held nothing on the subject
        was only picked (`urls_fetched`)."""
        if not isinstance(getattr(self, "urls_read", None), set):
            self.urls_read = set()
        self.urls_read.add(url)

    def _ledger_claims(self, parsed: Dict, page_text: str, n_sqs: int) -> List[str]:
        """`DR-1`. Put the extractor's claims in the ledger. A claim is kept
        only with a quote found on the page (word for word, or the page's own
        closest sentence), so every claim the report cites points at text the
        page holds. Returns the ids added."""
        ledger = getattr(self, "ledger", None)
        claims = parsed.get("claims")
        if ledger is None or not isinstance(claims, list):
            return []
        added: List[str] = []
        for c in claims[:12]:
            if not isinstance(c, dict):
                continue
            claim = guard_links(str(c.get("claim") or ""), [parsed["url"]])[0].strip()
            quote = locate_quote(str(c.get("quote") or ""), page_text)
            if not claim or not quote:
                continue
            sq = c.get("sq")
            try:
                sq = int(sq) - 1 if sq not in (None, "") else None
            except (TypeError, ValueError):
                sq = None
            if sq is not None and not 0 <= sq < n_sqs:
                sq = None
            entry = ledger.add(claim=claim[:400], quote=quote[:800], url=parsed["url"],
                               title=parsed.get("title") or "", sq=sq,
                               round_num=getattr(self, "round_count", 0),
                               cred=parsed.get("credibility"))
            if entry:
                added.append(entry["id"])
        return added

    # ------------------------------------------------------------------
    # SYNTHESIZE
    # ------------------------------------------------------------------
    async def _synthesize(self, question: str, findings: List[Dict],
                          current_report: str) -> str:
        """LLM synthesizes all findings into an updated report."""
        # Format findings for the prompt
        window = findings[-self.synthesis_window:]
        findings_text = self._format_findings(window)
        if len(findings) > self.synthesis_window:
            # `DR-1`. Older findings past the window used to be dropped; they
            # now go in as one line each, so every page read is seen.
            older = findings[:-self.synthesis_window]
            logger.info(f"Synthesis: {len(window)} findings in full, {len(older)} in brief")
            brief = "\n".join(
                f"- [{f.get('title') or f.get('url', '')}]({f.get('url', '')}): "
                f"{str(f.get('summary') or f.get('evidence') or '')[:240]}"
                for f in older)
            findings_text = f"Earlier findings in brief:\n{brief}\n\n{findings_text}"

        prompt = SYNTHESIZE_PROMPT.format(
            question=question,
            report=current_report or "(First round — no report yet.)",
            new_findings=findings_text,
        )

        try:
            return await self._llm(
                [{"role": "user", "content": prompt}],
                temperature=0.3,
                max_tokens=self.max_report_tokens,
                # Synthesis is a heavy generation call like the final report
                # (which gets 180s); a slow local model (e.g. a 20B served from
                # LM Studio) routinely needs >60s for it. The old 60s cap timed
                # out mid-stream and discarded the round's findings (#1551).
                timeout=180,
            )
        except Exception as e:
            logger.error(f"Synthesis failed: {e}")
            self._emit(phase="warning", message="Synthesis failed, keeping previous report")
            return current_report  # keep the old report on failure

    # ------------------------------------------------------------------
    # DECIDE
    # ------------------------------------------------------------------
    async def _should_stop(self, question: str, report: str,
                           round_num: int) -> bool:
        """Let the LLM decide whether the report is comprehensive enough."""
        ledger = getattr(self, "ledger", None)
        if ledger is not None and len(ledger) and getattr(self, "sub_questions", None):
            prompt = COVERAGE_STOP_PROMPT.format(
                question=question, coverage=self._coverage_table(),
                round_num=round_num, max_rounds=self.max_rounds,
            )
        else:
            prompt = STOP_PROMPT.format(
                question=question,
                report=report,
                round_num=round_num,
                max_rounds=self.max_rounds,
            )
        prompt += self._steering_text()   # `DR-7`

        try:
            response = await self._llm(
                [{"role": "user", "content": prompt}],
                temperature=0.1,
                max_tokens=128,
            )
            # Reasoning models prepend a <think>...</think> block — strip it
            # before checking for YES/NO, otherwise the answer always looks
            # like it starts with "<THINK>" and the engine never stops.
            clean = strip_thinking(response).strip()
            # Tolerate "**YES**", "Yes.", quotes, etc.
            answer = re.sub(r'^[\s*_`"\'>#\-]+', '', clean).upper()
            should_stop = answer.startswith("YES")
            logger.info(f"Stop decision (round {round_num}): {clean[:120]}")
            return should_stop
        except Exception as e:
            logger.warning(f"Stop decision failed: {e}")
            return False  # continue on error

    # ------------------------------------------------------------------
    # FINAL REPORT
    # ------------------------------------------------------------------
    async def _final_report(self, question: str, report: str) -> str:
        """LLM writes a polished final report, retrying if too short."""
        prompt = FINAL_REPORT_PROMPT.format(
            question=question,
            report=report,
        )
        cat_extra = CATEGORY_PROMPTS.get(self.category or "", "")
        if cat_extra:
            prompt += "\n\n" + cat_extra

        try:
            result = await self._llm(
                [{"role": "user", "content": prompt}],
                temperature=0.3,
                max_tokens=self.max_report_tokens,
                timeout=180,
            )

            # If report is too short, ask the LLM to expand it
            if len(result.split()) < 400:
                logger.info(f"Final report too short ({len(result.split())} words), requesting expansion")
                self._emit(phase="writing", message="Expanding report...")
                expanded = await self._llm(
                    [
                        {"role": "user", "content": prompt},
                        {"role": "assistant", "content": result},
                        {"role": "user", "content":
                            "This report is too brief. Please expand it significantly:\n"
                            "- Add detailed paragraphs for each section (not just bullet points)\n"
                            "- Include specific data, numbers, and comparisons from the evidence\n"
                            "- Explain context and significance — don't just list facts\n"
                            "- Use ## headings and ### subheadings\n"
                            "- Target at least 1000 words\n"
                            "Write the full expanded report now."
                        },
                    ],
                    temperature=0.4,
                    max_tokens=self.max_report_tokens,
                    timeout=180,
                )
                if len(expanded.split()) > len(result.split()):
                    result = expanded

            return self._guard(result)
        except Exception as e:
            logger.error(f"Final report generation failed: {e}")
            return self._guard(report)  # return the evolving report as-is

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _guard(self, text: str, read=()) -> str:
        """`DR-1`. Unlink any source the run never read. Every report a run
        hands on goes through here: the written one, the notes it is written
        from (what a run cut short is left with), and the bare findings."""
        allowed = set(getattr(self, "urls_read", None) or ()) | {u for u in read if u}
        ledger = getattr(self, "ledger", None)
        if ledger is not None:
            allowed |= {e["url"] for e in ledger.entries}
        out, cut = guard_links(text, allowed)
        if cut:
            logger.info("Unlinked %d source(s) the run never read", len(cut))
            self.links_cut = getattr(self, "links_cut", 0) + len(cut)
        return out

    def _emit(self, **kwargs):
        """Send a progress event via the callback, if one is registered. A
        run with a team carries each researcher's state on every event
        (`DR-3`): the handler keeps only the newest event."""
        if getattr(self, "workers_planned", 1) > 1 and getattr(self, "workers", None) \
                and "workers" not in kwargs:
            kwargs["workers"] = research_workers.view(self.workers)
        if self._progress:
            try:
                self._progress(kwargs)
            except Exception:
                pass

    def _time_exceeded(self) -> bool:
        return (time.time() - self._start_time) > self.max_time

    # _strip_think_tags removed — use research_utils.strip_thinking()

    @staticmethod
    def _strip_code_block(text: str) -> str:
        """Strip markdown code-block fences (```json ... ```) if present."""
        text = text.strip()
        if text.startswith("```"):
            text = re.sub(r'^```(?:json)?\s*', '', text)
            text = re.sub(r'\s*```$', '', text)
        return text.strip()

    def _parse_json_array(self, text: str) -> List[str]:
        """Extract a JSON array of strings from LLM output."""
        text = self._strip_code_block(text)
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [str(item) for item in parsed]
        except json.JSONDecodeError:
            pass

        # Handle truncated arrays — e.g. '["query one", "query two", "query thr'
        # Repair from the LAST array start so an echoed example array earlier
        # in the reply is not harvested into the real query set.
        last_start = text.rfind('[')
        truncated = last_start != -1 and ']' not in text[last_start:]
        if truncated:
            complete_items = re.findall(r'"([^"]*)"', text[last_start:])
            if complete_items:
                logger.info(f"Repaired truncated JSON array: recovered {len(complete_items)} items")
                return complete_items

        # Greedy match to capture the full outermost array
        match = re.search(r'\[[\s\S]*\]', text)
        if match:
            try:
                parsed = json.loads(match.group())
                if isinstance(parsed, list):
                    return [str(item) for item in parsed]
            except json.JSONDecodeError:
                pass

        # Multiple complete arrays in one reply (e.g. the model echoes the
        # prompt's Example: [...] before the real array). The greedy match
        # above spans them all and fails to parse, so scan non-greedily and
        # keep the LAST parseable array, which is the model's actual answer.
        last_parsed = None
        for m in re.finditer(r'\[[\s\S]*?\]', text):
            try:
                parsed = json.loads(m.group())
                if isinstance(parsed, list):
                    last_parsed = parsed
            except json.JSONDecodeError:
                continue
        if last_parsed is not None:
            return [str(item) for item in last_parsed]

        # Last resort: harvest quoted strings from the first array start
        arr_start = text.find('[')
        if arr_start != -1:
            fragment = text[arr_start:]
            # Find the last complete quoted string
            complete_items = re.findall(r'"([^"]*)"', fragment)
            if complete_items:
                logger.info(f"Repaired truncated JSON array: recovered {len(complete_items)} items")
                return complete_items

        logger.warning(f"Could not parse JSON array from: {text[:200]}")
        return []

    def _parse_json_object(self, text: str) -> Optional[Dict]:
        """Extract a JSON object from LLM output."""
        text = self._strip_code_block(text)
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            pass

        # Greedy match to capture the full outermost object
        match = re.search(r'\{[\s\S]*\}', text)
        if match:
            try:
                return json.loads(match.group())
            except json.JSONDecodeError:
                pass

        return None

    def _format_findings(self, findings: List[Dict]) -> str:
        """Format findings list into readable text for synthesis prompt."""
        parts = []
        for i, f in enumerate(findings, 1):
            url = f.get("url", "unknown")
            title = f.get("title", "")
            summary = f.get("summary", "")
            evidence = f.get("evidence", "")
            # Use summary if available, fall back to truncated evidence
            content = summary if summary else (evidence[:1000] if evidence else "(no content)")
            parts.append(f"**Finding {i}** — [{md_label(title)}]({md_url(url)})\n{content}")
        return "\n\n".join(parts)

    def _fallback_report(self, question: str, findings: List[Dict]) -> str:
        """Compile gathered findings into a basic report.

        Used when the LLM synthesis step produced no report (e.g. it timed out)
        but the search rounds did collect findings — so the user still gets the
        material that was gathered instead of "No information could be gathered"
        (#1551).
        """
        return self._guard(
            f"# {question}\n\n"
            "_Automatic synthesis did not complete, so this report lists the "
            f"{len(findings)} finding(s) gathered during research._\n\n"
            f"{self._format_findings(findings)}",
            read=[f.get("url") for f in findings],     # each is a page it read
        )

    def get_stats(self) -> Dict:
        """Return research statistics."""
        elapsed = time.time() - self._start_time if self._start_time else 0
        stats = {
            "Duration": f"{elapsed:.1f}s",
            "Rounds": self.round_count,
            "Queries": len(self.queries_used),
            "URLs": len(getattr(self, "urls_read", None) or ()),
            "Model": self.llm_model,
        }
        if self.providers_used:
            stats["Search"] = ", ".join(self.providers_used)
        if self.category:
            stats["Category"] = self.category.capitalize()
        ledger = getattr(self, "ledger", None)
        if ledger is not None and len(ledger):
            stats["Evidence"] = len(ledger)
        ver = getattr(self, "verification", None) or {}
        if ver.get("checked"):
            stats["Supported"] = f"{round(100 * ver['held'] / ver['checked'])}%"
            if ver["checked"] < ver.get("cited", 0):
                stats["Supported"] += f" of the {ver['checked']} checked, of {ver['cited']}"
        elif ver.get("cited"):
            stats["Supported"] = "not checked"       # the checking model gave no verdict
        if getattr(self, "library_docs", 0):
            stats["Library"] = self.library_docs
        if getattr(self, "sites", None):
            stats["Sites"] = ", ".join(self.sites)
        if getattr(self, "workers_planned", 1) > 1:
            stats["Researchers"] = (f"{self.workers_planned} (one after the paid-token cap)"
                                    if self.parallel_stopped else self.workers_planned)
        if getattr(self, "trajectories", None):   # `DR-8`
            stats["Runs"] = sum(1 for t in self.trajectories if t["state"] == "done")
            stats["Agreed"] = self.agreed()
        return stats
