# SPDX-License-Identifier: AGPL-3.0-or-later
"""The change tier on a host: one approved command, held, guarded and run.

`B2672`, host-access phase H5. The owner, 2026-12-19: *"Apollo ... can also
alert the user "error detected" and can resolve any/all issues as need be"*.

Pantheon sends a change only after a person approved that exact command (or,
later, a playbook under Autopilot). This file is what runs it **on the
host**, and it holds three lines Pantheon cannot move:

  * **The hold.** While `/etc/pantheon/hold` exists (or the runner was started
    with `--hold`), every change is refused. The host's owner switches Pantheon
    off without touching Pantheon.
  * **The guard.** `netagent/guard.py`, the compiled list that nothing widens,
    is asked first, as the network agent's `/exec` asks it.
  * **The account.** It runs as the change account the host's setup made, which
    may run as root only the commands its sudoers drop-in lists (`sudo -n`).

It is the forced command of a change certificate (`SSH_ORIGINAL_COMMAND`), the
command Tailscale SSH is sent (its argument), and what the runner calls for a
change job. Stdlib only; prints one JSON object.
"""
from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional, Sequence

try:
    from netagent import guard
except ImportError:  # installed on a host as /usr/local/bin/pantheon-change
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location("pantheon_guard", "/usr/local/lib/pantheon/guard.py")
    guard = _ilu.module_from_spec(_spec)  # type: ignore[assignment]
    _spec.loader.exec_module(guard)

HOLD_PATHS = (Path("/etc/pantheon/hold"),)
TIMEOUT_SECONDS = 300
MAX_OUTPUT_CHARS = 12_000
HELD = ("This host is held by its owner (/etc/pantheon/hold exists), so it makes no change. "
        "Remove that file there to let changes through again.")


def held(paths: Optional[Sequence[Path]] = None) -> bool:
    return any(p.exists() for p in (HOLD_PATHS if paths is None else paths))


def _truncate(text: str) -> str:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    return text[:MAX_OUTPUT_CHARS] + f"\n… [{len(text) - MAX_OUTPUT_CHARS} more characters]"


def _argv(command: str) -> List[str]:
    if platform.system() == "Windows":
        return ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command]
    return ["/bin/sh", "-c", command]


def run(command: str, *, hold_paths: Optional[Sequence[Path]] = None, also_held: bool = False,
        timeout: int = TIMEOUT_SECONDS) -> Dict[str, object]:
    """Run one change. Never raises; `allowed` False carries the sentence."""
    command = str(command or "").strip()
    if also_held or held(hold_paths):
        return {"allowed": False, "error": HELD, "held": True}
    verdict = guard.check(command)
    if not verdict.allowed:
        return {"allowed": False, "error": verdict.reason, "rule": verdict.rule}
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "HOME", "USER",
                                                         "LOGNAME", "SYSTEMROOT", "TZ")}
    env.setdefault("PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
    try:
        done = subprocess.run(_argv(command), capture_output=True, text=True, timeout=timeout,
                              env=env, stdin=subprocess.DEVNULL, errors="replace")
    except subprocess.TimeoutExpired as late:
        return {"allowed": True, "exit_code": 124, "timed_out": True,
                "output": _truncate(str(late.stdout or "")), "stderr": f"stopped after {timeout} seconds"}
    except OSError as e:
        return {"allowed": True, "exit_code": 127, "output": "", "stderr": f"could not start: {e}"}
    return {"allowed": True, "exit_code": done.returncode, "output": _truncate(done.stdout),
            "stderr": _truncate(done.stderr)}


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    command = " ".join(args) if args else os.environ.get("SSH_ORIGINAL_COMMAND", "")
    result = run(command)
    print(json.dumps(result))
    return 0 if result.get("allowed") and result.get("exit_code") == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
