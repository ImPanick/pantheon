# SPDX-License-Identifier: AGPL-3.0-or-later
"""Language packs and new projects (`code-ide` P34, `B2643`–`B2645`).

The plan: "One button per language installs its toolchain, language server,
debugger and formatter into the person's own workstation VM (.NET with
csharp-ls and netcoredbg, Go, Rust, Java, Node, Python, Swift, Dart and so
on), with the size shown first and nothing installed without the click;
"new project" templates (`dotnet new`, `cargo new`, Vite and others) and run
configurations found from the project."

**A pack** is a shell script run as the person's own account, never as root:
sudo is off in a workstation, so everything goes under
`~/.local/share/pantheon/packs/<pack>` and is linked into `~/.local/bin`,
which the language servers' and debuggers' discovery already puts first on
PATH (`src/code_lsp.py`, `src/code_dap.py`). Each download comes from the
language's own publisher over https (Microsoft's install script, go.dev,
rustup, nodejs.org, PyPI, Adoptium, Eclipse, Google's Dart archive,
swift.org); the script refuses any other scheme. A file of the person's own in
`~/.local/bin` is never replaced: the pack says so and leaves it. The SDKs'
own usage reporting is turned off where it has a switch (.NET, Dart).

`packs` reads what the workstation has, part by part, and the size each pack
needs, so the Languages pane shows both before anything runs. `install`
writes the script to `~/.cache/pantheon/packs/<pack>.sh`, where the person
can read it, and runs it as the account's own process; `packs` then carries
its last output and how it ended. `remove` takes away only what a pack put
there.

**A new project** (`templates`, `create`) runs the language's own generator
(`dotnet new`, `cargo new`, `npm create vite`, `go mod init`, `dart create`,
`swift package init`) in a new folder of `~/projects` and answers the folder,
which the window opens. A template whose tool is missing names the pack that
brings it.
"""
from __future__ import annotations

import base64
import posixpath
import re
import shlex
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

#: The process title of an install, in the workstation's process list.
TITLE_PREFIX = "Pantheon language pack: "
#: Where packs live, under the home, and the folder of their scripts.
PACKS_DIR = ".local/share/pantheon/packs"
SCRIPTS_DIR = ".cache/pantheon/packs"
#: The most of an install's output kept for the pane.
TAIL_MAX = 6000
#: How long a finished install's result is still shown.
KEEP_DONE_S = 30 * 60
#: How long a new project's generator may run.
CREATE_TIMEOUT_S = 300
#: A new project's name: a folder name every generator here takes.
NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$")
#: The hosts the packs download from: the test holds every literal https
#: address in a script to this list.
HOSTS = ("dot.net", "github.com", "go.dev", "sh.rustup.rs", "nodejs.org",
         "api.adoptium.net", "download.eclipse.org", "storage.googleapis.com",
         "download.swift.org")


class PackError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class Part:
    #: The command that shows the part is there.
    command: str
    #: What it is, as the pane says it.
    name: str
    #: toolchain, language server, debugger or formatter.
    role: str


@dataclass(frozen=True)
class Pack:
    id: str
    name: str
    #: The languages it serves, as the pane lists them.
    languages: Tuple[str, ...]
    parts: Tuple[Part, ...]
    #: About how much it downloads and how much room it takes, in MB.
    download_mb: int
    disk_mb: int
    #: The steps, in bash, after the shared prelude.
    body: str
    #: Anything the pane should say beside it.
    note: str = ""
    #: Removing it, after the links and its folder go.
    remove_extra: str = ""
    #: Commands a template may need that this pack brings.
    brings: Tuple[str, ...] = field(default=())


# ── the scripts ─────────────────────────────────────────────────────────────

