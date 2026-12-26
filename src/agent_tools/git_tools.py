# SPDX-License-Identifier: AGPL-3.0-or-later
"""`git` — a person's own git, called by the agent. `P25-03`.

One call is one action — `status`, `diff`, `log`, `branch`, `commit`, `pull`,
`push` or `clone` — on one repository, run **where this person's shell runs**
(`P20-03`): in their workstation home when the workstation routes their tools,
otherwise on this machine for the people allowed its shell (admins: `git` sits
beside `bash` in the non-admin blocklist and is lifted with it,
`tool_security`, `workstation_tools.LIFTED_TOOLS`). A tool that reached further
than the shell already does would be a second door to the same room with a
different lock.

**As the person.** Every command carries their own identity (`user.name`,
`user.email`, Settings → Git, `src/git_accounts.py`) and, for a command that
reaches a host, their own token for **that host only** — read for this one
command and handed to this one process in its environment, where an inline
credential helper answers git with it only when git asks about that host. The
token is never written to a file, a remote URL or the home, and an output that
somehow repeats it has it replaced before anyone reads it.

**What each action is** (`tool_capabilities._ACTION_CAPABILITIES`): status,
diff and log read the repository; branch and commit change it; pull and clone
also reach a host; push is the one that changes something outside — it asks
first wherever the person's rung asks for that, like every other action
(`D-2026-10-29-01` §2: on the default rung a clean chat's push goes out
unasked), and a hired agent's own effects table answers first (`P24-07`).

**Never.** Hooks and the file-system monitor are off for every command
(`core.hooksPath=/dev/null`, `core.fsmonitor=false`), and so is every other
program a repository's own settings name (`_guarded`): a repository someone else
wrote cannot run code because the agent looked at it or committed in it. What the
person set for all their repositories (`git config --global`) is used. A clone is from `https://` only — a token belongs to a host by name, and a
`file://` or `ext::` URL is a way out of the room. A push never forces.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import posixpath
import re
import shlex
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

TOOL_NAME = "git"
ACTIONS: Tuple[str, ...] = ("status", "diff", "log", "blame", "branch", "stage", "unstage", "commit",
                             "worktree", "pull", "push", "clone", "pull_request")
READ_ACTIONS = frozenset({"status", "diff", "log", "blame"})
#: `code-ide` P5. What `worktree` does: list them, add one, remove one (never
#: forced: git refuses a worktree with changes, and that refusal stands).
WORKTREE_OPS = ("list", "add", "remove")
REACHING_ACTIONS = frozenset({"pull", "push", "clone", "pull_request"})
#: The owner's ask (2026-12-07): "use git when available and when directed.
#: Writing PR's doing merge requests on behalf of the user". `pull_request`
#: opens one from a pushed branch, with the token a push to that host uses: a
#: pull request on GitHub, a merge request on GitLab. Merging one is not here.
TITLE_MAX = 200
PR_BODY_MAX = 20_000

TIMEOUT_S = 120.0
REACH_TIMEOUT_S = 600.0
LOG_MAX = 50
BLAME_LINES_MAX = 400
OUTPUT_MAX = 20_000
MESSAGE_MAX = 5_000
_BRANCH_RE = re.compile(r"^(?!-)(?!.*\.\.)(?!.*//)[A-Za-z0-9._/-]{1,100}(?<!\.lock)(?<!/)$")
_REMOTE_RE = re.compile(r"^[A-Za-z0-9._-]{1,50}$")
_SCP_RE = re.compile(r"^[A-Za-z0-9._-]+@([A-Za-z0-9.-]+):")

def _aliases() -> Dict[str, str]:
    """The spellings `git` accepts — the classifier's table, so the action the
    gate classified is the action that runs (`Law 7`)."""
    from src.tool_capabilities import _ACTION_ALIASES
    return dict(_ACTION_ALIASES.get(TOOL_NAME, {}))

# The helper git asks for a password: it answers only for the host this
# command was given a token for. `$PANTHEON_GIT_*` are this process's own
# environment; nothing is written anywhere.
_HELPER = ('!f() { [ "$1" = get ] || exit 0; h=; while IFS= read -r l; do case "$l" in host=*) '
           'h="${l#host=}";; "") break;; esac; done; [ -n "$PANTHEON_GIT_HOST" ] && '
           '[ "$h" = "$PANTHEON_GIT_HOST" ] || exit 0; echo "username=$PANTHEON_GIT_USER"; '
           'echo "password=$PANTHEON_GIT_TOKEN"; }; f')

NO_IDENTITY = ("Your commits need a name and an email first. Set them in Settings → Git, then "
               "commit again.")


class _GitProblem(ValueError):
    pass


def _bool(v: Any) -> bool:
    """A yes/no argument from the model: the tools' one rule (`env_flags`)."""
    from src.env_flags import tool_arg_truthy
    return tool_arg_truthy(v)


