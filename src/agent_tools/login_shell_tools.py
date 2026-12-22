# SPDX-License-Identifier: AGPL-3.0-or-later
"""`shell_with_login` — one shell command run with logins from the person's
vault in its environment. `P27-07`.

The owner (2026-10-24): *"store the login details for the agent to login and
automate (using shell or even the browser)."* `agent_browser login` is the
browser half (`P27-06`); this is the shell half.

**By reference.** The model names the logins; it never sees them. For each,
the command's environment carries `LOGIN_<NAME>_USER`, `_PASSWORD`, `_OTP` (a
one-time code made now, when the login has a secret for one) and `_URL` (its
first address) — and, when only one login is named, the same without the name:
`LOGIN_USER`, `LOGIN_PASSWORD`, … So the model writes
`curl -u "$LOGIN_USER:$LOGIN_PASSWORD" "$LOGIN_URL/api/health"` and the values
exist only in that one process's environment: not in the command line the
approval card and the transcript show, not in a shell history (the shell is not
interactive), not on the disk. What the command prints is scrubbed of every
value before anyone sees it (`vault.scrub`).

**Where.** Exactly where `git` runs (`git_tools._Place`, the same question):
the person's workstation when their tools run there, otherwise this machine
for an admin — which is why it is blocked for everyone else
(`tool_security.NON_ADMIN_BLOCKED_TOOLS`) and lifted with `bash` for a person
with a workstation (`workstation_tools.LIFTED_TOOLS`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

TOOL_NAME = "shell_with_login"
LOGINS_MAX = 4
COMMAND_MAX = 8000
TIMEOUT_S = 300.0
OUTPUT_MAX = 20_000


def parse_args(content: Any) -> Tuple[Dict[str, Any], Optional[str]]:
    if isinstance(content, dict):
        raw: Any = dict(content)
    else:
        text = str(content or "").strip()
        if not text.startswith("{"):
            return {}, ('`shell_with_login` arguments are a JSON object: {"logins": ["Grafana (agent)"], '
                        '"command": "curl -u \\"$LOGIN_USER:$LOGIN_PASSWORD\\" \\"$LOGIN_URL/api/health\\""}.')
        try:
            raw = json.loads(text)
        except ValueError:
            return {}, "`shell_with_login` arguments are a JSON object."
    if not isinstance(raw, dict):
        return {}, "`shell_with_login` arguments are a JSON object."
    logins = raw.get("logins", raw.get("login"))
    if isinstance(logins, str):
        logins = [logins]
    if not isinstance(logins, list) or not logins or not all(isinstance(x, str) and x.strip() for x in logins):
        return {}, "“logins” is the names of one or more logins in the person's vault."
    if len(logins) > LOGINS_MAX:
        return {}, f"At most {LOGINS_MAX} logins in one command."
    command = raw.get("command")
    if not isinstance(command, str) or not command.strip():
        return {}, "“command” is the shell command to run."
    if len(command) > COMMAND_MAX:
        return {}, f"“command” is at most {COMMAND_MAX} characters."
    cwd = raw.get("cwd")
    if cwd is not None and not isinstance(cwd, str):
        return {}, "“cwd” is a folder, relative to the workspace."
    return {"logins": [x.strip() for x in logins], "command": command, "cwd": cwd}, None


def env_name(label: str) -> str:
    """`Grafana (agent)` → `GRAFANA_AGENT`."""
    slug = re.sub(r"[^A-Za-z0-9]+", "_", label).strip("_").upper()
    return slug or "ITEM"


def environment(items: List[Dict[str, Any]]) -> Tuple[Dict[str, str], List[str]]:
    """The command's environment for these vault items, and the variable
    names it was given — names only, for the answer."""
    env: Dict[str, str] = {}
    for item in items:
        url = (item.get("origins") or [""])[0]
        fields = {"USER": item.get("username") or "", "PASSWORD": item.get("secret") or "",
                  "OTP": item.get("otp") or "", "URL": url}
        # `P27-04` / `D-2026-10-24-03` §4. For a tool that is not HTTP and so
        # does not go through the person's proxy: the address itself, and the port.
        if url:
            from urllib.parse import urlsplit
            parts = urlsplit(url)
            host = parts.hostname or ""
            fields["HOST"] = host
            fields["HOST_IP"] = (item.get("mapped") or {}).get(host, "")
            fields["PORT"] = str(parts.port or (443 if parts.scheme == "https" else 80))
        # A key (an API token) is spelled as one too: `$LOGIN_GITHUB_TOKEN`
        # reads as what it is, where `_PASSWORD` would not.
        if item.get("kind") == "key" and item.get("secret"):
            fields["TOKEN"] = item["secret"]
        prefixes = [f"LOGIN_{env_name(item['label'])}_"] + (["LOGIN_"] if len(items) == 1 else [])
        for prefix in prefixes:
            for k, v in fields.items():
                if v:
                    env[prefix + k] = v
    env.update(_forge_environment(items))
    return env, sorted(env)


#: The variables each forge's own command-line tools read a token from.
FORGE_TOKEN_VARS = {
    "github.com": ("GH_TOKEN", "GITHUB_TOKEN"),
    "gitlab.com": ("GITLAB_TOKEN",),
}


def _forge_environment(items: List[Dict[str, Any]]) -> Dict[str, str]:
    """`B-vault-git`. For the first item that is a token for a git host: the
    variables `gh` (or `glab`) reads, and a credential helper for that host
    alone, given to git through its environment (`GIT_CONFIG_*`), so a plain
    `git push` or `git clone https://…` in the command signs in with it. Like
    every other value here it lives only in this one process's environment —
    no file, no remote URL, no home is written."""
    from src import vault as V
    from src.agent_tools.git_tools import _HELPER
    for item in items:
        secret = item.get("secret") or ""
        if not secret:
            continue
        host = V.git_host_of(item.get("kind"), item.get("label"), item.get("origins") or [], item.get("username"))
        if not host:
            continue
        env = {name: secret for name in FORGE_TOKEN_VARS.get(host, ())}
        env.update({"PANTHEON_GIT_HOST": host, "PANTHEON_GIT_USER": V.git_username(host, item.get("username")),
                    "PANTHEON_GIT_TOKEN": secret, "GIT_TERMINAL_PROMPT": "0",
                    # An empty helper first clears any the home configured,
                    # so this token is the one git is answered with.
                    "GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": f"credential.https://{host}.helper",
                    "GIT_CONFIG_VALUE_0": "", "GIT_CONFIG_KEY_1": f"credential.https://{host}.helper",
                    "GIT_CONFIG_VALUE_1": _HELPER})
        return env
    return {}


#: Variables that carry no secret: never scrubbed out of what a command prints.
_PLAIN_VARS = ("_URL", "_HOST", "_HOST_IP", "_PORT")
_PLAIN_NAMES = frozenset({"PANTHEON_GIT_HOST", "PANTHEON_GIT_USER", "GIT_TERMINAL_PROMPT", "GIT_CONFIG_COUNT",
                          "GIT_CONFIG_KEY_0", "GIT_CONFIG_VALUE_0", "GIT_CONFIG_KEY_1",
                          "GIT_CONFIG_VALUE_1"})


def secret_values(env: Dict[str, str]) -> List[str]:
    """The values a command's output is scrubbed of."""
    return [v for k, v in env.items()
            if v and k not in _PLAIN_NAMES and not k.endswith(_PLAIN_VARS)
            and not v.startswith(("http://", "https://"))]