_PRELUDE = r"""#!/usr/bin/env bash
# A Pantheon language pack, run as you: nothing here uses sudo. What it
# installs goes under ~/.local/share/pantheon/packs and is linked into
# ~/.local/bin. Remove it from the Languages pane of the Code window.
set -euo pipefail
umask 022
PACK=__PACK__
P="$HOME/.local/share/pantheon/packs"
BIN="$HOME/.local/bin"
case "$(uname -m)" in
  x86_64|amd64) ARCH=x64; GOARCH=amd64; UARCH=x86_64 ;;
  aarch64|arm64) ARCH=arm64; GOARCH=arm64; UARCH=aarch64 ;;
  *) echo "This workstation is $(uname -m); the packs are made for x86_64 and arm64." >&2; exit 2 ;;
esac
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
say() { printf '\n== %s\n' "$*"; }
# fetch URL FILE: https only, the publisher's own address.
fetch() {
  case "$1" in https://*) ;; *) echo "Refused a download that is not https: $1" >&2; exit 2 ;; esac
  curl --proto '=https' --tlsv1.2 -fSL --retry 3 --retry-delay 3 -o "$2" "$1"
}
# final URL: where an https address leads (a release's "latest").
final() {
  case "$1" in https://*) ;; *) echo "Refused an address that is not https: $1" >&2; exit 2 ;; esac
  curl --proto '=https' --tlsv1.2 -fsSLI -o /dev/null -w '%{url_effective}' "$1"
}
# room MB: stop before a download that would fill the home.
room() {
  local have
  have=$(df -Pk "$HOME" | awk 'NR==2 {print int($4/1024)}')
  if [ "${have:-0}" -lt "$1" ]; then
    echo "This pack needs about $1 MB free in your home, and $have MB is free." >&2
    exit 3
  fi
}
# link TARGET NAME: ~/.local/bin/NAME, unless a file of your own is there.
link() {
  local to="$BIN/$2"
  mkdir -p "$BIN"
  if [ -e "$to" ] && [ ! -L "$to" ]; then
    echo "Left $to as it is: it is your own file, not a link."
    return 0
  fi
  ln -sfn "$1" "$to"
  echo "$to" >> "$P/$PACK/.links"
}
# wrap NAME BODY: a small launcher that sets what the tool needs, linked.
wrap() {
  mkdir -p "$P/$PACK/bin"
  printf '#!/bin/sh\n%s\n' "$2" > "$P/$PACK/bin/$1"
  chmod 755 "$P/$PACK/bin/$1"
  link "$P/$PACK/bin/$1" "$1"
}
finish() {
  date -u +%FT%TZ > "$P/$PACK/.pantheon-pack"
  say "Done. Open a file in the language and its server starts; reload the Code window's terminals to pick up new commands."
}
mkdir -p "$P/$PACK"
: > "$P/$PACK/.links"
"""

_REMOVE = r"""#!/usr/bin/env bash
# Removes what the Pantheon language pack put there, and nothing else.
set -euo pipefail
PACK=__PACK__
P="$HOME/.local/share/pantheon/packs"
if [ ! -d "$P/$PACK" ]; then
  echo "This pack is not installed by Pantheon, so nothing was removed."
  exit 0
fi
OURS=0
[ -f "$P/$PACK/.pantheon-pack" ] && OURS=1
if [ -f "$P/$PACK/.links" ]; then
  while IFS= read -r l; do
    if [ -L "$l" ]; then rm -f -- "$l"; fi
  done < "$P/$PACK/.links"
fi
__EXTRA__
rm -rf -- "${P:?}/${PACK:?}"
echo "Removed."
"""

_DOTNET = r"""
room 1300
say "Downloading Microsoft's install script for .NET"
fetch https://dot.net/v1/dotnet-install.sh "$TMP/dotnet-install.sh"
say "Installing the .NET SDK (the current long-term support release)"
D="$P/dotnet/sdk"
bash "$TMP/dotnet-install.sh" --channel LTS --install-dir "$D" --no-path
export DOTNET_ROOT="$D" DOTNET_CLI_TELEMETRY_OPTOUT=1 DOTNET_NOLOGO=1
wrap dotnet "export DOTNET_ROOT='$D' DOTNET_CLI_TELEMETRY_OPTOUT=1 DOTNET_NOLOGO=1
exec '$D/dotnet' \"\$@\""
say "Installing csharp-ls (the C# language server) and FsAutoComplete (F#)"
for t in csharp-ls fsautocomplete; do
  "$D/dotnet" tool install --tool-path "$P/dotnet/tools" "$t" \
    || "$D/dotnet" tool update --tool-path "$P/dotnet/tools" "$t"
  wrap "$t" "export DOTNET_ROOT='$D' DOTNET_ROLL_FORWARD=Major DOTNET_CLI_TELEMETRY_OPTOUT=1
exec '$P/dotnet/tools/$t' \"\$@\""
done
say "Installing netcoredbg (the .NET debugger)"
NA=amd64
if [ "$ARCH" = arm64 ]; then NA=arm64; fi
fetch "https://github.com/Samsung/netcoredbg/releases/latest/download/netcoredbg-linux-$NA.tar.gz" "$TMP/netcoredbg.tgz"
rm -rf "$P/dotnet/netcoredbg"
tar -xzf "$TMP/netcoredbg.tgz" -C "$P/dotnet"
link "$P/dotnet/netcoredbg/netcoredbg" netcoredbg
finish
"""