def parse_args(content: Any) -> Tuple[Dict[str, Any], Optional[str]]:
    """`(arguments, problem)`, the action de-aliased and every field checked."""
    if isinstance(content, dict):
        raw: Any = dict(content)
    else:
        text = str(content or "").strip()
        if not text:
            return {}, f"`git` needs an action: one of {', '.join(ACTIONS)}."
        if text.startswith("{"):
            try:
                raw = json.loads(text)
            except ValueError:
                return {}, ('`git` arguments are a JSON object, such as '
                            '{"action": "status", "repo": "my-project"}.')
        else:
            raw = {"action": text.split()[0]}
    if not isinstance(raw, dict):
        return {}, "`git` arguments are a JSON object."
    a = dict(raw)
    action = str(a.get("action") or "").strip().lower().replace("-", "_")
    action = _aliases().get(action, action)
    if action not in ACTIONS:
        return {}, f"“{a.get('action')}” is not a `git` action. It is one of {', '.join(ACTIONS)}."
    a["action"] = action
    try:
        if a.get("repo") is not None and not isinstance(a.get("repo"), str):
            raise _GitProblem("“repo” is a folder, as a path.")
        if action == "log":
            n = a.get("limit", 10)
            n = int(n) if str(n).strip().lstrip("-").isdigit() else 10
            a["limit"] = max(1, min(LOG_MAX, n))
        if action == "branch" and a.get("name") is not None:
            if not _BRANCH_RE.match(str(a["name"])):
                raise _GitProblem(f"“{a['name']}” is not a branch name git accepts.")
        if action in ("blame", "stage", "unstage") or (action == "worktree" and a.get("path") is not None):
            a.update(_paths_of(action, a))
        if action == "blame":
            for k in ("start", "end"):
                if a.get(k) is not None:
                    v = str(a[k]).strip()
                    if not v.isdigit() or int(v) < 1:
                        raise _GitProblem(f"“{k}” is a line number, from 1.")
                    a[k] = int(v)
            if a.get("start") and a.get("end") and a["end"] < a["start"]:
                raise _GitProblem("“end” is a line at or after “start”.")
        if action == "worktree":
            op = str(a.get("op") or "list").strip().lower()
            if op not in WORKTREE_OPS:
                raise _GitProblem(f"“{op}” is not a worktree op. It is one of {', '.join(WORKTREE_OPS)}.")
            a["op"] = op
            if op in ("add", "remove") and not a.get("path"):
                raise _GitProblem(f"A worktree {op} needs “path”, the worktree's folder.")
            if a.get("branch") is not None and not _BRANCH_RE.match(str(a["branch"])):
                raise _GitProblem(f"“{a['branch']}” is not a branch name git accepts.")
            if op == "add" and _bool(a.get("create")) and not a.get("branch"):
                raise _GitProblem("A worktree on a new branch needs “branch”, the branch to make.")
        if action == "commit":
            msg = str(a.get("message") or "").strip()
            if not msg:
                raise _GitProblem("A commit needs a message: say what changed and why.")
            if len(msg) > MESSAGE_MAX:
                raise _GitProblem(f"A commit message is at most {MESSAGE_MAX:,} characters.")
            a["message"] = msg
            files = a.get("files")
            if files is not None:
                if isinstance(files, str):
                    files = [files]
                if not isinstance(files, list) or not all(isinstance(f, str) and f.strip() for f in files):
                    raise _GitProblem("“files” is a list of paths in the repository.")
                if any(f.startswith("-") for f in files):
                    raise _GitProblem("A path to commit does not start with “-”.")
                a["files"] = [f.strip() for f in files][:200]
        if action in ("pull", "push"):
            remote = str(a.get("remote") or "origin")
            if not _REMOTE_RE.match(remote):
                raise _GitProblem(f"“{remote}” is not a remote's name.")
            a["remote"] = remote
            if a.get("branch") is not None and not _BRANCH_RE.match(str(a["branch"])):
                raise _GitProblem(f"“{a['branch']}” is not a branch name git accepts.")
        if action == "pull_request":
            title = str(a.get("title") or "").strip()
            if not title:
                raise _GitProblem("A pull request needs a title: say what it changes.")
            if len(title) > TITLE_MAX or len(str(a.get("body") or "")) > PR_BODY_MAX:
                raise _GitProblem(f"A pull request's title is at most {TITLE_MAX} characters and "
                                 f"its body {PR_BODY_MAX:,}.")
            a["title"], a["body"] = title, str(a.get("body") or "")
            # `code-ide` P41 (`B2654`): opened as a draft, for work the person still reviews.
            a["draft"] = a.get("draft") is True
            remote = str(a.get("remote") or "origin")
            if not _REMOTE_RE.match(remote):
                raise _GitProblem(f"“{remote}” is not a remote's name.")
            a["remote"] = remote
            for k in ("base", "branch"):
                if a.get(k) is not None and not _BRANCH_RE.match(str(a[k])):
                    raise _GitProblem(f"“{a[k]}” is not a branch name git accepts.")
        if action == "clone":
            url = str(a.get("url") or "").strip()
            parts = urlsplit(url)
            if parts.scheme != "https" or not parts.hostname:
                raise _GitProblem("A clone is from an https:// address, like "
                                 "https://github.com/owner/project.git.")
            if parts.username or parts.password:
                raise _GitProblem("Give the address without a user or token in it; your token for "
                                 "that host is used from Settings → Git.")
            a["url"] = url
            into = a.get("into")
            if into is not None and (not isinstance(into, str) or not into.strip()
                                     or into.strip().startswith("-")):
                raise _GitProblem("“into” is the folder to clone into.")
    except _GitProblem as p:
        return {}, str(p)
    return a, None


def _paths_of(action: str, a: Dict[str, Any]) -> Dict[str, Any]:
    """`blame`'s one `path`, `stage`/`unstage`'s `files`, `worktree`'s `path`:
    each a path that cannot be read as an option."""
    if action in ("blame", "worktree"):
        p = a.get("path")
        if not isinstance(p, str) or not p.strip():
            raise _GitProblem(f"`git {action}` needs “path”: " +
                              ("the file to blame." if action == "blame" else "the worktree's folder."))
        if p.strip().startswith("-"):
            raise _GitProblem("A path does not start with “-”.")
        return {"path": p.strip()}
    files = a.get("files")
    if isinstance(files, str):
        files = [files]
    if not isinstance(files, list) or not files or not all(isinstance(f, str) and f.strip() for f in files):
        raise _GitProblem(f"`git {action}` needs “files”, a list of paths in the repository.")
    if any(f.strip().startswith("-") for f in files):
        raise _GitProblem("A path does not start with “-”.")
    return {"files": [f.strip() for f in files][:200]}


