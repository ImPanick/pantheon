# SPDX-License-Identifier: AGPL-3.0-or-later
"""When a person asks for the VM, the work is done on the VM's screen. `B2760`.

The owner, 2026-12-25: *"if the user requests the Agent to use the VM instead
of any CLI... the LLM should do so. Thats one of the reasons we put it in. The
user can watch the job get done."*

Until this module a request for the VM was one more word in the message. The
coding and devops rules (`agent_loop.COMPUTER_USE_CODING_RULES`) then said
"never the screen", the shell was offered beside `computer` and won, and a goal
was handed to its lead with the VM left out. So the ask is read here, once, and
everything that runs work for a person asks this module:

  * :func:`read` — what one message asks: the VM, no VM any more, or neither;
  * :func:`standing` — what a conversation asks now, message by message: an ask
    holds for the job it was made for, until the person ends it;
  * :data:`DOING_TOOLS` — the tools that do work where nobody can watch. A turn
    asked for the VM doesn't have them, so "use the VM" cannot quietly become a
    shell command (running the shell inside the VM is still not watching);
  * :func:`turn_rules` and :func:`refusal` — what the model is told.

It reads words and grants nothing. The person's permissions, the Shell switch,
Computer Use and every approval stay as they are: `computer` is offered only
where it was allowed before, and an ask that can't be met is said, not worked
around.
"""

from __future__ import annotations

import enum
import logging
import re
from dataclasses import dataclass
from typing import List, Optional, Sequence


logger = logging.getLogger(__name__)


class Ask(str, enum.Enum):
    """What one message says about where the work happens."""

    NONE = "none"
    VM = "vm"
    #: The person ended an earlier ask: "use bash instead", "not in the VM".
    RELEASE = "release"


class Hold(str, enum.Enum):
    """How firmly a turn is held to the VM."""

    NONE = "none"
    #: The VM is named, or was asked for on an earlier job: the model is told,
    #: and judges. Nothing is withheld.
    SOFT = "soft"
    #: Asked for, or carried on from an ask: the work happens on the screen.
    FIRM = "firm"


#: The tools that change something without the VM's screen: shells, file
#: writers, the background and Code-page ones, and the agent's own browser,
#: which has a screen of its own. Reading tools (`read_file`, `grep`, `ls`,
#: `web_search`) stay: they do no part of the job. Another MCP server's tools
#: stay too; the rules say the work itself belongs on the screen.
DOING_TOOLS = frozenset({
    "bash", "python", "host_shell", "shell_with_login", "debug", "manage_bg_jobs",
    "write_file", "edit_file", "apply_patch", "code", "git", "agent_browser",
    "builtin_browser", "host",
    # A Code chat's sub-task edits files in a session of its own, beside the
    # screen and not on it; and two hands on one mouse is no way to work.
    "subtask",
})
#: Actions that do the job where nobody can watch, of tools whose other actions
#: only read or keep the map: a plan's commands and web requests go straight to
#: the machines (`infra_plan`). Reading, checking and writing the map stay.
DOING_ACTIONS = {"infra": frozenset({"change"})}
#: Prefix of the bundled browser's MCP tools, which never touch the VM's screen.
BROWSER_MCP_PREFIX = "mcp__builtin_browser__"

# ── reading one message ──────────────────────────────────────────────────────

_DET = r"(?:(?:the|your|my|our|that|this|its|his|her|their)\s+)"
_KIND = r"(?:(?:own|linux|ubuntu|debian|fedora|work\s?station(?:'s)?|agent(?:'s)?|apollo(?:'s)?|pantheon(?:'s)?|android|shared|desktop)\s+)"
#: What a VM's own things are called: "the VM settings" is a page, "VM 104" and
#: "the VM called web01" are other machines.
_NOT_A_PART = (
    r"(?!['’]s\s+(?:ip|address|name|disk|settings?|config\w*|status|size|cpu\w*|ram|memory|image))"
    r"(?!\s+(?:images?|settings?|config\w*|ips?|address\w*|names?|templates?|disks?|hosts?|lists?|ids?|"
    r"status|tabs?|pages?|cards?|menus?|snapshots?|backups?|sizes?|cpus?|cores?|ram|memory|storage|"
    r"networks?|features?|options?|backends?|providers?|software|platforms?|clusters?|migrations?|"
    r"named|called|labell?ed|with\s+(?:id|ip|the\s+ip)|at\s+\d|on\s+(?:proxmox|esxi|vmware|hyper-?v|"
    r"virtualbox|pve\w*|the\s+(?:host|server|cluster|hypervisor))|that\s+(?:runs|hosts|holds)|#?\d))")