_GO = r"""
room 700
say "Finding Go's current release"
fetch "https://go.dev/VERSION?m=text" "$TMP/version"
V=$(head -n1 "$TMP/version")
case "$V" in go1.*) ;; *) echo "go.dev answered an unexpected version: $V" >&2; exit 5 ;; esac
say "Downloading $V"
fetch "https://go.dev/dl/$V.linux-$GOARCH.tar.gz" "$TMP/go.tgz"
rm -rf "$P/go/go"
tar -xzf "$TMP/go.tgz" -C "$P/go"
G="$P/go/go/bin"
link "$G/go" go
link "$G/gofmt" gofmt
say "Building gopls (the Go language server) and Delve (the Go debugger)"
GOBIN="$P/go/bin" "$G/go" install golang.org/x/tools/gopls@latest
GOBIN="$P/go/bin" "$G/go" install github.com/go-delve/delve/cmd/dlv@latest
link "$P/go/bin/gopls" gopls
link "$P/go/bin/dlv" dlv
finish
"""

_RUST = r"""
room 1000
say "Downloading rustup, Rust's installer"
fetch https://sh.rustup.rs "$TMP/rustup-init.sh"
say "Installing Rust: cargo, rustc, rust-analyzer, rustfmt and clippy"
sh "$TMP/rustup-init.sh" -y --no-modify-path --profile minimal \
  -c rust-analyzer -c rustfmt -c clippy -c rust-src
C="${CARGO_HOME:-$HOME/.cargo}/bin"
for t in cargo rustc rustup rust-analyzer rustfmt cargo-fmt cargo-clippy; do
  if [ -e "$C/$t" ]; then link "$C/$t" "$t"; fi
done
finish
"""

_RUST_REMOVE = r"""
if [ "$OURS" = 1 ] && [ -x "${CARGO_HOME:-$HOME/.cargo}/bin/rustup" ]; then
  "${CARGO_HOME:-$HOME/.cargo}/bin/rustup" self uninstall -y
fi
"""

_NODE = r"""
room 600
say "Finding Node.js's current long-term support release"
fetch https://nodejs.org/dist/index.json "$TMP/index.json"
V=$(python3 -I -c 'import json, sys; print(next(r["version"] for r in json.load(open(sys.argv[1])) if r.get("lts")))' "$TMP/index.json")
case "$V" in v[0-9]*) ;; *) echo "nodejs.org answered an unexpected version: $V" >&2; exit 5 ;; esac
say "Downloading Node.js $V"
fetch "https://nodejs.org/dist/$V/node-$V-linux-$ARCH.tar.xz" "$TMP/node.txz"
rm -rf "$P/node/node"
mkdir -p "$P/node/node"
tar -xJf "$TMP/node.txz" -C "$P/node/node" --strip-components=1
N="$P/node/node/bin"
export PATH="$N:$PATH"
link "$N/node" node
link "$N/npm" npm
link "$N/npx" npx
say "Installing the TypeScript, HTML, CSS, JSON, shell, YAML, Vue and Svelte servers, and Prettier"
npm install -g --prefix "$P/node/global" --no-fund --no-audit --no-update-notifier \
  typescript typescript-language-server prettier vscode-langservers-extracted \
  bash-language-server yaml-language-server @vue/language-server svelte-language-server
for t in tsc tsserver typescript-language-server prettier vscode-html-language-server \
         vscode-css-language-server vscode-json-language-server vscode-eslint-language-server \
         bash-language-server yaml-language-server vue-language-server svelteserver; do
  if [ -e "$P/node/global/bin/$t" ]; then link "$P/node/global/bin/$t" "$t"; fi
done
say "Installing vscode-js-debug (the JavaScript and TypeScript debugger)"
U=$(final https://github.com/microsoft/vscode-js-debug/releases/latest)
JV=${U##*/}
case "$JV" in v[0-9]*) ;; *) echo "GitHub answered an unexpected release: $JV" >&2; exit 5 ;; esac
fetch "https://github.com/microsoft/vscode-js-debug/releases/download/$JV/js-debug-dap-$JV.tar.gz" "$TMP/js-debug.tgz"
rm -rf "$P/node/js-debug"
tar -xzf "$TMP/js-debug.tgz" -C "$P/node"
wrap js-debug-adapter "exec '$N/node' '$P/node/js-debug/src/dapDebugServer.js' \"\$@\""
finish
"""