def describe(args: Dict[str, Any]) -> str:
    """One line a person reads on the card: *commit “Fix the footer”*."""
    action = args.get("action")
    repo = f" in {args['repo']}" if args.get("repo") else ""
    if action == "commit":
        m = args.get("message", "").splitlines()[0]
        return f"commit “{m if len(m) <= 60 else m[:59] + '…'}”{repo}"
    if action == "branch":
        if args.get("name"):
            return f"{'new branch' if _bool(args.get('create')) else 'switch to'} {args['name']}{repo}"
        return f"branches{repo}"
    if action in ("pull", "push"):
        b = f" {args['branch']}" if args.get("branch") else ""
        return f"{action} {args.get('remote', 'origin')}{b}{repo}"
    if action == "clone":
        return f"clone {args.get('url')}"
    if action == "pull_request":
        t = args.get("title", "")
        into = f" into {args['base']}" if args.get("base") else ""
        return f"open pull request “{t if len(t) <= 60 else t[:59] + '…'}”{into}{repo}"
    if action == "log":
        return f"log, last {args.get('limit', 10)}{repo}"
    if action == "blame":
        span = f" lines {args.get('start') or 1}–{args['end']}" if args.get("end") else (
            f" from line {args['start']}" if args.get("start") else "")
        return f"blame {args.get('path')}{span}{repo}"
    if action in ("stage", "unstage"):
        f = args.get("files") or []
        return f"{action} {f[0] if len(f) == 1 else f'{len(f)} files'}{repo}"
    if action == "worktree":
        op = args.get("op", "list")
        if op == "list":
            return f"worktrees{repo}"
        b = f" on {args['branch']}" if args.get("branch") else ""
        return f"{'new' if op == 'add' else 'remove'} worktree {args.get('path')}{b}{repo}"
    if action == "diff":
        return f"diff{' (staged)' if _bool(args.get('staged')) else ''}{repo}"
    return f"{action}{repo}"


def command_line(content: Any) -> str:
    args, problem = parse_args(content)
    return str(content or "").strip()[:200] if problem else describe(args)


def host_of(url: str) -> Optional[str]:
    """The host a remote URL reaches, for https and scp-style addresses."""
    url = (url or "").strip()
    m = _SCP_RE.match(url)
    if m:
        return m.group(1).lower()
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if not parts.hostname:
        return None
    return parts.hostname.lower() + (f":{parts.port}" if parts.port else "")


# ── what a repository's own settings may not decide ─────────────────────────
#
# A repository's `.git/config` can come from somebody else: a project imported
# from an archive, or one that several people edit. These settings of it name
# a program git runs, or decide where a person's token goes, and what they are
# is the person's to say. (`git` prints a setting's section and name in lower case.)
_ON_FILES = r"filter\..*\.(clean|smudge|process)|lfs\.(standalonetransferagent|customtransfer\..*|extension\..*)"
_ON_SIGNING = r"gpg\.(.*\.)?program|gpg\.ssh\.defaultkeycommand"
_ON_TIDYING = r"gc\.recentobjectshook"
_ON_MERGING = r"merge\..*\.driver"
_ON_REACHING = (r"core\.(sshcommand|alternaterefscommand)|remote\..*\.(proxy|vcs|uploadpack|receivepack)"
                r"|http\.(.*\.)?(proxy|sslverify|sslcainfo|sslcapath|curloptresolve|cookiefile|savecookies)")
#: What each command would act on, so it is refused where the repository sets it.
_ACTS_ON = {
    "add": (_ON_FILES,), "apply": (_ON_FILES,), "restore": (_ON_FILES,), "switch": (_ON_FILES,),
    "worktree": (_ON_FILES,),
    "commit": (_ON_FILES, _ON_SIGNING, _ON_TIDYING),
    "merge": (_ON_FILES, _ON_SIGNING, _ON_TIDYING, _ON_MERGING),
    "pull": (_ON_FILES, _ON_SIGNING, _ON_TIDYING, _ON_MERGING, _ON_REACHING),
    "push": (_ON_SIGNING, _ON_REACHING),
}
#: What any other command leaves alone: it only looks, so it looks without them.
_LEFT_OUT = rf"{_ON_FILES}|filter\..*\.required|{_ON_SIGNING}|core\.sshcommand|credential\.(.*\.)?helper"
#: Said when a command is refused; the setting is named without the repository's own part of it.
_OWN_SETTING = ("This repository has a setting of its own, %s, that git would act on as you, so nothing "
                "was run. Pantheon goes by your own settings: if it is right, set it with "
                "git config --global, or run this in the terminal.\n")
