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

#: Planning and advice never establish that the goal was carried out.
_BOOKS = frozenset({"update_plan", "ask_user", "use_skill", "manage_skills", "ask_teacher"})
_FLEET_RESEARCH = re.compile(r'"action"\s*:\s*"research"', re.I)

#: A lead is told to open its report with this when any part isn't met
#: (`runs.apollo_brief`), the way a reviewer opens with `Verdict:`.
NOT_DONE_MARK = "Not done:"
#: "I couldn't find any broken links" is what came of looking, not a failure to.
_NONE_THERE = (r"(?! (?:find|see|detect|spot|reproduce|identify|locate) (?:any|anything|a single|(?:further |other |more |known |"
               r"obvious |security )*(?:errors|issues|problems|bugs|faults|evidence|signs?|traces?|indications?|proof|duplicates|"
               r"broken|bad|dead|failed|failing|missing|vulnerabilities|conflicts|leaks|regressions))\b)")
_NOT_DONE = re.compile(
    r"^\W*(?:not (?:yet )?(?:done|finished|complete[d]?|met|possible)\b|incomplete\b(?=\W*(?:$|[.:;,!—–-]))"
    r"|(?:only )?part(?:ly|ially) (?:done|finished|complete[d]?)\b"
    r"|(?:i[’']?m |i am |we are |we[’']re )?(?:very |so )?sorry\b(?=.*\b(?:not|no|unable|failed|cannot|\w+n[’']?t|as an ai)\b)"
    r"|(?:unable|failed) to\b"
    r"|(?:i|we)(?:[’']m| am| are| was| were)? (?:could ?n[’']?o?t|can ?n[’']?o?t|can[’']t|unable to|"
    r"not able to|wasn[’']t able to|weren[’']t able to|did ?n[’']?o?t manage to|didn[’']t manage to|"
    r"failed to|have failed to)\b)"
    rf"{_NONE_THERE}", re.I)
#: A change claimed as this run's own doing: "Wrote notes.md", "I restarted
#: it", "The service is fixed". "It was changed on Monday" is a finding.
_DID = (r"(?:wrote|written|created|added|updated|fixed|repaired|resolved|installed|configured|set up|saved|sent|"
        r"deleted|removed|moved|renamed|deployed|built|restarted|started|stopped|enabled|disabled|changed|"
        r"edited|replaced|migrated|upgraded|published|pushed|committed|generated|implemented|refactored|"
        r"cleaned up|made)")
#: What follows a word like that where it is a finding: who did it, when, in what version,
#: or that there was nothing to do.
_FOUND = (r"(?!\s+(?:no|nothing|none|sure|by|since|as of|until|every|daily|weekly|monthly|hourly|nightly|yearly|annually"
          r"|(?:in|on|with|from|as) (?:version |release |early |late )?v?\d|(?:in|on) (?:version|release|mon|tue|wed|thu|fri|sat|sun|jan|feb|"
          r"mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w*)\b)")
#: Of itself such a word says how something is, not that this run made it so: "Docker is
#: installed on three hosts", "it is written in Rust".
_MENDED = r"(?:fixed|repaired|resolved|restarted|cleaned up|migrated|upgraded|refactored|implemented|deleted|removed|renamed|replaced)"
_CLAIMS = re.compile(rf"^\W*(?:done\W+)?(?:successfully )?{_DID}\b{_FOUND}(?! (?:in|of|from) (?!/|the |your |a |~)\w+\W)"
                     rf"|\b(?:I|we)(?:[’']ve| have)?(?: now| also| successfully)* {_DID}\b{_FOUND}"
                     rf"|\b(?:is|are) (?:now |all |both |successfully )*{_MENDED}\b{_FOUND}"
                     rf"|\b(?:is|are)(?: all| both)? (?:now|successfully) {_DID}\b{_FOUND}"
                     rf"|\b(?:has been|have been)(?: now| all| both| successfully)* {_DID}\b{_FOUND}", re.I)
#: A change whose whole product is the words of the report: "I made a short comparison".
_IN_WORDS = re.compile(r"\b(?:wrote|written|created|made|built|generated|added|updated) (?:up )?(?:you )?(?:a|an|the|this|your|some|\w+) (?:[\w-]+ ){0,4}?"
                       r"(?:summary|comparison|list|shortlist|table|overview|outline|draft|proposal|recommendations?|analysis|breakdown|"
                       r"answer|report|note|timeline|review)\b(?!.*(?:/|\w\.\w{1,5}\b|\b(?:saved|file|folder|sent|calendar|doc|document)\b))", re.I)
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
    line = str(line or "")
    return bool(_CLAIMS.search(line)) and not _IN_WORDS.search(line)