_PYTHON = r"""
room 400
say "Making a Python environment for the tools"
rm -rf "$P/python/env"
python3 -m venv "$P/python/env"
E="$P/python/env/bin"
"$E/python" -m pip install --disable-pip-version-check --no-input --upgrade pip
say "Installing basedpyright (the language server), debugpy (the debugger) and Ruff (lint and format)"
"$E/python" -m pip install --disable-pip-version-check --no-input basedpyright debugpy ruff
for t in basedpyright basedpyright-langserver ruff; do link "$E/$t" "$t"; done
finish
"""

_JAVA = r"""
room 800
say "Downloading Eclipse Temurin 21, a Java JDK, from Adoptium"
JA=x64
if [ "$ARCH" = arm64 ]; then JA=aarch64; fi
fetch "https://api.adoptium.net/v3/binary/latest/21/ga/linux/$JA/jdk/hotspot/normal/eclipse" "$TMP/jdk.tgz"
J="$P/java/jdk"
rm -rf "$J"
mkdir -p "$J"
tar -xzf "$TMP/jdk.tgz" -C "$J" --strip-components=1
for t in java javac jar jshell; do
  wrap "$t" "export JAVA_HOME='$J'
exec '$J/bin/$t' \"\$@\""
done
say "Downloading the Eclipse JDT language server"
fetch https://download.eclipse.org/jdtls/snapshots/jdt-language-server-latest.tar.gz "$TMP/jdtls.tgz"
rm -rf "$P/java/jdtls"
mkdir -p "$P/java/jdtls"
tar -xzf "$TMP/jdtls.tgz" -C "$P/java/jdtls"
wrap jdtls "export JAVA_HOME='$J' PATH='$J/bin':\"\$PATH\"
D=\"\${XDG_CACHE_HOME:-\$HOME/.cache}/jdtls/\$(pwd | cksum | cut -d' ' -f1)\"
exec python3 '$P/java/jdtls/bin/jdtls' -data \"\$D\" \"\$@\""
finish
"""

_DART = r"""
room 700
say "Downloading the Dart SDK (stable)"
DA=x64
if [ "$ARCH" = arm64 ]; then DA=arm64; fi
fetch "https://storage.googleapis.com/dart-archive/channels/stable/release/latest/sdk/dartsdk-linux-$DA-release.zip" "$TMP/dart.zip"
rm -rf "$P/dart/dart-sdk"
unzip -q "$TMP/dart.zip" -d "$P/dart"
"$P/dart/dart-sdk/bin/dart" --disable-analytics >/dev/null 2>&1 || true
link "$P/dart/dart-sdk/bin/dart" dart
finish
"""

_SWIFT = r"""
room 3500
say "Downloading swiftly, Swift's toolchain installer"
fetch "https://download.swift.org/swiftly/linux/swiftly-$UARCH.tar.gz" "$TMP/swiftly.tgz"
tar -xzf "$TMP/swiftly.tgz" -C "$TMP"
export SWIFTLY_HOME_DIR="$P/swift/home" SWIFTLY_BIN_DIR="$P/swift/bin"
say "Installing the latest Swift toolchain (this is the big one)"
"$TMP/swiftly" init --assume-yes --no-modify-profile --quiet-shell-followup
for t in swift swiftc sourcekit-lsp lldb lldb-dap swift-format swiftly; do
  if [ -e "$P/swift/bin/$t" ]; then link "$P/swift/bin/$t" "$t"; fi
done
finish
"""