# `own DIR REFUSED` goes through the settings of the repository at DIR: one that REFUSED
# names stops everything, and one that `_LEFT_OUT` names is emptied for the `git` lines
# after it, and for what they start. `inside DIR GIT…` does the same, without refusing, for
# every repository kept inside the one GIT lists: `git add` and `git status` look into those,
# and each has settings of its own.
_SETTINGS = (
    "own() { local s k; while IFS= read -r -d '' s && IFS= read -r -d '' k; do "
    'case "$s" in local|worktree) ;; *) continue;; esac; '
    'if [[ -n "$2" && "$k" =~ ^($2)$ ]]; then printf ' + shlex.quote(_OWN_SETTING)
    + ' "${k%%.*}.${k##*.}" >&2; exit 128; fi; '
    'local left=' + shlex.quote(_LEFT_OUT) + '; [[ "$k" =~ ^($left)$ ]] || continue; '
    r"local q=${k//\'/\'\\\'\'}; "
    '''GIT_CONFIG_PARAMETERS="${GIT_CONFIG_PARAMETERS:+$GIT_CONFIG_PARAMETERS }'$q'=''"; '''
    'case "$k" in lfs.*) for q in clean smudge process required; do '
    '''GIT_CONFIG_PARAMETERS="$GIT_CONFIG_PARAMETERS 'filter.lfs.$q'=''"; done;; esac; '''
    'done < <(git -C "$1" config --show-scope --name-only -z --get-regexp . </dev/null 2>/dev/null); '
    "export GIT_CONFIG_PARAMETERS; }; "
    'inside() { local d=$1 e; shift; while IFS= read -r -d "" e; do e=$d/${e#*$\'\\t\'}; '
    '[ -e "$e/.git" ] || continue; own "$e" ""; inside "$e" git -c core.fsmonitor=false; '
    'done < <("$@" -C "$d" ls-files -s -z </dev/null 2>/dev/null | '
    "tr '\\0\\n' '\\n\\0' | LC_ALL=C grep -a '^160000 ' | tr '\\n\\0' '\\0\\n'); }; ")
_LOOKS_INSIDE = frozenset({"status", "diff", *_ACTS_ON}) - {"push"}


def outside_only(git: str, folder: str) -> str:
    """Shell that has the `git` lines after it do without the programs named by the
    repositories inside the one that `git`, with its options, keeps of `folder`."""
    return f"{_SETTINGS}inside {shlex.quote(folder)} {git}; "


def _guarded(command: str, argv: Tuple[str, ...]) -> str:
    """`command` (git with `argv`), so that no program the repository names is run by it: a
    command that would act on one is refused in words, one that only looks does without."""
    at = 0
    while argv[at] == "-c":
        at += 2
    sub, rest = argv[at], argv[at + 1:]
    if sub == "clone":
        return command      # it makes the repository, and reads no other
    looks = ((sub == "restore" and "--worktree" not in rest and "--staged" in rest)
             or (sub == "switch" and "--create" in rest)
             or (sub == "worktree" and rest[0] in ("list", "prune")))
    refused = "" if looks else "|".join(_ACTS_ON.get(sub, ()))
    guard = f"({_SETTINGS}own . {shlex.quote(refused)}; "
    if sub in _LOOKS_INSIDE:
        guard += 'inside "$(git rev-parse --show-toplevel 2>/dev/null)" git -c core.fsmonitor=false; '
    return guard + f"export GIT_ALLOW_PROTOCOL=https:ssh; exec {command})"


#: What a command is told so that it runs no program of a repository's own to show a file,
#: and changes nothing in a repository inside this one.
_SHOWS = {
    "diff": ("--no-ext-diff", "--no-textconv", "--submodule=short"),
    "log": ("--no-ext-diff", "--no-textconv"),
    "blame": ("--no-textconv",),
    "pull": ("--no-recurse-submodules",),
    "push": ("--no-recurse-submodules",),
}


def _git(identity: Optional[Dict[str, str]], *argv: str, helper: bool = False) -> str:
    """One git command line, with the settings every command carries."""
    pre = ["git", "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
           "-c", "core.quotePath=false",
           "-c", "color.ui=false", "-c", "advice.detachedHead=false",
           "-c", "protocol.allow=never", "-c", "protocol.https.allow=always",
           "-c", "protocol.ssh.allow=always",
           "-c", "log.showSignature=false", "-c", "submodule.recurse=false"]
    if identity:
        pre += ["-c", f"user.name={identity['name']}", "-c", f"user.email={identity['email']}"]
    if helper:
        pre += ["-c", "credential.helper=", "-c", f"credential.helper={_HELPER}"]
    at = 0
    while argv[at] == "-c":
        at += 2
    told = [*argv[:at + 1], *_SHOWS.get(argv[at], ()), *argv[at + 1:]]
    return _guarded(shlex.join(pre + told), argv)