_THING = (r"(?:vm|virtual[\s-]?machine|virtual[\s-]?(?:desktop|computer)|work\s?station(?:\s+vm)?|"
          r"computer[\s-]use|(?:remote|virtual|linux|ubuntu|vm)\s+desktop)\b")
#: The VM, however it is named, and not one of its parts.
VM = rf"(?:{_DET}?{_KIND}{{0,2}}{_THING}{_NOT_A_PART})"
#: Words that only mean the screen when they are what to use.
_SCREEN = (r"(?:(?:the|its|a)\s+)?(?:gui|mouse(?:\s+and\s+(?:the\s+)?keyboard)?|desktop|screen|"
           r"graphical\s+(?:interface|desktop))\b(?!\s*(?:reader|shots?|size|resolution|app|version|time))")

_DO = (r"(?:do|doing|done|run|running|build|building|make|making|set\s?up|setting\s?up|install\w*|"
       r"configur\w+|writ\w+|creat\w+|fix\w*|test\w*|finish\w*|handle|handling|work\w*|perform\w*|"
       r"complet\w+|carry|try|start\w*|open\w*|edit\w*|chang\w+|updat\w+|check\w*|show|happen\w*|"
       r"download\w*|brows\w+|search\w*|launch\w*|deploy\w*|stay\w*|keep|continu\w+|redo)")
_JOB = (r"(?:it|this|that|these|those|them|everything|all(?:\s+of\s+(?:it|this|that))?|the\s+(?:whole\s+)?"
        r"(?:job|task|work|thing|rest|build|install\w*|setup|set-up))")
_CLI = (r"(?:(?:the|your|a|any)\s+)?(?:cli|shell|bash|terminal\s+tools?|command[\s-]?lines?|commands?|"
        r"python|scripts?|ssh|code\s+tools?|file\s+tools?)\b")
_POLITE = (r"(?:(?:please|just|now|also|then|and|so|ok(?:ay)?|hey|apollo|actually|always|only|instead|"
           r"again|go\s+ahead\s+and|make\s+sure\s+(?:to|you)|remember\s+to|be\s+sure\s+to|you\s+(?:should|"
           r"must|can|need\s+to|have\s+to|could|may)|(?:can|could|would|will)\s+you|i\s+(?:want|need|asked|"
           r"told|told\s+you|would\s+like|said)\s+(?:for\s+)?(?:you\s+)?(?:to)?|i['’]d\s+(?:like|prefer|"
           r"rather)\s+(?:for\s+)?you\s*(?:to)?|let['’]?s|feel\s+free\s+to|try\s+to|from\s+now\s+on)[\s,:]+)*")


def _rx(pattern: str) -> "re.Pattern[str]":
    return re.compile(pattern, re.IGNORECASE)


#: Ends an earlier ask. The words between a "don't" and the VM are the small
#: ones a refusal uses, so "don't use bash, use the VM" is not one.
_NOT_WORDS = (r"(?:(?:actually|ever|you|to|bother|have|need|want|be|use|using|used|touch|touching|open|opening|"
              r"work|working|run|running|do|doing|put|it|this|that|anything|any\s+of\s+(?:it|this)|in|inside|"
              r"on|with|through|via|into|from)\s+)")