PACKS: Tuple[Pack, ...] = (
    Pack("dotnet", ".NET", ("C#", "F#", "Visual Basic", "Razor", "XAML"),
         (Part("dotnet", ".NET SDK", "toolchain"),
          Part("csharp-ls", "csharp-ls (C#)", "language server"),
          Part("fsautocomplete", "FsAutoComplete (F#)", "language server"),
          Part("netcoredbg", "netcoredbg", "debugger"),
          Part("dotnet", "dotnet format", "formatter")),
         250, 1100, _DOTNET, brings=("dotnet",),
         note="The current long-term support SDK. Avalonia's previewer in the Design tab needs it."),
    Pack("go", "Go", ("Go",),
         (Part("go", "Go", "toolchain"), Part("gopls", "gopls", "language server"),
          Part("dlv", "Delve", "debugger"), Part("gofmt", "gofmt", "formatter")),
         150, 650, _GO, brings=("go",)),
    Pack("rust", "Rust", ("Rust",),
         (Part("cargo", "cargo and rustc", "toolchain"),
          Part("rust-analyzer", "rust-analyzer", "language server"),
          Part("gdb", "gdb (already in your workstation)", "debugger"),
          Part("rustfmt", "rustfmt", "formatter")),
         120, 900, _RUST, remove_extra=_RUST_REMOVE, brings=("cargo",),
         note="Installed with rustup into ~/.rustup and ~/.cargo, where Rust's tools expect it."),
    Pack("node", "JavaScript and TypeScript", ("JavaScript", "TypeScript", "HTML", "CSS", "JSON",
                                               "Vue", "Svelte", "Shell", "YAML"),
         (Part("node", "Node.js (long-term support)", "toolchain"),
          Part("typescript-language-server", "TypeScript language server", "language server"),
          Part("vscode-html-language-server", "HTML, CSS and JSON servers", "language server"),
          Part("vue-language-server", "Vue and Svelte servers", "language server"),
          Part("js-debug-adapter", "vscode-js-debug", "debugger"),
          Part("prettier", "Prettier", "formatter")),
         110, 450, _NODE, brings=("node", "npm"),
         note="Its Node.js comes before the workstation's own on your PATH."),
    Pack("python", "Python tools", ("Python",),
         (Part("python3", "Python (already in your workstation)", "toolchain"),
          Part("basedpyright-langserver", "basedpyright", "language server"),
          Part("debugpy", "debugpy", "debugger"),
          Part("ruff", "Ruff", "formatter")),
         70, 300, _PYTHON, brings=("python3",)),
    Pack("java", "Java", ("Java",),
         (Part("java", "Temurin 21 JDK", "toolchain"),
          Part("jdtls", "Eclipse JDT language server", "language server")),
         250, 550, _JAVA, brings=("java",),
         note="No debugger or formatter yet: the JDT server formats on request."),
    Pack("dart", "Dart", ("Dart",),
         (Part("dart", "Dart SDK", "toolchain"),
          Part("dart", "dart language-server", "language server"),
          Part("dart", "dart format", "formatter")),
         200, 550, _DART, brings=("dart",),
         note="Debugging Dart in the Code window comes later; dart run works in the terminal."),
    Pack("swift", "Swift", ("Swift", "C", "C++"),
         (Part("swift", "Swift toolchain", "toolchain"),
          Part("sourcekit-lsp", "SourceKit-LSP", "language server"),
          Part("lldb-dap", "lldb-dap", "debugger"),
          Part("swift-format", "swift-format", "formatter")),
         900, 3200, _SWIFT, brings=("swift",),
         note="Swift supports Ubuntu, Debian, Fedora and RHEL-like systems. If it asks for system "
              "packages, an admin installs them, since sudo is off for you."),
)
_BY_ID = {p.id: p for p in PACKS}


def pack(pack_id: Any) -> Pack:
    got = _BY_ID.get(pack_id) if isinstance(pack_id, str) else None
    if got is None:
        raise PackError(404, "There is no such language pack.")
    return got


