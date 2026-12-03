# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2340`. Why a command failed, in words, from its exit code and its error stream.

A failed run used to end on a red card and one line, ``Exited 127``. The
number is the most precise thing the process said and the least readable: it
takes knowing that 127 is "not found", 137 is a SIGKILL (usually the
out-of-memory killer), 139 a segfault and 0xC0000135 a missing DLL to get
anything out of it, and the person reading the card is not expected to.

This module turns the code and the tail of the output into three short
sentences: what the code means, the likely cause, and what to try next. It is
deterministic on purpose: it needs no model, so a run on an account with no
model, or a model that is down, still gets its explanation. Every surface that
shows a failed run draws from this one function (`Law 14`): the agent's tool
card (live, after a reload and in a compare pane), the background-job notice,
``/api/shell/exec`` (the ``/sh`` command and a code block's Run button), and the
text the agent itself reads back, so it can correct the command on its retry
instead of repeating it.

What it reads and nothing else: the exit code, the command line (only to know
when a non-zero code is not a failure, such as ``grep`` finding nothing) and
the last lines of stderr, falling back to the output when stderr is empty.
The explanation never contains more of the output than the one line it quotes
as evidence, capped.
"""

from __future__ import annotations

import re
import shlex
from typing import Any, Dict, Iterable, List, Optional, Tuple

#: The wire key a result, an event and an API answer carry the explanation
#: under. Present only when there is a failure to explain, the way
#: `_stream_fields` carries stderr only when there is some.
FAILURE_KEY = "failure"

#: How much of the output is read, from the end. The cause of a failure is
#: almost always in its last lines, and a regex pass over a 10,000-character
#: tail costs nothing.
_TAIL_CHARS = 6000
_EVIDENCE_MAX = 220

# POSIX signals by number (Linux numbering, which is what the workstation and
# the container run). 128+N is how a shell reports a child killed by signal N;
# Python's subprocess reports the same death as -N.
_SIGNALS: Dict[int, Tuple[str, str, str, str]] = {
    # num: (name, meaning, cause, next)
    1: ("SIGHUP", "Stopped: its terminal or session closed",
        "The terminal or session it was attached to went away while it ran.",
        "Run it in the background (nohup, a background job, or tmux) if it has to outlive the session."),
    2: ("SIGINT", "Interrupted (Ctrl+C)",
        "It was interrupted, by Ctrl+C or a Stop.",
        "Run it again and let it finish, if the stop was not intended."),
    3: ("SIGQUIT", "Quit with a core dump request",
        "It received a quit signal (Ctrl+\\).",
        "Run it again; if nobody pressed Ctrl+\\, something sent it SIGQUIT."),
    4: ("SIGILL", "Crashed on an illegal CPU instruction",
        "The binary uses an instruction this CPU does not have, usually a build for a newer CPU (AVX2, AVX-512).",
        "Install a build made for this CPU, or build it from source on this machine."),
    5: ("SIGTRAP", "Stopped at a debugger trap",
        "It hit a breakpoint or trap instruction with no debugger attached.",
        "Run it without debug or trap options."),
    6: ("SIGABRT", "Aborted itself",
        "The program called abort(): a failed assertion, a fatal internal check or a C++ exception nobody caught.",
        "Read the last lines it printed before the abort; they usually name the check that failed."),
    7: ("SIGBUS", "Crashed on a bad memory access (bus error)",
        "It read memory that does not exist, often a file it had mapped that shrank or a full /dev/shm.",
        "Check free space in /dev/shm and on the disk it writes to, then run it again."),
    8: ("SIGFPE", "Crashed on an arithmetic error",
        "An integer division by zero or overflow inside the program.",
        "Check the input values it was given; this is a bug in the program or its input."),
    9: ("SIGKILL", "Killed (SIGKILL), most often out of memory",
        "Something force-killed it. The usual cause is the kernel's out-of-memory killer; a hard Stop or a container limit does the same.",
        "Give it more memory (or the workstation more RAM), or make it use less, e.g. smaller batches, then run it again."),
    10: ("SIGUSR1", "Stopped by a user signal (SIGUSR1)",
         "Another process sent it SIGUSR1 and it does not handle that signal.",
         "Find what sends it SIGUSR1, or run it again."),
    11: ("SIGSEGV", "Crashed (segmentation fault)",
         "It read or wrote memory it does not own: a bug in the program or a native library, or a library built for another version.",
         "Update or reinstall the program and its native libraries; if it persists, it is a bug to report with the command that triggers it."),
    12: ("SIGUSR2", "Stopped by a user signal (SIGUSR2)",
         "Another process sent it SIGUSR2 and it does not handle that signal.",
         "Find what sends it SIGUSR2, or run it again."),
    13: ("SIGPIPE", "Stopped writing to a closed pipe",
         "Whatever was reading its output stopped first, e.g. `| head` took the lines it needed.",
         "Usually harmless after `| head` or `| grep -q`; otherwise check the command on the right of the pipe."),
    14: ("SIGALRM", "Stopped by an alarm timer",
         "A timer it or its wrapper set ran out.",
         "Give it longer, or find which step is slow."),
    15: ("SIGTERM", "Terminated (SIGTERM)",
         "It was asked to stop: a Stop, a timeout, a container shutdown or a service restart.",
         "Run it again; if it keeps happening, check what is stopping it (a time limit, or the container restarting)."),
    24: ("SIGXCPU", "Stopped: CPU time limit reached",
         "It used more CPU time than its limit allows.",
         "Raise the CPU-time limit (ulimit -t) or make the work smaller."),
    25: ("SIGXFSZ", "Stopped: file size limit reached",
         "It tried to write a file bigger than its limit allows.",
         "Raise the file-size limit (ulimit -f) or write smaller files."),
}

# Windows NTSTATUS codes a crashed process exits with, unsigned.
_NTSTATUS: Dict[int, Tuple[str, str, str]] = {
    0xC0000005: ("Crashed (access violation)",
                 "It read or wrote memory it does not own: a bug in the program or a mismatched DLL.",
                 "Update or reinstall the program; if it persists, report it with the command that triggers it."),
    0xC0000135: ("Could not start: a DLL is missing",
                 "A library the program needs is not installed, often a Visual C++ Redistributable or a runtime.",
                 "Install the runtime the program asks for (the latest Visual C++ Redistributable is the usual one)."),
    0xC0000142: ("Could not start: a DLL failed to initialise",
                 "A library it loads failed while starting, often a broken install or a desktop-session limit.",
                 "Reinstall the program, or run it from a normal signed-in session."),
    0xC000013A: ("Interrupted (Ctrl+C or the console closed)",
                 "It was interrupted, by Ctrl+C, a Stop, or its console window closing.",
                 "Run it again and let it finish, if the stop was not intended."),
    0xC00000FD: ("Crashed (stack overflow)",
                 "It recursed too deeply or put too much on the stack.",
                 "This is a bug in the program or a far larger input than it expects."),
    0xC0000409: ("Crashed (fail-fast / stack buffer overrun)",
                 "The program stopped itself on a fatal internal check.",
                 "Read the last lines it printed; update or reinstall the program."),
    0xC0000017: ("Ran out of memory",
                 "Windows could not give it the memory it asked for.",
                 "Close other programs or give it a smaller job, then run it again."),
    0xC000001D: ("Crashed on an illegal CPU instruction",
                 "The binary uses an instruction this CPU does not have.",
                 "Install a build made for this CPU."),
    0xC0000374: ("Crashed (heap corruption)",
                 "The program corrupted its own memory.",
                 "Update or reinstall the program; this is a bug in it."),
    0xE0434352: ("Crashed (unhandled .NET exception)",
                 "A .NET program threw an exception nothing caught.",
                 "Read the exception it printed above; it names the cause."),
    0xC0000022: ("Access denied",
                 "Windows refused it the access it needed.",
                 "Run it from an account with the right permissions, or check the file's permissions."),
}

#: Commands whose exit code 1 is an answer rather than a failure.
_ONE_IS_AN_ANSWER = {
    "grep": ("No match", "grep exits 1 when nothing matched, which is not an error.",
             "If a match was expected, check the pattern and the files it searched."),
    "egrep": ("No match", "grep exits 1 when nothing matched, which is not an error.",
              "If a match was expected, check the pattern and the files it searched."),
    "fgrep": ("No match", "grep exits 1 when nothing matched, which is not an error.",
              "If a match was expected, check the pattern and the files it searched."),
    "rg": ("No match", "ripgrep exits 1 when nothing matched, which is not an error.",
           "If a match was expected, check the pattern and the paths it searched."),
    "diff": ("The files differ", "diff exits 1 when its inputs differ, which is its answer, not an error.",
             "Read the diff above; exit 2 would have meant diff itself failed."),
    "cmp": ("The files differ", "cmp exits 1 when its inputs differ, which is its answer, not an error.",
            "Exit 2 would have meant cmp itself failed."),
    "test": ("The condition was false", "test exits 1 when its condition is false.",
             "Nothing to fix unless the condition was expected to hold."),
    "[": ("The condition was false", "[ ... ] exits 1 when its condition is false.",
          "Nothing to fix unless the condition was expected to hold."),
}

_CRLF_HINT = (" If the file does exist, its first line (#!) names an interpreter that is not installed,"
              " or it was saved with Windows line endings (CRLF): convert it with `dos2unix` or `sed -i 's/\\r$//'`.")


def _q(s: str, limit: int = 120) -> str:
    s = s.strip().strip("'\"`")
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _pip_name(module: str) -> str:
    top = module.split(".")[0]
    return {"cv2": "opencv-python", "PIL": "pillow", "yaml": "pyyaml", "sklearn": "scikit-learn",
            "bs4": "beautifulsoup4", "dotenv": "python-dotenv", "Crypto": "pycryptodome",
            "dateutil": "python-dateutil", "magic": "python-magic", "attr": "attrs"}.get(top, top)


# Each pattern: (regex, builder). The builder takes the match and returns
# (meaning-or-None, cause, next). Ordered: a specific cause before the generic
# one that would also match its line (a Docker socket's "permission denied"
# before plain "permission denied").
def _not_found(m: re.Match) -> Tuple[Optional[str], str, str]:
    name = _q(m.group("name"))
    if "/" in name or "\\" in name:
        return ("Command not found",
                f"Nothing could be run at `{name}`: that path does not exist or is not a program." + _CRLF_HINT,
                f"Check the path (`ls -l {name}`), and that the file was created where the command expects it.")
    return ("Command not found",
            f"`{name}` is not installed, or it is not on PATH in the shell that ran it.",
            f"Install `{name}` (e.g. `apt-get install` or `pip install`), or call it by its full path; `command -v {name}` shows whether it is visible.")


def _env_missing(m: re.Match) -> Tuple[Optional[str], str, str]:
    raw = m.group("name")
    interp = _q(raw)
    if raw.rstrip(" ").endswith("\r") or raw.endswith("^M"):
        return ("Command not found",
                "The script was saved with Windows line endings (CRLF), so its #! line asks for an interpreter whose name ends in a carriage return.",
                "Convert it to Unix line endings with `dos2unix` or `sed -i 's/\\r$//' <file>`, then run it again.")
    return ("Command not found",
            f"The script's #! line asks for `{interp}`, which is not installed." ,
            f"Install `{interp}`, or change the script's first line to an interpreter that is installed.")


def _perm(m: re.Match) -> Tuple[Optional[str], str, str]:
    return ("Permission denied",
            "The system refused access: the file is not executable, belongs to another user, or the action needs elevated rights.",
            "For a script, `chmod +x <file>` or run it with its interpreter (`bash file.sh`); for a protected path, use a folder you own or run with the rights it needs.")


def _no_such(m: re.Match) -> Tuple[Optional[str], str, str]:
    what = _q(m.group("name")) if m.groupdict().get("name") else ""
    where = f"`{what}`" if what else "A file or folder it needs"
    return ("File or folder not found",
            f"{where} does not exist where the command looked for it.",
            "Check the path and the working directory (`pwd`, `ls`); a relative path is resolved from where the command ran.")


def _module(m: re.Match) -> Tuple[Optional[str], str, str]:
    mod = _q(m.group("name"))
    return ("A Python module is missing",
            f"Python could not import `{mod}`: it is not installed in the environment that ran the script.",
            f"Install it into that same environment (`python -m pip install {_pip_name(mod)}`), or activate the virtualenv that has it.")


def _node_module(m: re.Match) -> Tuple[Optional[str], str, str]:
    mod = _q(m.group("name"))
    if mod.startswith((".", "/")):
        return ("A Node module is missing",
                f"Node could not find the file `{mod}` that the code requires.",
                "Check the path in the require/import, and that the project was built.")
    return ("A Node module is missing",
            f"Node could not find the package `{mod}`.",
            f"Run `npm install` in the project folder (or `npm install {mod}`).")


def _const(meaning: Optional[str], cause: str, nxt: str):
    return lambda m: (meaning, cause, nxt)


_PATTERNS: List[Tuple[re.Pattern, Any]] = [
    # Docker before generic permission / connection patterns.
    (re.compile(r"permission denied while trying to connect to the docker daemon", re.I),
     _const("Docker refused access",
            "This user is not allowed to talk to the Docker daemon.",
            "Add the user to the `docker` group (then sign in again), or run Docker from an account that has access.")),
    (re.compile(r"cannot connect to the docker daemon", re.I),
     _const("Docker is not running",
            "The Docker daemon is not running, or not reachable at the socket the command used.",
            "Start Docker (Docker Desktop, or `systemctl start docker`) and run the command again.")),
    # Command not found, every shell's spelling.
    (re.compile(r"/usr/bin/env: ['‘\"]?(?P<name>[^'’\"\n:]+)['’\"]?: No such file or directory"), _env_missing),
    (re.compile(r"bad interpreter: (?P<name>[^:\n]+)"), _env_missing),
    (re.compile(r"(?:^|\n)[^\n]*?(?:ba|z|da|k|fi)?sh(?:: line \d+|: \d+)?: (?P<name>[^\n:]+): (?:command )?not found"), _not_found),
    (re.compile(r"(?:^|\n)(?P<name>/[^\n:]+): not found"), _not_found),
    (re.compile(r"zsh: command not found: (?P<name>\S+)"), _not_found),
    (re.compile(r"(?:^|\n)(?P<name>[^\s:]+): command not found"), _not_found),
    (re.compile(r"['‘](?P<name>[^'’]+)['’] is not recognized as an internal or external command"), _not_found),
    (re.compile(r"The term ['‘](?P<name>[^'’]+)['’] is not recognized as (?:the )?name of a cmdlet"), _not_found),
    (re.compile(r"exec: \"?(?P<name>[^\":\n]+)\"?: executable file not found"), _not_found),
    # Missing modules.
    (re.compile(r"ModuleNotFoundError: No module named ['\"](?P<name>[^'\"]+)['\"]"), _module),
    (re.compile(r"ImportError: No module named ['\"]?(?P<name>[\w.]+)"), _module),
    (re.compile(r"Cannot find module ['\"](?P<name>[^'\"]+)['\"]"), _node_module),
    (re.compile(r"externally-managed-environment", re.I),
     _const("pip refused to install system-wide",
            "This Python is managed by the OS package manager, so pip will not install into it.",
            "Make a virtualenv (`python3 -m venv .venv && . .venv/bin/activate`) and install there, or use `pipx` for a tool.")),
    # Memory and disk.
    (re.compile(r"JavaScript heap out of memory", re.I),
     _const("Out of memory",
            "Node ran out of heap memory.",
            "Raise its heap (`NODE_OPTIONS=--max-old-space-size=4096`) or give the machine more memory.")),
    (re.compile(r"MemoryError|std::bad_alloc|(?i:cannot allocate memory|out of memory)|OutOfMemoryError|\bOOM(?:Killed)?\b|(?:^|\n)Killed\s*$"),
     _const("Out of memory",
            "It needed more memory than it could get.",
            "Free memory or give the workstation more RAM, or make the job smaller (smaller batches or inputs).")),
    (re.compile(r"No space left on device|ENOSPC|Disk quota exceeded", re.I),
     _const("Disk full",
            "The disk (or a quota on it) is full, so it could not write.",
            "Free space (`df -h` shows where), e.g. clear caches, old images or logs, then run it again.")),
    (re.compile(r"Read-only file system", re.I),
     _const(None, "It tried to write to a read-only file system.",
            "Write to a folder that is writable, such as your home folder or /tmp.")),
    # Package managers.
    (re.compile(r"Could not get lock|Unable to acquire the dpkg frontend lock|dpkg was interrupted", re.I),
     _const("The package manager is busy",
            "Another apt/dpkg is running, or an earlier one was interrupted.",
            "Wait for the other install to finish; if one was interrupted, run `dpkg --configure -a` first.")),
    (re.compile(r"Unable to locate package (?P<name>\S+)"),
     lambda m: ("Package not found",
                f"apt does not know a package called `{_q(m.group('name'))}`: the name is wrong or the package lists are stale.",
                "Run `apt-get update` first, then check the exact package name (`apt-cache search <word>`).")),
    (re.compile(r"No matching distribution found for (?P<name>\S+)"),
     lambda m: ("Package not found",
                f"pip found no version of `{_q(m.group('name'))}` for this Python.",
                "Check the name and the version pin, and that this Python version is supported by the package.")),
    (re.compile(r"npm ERR! (?:code )?E404|404 Not Found - GET https://registry\.npmjs", re.I),
     _const("Package not found",
            "npm found no package by that name.",
            "Check the package name and version.")),
    # sudo.
    (re.compile(r"sudo: a (?:terminal is required|password is required)|is not in the sudoers file|sudo: .*no tty present", re.I),
     _const("Needs admin rights",
            "The command used sudo, and this account cannot use sudo without a password (or at all).",
            "Run it without sudo in a folder you own, or ask an admin to run it or to switch sudo on for this workstation.")),
    # Git and SSH before plain permission denied.
    (re.compile(r"Permission denied \(publickey", re.I),
     _const("SSH key refused",
            "The server did not accept any SSH key this machine offered.",
            "Add this machine's public key to the account, or use an HTTPS URL with a token.")),
    (re.compile(r"fatal: not a git repository", re.I),
     _const("Not a git repository",
            "The command ran in a folder that is not inside a git repository.",
            "`cd` into the repository first, or clone it.")),
    (re.compile(r"fatal: Authentication failed|could not read Username|terminal prompts disabled", re.I),
     _const("Git sign-in failed",
            "The remote needs credentials and none were available.",
            "Set up a token or SSH key for that remote, then run it again.")),
    (re.compile(r"\[rejected\].*\(non-fast-forward\)|failed to push some refs", re.I),
     _const("Push rejected",
            "The remote has commits this branch does not have.",
            "Pull (or fetch and rebase) first, then push again.")),
    (re.compile(r"CONFLICT \(|Automatic merge failed", re.I),
     _const("Merge conflict",
            "Git could not combine the changes on its own.",
            "Resolve the conflicted files (`git status` lists them), commit, and continue.")),
    # Permissions.
    (re.compile(r"Exec format error", re.I),
     _const("Could not execute",
            "The file is not a program this machine can run: a binary built for another CPU or OS, or a script with no #! line.",
            "Get the build for this platform (e.g. x86_64 vs arm64), or run the script through its interpreter.")),
    (re.compile(r"Permission denied|EACCES|Operation not permitted|EPERM|Access is denied|UnauthorizedAccessException", re.I), _perm),
    # Files.
    (re.compile(r"can't open file ['\"](?P<name>[^'\"]+)['\"]: \[Errno 2\]"), _no_such),
    (re.compile(r"cannot (?:access|stat|open) ['‘](?P<name>[^'’]+)['’]: No such file or directory"), _no_such),
    (re.compile(r"FileNotFoundError: \[Errno 2\] No such file or directory: ['\"](?P<name>[^'\"]+)['\"]"), _no_such),
    (re.compile(r"(?:^|\n)(?:[\w.-]+: )?(?P<name>[^\n:]+): No such file or directory"), _no_such),
    (re.compile(r"ENOENT|No such file or directory|cannot find the (?:path|file) specified", re.I), _no_such),
    (re.compile(r"Is a directory", re.I),
     _const(None, "It was given a folder where it expected a file.", "Point it at the file inside that folder.")),
    (re.compile(r"Not a directory", re.I),
     _const(None, "A part of the path it was given is a file, not a folder.", "Check each part of the path.")),
    (re.compile(r"Text file busy", re.I),
     _const(None, "It tried to change a program file that is running.", "Stop the running copy first, then try again.")),
    (re.compile(r"Argument list too long|E2BIG", re.I),
     _const(None, "Too many arguments for one command, usually a glob that matched thousands of files.",
            "Pass the files through `xargs` or `find ... -exec ... +` instead.")),
    # Network.
    (re.compile(r"Could not resolve host|Temporary failure in name resolution|Name or service not known|getaddrinfo (?:ENOTFOUND|EAI_AGAIN)|nodename nor servname|No address associated with hostname|NameResolutionError", re.I),
     _const("Network: name lookup failed",
            "The host name could not be resolved: a typo in the address, no DNS, or no internet from where it ran.",
            "Check the address, then the machine's network and DNS (`getent hosts <name>`).")),
    (re.compile(r"SSL certificate problem|CERTIFICATE_VERIFY_FAILED|certificate verify failed|unable to get local issuer certificate|self[- ]signed certificate", re.I),
     _const("Network: certificate not trusted",
            "The TLS certificate of the server could not be verified, often a proxy or a self-signed certificate.",
            "Install the proxy's or server's CA certificate on this machine; do not switch verification off.")),
    (re.compile(r"Connection refused|ECONNREFUSED", re.I),
     _const("Network: connection refused",
            "Nothing is listening at that address and port, or a firewall refused it.",
            "Check the service is running and the port is right (`ss -ltn` on the server).")),
    (re.compile(r"Network is unreachable|No route to host|ENETUNREACH|EHOSTUNREACH", re.I),
     _const("Network: unreachable",
            "There is no network route to that host from where the command ran.",
            "Check the machine's network connection and any VPN or firewall.")),
    (re.compile(r"Connection timed out|ETIMEDOUT|Operation timed out|connect timeout", re.I),
     _const("Network: timed out",
            "The other end did not answer in time.",
            "Check the address and that the service is up; a firewall that drops packets looks like this too.")),
    (re.compile(r"Address already in use|EADDRINUSE", re.I),
     _const("Port already in use",
            "Another process is already listening on that port.",
            "Stop the other process (`ss -ltnp` shows which), or use a different port.")),
    (re.compile(r"returned error: (?P<s>[45]\d\d)|HTTP(?:/[\d.]+)? (?P<s2>[45]\d\d)\b|status(?: code)?[:= ]+(?P<s3>[45]\d\d)\b", re.I),
     lambda m: ("HTTP error " + (m.group("s") or m.group("s2") or m.group("s3")),
                _http_cause(m.group("s") or m.group("s2") or m.group("s3")),
                "Check the URL and any credentials; a 5xx is the server's side and may pass if you try again later.")),
    # Syntax.
    (re.compile(r"syntax error near unexpected token|unexpected EOF while looking for matching|Syntax error:", re.I),
     _const("Shell syntax error",
            "The shell could not parse the command: an unbalanced quote or bracket, or a bash feature run by plain sh.",
            "Check the quotes and brackets; if it uses bash syntax, run it with `bash -c` rather than `sh`.")),
    (re.compile(r"(?:SyntaxError|IndentationError|TabError): (?P<msg>[^\n]*)"),
     lambda m: ("Python syntax error",
                f"Python could not parse the code: {_q(m.group('msg'), 160)}.",
                "Fix the line the traceback points at, then run it again.")),
    # A Python traceback's final line, as the generic case for Python.
    (re.compile(r"Traceback \(most recent call last\):[\s\S]*\n(?P<exc>[A-Za-z_][\w.]*(?:Error|Exception|Exit|Interrupt))(?:: (?P<msg>[^\n]*))?\s*$"),
     lambda m: ("Python raised " + m.group("exc").rsplit(".", 1)[-1],
                f"The script stopped on an uncaught {m.group('exc').rsplit('.', 1)[-1]}"
                + (f": {_q(m.group('msg'), 160)}." if m.group("msg") else "."),
                "Read the traceback above it: the last line of your own code in it is where to look.")),
    (re.compile(r"\btimed out\b|deadline exceeded", re.I),
     _const("Timed out", "Something it waited on did not answer in time.",
            "Give it longer, or check what it was waiting for.")),
]


def _http_cause(status: str) -> str:
    return {
        "400": "The server rejected the request as malformed (400).",
        "401": "The server wants credentials and got none or wrong ones (401).",
        "403": "The server understood but refused access (403).",
        "404": "The server has nothing at that URL (404).",
        "405": "The server does not allow that method at that URL (405).",
        "408": "The server timed out waiting for the request (408).",
        "409": "The request conflicts with the current state on the server (409).",
        "413": "The request was too large for the server (413).",
        "422": "The server could not process the request's content (422).",
        "429": "Too many requests: the server is rate-limiting (429).",
        "500": "The server hit an internal error (500).",
        "502": "A gateway or proxy got a bad answer from the server behind it (502).",
        "503": "The server is unavailable or overloaded (503).",
        "504": "A gateway or proxy timed out waiting for the server (504).",
    }.get(str(status), f"The server answered with status {status}.")


def parse_exit_code(value: Any) -> Optional[int]:
    """An exit code as an int, or None for anything that is not one.

    `True` is not a code (it is an int in Python), and neither is a float
    with a fraction or a string that is not a whole number.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        s = value.strip()
        try:
            return int(s, 16) if s.lower().startswith("0x") else int(s)
        except ValueError:
            return None
    return None


def _first_word(command: Optional[str]) -> str:
    if not command or not isinstance(command, str):
        return ""
    line = command.strip().splitlines()[0] if command.strip() else ""
    try:
        words = shlex.split(line)
    except ValueError:
        words = line.split()
    for w in words:
        if "=" in w and not w.startswith(("=", "/")) and w.split("=", 1)[0].isidentifier():
            continue   # FOO=bar cmd
        if w in ("sudo", "env", "nice", "time", "command", "exec", "nohup"):
            continue
        return w.rsplit("/", 1)[-1]
    return ""


def _is_pipeline(command: Optional[str]) -> bool:
    return bool(command) and bool(re.search(r"\|\||&&|;|(?<!\|)\|(?!\|)", str(command)))


def _tail(*texts: Iterable[Any]) -> str:
    parts = [t for t in texts if isinstance(t, str) and t.strip()]
    if not parts:
        return ""
    return parts[0][-_TAIL_CHARS:]


def _evidence_line(text: str, m: re.Match) -> str:
    """The one line of output the explanation rests on."""
    pos = m.start()
    for g in ("exc", "name", "msg"):
        if g in m.re.groupindex and m.start(g) >= 0:
            pos = m.start(g)
            break
    if pos < len(text) and text[pos] == "\n":
        pos += 1
    start = text.rfind("\n", 0, pos) + 1
    end = text.find("\n", pos)
    line = text[start: end if end != -1 else len(text)].strip()
    return line if len(line) <= _EVIDENCE_MAX else line[: _EVIDENCE_MAX - 1] + "…"


def _last_line(text: str) -> str:
    for line in reversed(text[-_TAIL_CHARS:].splitlines()):
        line = line.strip()
        if line:
            return line if len(line) <= _EVIDENCE_MAX else line[: _EVIDENCE_MAX - 1] + "…"
    return ""


def _code_default(code: int) -> Tuple[str, str, str, Optional[str]]:
    """(meaning, cause, next, signal name) from the code alone."""
    if code == -1:
        return ("Did not finish normally",
                "It could not be started, or it was stopped before it reported an exit code.",
                "Run it again; if it repeats, the output above (or the workstation's status) says what stopped it.",
                None)
    if code < 0 and -code in _SIGNALS:
        name, meaning, cause, nxt = _SIGNALS[-code]
        return (meaning, cause, nxt, name)
    unsigned = code & 0xFFFFFFFF
    if unsigned in _NTSTATUS:
        meaning, cause, nxt = _NTSTATUS[unsigned]
        return (meaning, cause, nxt, f"0x{unsigned:08X}")
    if code == 9009:
        return ("Command not found",
                "Windows could not find the command (cmd.exe's \"not recognized\").",
                "Install it, or call it by its full path; `where <name>` shows whether it is on PATH.", None)
    if code == 1:
        return ("Failed (general error)",
                "The program reported a failure; exit code 1 is the generic one and says nothing more by itself.",
                "Read the error output above for the reason; adding a verbose flag (-v) often makes it say more.",
                None)
    if code == 2:
        return ("Failed: wrong usage or arguments",
                "Most tools exit 2 when they are called wrongly: an unknown option, a missing argument, or a file they could not read.",
                "Check the arguments against the tool's `--help`.", None)
    if code == 124:
        return ("Timed out",
                "It was stopped because it ran past its time limit.",
                "Give it a longer limit, run it as a background job, or make it do less per run.", None)
    if code == 125:
        return ("The wrapper failed before the command ran",
                "The `timeout` or `docker run` around the command failed itself, so the command never started.",
                "Read the error output: for `docker run` it is Docker's own error (a bad image name, flag or mount).", None)
    if code == 126:
        return ("Found, but could not be executed",
                "The command exists but is not executable: missing execute permission, a folder, or a binary for another platform.",
                "`chmod +x <file>` for a script, or run it through its interpreter (`bash file.sh`, `python3 file.py`).", None)
    if code == 127:
        return ("Command not found",
                "The shell could not find the command: it is not installed, not on PATH, or the path is wrong.",
                "Install it, or call it by its full path; `command -v <name>` shows whether it is visible.", None)
    if code == 128:
        return ("Fatal error (128)",
                "Git exits 128 on a fatal error; elsewhere 128 means an invalid exit argument.",
                "Read the `fatal:` line in the error output for the reason.", None)
    if 128 < code < 160 and (code - 128) in _SIGNALS:
        name, meaning, cause, nxt = _SIGNALS[code - 128]
        return (meaning, cause, nxt, name)
    if 128 < code < 192:
        return (f"Killed by signal {code - 128}",
                f"It was stopped by signal {code - 128} (128 + {code - 128}).",
                "Find what sent the signal: a Stop, a limit, or another process.", f"SIG{code - 128}")
    if code == 255:
        return ("Failed (255)",
                "255 is what `exit -1` becomes, and what ssh returns when the connection itself failed.",
                "Read the error output; for ssh, check the host, the key and the network.", None)
    return (f"Failed with code {code}",
            f"The program chose code {code}; what it means is specific to that program.",
            "Read the error output above, or the program's documentation for its exit codes.", None)


def _stopped_from_outside(code: int) -> bool:
    """A timeout, a Stop or a run that never reported: the code is the whole
    story, and whatever the output last said is not why it ended."""
    if code in (124, 125, -1):
        return True
    sig = -code if code < 0 else (code - 128 if 128 < code < 192 else None)
    if sig in (1, 2, 14, 15):
        return True
    return (code & 0xFFFFFFFF) == 0xC000013A


def explain_failure(exit_code: Any, *, stderr: Any = "", stdout: Any = "", output: Any = "",
                    command: Any = None) -> Optional[Dict[str, Any]]:
    """What a non-zero exit code means, the likely cause and the next step.

    None for a success, an absent code, or anything that is not a code: a card
    for a run that worked says nothing more than it did.
    """
    code = parse_exit_code(exit_code)
    if code is None or code == 0:
        return None
    meaning, cause, nxt, signal = _code_default(code)

    # An answer, not a failure: `grep` with no match, `diff` on files that
    # differ. Only for a plain command, because in a pipeline the code is the
    # last command's and the first word says nothing about it.
    first = _first_word(command if isinstance(command, str) else None)
    err_text = stderr if isinstance(stderr, str) else ""
    if code == 1 and first in _ONE_IS_AN_ANSWER and not _is_pipeline(command) and not err_text.strip():
        m_, c_, n_ = _ONE_IS_AN_ANSWER[first]
        return {"code": code, "meaning": m_, "cause": c_, "next": n_, "not_an_error": True}

    text = _tail(err_text, output if isinstance(output, str) else "", stdout if isinstance(stdout, str) else "")
    evidence = None
    if text and not _stopped_from_outside(code):
        for rx, build in _PATTERNS:
            found = None
            for found in rx.finditer(text):
                pass   # the last match: the error nearest the end is the one that stopped it
            if found is None:
                continue
            p_meaning, p_cause, p_next = build(found)
            # A signal or a crash code is the more exact meaning; a pattern
            # supplies the cause and the step.
            if p_meaning and signal is None:
                meaning = p_meaning
            cause, nxt = p_cause, p_next
            evidence = _evidence_line(text, found)
            break
        else:
            # Nothing recognised: the program's own last error line is still
            # the best evidence there is, so it is quoted rather than lost
            # under a sentence that only says "code 1 is generic".
            last = _last_line(err_text)
            if last:
                evidence = last
                if code == 1:
                    cause = "The program reported a failure; its own last error line is quoted below."
    out: Dict[str, Any] = {"code": code, "meaning": meaning, "cause": cause, "next": nxt}
    if signal:
        out["signal"] = signal
    if evidence:
        out["evidence"] = evidence
    return out


def failure_for_result(result: Any, command: Any = None) -> Optional[Dict[str, Any]]:
    """The explanation for one tool or API result, or None.

    A result that carries its own `error` sentence and no process output is a
    tool that already said what went wrong in words ("write_file: not found");
    an exit-code explanation under it would only repeat it less precisely. A
    refused call was never run, so there is nothing about a run to explain.
    """
    if not isinstance(result, dict) or result.get("blocked"):
        return None
    texts = [result.get(k) for k in ("stderr", "stdout", "output")]
    has_output = any(isinstance(t, str) and t.strip() for t in texts)
    err = result.get("error")
    if isinstance(err, str) and err.strip() and not has_output:
        return None
    return explain_failure(result.get("exit_code"), stderr=result.get("stderr") or "",
                           stdout=result.get("stdout") or "", output=result.get("output") or "",
                           command=command)


def failure_fields(result: Any, command: Any = None) -> Dict[str, Any]:
    """`{"failure": {...}}` for a failed run, `{}` otherwise — spread into an event."""
    f = failure_for_result(result, command)
    return {FAILURE_KEY: f} if f else {}


def failure_text(f: Optional[Dict[str, Any]]) -> str:
    """The explanation as plain lines, for the model and for a text notice."""
    if not f:
        return ""
    head = "**exit code, not an error here:**" if f.get("not_an_error") else "**why it failed:**"
    lines = [f"{head} {f['meaning']}. {f['cause']}"]
    if f.get("evidence"):
        lines.append(f"**from:** `{f['evidence']}`")
    lines.append(f"**try next:** {f['next']}")
    return "\n".join(lines)