_RELEASE = tuple(_rx(p) for p in (
    rf"\b(?:don['’]?t|do\s+not|never|stop|quit|without|avoid|no\s+longer|no\s+need(?:\s+to)?|needn['’]?t|"
    rf"not|skip|forget|leave|outside(?:\s+of)?)\s+{_NOT_WORDS}{{0,6}}{VM}",
    rf"\b(?:instead\s+of|rather\s+than|and\s+not|over)\s+(?:using\s+|in\s+|on\s+|with\s+)?{VM}",
    rf"\b(?:get|step|come|move|go)\s+(?:back\s+)?out\s+of\s+{VM}",
    rf"\b(?:no|enough)\s+(?:more\s+)?{_THING}",
))
#: Going back to the command line, with no VM in the message.
_BACK_TO_CLI = _rx(
    rf"^{_POLITE}(?:(?:go|switch|move)\s+(?:back\s+)?to|use|using|do\s+(?:it|this|that)\s+(?:with|in|from|on|via)|"
    rf"run\s+(?:it|this|that)\s+(?:with|in|from|via))\s+{_CLI}")

_ASK = tuple(_rx(p) for p in (
    # use / drive / work in the VM, and the like, as an instruction
    rf"\b(?:use|using|utili[sz]e|utili[sz]ing|drive|driving|operate|operating|control)\s+{VM}",
    rf"\b(?:work|working|stay|staying)\s+(?:in|inside|on|from|within|through)\s+{VM}",
    rf"\b(?:switch|move|go|jump|hop|get|log|head)(?:ing)?\s+(?:\w+\s+){{0,3}}?(?:over\s+)?(?:in)?to\s+{VM}",
    rf"\b(?:hop|jump|get|go|log)\s+(?:back\s+)?(?:on|in|inside)\s+{VM}",
    rf"\bopen(?:\s+up)?\s+{VM}(?:\s+(?:and|to)|\s*,|\s*$)",
    rf"\b(?:take|taking)\s+(?:control\s+of|over)\s+{VM}",
    # the job, and where it happens
    rf"\b{_DO}\b[^.;!?\n]{{0,160}}?\b(?:in|inside|within|through|via|using)\s+{VM}",
    rf"\b{_JOB}\s+(?:\w+\s+){{0,3}}?(?:in|inside|within|through|via|with|using)\s+{VM}",
    # "on the VM" is where the job is done, or where a thing is put: "deploy it
    # on the VM" is a target and stays the model's to judge
    rf"\b(?:do|doing|done|finish\w*|handle|handling|try|redo|perform\w*|complet\w+|continu\w+|happen\w*)\s+"
    rf"(?:{_JOB}\s+)?(?:\w+\s+){{0,2}}?on\s+{VM}",
    rf"^(?:in|inside|on|within|through|via|using)\s+{VM}\s*(?:please\s*)?[,:]",
    # the VM and not a command line
    rf"{VM}\s*,?\s*(?:instead\s+of|rather\s+than|not|over|and\s+not|, not)\s+(?:using\s+|with\s+|in\s+|through\s+)?{_CLI}",
    rf"\b(?:not|instead\s+of|rather\s+than|no|stop\s+using|don['’]?t\s+use)\s+(?:using\s+)?{_CLI}[^.;!?\n]{{0,40}}?{VM}",
    # the screen, named as what to use
    rf"\b(?:use|using|with|through|via)\s+{_SCREEN}\s*(?:instead|not\s+{_CLI}|so\s+(?:that\s+)?i\s+can|for\s+(?:this|that|it)|to\s+\w+|$)",
    rf"\b{_JOB}\s+(?:\w+\s+){{0,2}}?on\s+(?:the\s+)?(?:screen|desktop)\b\s*(?:so\s+(?:that\s+)?i\s+can|$)",
))
_WATCH = _rx(r"\b(?:watch|see|follow|look\s+at)\b(?:\s+(?:you|it|this|that|along|what|how|the\s+(?:work|job)|while|as)\b|\s*$|\s*[,.!])")
_COMPLAINT = tuple(_rx(p) for p in (
    rf"\b(?:why|how\s+come)\b[^?\n]{{0,60}}?\b(?:aren['’]?t|are\s+you\s+not|didn['’]?t|did\s+you\s+not|don['’]?t|"
    rf"not|won['’]?t|isn['’]?t)\b[^?\n]{{0,60}}?{VM}",
    rf"\b(?:you['’]?re|you\s+are|it['’]?s|it\s+is|that['’]?s|this\s+is)\s+(?:still\s+)?not\s+(?:even\s+)?"
    rf"(?:using|in|on|working\s+in|doing\s+(?:it|this)\s+(?:in|on))\s+{VM}",
    rf"\byou\s+(?:didn['’]?t|did\s+not|never)\s+(?:even\s+)?(?:use|used|open|touch)\s+{VM}",
    rf"\bi\s+(?:said|asked|told\s+you)\b[^.;!?\n]{{0,60}}?{VM}",
))
_BARE = _rx(rf"^(?:no\s*,?\s*)?(?:in|on|inside|use|with)?\s*{VM}\s*(?:please|instead|thanks|then|this\s+time)?\W*$")