def script_for(p: Pack) -> str:
    """The whole install script, as the person can read it."""
    return _PRELUDE.replace("__PACK__", p.id) + p.body


def remove_script_for(p: Pack) -> str:
    return _REMOVE.replace("__PACK__", p.id).replace("__EXTRA__", p.remove_extra.strip())


# ── what the workstation has ────────────────────────────────────────────────

_FIND = r"""
cd -- "$HOME" 2>/dev/null || exit 0
PATH="$HOME/.local/bin:$PATH"
P="$HOME/.local/share/pantheon/packs"
for c in "$@"; do
  p=$(command -v -- "$c" 2>/dev/null) && printf 'cmd\t%s\t%s\n' "$c" "$p"
done
for py in python3 "$P/python/env/bin/python"; do
  if command -v -- "$py" >/dev/null 2>&1 && "$py" -c 'import debugpy' >/dev/null 2>&1; then
    printf 'cmd\tdebugpy\t%s\n' "$(command -v -- "$py")"; break
  fi
done
for d in "$P"/*/; do
  [ -d "$d" ] || continue
  n=$(basename "$d")
  if [ -f "$d.pantheon-pack" ]; then printf 'pack\t%s\tdone\n' "$n"; else printf 'pack\t%s\tpartial\n' "$n"; fi
done
df -Pk "$HOME" | awk 'NR==2 {printf "free\t%d\n", int($4/1024)}'
"""


async def survey(client, account: str) -> Dict[str, Any]:
    """`{"commands": {name: path}, "packs": {id: "done"|"partial"},
    "free_mb": int|None}` from one login shell."""
    names = sorted({part.command for p in PACKS for part in p.parts} - {"debugpy"}
                   | {t.tool for t in TEMPLATES})
    command = "bash -lc " + shlex.quote(_FIND) + " find " + " ".join(shlex.quote(n) for n in names)
    got = await client.exec(account, command, shell="bash", timeout_s=30)
    commands: Dict[str, str] = {}
    packs: Dict[str, str] = {}
    free: Optional[int] = None
    for line in str(got.get("stdout") or "").splitlines():
        bits = line.split("\t")
        if bits[0] == "cmd" and len(bits) == 3 and bits[2].startswith("/"):
            commands.setdefault(bits[1], bits[2])
        elif bits[0] == "pack" and len(bits) == 3 and bits[1] in _BY_ID:
            packs[bits[1]] = bits[2]
        elif bits[0] == "free" and len(bits) == 2 and bits[1].isdigit():
            free = int(bits[1])
    return {"commands": commands, "packs": packs, "free_mb": free}


