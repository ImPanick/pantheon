# SPDX-License-Identifier: AGPL-3.0-or-later
"""How a reply is formatted, told to every model the chat sends a turn to.

The owner's chat, 2026-12-08: a local model wrote two pytest files with the
language tag glued to the first line of code (```` ```pythonimport pytest ````)
and its line breaks run together, and the reply drew as prose with a code box
holding only the separator between the files. The same model, told in one
sentence to open each block with three backticks and the language on a line of
their own, wrote both files cleanly. Nothing in the prompt had said how
Pantheon draws a reply, so a model fell back on whatever its training left it.

`MARKDOWN_RULES` is that sentence, for every model and every turn: a chat turn
gets it from `ChatProcessor.build_context_preface`, and an agent turn (agent
chat, Apollo and its goal leads, code) from `agent_loop._build_base_prompt`,
which then drops the preface's copy so it is sent once.
It is a fixed string, so it never changes the system prefix a local backend
caches (issue #2927).

It describes only what `static/js/markdown.js` draws. The renderer also repairs
a fence a model still gets wrong (`static/js/markdown/fences.js`); this is the
half that stops it being written wrong in the first place.
"""

MARKDOWN_HEADING = "## How your reply is displayed"

MARKDOWN_RULES = f"""{MARKDOWN_HEADING}
Pantheon renders your reply as Markdown:
- Put code, commands, config, logs and file contents in fenced code blocks, never in prose.
- Open a block with ``` and a language tag (```py, ```sh, ```json...) alone on a line; code starts on the next line.
- Keep the code's real line breaks and indentation, one statement per line.
- Close a block with ``` alone on a line, with a blank line before the opening fence and after the closing one. Never put a fence mid-sentence.
- Name a file after the tag (```py app.py). Use ```diff for changes. To show text that contains ```, fence it with ~~~ or four backticks.
- Elsewhere: headings, **bold**, *italic*, ~~strike~~, ==highlight==, nested lists, task lists (- [ ] / - [x]), > quotes, > [!NOTE] / [!TIP] / [!WARNING] callouts (> [!NOTE]- folds one shut), footnotes ([^1] and [^1]: text), tables with a |---| row, --- rules, <kbd>Ctrl</kbd>, H<sub>2</sub>O, x<sup>2</sup>, $math$ or $$math$$.
- Diagrams: ```mermaid (flowchart, sequenceDiagram, gantt, timeline, mindmap...).
- Charts: ```chart with JSON {{"type":"bar","title":"...","labels":[...],"series":[{{"name":"...","data":[...]}}]}}; also line, area, pie or donut ("values" for "series"), scatter ([x,y] data); "stacked":true.
- A tool rule that gives a code block another meaning wins for those blocks."""


def has_markdown_rules(messages) -> bool:
    """Whether a system message in `messages` already carries the rules."""
    for msg in messages or ():
        if not isinstance(msg, dict) or msg.get("role") != "system":
            continue
        content = msg.get("content")
        if isinstance(content, str) and MARKDOWN_HEADING in content:
            return True
    return False


def without_markdown_rules(messages):
    """`messages` without the preface's copy of the rules (the agent's own prompt
    carries them). The same list comes back when there is nothing to drop."""
    if not any(isinstance(m, dict) and m.get("role") == "system"
               and m.get("content") == MARKDOWN_RULES for m in messages or ()):
        return messages
    return [m for m in messages
            if not (isinstance(m, dict) and m.get("role") == "system"
                    and m.get("content") == MARKDOWN_RULES)]