#: A question about the VM rather than a request. "Can you use the VM?" is one.
_QUESTION = _rx(
    r"^(?:(?:and|so|but|ok(?:ay)?|hey|also|well)[\s,]+)*(?:how|what|when|where|which|who|whose|why|is|are|was|were|does|"
    r"do\s+(?:i|we|they|you)|did|has|have|am|should\s+(?:i|we)|can\s+(?:i|we|it|they|the)|could\s+(?:i|we|it)|"
    r"may\s+i|would\s+it|will\s+it|if\s+i)\b")
#: The person's own doing: "I'm using the VM", "we work in the VM".
_SELF = _rx(
    r"\b(?:i|we)(?:['’]?m|['’]?re|['’]?ll|['’]?ve|\s+(?:am|are|was|were|will|have|had|can|could|should|might|may|do|did|"
    r"usually|already|always|often|just))?\s+(?:(?:to|been|going\s+to|gonna|want(?:ed)?\s+to|need\s+to|like\s+to|"
    r"plan\s+to|try(?:ing)?\s+to)\s+)*(?:use|used|using|work|worked|working|drive|open(?:ed)?|run|ran|running|"
    r"do|did|doing|installed|install|set|built|build|put|keep|kept)\b")
_ALWAYS = _rx(r"\b(?:always|from\s+now\s+on|every\s+time|going\s+forward|by\s+default|for\s+everything|whenever)\b")
_ALSO_CLI = _rx(rf"\b(?:and|but|or|plus|with|you\s+can|also|as\s+well\s+as)\s+(?:also\s+|still\s+)?(?:use\s+)?{_CLI}\s+"
                r"(?:for|to|when|if|where|as\s+well|too|is\s+(?:fine|ok(?:ay)?))\b")

#: What every ask, end and complaint above has in it. A clause without it is not
#: held against them, so an ordinary message costs one look and not forty.
_NEAR = _rx(rf"{_THING}|\b(?:gui|mouse|desktop|screen|graphical)\b")

#: The VM by any other name, for the note a model judges by. The strong patterns
#: above are English; a person who writes another language is still heard.
_NAMED = _rx(
    rf"{VM}|\bmáquinas?\s+virtua(?:l|is|les)\b|\bmachines?\s+virtuelles?\b|\bvirtuell\w*\s+(?:maschine|rechner)\w*\b|"
    r"\bmacchin[ae]\s+virtual[ei]\b|\bmaszyn\w+\s+wirtualn\w+\b|\bwirtualn\w+\s+maszyn\w+\b|\bvirtuele\s+machine\b|"
    r"\bvirtuell\w*\s+(?:maskin|dator)\w*\b|\bsanal\s+makine\w*\b|\bmáy\s+ảo\b|виртуальн\w+\s+машин\w*|віртуальн\w+\s+машин\w*|"
    r"\bвиртуалк\w+|虚拟机|虛擬機|仮想マシン|仮想環境|가상\s*머신|가상머신|الجهاز\s+الافتراضي|آلة\s+افتراضية|वर्चुअल\s+मशीन|"
    r"(?<![A-Za-z])VM(?=[^\x00-\x7f])|(?<=[^\x00-\x7f])\s?VM(?![A-Za-z])")