def describe(p: Pack, seen: Dict[str, Any], job: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """One pack for the pane: its parts and whether each is there."""
    cmds = seen.get("commands") or {}
    parts = [{"name": part.name, "role": part.role, "command": part.command,
              "found": cmds.get(part.command)} for part in p.parts]
    state = (seen.get("packs") or {}).get(p.id)
    out = {"id": p.id, "name": p.name, "languages": list(p.languages), "parts": parts,
           "download_mb": p.download_mb, "disk_mb": p.disk_mb, "note": p.note,
           "ready": all(x["found"] for x in parts),
           "installed_by_pantheon": state == "done", "partial": state == "partial",
           "fits": seen.get("free_mb") is None or seen["free_mb"] >= p.disk_mb}
    if job:
        out["job"] = job
    return out


# ── installs ────────────────────────────────────────────────────────────────

#: (account, pack) -> {"proc", "kind", "started", "ended"?, "exit_code"?, "tail"?}
_JOBS: Dict[Tuple[str, str], Dict[str, Any]] = {}


def _running(account: str) -> Optional[str]:
    for (acct, pid), job in _JOBS.items():
        if acct == account and job.get("ended") is None:
            return pid
    return None


async def _read_job(client, account: str, job: Dict[str, Any]) -> Dict[str, Any]:
    """The job's last output and how it stands; a finished one's answer is
    kept, since the workstation forgets an ended process."""
    if job.get("ended") is None:
        try:
            got = await client.proc("proc_read", account, {"id": job["proc"], "since": 0,
                                                            "stream": "out", "wait_ms": 0})
            text = base64.b64decode(got.get("data_b64") or "").decode("utf-8", "replace")
            job["tail"] = text[-TAIL_MAX:]
            if not got.get("running", True):
                job["ended"] = time.time()
                job["exit_code"] = got.get("exit_code")
        except Exception as e:  # noqa: BLE001 — a process the workstation no longer knows ended
            if getattr(e, "code", None) != "not_found":
                raise
            job["ended"] = time.time()
            job.setdefault("exit_code", None)
    return {"kind": job["kind"], "running": job.get("ended") is None,
            "exit_code": job.get("exit_code"), "tail": job.get("tail") or "",
            "ok": job.get("ended") is not None and job.get("exit_code") == 0}


async def status(client, account: str) -> Dict[str, Any]:
    seen = await survey(client, account)
    now = time.time()
    jobs: Dict[str, Dict[str, Any]] = {}
    for (acct, pid), job in list(_JOBS.items()):
        if acct != account:
            continue
        if job.get("ended") is not None and now - job["ended"] > KEEP_DONE_S:
            _JOBS.pop((acct, pid), None)
            continue
        jobs[pid] = await _read_job(client, account, job)
    if any(j["running"] is False for j in jobs.values()):
        # What an install just finished brought shows at once.
        seen = await survey(client, account)
    return {"packs": [describe(p, seen, jobs.get(p.id)) for p in PACKS],
            "free_mb": seen.get("free_mb"), "templates": template_list(seen)}


async def run(client, account: str, home: str, pack_id: Any, kind: str = "install") -> Dict[str, Any]:
    """Write the pack's script (or its removal) into the home and run it as
    the account's own process. One at a time for each person."""
    p = pack(pack_id)
    busy = _running(account)
    if busy is not None:
        raise PackError(409, f"The {_BY_ID[busy].name} pack is still being worked on; "
                             "wait for it to finish.")
    text = script_for(p) if kind == "install" else remove_script_for(p)
    path = posixpath.join(home, SCRIPTS_DIR, f"{p.id}-{kind}.sh")
    await client.write(account, path, text)
    opened = await client.proc("proc_open", account, {
        "kind": "pipe", "command": f"bash {shlex.quote(path)} 2>&1", "cwd": home,
        "title": f"{TITLE_PREFIX}{kind} {p.id}"})
    _JOBS[(account, p.id)] = {"proc": opened["id"], "kind": kind, "started": time.time()}
    return {"pack": p.id, "kind": kind, "script": path, "proc": opened["id"]}


async def stop(client, account: str, pack_id: Any) -> bool:
    p = pack(pack_id)
    job = _JOBS.get((account, p.id))
    if not job or job.get("ended") is not None:
        return False
    try:
        await client.proc("proc_close", account, {"id": job["proc"]})
    except Exception:  # noqa: BLE001 — gone already is stopped
        pass
    job["ended"] = time.time()
    job["exit_code"] = None
    job["tail"] = (job.get("tail") or "") + "\n== Stopped.\n"
    return True


# ── new projects ────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Template:
    id: str
    name: str
    #: The command it needs, and the pack that brings it.
    tool: str
    pack: str
    #: Run in the projects folder; {name} is the new folder's name, quoted.
    command: str


TEMPLATES: Tuple[Template, ...] = (
    Template("dotnet-console", "C# console app", "dotnet", "dotnet",
             "dotnet new console -o {name}"),
    Template("dotnet-webapi", "ASP.NET Core web API (C#)", "dotnet", "dotnet",
             "dotnet new webapi -o {name}"),
    Template("dotnet-blazor", "Blazor web app (C#, Razor)", "dotnet", "dotnet",
             "dotnet new blazor -o {name}"),
    Template("avalonia", "Avalonia desktop app (C#, XAML)", "dotnet", "dotnet",
             "dotnet new install Avalonia.Templates && dotnet new avalonia.app -o {name}"),
    Template("fsharp-console", "F# console app", "dotnet", "dotnet",
             "dotnet new console -lang F# -o {name}"),
    Template("cargo-bin", "Rust program", "cargo", "rust", "cargo new {name}"),
    Template("cargo-lib", "Rust library", "cargo", "rust", "cargo new --lib {name}"),
    Template("go-module", "Go module", "go", "go",
             "mkdir {name} && cd {name} && go mod init example.com/{name} && "
             "printf 'package main\\n\\nimport \"fmt\"\\n\\nfunc main() {\\n\\tfmt.Println(\"Hello\")\\n}\\n'"
             " > main.go"),
    Template("vite-react", "React with Vite (TypeScript)", "npm", "node",
             "npm create vite@latest {name} -- --template react-ts --no-interactive"),
    Template("vite-vue", "Vue with Vite (TypeScript)", "npm", "node",
             "npm create vite@latest {name} -- --template vue-ts --no-interactive"),
    Template("vite-svelte", "Svelte with Vite (TypeScript)", "npm", "node",
             "npm create vite@latest {name} -- --template svelte-ts --no-interactive"),
    Template("vite-vanilla", "Plain TypeScript with Vite", "npm", "node",
             "npm create vite@latest {name} -- --template vanilla-ts --no-interactive"),
    Template("python", "Python project (with .venv)", "python3", "python",
             "mkdir {name} && cd {name} && python3 -m venv .venv && "
             "printf 'def main():\\n    print(\"Hello\")\\n\\n\\nif __name__ == \"__main__\":\\n    main()\\n'"
             " > main.py"),
    Template("dart-console", "Dart console app", "dart", "dart", "dart create -t console {name}"),
    Template("swift-exe", "Swift package (program)", "swift", "swift",
             "mkdir {name} && cd {name} && swift package init --type executable"),
)
_TEMPLATES = {t.id: t for t in TEMPLATES}


def template_list(seen: Dict[str, Any]) -> List[Dict[str, Any]]:
    cmds = seen.get("commands") or {}
    return [{"id": t.id, "name": t.name, "pack": t.pack, "pack_name": _BY_ID[t.pack].name,
             "ready": t.tool in cmds} for t in TEMPLATES]


def checked_name(name: Any) -> str:
    if not isinstance(name, str) or not NAME_RE.match(name.strip()):
        raise PackError(400, "A project's name starts with a letter and holds letters, digits, "
                             "dots, dashes and underscores, up to 64.")
    return name.strip()


def create_command(template_id: Any, name: str) -> Tuple[Template, str]:
    t = _TEMPLATES.get(template_id) if isinstance(template_id, str) else None
    if t is None:
        raise PackError(404, "There is no such template.")
    return t, t.command.replace("{name}", shlex.quote(checked_name(name)))


async def create(client, account: str, home: str, template_id: Any, name: Any) -> Dict[str, Any]:
    """Make the project in `~/projects/<name>` with its language's own
    generator; the folder it made, and what the generator said."""
    t, command = create_command(template_id, name)
    name = checked_name(name)
    parent = posixpath.join(home, "projects")
    dest = posixpath.join(parent, name)
    seen = await survey(client, account)
    if t.tool not in seen["commands"]:
        raise PackError(409, f"{t.name} needs {t.tool}. Install the {_BY_ID[t.pack].name} "
                             "pack in the Languages pane first.")
    script = ('mkdir -p -- "$1" && cd -- "$1" || exit 1\n'
              'if [ -e "$2" ]; then echo "There is already a folder called $2 in your projects." >&2; exit 17; fi\n'
              'PATH="$HOME/.local/bin:$PATH"\n'
              'export DOTNET_CLI_TELEMETRY_OPTOUT=1 DOTNET_NOLOGO=1 CI=1\n' + command + "\n")
    got = await client.exec(account, "bash -lc " + shlex.quote(script) + " new "
                            + shlex.quote(parent) + " " + shlex.quote(name),
                            shell="bash", timeout_s=CREATE_TIMEOUT_S)
    said = (str(got.get("stdout") or "") + str(got.get("stderr") or ""))[-TAIL_MAX:]
    if got.get("exit_code") == 17:
        raise PackError(409, f"There is already a folder called {name} in your projects.")
    if got.get("exit_code") not in (0, None):
        raise PackError(422, f"{t.name} could not be made. The generator said:\n{said.strip()[-1500:]}")
    return {"path": dest, "template": t.id, "output": said}
