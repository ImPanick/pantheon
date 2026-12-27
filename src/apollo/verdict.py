# SPDX-License-Identifier: AGPL-3.0-or-later
"""Whether a lead's run did what its last words say, read off the run itself.

A lead that reports is not believed on its word alone. What can be read
without asking a model is read here, from the run's own record (its steps, its
last words) and never from a second model:

  * `silent`   it stopped without saying what came of it;
  * `asked`    its last words are a question, which is no outcome;
  * `not_done` it says itself that the goal isn't done;
  * `failed`   the last thing it tried failed, and nothing worked after it;
  * `looked`   it says it changed something, and everything run on the goal
               only looked;
  * `talked`   no tool did anything on the goal, by anyone on it, whether or
               not a plan was written or ticked.

`runs.report_landed` sends such a lead back to the goal once and then puts it
to the person, in these words. What this can't read is whether the work that
did run was the right work: a goal is Done when its lead worked, ticked its
whole plan and said so. The words are read in English; a lead writing
another language is held by its plan and its run alone. An admin's judge model (`agents_judge`) reads further.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

SILENT, ASKED, NOT_DONE, FAILED = "silent", "asked", "not_done", "failed"
LOOKED, TALKED = "looked", "talked"

#: What the board says while a lead sent back carries on, and what the lead is
#: told. Pantheon's words only: what the run said or printed never rides in
#: them, because the lead reads them as Pantheon's.
SENT_BACK = {
    SILENT: ("it stopped without saying what came of it",
             "Your last run on this ended without a word on what came of it. Look at what is there "
             "now, finish what is left with your tools, and end with your report."),
    ASKED: ("it asked in passing instead of finishing",
            "Your last run on this ended on a question, which nobody was asked. Decide it yourself "
            "where you can and carry on with your tools. When you can't go on without {who}, put the "
            "question with the fleet tool's escalate."),
    NOT_DONE: ("it said this isn't done yet",
               "Your last run on this said the goal wasn't done. Try another way now, with your tools. "
               "When you can't go on without {who}, say what you need with the fleet tool's escalate."),
    FAILED: ("the last thing it ran failed",
             "Your last run on this reported it done, but the last thing it ran had failed. Check what "
             "is really there now, with your tools, put right what isn't, and then report what you found."),
    LOOKED: ("it only looked, and said it made a change",
             "Your last run on this said it changed something, but everything it ran only looked. Make "
             "the change now, with your tools, check that it took, and then report. If nothing had to "
             "change, say so."),
    TALKED: ("its plan was ticked with nothing run",
             "Your last run on this ticked its plan, but no tool did anything, so none of it is done. "
             "Do each step now with your tools and tick it when it is finished. Where a step needs no "
             "tool, put what it produced, in full, in your report."),
}

#: What a teammate's report is headed with, for the lead above it to weigh.
HEADED = {
    SILENT: "(Ended without saying what came of it.)",
    FAILED: "(Reported after the last thing it ran had failed.)",
    LOOKED: "(It says it changed something; everything it ran only looked.)",
    TALKED: "(Reported with its plan ticked and no tool doing anything.)",
}

#: Tools that keep the run's own books. None of them is work on a goal.
_BOOKS = frozenset({"update_plan", "ask_user", "use_skill", "manage_skills"})
_FLEET_RESEARCH = re.compile(r'"action"\s*:\s*"research"', re.I)

#: A lead is told to open its report with this when any part isn't met
#: (`runs.apollo_brief`), the way a reviewer opens with `Verdict:`.
NOT_DONE_MARK = "Not done:"
_NOT_DONE = re.compile(
    r"^\W*(?:not (?:yet )?(?:done|finished|complete[d]?|met|possible)\b|incomplete\b"
    r"|(?:only )?part(?:ly|ially) (?:done|finished|complete[d]?)\b"
    r"|(?:i[’']?m |i am |we are |we[’']re )?(?:very |so )?sorry\b"
    r"|(?:unable|failed) to\b"
    r"|(?:i|we)(?:[’']m| am| are| was| were)? (?:could ?n[’']?o?t|can ?n[’']?o?t|can[’']t|unable to|"
    r"not able to|wasn[’']t able to|weren[’']t able to|did ?n[’']?o?t manage to|didn[’']t manage to|"
    r"failed to|have failed to)\b"
    r"(?! (?:find|see|detect|spot|reproduce) (?:any|anything|a single)\b))", re.I)
#: A change claimed as this run's own doing: "Wrote notes.md", "I restarted
#: it", "The service is fixed". "It was changed on Monday" is a finding.
_DID = (r"(?:wrote|written|created|added|updated|fixed|repaired|resolved|installed|configured|set up|saved|sent|"
        r"deleted|removed|moved|renamed|deployed|built|restarted|started|stopped|enabled|disabled|changed|"
        r"edited|replaced|migrated|upgraded|published|pushed|committed|generated|implemented|refactored|"
        r"cleaned up|made)")
_CLAIMS = re.compile(rf"^\W*(?:done\W+)?(?:successfully )?{_DID}\b|\b(?:I|we)(?:[’']ve| have)?"
                     rf"(?: now| also| successfully)* {_DID}\b|\b(?:is|are|has been|have been)"
                     rf"(?: now| all| both| successfully)* {_DID}\b", re.I)
#: Shell commands that print and leave nothing behind. A line with anything
#: else in it, or that redirects, is taken as able to change something.
_LOOKS = frozenset("ls cat pwd df du free head tail grep egrep rg wc stat file ps uname whoami id date which "
                   "uptime echo printf true test cd lsblk ip ss netstat hostname tree sort uniq cut nl "
                   "realpath readlink basename dirname sleep".split())
_ENDS_ASKING = re.compile(r"[?？؟]\W*$")


def works(step: Any) -> bool:
    """Whether a recorded step is a call on the goal rather than on the run's
    own books. Handing work on is judged by what the teammate did."""
    if not isinstance(step, dict) or step.get("kind") != "tool":
        return False
    tool = str(step.get("tool") or "")
    if tool == "fleet":
        return bool(_FLEET_RESEARCH.search(str(step.get("detail") or "")))
    return tool not in _BOOKS


def worked(steps: Optional[Iterable[Any]]) -> bool:
    """Whether any call on the goal went through."""
    return any(works(s) and s.get("status") in ("ok", None) for s in steps or ())


def _only_prints(command: Any) -> bool:
    line = re.sub(r"\d?>\s*(?:/dev/null|&\d)", " ", str(command or "").strip())
    if not line or line.endswith("…") or re.search(r"[>`]|\$\(|<\(|\n\s*<<|<<", line):
        return False
    parts = [p.split() for p in re.split(r"\|\||&&|[;|&\n]", line) if p.strip()]
    return all(p[0] in _LOOKS for p in parts)


def changes(step: Any) -> bool:
    """Whether a call that went through could have changed anything, as far as
    its record tells. What can't be told counts as a change."""
    if not works(step) or step.get("status") not in ("ok", None):
        return isinstance(step, dict) and step.get("kind") == "capped"      # what isn't in the log
    tool, detail = str(step.get("tool") or ""), str(step.get("detail") or "")
    if tool == "bash":
        return not _only_prints(detail)
    if tool == "fleet":
        return False        # research (`works`)
    from src.agents.runtime import _effect_bucket
    try:
        return _effect_bucket(tool, detail) != "read"
    except Exception:
        return True