_FENCE = re.compile(r"```.*?(?:```|\Z)|~~~.*?(?:~~~|\Z)", re.DOTALL)
_INLINE = re.compile(r"`[^`\n]*`")
_QUOTED_LINE = re.compile(r"(?m)^[^\S\n]*>.*$")
_QUOTED_SPAN = re.compile(r"\"[^\"\n]{0,400}\"|“[^”\n]{0,400}”")
_LONG = 6000
#: A full stop ends a sentence only with space after it: "web.example.com" is one word.
_CLAUSE_END = re.compile(r"(?<=[!?;])\s*|(?<=\.)[\]\)\"'”’]*(?:\s+|$)|\n+")


def _own(text: object) -> str:
    """The person's own words: no code, no quotation, spaces made single."""
    s = str(text or "")[:_LONG]
    s = _FENCE.sub(" . ", s)
    s = _INLINE.sub(" ", s)
    s = _QUOTED_LINE.sub(" . ", s)
    s = _QUOTED_SPAN.sub(" ", s)
    return re.sub(r"[ \t\u00a0]+", " ", s)


def _clauses(text: str) -> List[str]:
    """Sentences, each with the mark that ended it, so a question is known."""
    return [c.strip() for c in _CLAUSE_END.split(text) if c and c.strip(" .;\n")]


def _asks_of_the_agent(clause: str) -> bool:
    """Whether a clause that names the VM is said to the agent: not a question
    about it, and not the person's own doing."""
    if _QUESTION.match(clause) and clause.rstrip().endswith("?"):
        return False
    if re.match(r"(?i)^(?:how|what|when|where|which|who|if\s+i)\b", clause):
        return False
    own = _SELF.search(clause)
    if own:
        hit = re.search(VM, clause, re.IGNORECASE)
        told = re.search(r"(?i)\byou\b", clause[:hit.start()] if hit else clause)
        if not told:
            return False
    return True


def read(text: object) -> Ask:
    """What this message asks about the VM."""
    own = _own(text)
    if not own.strip():
        return Ask.NONE
    said = Ask.NONE
    for clause in _clauses(own):
        if not _NEAR.search(clause):
            if said is not Ask.VM and _BACK_TO_CLI.match(clause):
                said = Ask.RELEASE
            continue
        if any(p.search(clause) for p in _COMPLAINT):
            said = Ask.VM
            continue
        asked = any(p.search(clause) for p in _ASK) or bool(_BARE.match(clause.strip()))
        ended = any(p.search(clause) for p in _RELEASE)
        if ended:
            # "use bash, not the VM" is an end; "not bash, the VM" matched `_ASK`
            # alone; a clause that does both ("don't use the VM's shell, use the
            # VM") is read by which comes last.
            last_end = max(m.end() for p in _RELEASE for m in p.finditer(clause))
            last_ask = max((m.end() for p in _ASK for m in p.finditer(clause)), default=-1)
            if last_ask > last_end:
                ended = False
        if ended:
            said = Ask.RELEASE
        elif asked and _asks_of_the_agent(clause):
            said = Ask.VM
        elif said is not Ask.VM and _BACK_TO_CLI.match(clause) and not re.search(VM, clause, re.IGNORECASE):
            said = Ask.RELEASE
    if said is Ask.NONE and _WATCH.search(own) and re.search(VM, own, re.IGNORECASE):
        named = [c for c in _clauses(own) if re.search(VM, c, re.IGNORECASE)]
        if any(_asks_of_the_agent(c) for c in named):
            said = Ask.VM
    return said


def names_the_vm(text: object) -> bool:
    """Whether the message names the VM at all, in any of the languages here."""
    return bool(_NAMED.search(_own(text)))


def keeps_the_shell(text: object) -> bool:
    """"Use the VM, and bash for the installs": both were asked for."""
    own = _own(text)
    return bool(_ALSO_CLI.search(own)) and read(text) is Ask.VM