def plan(args: Dict[str, Any], identity: Optional[Dict[str, str]]) -> List[str]:
    """The command lines this action runs, in order. Every argument the model
    sent reaches git as one quoted word, after `--` where it is a path."""
    action = args["action"]
    if action == "status":
        return [_git(identity, "status", "--short", "--branch")]
    if action == "diff":
        argv = ["diff", "--stat", "--patch"] + (["--cached"] if _bool(args.get("staged")) else [])
        if args.get("path"):
            argv += ["--", str(args["path"])]
        return [_git(identity, *argv)]
    if action == "log":
        return [_git(identity, "log", f"-{args['limit']}", "--date=short",
                     "--pretty=format:%h %ad %an  %s")]
    if action == "blame":
        argv = ["blame", "--date=short"]
        start, end = args.get("start"), args.get("end")
        if start or end:
            s0 = start or 1
            argv += ["-L", f"{s0},{end}" if end else f"{s0},+{BLAME_LINES_MAX}"]
        return [_git(identity, *argv, "--", args["path"])]
    if action == "stage":
        return [_git(identity, "add", "--", *args["files"]),
                _git(identity, "status", "--short")]
    if action == "unstage":
        return [_git(identity, "restore", "--staged", "--", *args["files"]),
                _git(identity, "status", "--short")]
    if action == "worktree":
        op = args.get("op", "list")
        if op == "list":
            return [_git(identity, "worktree", "list")]
        if op == "remove":
            return [_git(identity, "worktree", "remove", "--", args["path"]),
                    _git(identity, "worktree", "list")]
        argv = ["worktree", "add"]
        if _bool(args.get("create")):
            argv += ["-b", str(args["branch"]), "--", args["path"]]
        else:
            argv += ["--", args["path"]] + ([str(args["branch"])] if args.get("branch") else [])
        return [_git(identity, *argv), _git(identity, "worktree", "list")]
    if action == "branch":
        name = args.get("name")
        if not name:
            return [_git(identity, "branch", "--all", "--verbose", "--no-abbrev")]
        if _bool(args.get("create")):
            return [_git(identity, "switch", "--create", str(name))]
        return [_git(identity, "switch", str(name))]
    if action == "commit":
        if not identity:
            raise _GitProblem(NO_IDENTITY)
        commit = _git(identity, "commit", "--message", args["message"])
        tail = _git(identity, "log", "-1", "--stat", "--pretty=format:%h %s")
        if _bool(args.get("staged")):
            # `code-ide` P5: what is staged, and only that — the Source
            # Control view's commit, and the agent's after `stage`.
            return [commit, tail]
        add = (["add", "--"] + args["files"]) if args.get("files") else ["add", "--all"]
        return [_git(identity, *add), _git(identity, "commit", "--message", args["message"]),
                _git(identity, "log", "-1", "--stat", "--pretty=format:%h %s")]
    if action == "pull":
        argv = ["pull", "--ff-only", args["remote"]] + ([str(args["branch"])] if args.get("branch") else [])
        return [_git(identity, *argv, helper=True)]
    if action == "push":
        argv = ["push", "--porcelain"]
        if _bool(args.get("set_upstream")):
            argv.append("--set-upstream")
        argv.append(args["remote"])
        argv.append(str(args["branch"]) if args.get("branch") else "HEAD")
        return [_git(identity, *argv, helper=True)]
    if action == "clone":
        argv = ["clone", "--", args["url"]] + ([args["into"].strip()] if args.get("into") else [])
        return [_git(identity, *argv, helper=True)]
    raise _GitProblem(f"`git` cannot {action}.")