def describe(args: Dict[str, Any]) -> str:
    first = args["command"].strip().splitlines()[0]
    return f"[{', '.join(args['logins'])}] {first[:160]}"


def command_line(content: Any) -> str:
    args, problem = parse_args(content)
    return str(content or "").strip()[:200] if problem else describe(args)


_SSH_PROGRAMS = ("ssh", "scp", "sshpass", "sftp", "rsync")


def registered_host_in(command: str) -> Optional[str]:
    """`B2672`. The name of a host set up in Settings → Host access that this
    command reaches over SSH (`ssh`, `scp`, `sshpass`, `sftp`, `rsync`), or
    None. Such a host is asked with `host` and changed with `host` fix, which
    its owner approves command by command, never through a stored login."""
    import shlex
    try:
        words = shlex.split(str(command or ""))
    except ValueError:
        words = str(command or "").split()
    if not any(w.rsplit("/", 1)[-1] in _SSH_PROGRAMS for w in words):
        return None
    try:
        from src import hosts as H
        rows = H.list_hosts(everyone=True)
    except Exception:  # noqa: BLE001 — no table readable is no host matched
        logger.debug("hosts unreadable for the shell_with_login check", exc_info=True)
        return None
    known = {}
    for h in rows:
        for name in (h.get("name"), h.get("address")):
            if name:
                known[str(name).lower()] = h["name"]
    for w in words:
        target = w.split("@", 1)[-1].split(":", 1)[0].strip("[]").lower()
        if target in known:
            return known[target]
    return None