def for_every_job(text: object) -> bool:
    """"Always use the VM": the ask is not for one job."""
    return bool(_ALWAYS.search(_own(text))) and read(text) is Ask.VM


# ── reading a conversation ───────────────────────────────────────────────────

@dataclass(frozen=True)
class Standing:
    """What a conversation asks of its next turn."""

    hold: Hold = Hold.NONE
    #: The person said it in the newest message, not an earlier one.
    fresh: bool = False
    #: The person's words that asked, for the rules (cut short).
    words: str = ""
    #: The shell was allowed beside the screen.
    shell_too: bool = False

    @property
    def firm(self) -> bool:
        return self.hold is Hold.FIRM


NOTHING = Standing()

#: A message that carries the job on: short, opening on what came before, or
#: leaning on it ("put that one behind the proxy").
_OPENS = _rx(
    r"^(?:(?:ok(?:ay)?|yes|yep|yeah|sure|no|and|also|now|then|next|but|great|good|perfect|thanks|nice|please|actually|"
    r"wait|hmm+)\b|(?:continue|keep|go\s+on|go\s+ahead|proceed|resume|retry|try|redo|finish|again|execute|do\s+it)\b)")
_LEANS = _rx(
    r"\b(?:it|that|this|them|those|these|there|again|instead|the\s+same|as\s+well|too|step|rest)\b")
_SHORT_WORDS = 7
_LEAN_WORDS = 25


def _carries_on(text: object) -> bool:
    own = _own(text).strip()
    words = len(own.split())
    return (words <= _SHORT_WORDS or bool(_OPENS.match(own))
            or (words <= _LEAN_WORDS and bool(_LEANS.search(own))))


def _short(text: object, most: int = 240) -> str:
    said = re.sub(r"\s+", " ", _own(text)).strip()
    return said if len(said) <= most else said[:most].rstrip() + "…"


def standing(messages: Sequence[object]) -> Standing:
    """What the person's messages, oldest first, ask of the turn that answers
    the last one.

    An ask holds while the messages after it carry the job on. A message that
    starts something else leaves it SOFT — the model is told what was asked and
    judges — because "for this job" is what a request means unless the person
    says "always"."""
    said = [m for m in (messages or ()) if str(m or "").strip()]
    now = NOTHING
    always = False
    for i, text in enumerate(said):
        last = i == len(said) - 1
        ask = read(text)
        if ask is Ask.VM:
            now = Standing(Hold.FIRM, fresh=last, words=_short(text), shell_too=keeps_the_shell(text))
            always = always or for_every_job(text)
        elif ask is Ask.RELEASE:
            now, always = NOTHING, False
        elif now.hold is Hold.FIRM and not always and not _carries_on(text):
            now = Standing(Hold.SOFT, words=now.words)
        elif now.hold is not Hold.NONE:
            now = Standing(now.hold, words=now.words, shell_too=now.shell_too)
        if last and now.hold is Hold.NONE and ask is Ask.NONE and names_the_vm(text):
            now = Standing(Hold.SOFT, fresh=True, words=_short(text))
    return now


# ── a goal carries it ────────────────────────────────────────────────────────

#: The line the server puts in the brief of a goal, a hand-off or a step whose
#: person asked for the VM. The model that rewrites a goal in its own words
#: drops "use the VM"; this line is not the model's to drop.
BRIEF_LINE = "[The person asked for this to be done in the VM, on its screen, where they can watch.]"


def with_line(brief: object) -> str:
    text = str(brief or "").rstrip()
    if BRIEF_LINE in text:
        return text
    return f"{text}\n\n{BRIEF_LINE}" if text else BRIEF_LINE


def brief_asks(*texts: object) -> bool:
    """Whether a goal's title, brief or later words ask for the VM: the last one
    that says anything decides."""
    now = False
    for text in texts:
        ask = Ask.VM if BRIEF_LINE in str(text or "") else read(text)
        if ask is not Ask.NONE:
            now = ask is Ask.VM
    return now


