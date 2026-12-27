# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2502`. Every command says which machine it ran on, and an admin can keep
commands off Pantheon's own machine.

With the workstation on for a person, `bash`, `python`, `shell_with_login` and
`git` run in their workstation, and the card says so (`P20-03`'s `ran_in`).
Anywhere else they run on the machine Pantheon itself runs on, the one that
holds its keys, and the card said nothing, so a `pwd` there read the same as
one in the workstation. Now a shell or Python command that ran here carries
`ran_on: "pantheon"` on its card, live and after a reload. The tool's own
result is unchanged, so what the model reads, and the host-and-workstation
parity the tests hold, are the same.

`agent_commands_only_in_workstation` (off by default) is the admin's switch to
run commands only in a workstation: with it on, those four tools are refused
before anything runs whenever the call would run on Pantheon's machine, for
admins too, with a sentence that says why and what to change. It narrows only,
and the agent cannot move it (`admin_tools._SELF_RESTRAINT_KEYS`).
"""
from __future__ import annotations

from typing import Any, Dict, Tuple

from src import oob

SETTING = "agent_commands_only_in_workstation"

#: The tools that run a command where the shell runs: in the workstation for
#: the people it routes for (`workstation_access.routes_tools`), here for
#: everyone else. `debug` and the Code page run in the workstation only, and
#: `host_shell` runs on the person's own computer, so none of them is here.
COMMAND_TOOLS = frozenset({"bash", "python", "shell_with_login", "git"})

#: The two whose results carry a command's `stdout`, which is how a card knows
#: the command ran (a refusal has none).
SHELL_TOOLS = frozenset({"bash", "python"})

HERE = "pantheon"

REFUSAL = ("An admin has set commands to run only in a workstation, and this one would run "
           "on the machine Pantheon itself runs on, so it was not run. An admin can turn the "
           "workstation on for this person, or switch \"Agent commands only in a "
           "workstation\" off in the Workstation settings.")


def only_in_workstation() -> bool:
    try:
        from src.settings import get_setting
        value = get_setting(SETTING, False)
    except Exception:  # noqa: BLE001 — unreadable settings are the shipped default
        return False
    return value is True


def refused_here(tool: Any, runs_in_workstation: bool) -> bool:
    """Would this call run a command on Pantheon's machine while the admin has
    said commands run only in a workstation?"""
    return (isinstance(tool, str) and tool in COMMAND_TOOLS and not runs_in_workstation
            and (only_in_workstation() or oob.commands_refusal() is not None))


def refusal(tool: str) -> Tuple[str, Dict[str, Any]]:
    """`B2791`: while a network is marked out-of-band, commands run only where
    the kernel keeps it closed, whatever the switch says."""
    if only_in_workstation():
        said, policy = REFUSAL, SETTING
    else:
        said, policy = oob.commands_refusal() or REFUSAL, "out_of_band"
    return f"{tool}: NOT RUN", {"error": said, "exit_code": 1, "blocked": True, "policy": policy}


def ran_on_fields(tool: Any, result: Any) -> Dict[str, str]:
    """`{"ran_on": "pantheon"}` for a shell or Python command that ran here,
    for the card; nothing for anything else."""
    if not (isinstance(tool, str) and tool in SHELL_TOOLS and isinstance(result, dict)):
        return {}
    if result.get("ran_in") or result.get("blocked"):
        return {}
    if "stdout" not in result and "stderr" not in result:
        return {}
    return {"ran_on": HERE}