def _scrub(text: str, secret: Optional[str]) -> str:
    text = str(text or "")
    if secret:
        text = text.replace(secret, "••••")
    if len(text) > OUTPUT_MAX:
        text = text[:OUTPUT_MAX // 2] + "\n… (cut) …\n" + text[-OUTPUT_MAX // 2:]
    return text


# ── where it runs ───────────────────────────────────────────────────────────

class _Place:
    """The person's shell: their workstation, or this machine."""

    def __init__(self, owner: Optional[str], station_workspace: Optional[str],
                 host_workspace: Optional[str] = None):
        self.owner = owner
        self.station_workspace = station_workspace
        self.host_workspace = host_workspace
        self.client = None
        self.account = None
        self.home = None
        # `P27-04`. The person's proxy and trusted file, for every command run
        # here (`src/vault_names.env_for`); empty on this machine.
        self.names_env: Dict[str, str] = {}
        # `B1647`. The folders a command here may be pointed at — the home, and
        # the person's own projects folder when it is mounted (`own_reach`).
        self.reach: Tuple[str, ...] = ()
        # `B1643`. Why a hire's projects folder is not where it runs, when not.
        self.said: Optional[str] = None
        # `B1646`. In a hire's run, `$PANTHEON_PROJECTS` naming its folder.
        self.run_env: Dict[str, str] = {}

    async def open(self) -> Optional[Dict[str, Any]]:
        from src.workstation_access import routes_tools
        if not routes_tools(self.owner):
            return None
        from src.agent_tools.workstation_tools import _home_path, own_reach, run_env, station_folder
        from src.workstation_access import sync_config, workstation_for
        from src.workstation_client import WorkstationError
        try:
            self.client, self.account = workstation_for(self.owner)
            daemon = await sync_config(self.client)
            self.home = await _home_path(self.client, self.account)
        except WorkstationError as e:
            return e.as_result()
        # `B1647`. A hire's run works in its projects folder (`B1642`), named
        # as Pantheon names it until the workstation names it — the bash and
        # file tools' own translation (`station_folder`) — and that folder is
        # the person's own beside the home, as the jail (`B1417`) and
        # `vet_workspace` hold it: `resolve` admitted the home alone, so
        # `git status` in a hire's folder was "outside your home".
        self.station_workspace, self.said = station_folder(self.owner, self.account,
                                                           self.station_workspace, daemon)
        self.reach = own_reach(self.home, daemon, self.account)
        self.run_env = run_env(self.station_workspace)
        from src import vault_names
        try:
            self.names_env = vault_names.env_for(await vault_names.sync(self.client, self.account, self.owner))
        except WorkstationError as e:
            # A daemon older than `P27-04` has no names route: commands run as
            # before, and a mapped name is said not to resolve in its own words.
            logger.info("names not applied for %s: %s", self.account, e.message)
        except Exception as e:  # noqa: BLE001 — names unread never stop a command; see above
            logger.warning("names not read for %s: %s", self.account, e)
        return None

    @property
    def in_workstation(self) -> bool:
        return self.client is not None

    def base(self) -> str:
        if self.in_workstation:
            return self.station_workspace or self.home
        if self.host_workspace:
            return self.host_workspace
        from src.tool_execution import agent_cwd
        return agent_cwd()

    def reach_words(self) -> str:
        """Where a command here may work, in a person's words."""
        if len(self.reach) > 1:
            return f"your home and your projects folder ({self.reach[1]})"
        return "your home"

    def resolve(self, raw: Optional[str]) -> str:
        """The repository's folder: `raw` against the workspace, kept inside
        the person's own folders on the workstation — the home, and (`B1647`)
        their own projects folder, never another person's."""
        if self.in_workstation:
            from src.agent_tools.workstation_tools import _sensitive, within
            path = posixpath.normpath(posixpath.join(self.base(), raw or "."))
            if raw and raw.startswith("~"):
                path = posixpath.normpath(posixpath.join(self.home, raw[1:].lstrip("/")))
            if not any(within(path, folder) for folder in self.reach):
                raise _GitProblem(f"{raw or path} is outside {self.reach_words()}, so git does not "
                                  "work there.")
            if _sensitive(path):
                raise _GitProblem(f"{raw} is a folder git is not run in.")
            return path
        path = os.path.normpath(os.path.join(self.base(), os.path.expanduser(raw or ".")))
        return path

    async def run(self, command: str, cwd: str, env: Dict[str, str], timeout: float,
                  stdin: Optional[str] = None, *, reaches: bool = False) -> Dict[str, Any]:
        """`reaches`: this is Pantheon's own git on its way to a remote."""
        base_env = {"GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "/bin/false", "SSH_ASKPASS": "/bin/false",
                    "GIT_CONFIG_NOSYSTEM": "1", "LC_ALL": "C.UTF-8"}
        if self.in_workstation:
            r = await self.client.exec(self.account, command, shell="bash", cwd=cwd, timeout_s=timeout,
                                       env={**base_env, **self.names_env, **self.run_env, **env},
                                       **({"stdin": stdin} if stdin is not None else {}))
            return {"stdout": r.get("stdout") or "", "stderr": r.get("stderr") or "",
                    "exit_code": r.get("exit_code"), "timed_out": bool(r.get("timed_out"))}
        from src.agent_tools.subprocess_tools import _create_bash_subprocess, kill_tree, own_process_group
        from src.tool_execution import projects_env
        # `B1640`: the person's projects folder, as the workstation's daemon
        # gives every command it runs — `shell_with_login`'s command is a
        # model's, and may `cd "$PANTHEON_PROJECTS"/…` as a runbook does.
        # `B2470`: and never the server's own environment, which holds its
        # secrets. Git also needs its own settings (`GIT_SSL_CAINFO`, `GIT_SSH`),
        # less the ones that can carry a header with a password in it, and to
        # reach a remote the proxy that is the only way out of some networks.
        from src.agent_env import agent_subprocess_env, proxy_settings, reads_like_a_credential
        git_needs = {name: value for name, value in os.environ.items()
                     if name in ("HOME", "SSH_AUTH_SOCK", "GNUPGHOME", "GIT_AUTHOR_NAME",
                                 "GIT_AUTHOR_EMAIL", "GIT_AUTHOR_DATE")
                     or (name.startswith("GIT_") and not reads_like_a_credential(name)
                         and not name.startswith(("GIT_CONFIG_VALUE", "GIT_CONFIG_COUNT",
                                                  "GIT_CONFIG_PARAMETERS")))}
        if reaches:
            git_needs.update(proxy_settings())
        proc = await _create_bash_subprocess(
            command, cwd=cwd,
            env=agent_subprocess_env({**git_needs, **projects_env(self.owner), **base_env, **env}),
            # `B1993`: not the server's terminal
            stdin=asyncio.subprocess.DEVNULL if stdin is None else asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, **own_process_group())
        try:
            out, err = await asyncio.wait_for(proc.communicate(*([stdin.encode()] if stdin is not None else [])),
                                              timeout=timeout)
        except asyncio.TimeoutError:
            kill_tree(proc)
            return {"stdout": "", "stderr": "", "exit_code": None, "timed_out": True}
        return {"stdout": out.decode("utf-8", "replace"), "stderr": err.decode("utf-8", "replace"),
                "exit_code": proc.returncode, "timed_out": False}


def _where(place: _Place) -> Dict[str, Any]:
    if not place.in_workstation:
        return {}
    # `B1643`: a hire's projects folder that is not mounted — it ran in the
    # home, and says why, as `bash` does.
    return {"ran_in": "workstation", "account": place.account, **({"note": place.said} if place.said else {})}


async def run_git(content: Any, *, owner: Optional[str], station_workspace: Optional[str] = None,
                  session_id: Optional[str] = None, agent_id: Optional[str] = None) -> Dict[str, Any]:
    """Run one `git` action for `owner`. Answers a tool result."""
    from core.database import SessionLocal
    from src import git_accounts as G

    args, problem = parse_args(content)
    if problem:
        return {"error": problem, "exit_code": 1}
    place = _Place(owner, station_workspace)
    refused = await place.open()
    if refused is not None:
        return refused
    try:
        cwd = place.resolve(args.get("repo"))
        if args["action"] == "worktree" and args.get("path"):
            # The worktree's folder, from the repository's (`../app-fix`),
            # held to the same folders the repository is (`B1647`).
            raw = args["path"]
            join = posixpath if place.in_workstation else os.path
            args["path"] = place.resolve(raw if raw.startswith("~") else join.normpath(join.join(cwd, raw)))
    except _GitProblem as p:
        return {"error": str(p), "exit_code": 1, **_where(place)}

    db = SessionLocal()
    try:
        identity = G.identity(db, owner)
        env: Dict[str, str] = {}
        secret: Optional[str] = None
        host: Optional[str] = None
        remote_url = ""
        vault_hint = ""
        if args["action"] in REACHING_ACTIONS:
            if args["action"] == "clone":
                host = host_of(args["url"])
            else:
                got = await place.run(_git(None, "remote", "get-url", "--", args["remote"]), cwd, {}, TIMEOUT_S)
                if got.get("exit_code") != 0:
                    return {"error": _scrub(got.get("stderr") or got.get("stdout") or
                                            f"There is no remote called {args['remote']}.", None).strip(),
                            "exit_code": 1, **_where(place)}
                remote_url = got.get("stdout", "").strip().splitlines()[0] if got.get("stdout") else ""
                host = host_of(remote_url)
            cred = G.credential_for(db, owner, host) if host else None
            if not cred and host:
                cred, vault_hint = await _vault_credential(db, owner, host, session_id, agent_id, args["action"])
            if cred:
                env = {"PANTHEON_GIT_HOST": host, "PANTHEON_GIT_USER": cred[0], "PANTHEON_GIT_TOKEN": cred[1]}
                secret = cred[1]
        if args["action"] == "pull_request":
            commands = []
        else:
            try:
                commands = plan(args, identity)
            except _GitProblem as p:
                return {"error": str(p), "exit_code": 1, **_where(place)}
    finally:
        db.close()

    if args["action"] == "pull_request":
        if not secret:
            return {"error": (f"You have no token for {host or 'that host'} in Settings → Git or in "
                              "your vault, so a pull request can't be opened as you."
                              + vault_hint), "exit_code": 1, **_where(place)}
        return {**await _open_pull_request(args, place, cwd, remote_url, host, secret), **_where(place)}

    timeout = REACH_TIMEOUT_S if args["action"] in REACHING_ACTIONS else TIMEOUT_S
    out_parts: List[str] = []
    for n, command in enumerate(commands):
        r = await place.run(command, cwd, env, timeout, reaches=args["action"] in REACHING_ACTIONS)
        stdout, stderr = _scrub(r.get("stdout"), secret), _scrub(r.get("stderr"), secret)
        if r.get("timed_out"):
            return {"error": f"git {args['action']} did not finish within {int(timeout)} seconds.",
                    "output": "\n".join(out_parts), "exit_code": 124, **_where(place)}
        if r.get("exit_code") != 0:
            said = (stderr or stdout).strip() or f"git {args['action']} failed."
            hint = ""
            if args["action"] in REACHING_ACTIONS and not secret and re.search(
                    r"Authentication failed|could not read Username|403|401|terminal prompts disabled", said):
                hint = vault_hint or (f" You have no token for {host or 'that host'} in Settings → Git "
                                      "or in your vault; add one, then try again.")
            if args["action"] == "commit" and " commit " in command and re.search(
                    r"nothing to commit|no changes added to commit|nothing added to commit", stdout + stderr):
                return {"output": "Nothing to commit: the working tree is clean.", "exit_code": 0,
                        **_where(place)}
            return {"error": said + hint, "output": "\n".join(out_parts), "exit_code": r.get("exit_code") or 1,
                    **_where(place)}
        text = "\n".join(t for t in (stdout.strip(), stderr.strip()) if t)
        if text:
            out_parts.append(text)
    output = "\n".join(out_parts).strip()
    if not output:
        output = {"status": "Clean.", "diff": "No changes.", "log": "No commits yet.",
                  "pull": "Already up to date.", "push": "Pushed."}.get(args["action"], "Done.")
    result = {"output": output, "exit_code": 0, "repo": cwd, **_where(place)}
    if args["action"] in REACHING_ACTIONS and host:
        result["host"] = host
        result["as"] = "your token" if secret else "no token"
    return result


def forge_of(remote_url: str, host: Optional[str]) -> Optional[Tuple[str, str]]:
    """`(forge, "owner/repo")` for a remote on GitHub or GitLab, or None."""
    m = _SCP_RE.match(remote_url or "")
    path = remote_url[m.end():] if m else urlsplit(remote_url or "").path
    path = path.strip("/")
    path = path[:-4] if path.endswith(".git") else path
    if not host or path.count("/") < 1:
        return None
    if host == "github.com":
        return "github", path
    if host == "gitlab.com" or host.startswith("gitlab."):
        return "gitlab", path
    return None


async def _open_pull_request(args: Dict[str, Any], place: "_Place", cwd: str, remote_url: str,
                             host: Optional[str], token: str) -> Dict[str, Any]:
    """Open one pull (or merge) request from a pushed branch, as the person."""
    from urllib.parse import quote
    from src import paced_http

    forge = forge_of(remote_url, host)
    if forge is None:
        return {"error": f"Opening a pull request works on GitHub and GitLab; {host or 'this remote'} "
                         "is neither.", "exit_code": 1}
    kind, path = forge
    head = args.get("branch")
    if not head:
        got = await place.run(_git(None, "symbolic-ref", "--short", "HEAD"), cwd, {}, TIMEOUT_S)
        head = (got.get("stdout") or "").strip()
        if got.get("exit_code") != 0 or not head:
            return {"error": "No branch is checked out: name the branch to open it from.", "exit_code": 1}
    base = args.get("base")
    if not base:
        got = await place.run(_git(None, "symbolic-ref", "--short", f"refs/remotes/{args['remote']}/HEAD"),
                              cwd, {}, TIMEOUT_S)
        base = (got.get("stdout") or "").strip().split("/", 1)[-1]
        if got.get("exit_code") != 0 or not base:
            return {"error": "Name the branch it goes into (base).", "exit_code": 1}
    if kind == "github":
        url = f"https://api.github.com/repos/{path}/pulls"
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
        payload = {"title": args["title"], "body": args["body"], "head": head, "base": base}
        if args.get("draft"):
            payload["draft"] = True
    else:
        url = f"https://{host}/api/v4/projects/{quote(path, safe='')}/merge_requests"
        headers = {"PRIVATE-TOKEN": token}
        # GitLab marks a draft by its title.
        title = f"Draft: {args['title']}" if args.get("draft") and not args["title"].lower().startswith("draft:") else args["title"]
        payload = {"title": title, "description": args["body"],
                   "source_branch": head, "target_branch": base}
    try:
        r = await paced_http.post(url, headers=headers, json=payload, authenticated=True, timeout=60)
    except Exception as exc:  # noqa: BLE001 — an unreachable host is a sentence
        return {"error": f"{host} did not answer ({type(exc).__name__}).", "exit_code": 1}
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.status_code not in (200, 201):
        said = body.get("message") if isinstance(body, dict) else None
        errors = body.get("errors") if isinstance(body, dict) else None
        if errors:
            said = f"{said or ''} {json.dumps(errors)[:500]}".strip()
        return {"error": _scrub(f"{host} refused the pull request ({r.status_code}): "
                                f"{said or 'no reason given'}. Push {head} first if it isn't on "
                                f"{args['remote']}.", token), "exit_code": 1}
    link = body.get("html_url") or body.get("web_url")
    number = body.get("number") or body.get("iid")
    what = "Merge request" if kind == "gitlab" else "Pull request"
    return {"output": f"{what} {'#' if kind == 'github' else '!'}{number} opened: {head} into {base}. {link}",
            "url": link, "number": number, "exit_code": 0, "repo": cwd, "host": host, "as": "your token"}


async def _vault_credential(db, owner: Optional[str], host: str, session_id: Optional[str],
                            agent_id: Optional[str], action: str = "push"
                            ) -> Tuple[Optional[Tuple[str, str]], str]:
    """`B-vault-git`. With no token in Settings → Git, a token for this host
    kept in the person's vault: `((username, token), "")`, or `(None, the
    sentence a failure adds)`. The item's own *how it may be used* holds —
    this tool raises no card of its own, so an item set to ask is left for
    `shell_with_login`, which asks."""
    from src import vault as V
    try:
        row = V.for_git_host(db, owner, host, agent_id)
    except Exception as exc:  # noqa: BLE001 — an unreadable vault is no token, not a failed command
        logger.warning("git: the vault could not be read for %s (%s)", host, type(exc).__name__)
        db.rollback()
        return None, ""
    if row is None:
        return None, ""
    if not V.may_use_unasked(owner, session_id, row):
        cmd = f"git {action}"
        return None, (f" Your vault has “{row.label}” for {host}, which asks before an agent uses it: run "
                      f"the same git command with shell_with_login {{\"logins\": [\"{row.label}\"], "
                      f"\"command\": \"{cmd} …\"}} (git signs in with it there), or set it to "
                      "“Agents may use it” in Settings → Vault.")
    try:
        got = await V.resolve(db, owner, row.id, by="git", session=session_id, agent=agent_id)
    except V.VaultRefused as r:
        return None, " " + r.sentence
    if not got.get("secret"):
        return None, ""
    return (V.git_username(host, got.get("username")), got["secret"]), ""


# ── the repositories a person has (`P25-04`'s *Git ›*) ──────────────────────

REPOS_MAX = 50
_LIST = ('find . -maxdepth 4 -type d -name .git -prune 2>/dev/null | head -n {n} | '
         'while IFS= read -r g; do r="${{g%/.git}}"; ( cd "$r" 2>/dev/null || exit; '
         'b=$( {branch} || {commit} 2>/dev/null ); '
         'c=$( {status} 2>/dev/null | wc -l ); '
         'printf "%s\\t%s\\t%s\\n" "$r" "$b" "$c" ); done')


async def list_repos(owner: Optional[str], *, station_workspace: Optional[str] = None,
                     host_workspace: Optional[str] = None) -> Dict[str, Any]:
    """`{repos: [{path, name, branch, changes}], where, base}` — the git
    repositories four folders deep under where this person's shell starts —
    or `{error}` with the sentence why not."""
    place = _Place(owner, station_workspace, host_workspace)
    refused = await place.open()
    if refused is not None:
        return {"error": refused.get("error") or "Your workstation did not answer."}
    if not place.in_workstation:
        # The dispatcher's own question for a blocked tool on this machine
        # (`tool_execution`), not a second one (`check-auth-map.py`).
        from src.tool_execution import _owner_is_admin
        if not _owner_is_admin(owner):
            return {"error": "Git runs where your shell runs, and you have no shell here yet: an "
                             "admin can switch the workstation on for you in Settings → Workstation."}
    base = place.base()
    r = await place.run(_LIST.format(n=REPOS_MAX, branch=_git(None, "symbolic-ref", "--short", "-q", "HEAD"),
                                     commit=_git(None, "rev-parse", "--short", "HEAD"),
                                     status=_git(None, "status", "--porcelain")), base, {}, TIMEOUT_S)
    repos = []
    for line in str(r.get("stdout") or "").splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        rel = parts[0][2:] if parts[0].startswith("./") else parts[0]
        rel = rel or "."
        full = posixpath.normpath(posixpath.join(base, rel)) if place.in_workstation \
            else os.path.normpath(os.path.join(base, rel))
        repos.append({"path": rel, "abs": full,
                      "name": posixpath.basename(rel.rstrip("/")) if rel != "." else posixpath.basename(base),
                      "branch": parts[1] or None,
                      "changes": int(parts[2]) if parts[2].strip().isdigit() else 0})
    repos.sort(key=lambda x: x["path"].lower())
    return {"repos": repos, "where": "workstation" if place.in_workstation else "server", "base": base}


class GitTool:
    """The registry's handler: the dispatcher calls `run_git` by name with the
    turn's owner and workspace; this answers a call that reaches it another
    way, with the owner in `ctx`."""

    async def execute(self, content: str, ctx: Optional[dict] = None) -> Dict[str, Any]:
        return await run_git(content, owner=(ctx or {}).get("owner"))