def asked_in_chat(session_id: Optional[str], owner: Optional[str], *, just_now: bool = False) -> bool:
    """Whether the person asks, in this chat and now (`just_now`: in their
    newest message), for the VM: read from the
    messages they typed (`infra_words.person_words`), so what a page or another
    session wrote into the chat is no ask. Blocking (a database read)."""
    try:
        from src.infra_words import person_words
        state = standing(person_words(session_id, owner))
        return state.firm and (state.fresh or not just_now)
    except Exception:
        logger.warning("could not read whether the VM was asked for in this chat", exc_info=True)
        return False


def asked_for_this_turn(session_id: Optional[str], owner: Optional[str], message: object) -> bool:
    """Whether the turn that answers `message` is held to the VM: their earlier
    messages in this chat, and this one, which is not saved yet. Blocking."""
    earlier: List[str] = []
    try:
        from src.infra_words import person_words
        earlier = person_words(session_id, owner)
    except Exception:
        logger.warning("could not read this chat for an ask for the VM", exc_info=True)
    if earlier and str(message or "").strip() == earlier[-1].strip():
        earlier.pop()
    return standing([*earlier, message]).firm


def run_hold(prompt: object, *, computer_use: bool) -> Hold:
    """How a scheduled job's own words hold its run. Nobody is there to press
    Allow on every click, so a job is held firmly only with Computer Use on;
    without it the ask is told to the model, which says what it couldn't do."""
    if read(prompt) is Ask.VM:
        return Hold.FIRM if computer_use else Hold.SOFT
    return Hold.SOFT if names_the_vm(prompt) else Hold.NONE


# ── what the model is told ───────────────────────────────────────────────────

RULES = (
    "\n\n🖥️ THE PERSON ASKED FOR THE VM. Do this job on the VM's screen, with `computer`, the way a "
    "person sitting at it would, because they want to watch it being done. This comes before "
    "any other rule here about using a shell, files or code tools first.\n"
    "1. Look: `computer` action `screenshot`.\n"
    "2. Do one thing: click, type, press a key or scroll.\n"
    "3. Read the screenshot it returns before the next one. Repeat until the screen shows the job done.\n"
    "- Commands: open the terminal window on that desktop and type them there. Files: write them in "
    "an editor on that desktop, or in its terminal. Web pages: the browser on that desktop.\n"
    "- The shell, file-writing and code tools are off for this job, and so are plans made with `infra` "
    "`change`, because their work can't be watched. Reading files and searching still work.\n"
    "- If the VM is off, turn it on with `computer` action `power_on`, and restart it with `restart` when the job "
    "needs that. No need to ask: the person is notified. Then look at the screen and carry on "
    "where the job was.\n"
    "- Never type a password, key, token or other secret, and never open one on that screen. When a "
    "step needs a login, stop there and ask the person to press Take over in the VM window, type it "
    "themselves and hand the screen back.\n"
    "- If the VM can't be used, say why in one plain sentence and ask what they want. Do not do the job another way.\n"
    "Finish by saying what the last screenshot shows."
)
#: With the shell asked for as well.
SHELL_TOO_RULE = (
    "\nThey also said a command-line tool may be used, for what they named. Use it for that and nothing "
    "else, and do the rest on the screen."
)
ASKS_RULE = (
    "\nComputer Use is off for this person, so each step on the screen asks them first. Say that once, "
    "before the first step, and that switching Computer Use on in the VM window lets you work without asking."
)
CANNOT_SEE = (
    "This model can't see pictures, so it can't work the VM's screen. Pick a model with vision for this "
    "chat and ask again, or say to go ahead without the VM."
)
_BLOCKED_RULES = (
    "\n\n🖥️ THE PERSON ASKED FOR THE VM AND IT CAN'T BE USED NOW. {why}\n"
    "Tell them that plainly, as the first thing you say. Do not do the job with a shell, file or code "
    "tool, or any other way, unless they say to: those tools are off for this turn."
)
PLAN_RULE = (
    "\n\n🖥️ THE PERSON ASKED FOR THIS TO BE DONE IN THE VM, on its screen, where they can watch. Plan the "
    "steps as steps on that screen (its terminal window, its browser, its apps), not as shell or file-tool calls."
)
_SOFT_NAMED = (
    "The person's message names the VM (their workstation). If they are asking for the work to be done "
    "there, do it on its screen with `computer`, where they can watch, and not with a shell, file or "
    "code tool; if the screen can't be used, say so plainly first. If the VM is only a subject, a place "
    "to deploy to, or another machine, work as usual."
)
_SOFT_EARLIER = (
    "Earlier in this chat the person asked for a job to be done in the VM, on its screen, where they can "
    "watch: \"{words}\". If this message carries that job on, keep doing it on the screen with "
    "`computer`, not with a shell, file or code tool. If it is a different job, work as usual."
)