def claims_a_change(line: Any) -> bool:
    return bool(_CLAIMS.search(str(line or "")))


def last_failure(steps: Optional[Iterable[Any]]) -> Optional[Dict[str, Any]]:
    """The last call on the goal, when it failed or was refused."""
    last = next((s for s in reversed(list(steps or ())) if works(s)), None)
    return last if last is not None and last.get("status") in ("error", "blocked") else None


def kept_steps(text: Any) -> List[Any]:
    try:
        found = json.loads(text or "[]")
    except (TypeError, ValueError):
        return []
    return found if isinstance(found, list) else []


def last_words(answer: Any, last: Optional[str]) -> Tuple[str, str]:
    """`(report, words)`: the body of the run's report section, and everything
    it said after its last call on the goal, tool calls taken out. `last` is
    that stretch when the scheduler kept it; without it the whole answer is."""
    from src.agents.runtime import REPORT_HEADING
    from src.text_helpers import strip_think
    from src.tool_parsing import strip_tool_blocks
    words = strip_tool_blocks(str((answer if last is None else last) or "")).strip()
    words = strip_think(words, prose=False).strip()        # reasoning alone says nothing
    words = strip_think(words, prose=True, prompt_echo=True).strip() or words
    at = list(re.finditer(rf"^\s*{re.escape(REPORT_HEADING)}\b[ \t:]*", words, re.M | re.I))
    if not at:
        return "", words
    body = words[at[-1].end():]
    after = re.search(r"^## ", body, re.M)
    body = (body[:after.start()] if after else body).strip()
    # A heading with nothing under it said nothing: what stands before it is all there is.
    return body, words if body else words[:at[-1].start()].strip()


def reads_not_done(line: Any) -> bool:
    return bool(_NOT_DONE.match(str(line or "").strip()))


def question_in(report: str, words: str, outcome: str) -> Optional[str]:
    """The question a run ended on instead of an outcome: its outcome line is
    one, or, in a run that gave no report section, its last line is."""
    if _ENDS_ASKING.search(outcome or ""):
        return outcome
    if report:
        return None
    lines = [line.strip().lstrip("#-*• ").strip() for line in str(words or "").splitlines() if line.strip()]
    return lines[-1] if lines and _ENDS_ASKING.search(lines[-1]) else None


def read(*, report: str, words: str, outcome: str, heard: bool,
         steps: Optional[List[Dict[str, Any]]], everyones: Iterable[Any] = (),
         vouched: bool = False) -> Optional[str]:
    """Why this run's word that it is done doesn't stand, or `None`. `heard`:
    the caller kept what the run said last (without it silence can't be told).
    `steps`: this run's record, or `None` when it isn't in hand, and then what
    ran is not judged. `everyones`: the record of every run on the goal.
    `vouched`: a reviewer or the person passed work handed on under it."""
    if heard and not (report or words):
        return SILENT
    if question_in(report, words, outcome):
        return ASKED
    if reads_not_done(outcome):
        return NOT_DONE
    if steps is None:
        return None
    if last_failure(steps):
        return FAILED
    if vouched:
        return None
    ran = [*steps, *everyones]
    if not worked(ran):
        return TALKED
    return LOOKED if claims_a_change(outcome) and not any(changes(s) for s in ran) else None