def last_failure(steps: Optional[Iterable[Any]]) -> Optional[Dict[str, Any]]:
    """The last call on the goal, when it failed or was refused. A log that was full
    before the run's end doesn't have it."""
    steps = list(steps or ())
    if any(isinstance(s, dict) and s.get("kind") == "capped" for s in steps):
        return None
    # A successful consultation cannot erase an earlier failure. Keep
    # treating a failed or refused consultation as a failure in its own right.
    last = next((s for s in reversed(steps) if works(s) or (
        isinstance(s, dict) and s.get("kind") == "tool" and s.get("tool") == "ask_teacher"
        and s.get("status") in ("error", "blocked"))), None)
    return last if last is not None and last.get("status") in ("error", "blocked") else None


_SEARCHES = re.compile(r"(?:^|[|;&]\s*)(?:[ef]?grep|rg|pgrep|which)\b[^|;&]*$")
_SAYS_NONE = re.compile(r"\b(?:no|none|nothing|not|zero|0|without|any|every|all|gone)\b", re.I)


def unsettles(step: Optional[Dict[str, Any]], steps: Iterable[Any], outcome: str, said: str) -> bool:
    """Whether the call a run ended on, having failed, speaks against its report. One
    that could only have looked does so when the report claims a change, or when no
    other call went through: one page of five that didn't open is no reason to doubt an
    answer read off the other four. And a search that found nothing bears out a report
    that says there is nothing."""
    if step is None:
        return False
    if step.get("status") != "error" or changes({**step, "status": "ok"}):
        return True
    if step.get("tool") == "bash" and _SEARCHES.search(str(step.get("detail") or "").strip()) \
            and str(step.get("output") or "").strip() in ("", "(no output)") and _SAYS_NONE.search(said):
        return False
    return claims_a_change(outcome) or not worked(steps)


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
    body, words = _said(answer if last is None else last)
    if words or last is None:
        return body, words
    # Some models write their report beside their last call and have nothing to add to it.
    body, before = _said(answer)
    return (body, before) if body else ("", "")


def _said(text: Any) -> Tuple[str, str]:
    from src.agents.runtime import REPORT_HEADING
    from src.text_helpers import strip_think
    from src.tool_parsing import strip_tool_blocks
    words = strip_tool_blocks(str(text or "")).strip()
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


#: What many models close on once the work is done. Nobody has to answer it.
_OFFERS_MORE = re.compile(
    r"\b(?:anything|something) else\b|\bany(?:thing)? (?:more|other|further)\b"
    r"|^\W*(?:would you like|do you want|want|shall i|should i|need)\b.*\b(?:also|as well|too|more detail(?:s|ed)?|more specific|further|"
    r"next|another|additional)\b", re.I)


def answer_in(text: str, goal: Any) -> str:
    """`text` from its answer on: a report may open with the goal's own question."""
    first, _, rest = str(text or "").strip().partition("\n")
    asked, said = (set(re.findall(r"\w+", str(t or "").lower())) for t in (goal, first))
    again = _ENDS_ASKING.search(first) and said and len(asked & said) >= 0.6 * len(said)
    return rest.strip() if again and rest.strip() else str(text or "")


def question_in(report: str, words: str, outcome: str) -> Optional[str]:
    """The question a run ended on instead of an outcome: its outcome line is
    one, or, in a run that gave no report section, its last line is. An offer
    to do more is no question."""
    if _ENDS_ASKING.search(outcome or ""):
        return outcome
    if report:
        return None
    lines = [line.strip().lstrip("#-*• ").strip() for line in str(words or "").splitlines() if line.strip()]
    if len(lines) > 1 and _OFFERS_MORE.search(lines[-1]):
        return None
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
    if unsettles(last_failure(steps), steps, outcome, report or words):
        return FAILED
    if vouched:
        return None
    ran = [*steps, *everyones]
    if not worked(ran):
        return TALKED
    return LOOKED if claims_a_change(outcome) and not any(changes(s) for s in ran) else None