ENDED_NOTE = (
    "The person no longer wants this done on the VM's screen. The shell, file and code tools are back; "
    "carry on from where the work is, with whatever suits it best."
)
#: What the person reads beside the work, by where it stands (`vm_work`).
SAID = {
    "watch": "Working in the VM. You can watch, and take over any time.",
    "asks": ("Working in the VM. Each step asks you first; switch Computer Use on in the VM window "
             "to let it work without asking."),
    "ended": "No longer working on the VM's screen.",
}


def turn_rules(state: Standing, *, blocked: Optional[str] = None, asks: bool = False,
               sees: bool = True) -> str:
    """The system rules of a turn held to the VM. `blocked`: why the screen
    can't be used at all; `asks`: Computer Use is off; `sees`: the model takes
    pictures."""
    if not state.firm:
        return ""
    why = blocked or (None if sees else CANNOT_SEE)
    if why:
        return _BLOCKED_RULES.format(why=why)
    return RULES + (SHELL_TOO_RULE if state.shell_too else "") + (ASKS_RULE if asks else "")


def soft_note(state: Standing) -> str:
    """The note for a turn that is told and left to judge."""
    if state.hold is not Hold.SOFT:
        return ""
    return _SOFT_NAMED if state.fresh else _SOFT_EARLIER.format(words=state.words)


def does_unwatched(tool: object, content: object) -> bool:
    """Whether this call is one of `DOING_ACTIONS`. A call its tool can't read
    is not: the tool answers that itself and does nothing."""
    if tool not in DOING_ACTIONS:
        return False
    from src.agent_tools.infra_tools import parse_args
    args, problem = parse_args(content)
    return not problem and args.get("action") in DOING_ACTIONS[tool]


def plan_refusal() -> str:
    """`refusal` for a plan on the person's infrastructure, which names machines
    that are not this VM."""
    return ("A plan with `infra` action `change` is off for this job: the person asked for it to be done in the "
            "VM, on its screen, where they can watch. Make the change there with `computer` (its browser opens a "
            "web page of theirs, its terminal window runs commands). `infra` still reads and checks the map. If "
            "they meant a VM on their map and not this one, ask them which. If the screen can't be used, "
            "tell them so and stop.")


def refusal(tool: str) -> str:
    """Why a doing tool is off, for the model that calls it anyway."""
    return (f"{tool} is off for this job: the person asked for it to be done in the VM, on its screen, "
            "where they can watch. Do this step there with `computer` (its terminal window runs "
            "commands). If the screen can't be used, tell them so and stop.")


__all__ = ["Ask", "BRIEF_LINE", "BROWSER_MCP_PREFIX", "CANNOT_SEE", "DOING_ACTIONS", "DOING_TOOLS", "Hold", "NOTHING",
           "ENDED_NOTE", "PLAN_RULE", "RULES", "SAID", "Standing", "asked_for_this_turn", "asked_in_chat", "brief_asks", "does_unwatched", "for_every_job", "keeps_the_shell",
           "names_the_vm", "plan_refusal", "read", "refusal", "run_hold", "soft_note", "standing", "turn_rules", "with_line"]