async def run_with_login(content: Any, *, owner: Optional[str], station_workspace: Optional[str] = None,
                         session_id: Optional[str] = None, agent_id: Optional[str] = None) -> Dict[str, Any]:
    from core.database import SessionLocal
    from src import vault as V
    from src.agent_tools.git_tools import _GitProblem, _Place, _where

    args, problem = parse_args(content)
    if problem:
        return {"error": problem, "exit_code": 1}
    registered = await asyncio.to_thread(registered_host_in, args.get("command") or "")
    if registered:
        return {"error": f"“{registered}” is set up in Settings → Host access, so it is not reached with a "
                         "login here. Ask it with the host tool (diagnose), and propose a change with host "
                         "fix, which its owner approves before it runs.", "exit_code": 1}
    place = _Place(owner, station_workspace)
    refused = await place.open()
    if refused is not None:
        return refused
    try:
        cwd = place.resolve(args.get("cwd"))
    except _GitProblem:
        # `B1647`: the person's own projects folder is in reach beside the home.
        return {"error": f"{args.get('cwd') or place.base()} is outside {place.reach_words()}, so nothing "
                "runs there.", "exit_code": 1, **_where(place)}
    db = SessionLocal()
    items = []
    try:
        for ref in args["logins"]:
            items.append(await V.resolve(db, owner, ref, by=TOOL_NAME, session=session_id, agent=agent_id))
    except V.VaultRefused as r:
        return {"error": r.sentence, "exit_code": 1, **_where(place)}
    finally:
        db.close()
    env, names = environment(items)
    values = secret_values(env)
    names = [n for n in names if n not in _PLAIN_NAMES and n != "PANTHEON_GIT_TOKEN"]
    r = await place.run(args["command"], cwd, env, TIMEOUT_S)
    out = V.scrub(r.get("stdout") or "", values)
    err = V.scrub(r.get("stderr") or "", values)
    text = (out + (("\n" + err) if err.strip() else "")).strip()
    if len(text) > OUTPUT_MAX:
        text = text[:OUTPUT_MAX // 2] + "\n… (cut) …\n" + text[-OUTPUT_MAX // 2:]
    given = f"(The command had {', '.join('$' + n for n in names)}"
    if env.get("PANTHEON_GIT_HOST"):
        given += f"; git signed in to {env['PANTHEON_GIT_HOST']} with it"
    given += ".)"
    if r.get("timed_out"):
        return {"error": f"The command did not finish within {int(TIMEOUT_S)} seconds. {given}",
                "output": text, "exit_code": 124, **_where(place)}
    code = r.get("exit_code")
    result = {"output": f"{text or '(no output)'}\n{given}", "exit_code": code if code is not None else 1,
              **_where(place)}
    if code not in (0, None):
        result["error"] = f"The command exited with {code}."
    return result


class LoginShellTool:
    """The registry's handler: the dispatcher calls `run_with_login` by name
    with the turn's owner and workspace; this answers a call that reaches it
    another way, with the owner in `ctx`."""

    async def execute(self, content: str, ctx: Optional[dict] = None) -> Dict[str, Any]:
        return await run_with_login(content, owner=(ctx or {}).get("owner"),
                                    session_id=(ctx or {}).get("session_id"),
                                    agent_id=(ctx or {}).get("agent_id"))
