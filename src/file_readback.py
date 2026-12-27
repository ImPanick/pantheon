# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2501`. "Done" is said of a file only when the file reads back.

A write tool answered "Wrote N bytes" from the call it made, not from the file:
the bytes went to `open(path, "w")` (or the workstation's daemon) and the answer
was the length of the body. A disk that is full, a sync tool that put the old
copy back, a second writer in between, or a daemon that took the call and kept
less, all left the same answer, and the model's "I've updated the file" stood on
it.

So `write_file` and `edit_file`, here and in the workstation, read the file back
once the write returns and compare it with what they meant it to hold:

- `matches`: the answer is as it was, with `readback: "matches"` on it.
- `differs`: the step fails. The model reads that the file does not hold what
  was written, and the answer the person reads carries one line from Pantheon
  saying so, whatever the model then says (`answer_line`).
- `unreadable`: the write stands (it may well have worked), and both the step
  and the answer say Pantheon could not check it.

A step whose effect is outside this app (a mail sent, a request made, a push)
cannot be read back from here at all, so the answer says that it reported
success and that Pantheon has not checked it independently. Its effect is read
off the persisted tool event (`effects`, resolved per action by
`capabilities_for_action`), so `manage_workflows list` does not count and
`manage_workflows test_run` does.

Carriage returns do not count in the comparison: a text-mode write on Windows
turns "\\n" into "\\r\\n", and that is the file holding what was meant.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Iterable, List, Optional

MATCHES = "matches"
DIFFERS = "differs"
UNREADABLE = "unreadable"

OUTSIDE_EFFECT = "external_side_effect"

# Tools whose answer is the file's own text after the step. Kept to the two
# whose result already names a path; `apply_patch` touches several files and
# says so per file, which is a later row's.
READ_BACK_TOOLS = frozenset({"write_file", "edit_file"})


def _plain(text: str) -> str:
    return text.replace("\r", "")


def read_back(open_text: Callable[[], Any], expected: str, *, append: bool = False) -> str:
    """Read the file through `open_text` and say whether it holds `expected`.

    `append`: the file need only end with `expected`, because what it held
    before is not this step's to vouch for (and may not be text)."""
    try:
        with open_text() as f:
            got = f.read()
    except (OSError, UnicodeDecodeError, ValueError):
        return UNREADABLE
    except Exception:   # a workstation client's own error type
        return UNREADABLE
    got, want = _plain(got), _plain(expected)
    if append:
        return MATCHES if got.endswith(want) else DIFFERS
    return MATCHES if got == want else DIFFERS


def apply(result: Dict[str, Any], tool: str, path: str, readback: str) -> Dict[str, Any]:
    """Put a readback on a write's answer. A file that reads back as something
    else fails the step; one that could not be read keeps its success and says
    that it was not checked."""
    out = dict(result)
    out["readback"] = readback
    out["readback_path"] = path
    if readback == DIFFERS:
        said = out.get("output") or ""
        out["error"] = (f"{tool}: {said + '. ' if said else ''}Reading {path} back afterwards "
                        f"shows something other than what was written, so this write cannot be "
                        f"counted as done. Read the file before relying on it.")
        out["exit_code"] = 1
    elif readback == UNREADABLE:
        out["output"] = (f"{out.get('output') or 'Written'}. Pantheon could not read {path} "
                         f"back afterwards, so it has not checked what the file now holds.")
    return out


def _path_of(event: Dict[str, Any]) -> str:
    for key in ("readback_path", "command"):
        value = event.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip().splitlines()[0][:160]
    return "the file"


def _is_ok(event: Dict[str, Any]) -> bool:
    status = event.get("status")
    if status is not None:
        return status == "ok"
    return not event.get("exit_code") and not event.get("error")


def answer_line(tool_events: Iterable[Dict[str, Any]]) -> str:
    """The lines Pantheon adds to the end of an answer, from what the turn's
    steps showed. Empty when there is nothing to say."""
    differs: List[str] = []
    unchecked_files: List[str] = []
    outside: List[str] = []
    for ev in tool_events or ():
        if not isinstance(ev, dict):
            continue
        tool = str(ev.get("tool") or "")
        readback = ev.get("readback")
        if readback == DIFFERS:
            differs.append(_path_of(ev))
        elif readback == UNREADABLE:
            unchecked_files.append(_path_of(ev))
        elif (tool not in READ_BACK_TOOLS and _is_ok(ev) and not ev.get("ask_user")      # waiting for a yes is no success
              and OUTSIDE_EFFECT in (ev.get("effects") or ())):
            if tool and tool not in outside:
                outside.append(tool)
    lines: List[str] = []
    if differs:
        lines.append(f"_Pantheon read back {_names(differs)} after writing and "
                     f"{'it does' if len(differs) == 1 else 'they do'} not hold what was written._")
    if unchecked_files:
        lines.append(f"_Pantheon could not read back {_names(unchecked_files)} to check "
                     f"{'it' if len(unchecked_files) == 1 else 'them'}._")
    if outside:
        lines.append(f"_{_names(outside)} reported success outside Pantheon; "
                     f"Pantheon has not checked that independently._")
    return "\n\n".join(lines)


def _names(items: List[str]) -> str:
    seen: List[str] = []
    for item in items:
        if item not in seen:
            seen.append(item)
    quoted = [f"`{s}`" for s in seen[:4]]
    if len(seen) > 4:
        quoted.append(f"{len(seen) - 4} more")
    if len(quoted) == 1:
        return quoted[0]
    return ", ".join(quoted[:-1]) + " and " + quoted[-1]


def event_fields(result: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The keys a persisted tool event keeps from a result, so a reload and
    `answer_line` see what the live step saw."""
    if not isinstance(result, dict) or not result.get("readback"):
        return {}
    fields = {"readback": result["readback"]}
    if result.get("readback_path"):
        fields["readback_path"] = str(result["readback_path"])
    return fields
