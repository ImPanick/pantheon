# SPDX-License-Identifier: AGPL-3.0-or-later
"""Format what the agent wrote, as the project formats it (`code-ide` P5, `B2324`).

After `write_file`, `edit_file` or `apply_patch` in a workspace, each file the
call wrote is run through the project's own formatter, in the person's
workstation, as OpenCode does after an edit. **Only where the project has that
formatter's config** — a `ruff.toml`, a `.prettierrc`, a `.clang-format`, a
`go.mod` — looked for from the file's folder up to the workspace, and only when
the formatter is installed there: a project that never asked for formatting is
never reformatted, and a missing formatter is not an error.

The first formatter that fits a file is the one run:

  ===============  ======================================  ==========================
  formatter        files                                   config that switches it on
  ===============  ======================================  ==========================
  ruff format      .py .pyi                                ruff.toml, .ruff.toml, or
                                                           [tool.ruff] in pyproject.toml
  black            .py .pyi                                [tool.black] in pyproject.toml
  biome            .js .jsx .ts .tsx .mjs .cjs .json        biome.json, biome.jsonc
                   .jsonc .css .graphql
  prettier         .js .jsx .ts .tsx .mjs .cjs .json .css   .prettierrc*, prettier.config.*,
                   .scss .less .html .vue .svelte .md       or "prettier" in package.json
                   .mdx .yaml .yml .graphql
  gofmt            .go                                     go.mod
  rustfmt          .rs                                     rustfmt.toml, .rustfmt.toml,
                                                           Cargo.toml
  clang-format     .c .h .cc .cpp .cxx .hpp .hh .m .mm     .clang-format, _clang-format
                   .proto .java
  shfmt            .sh .bash                               .editorconfig
  mix format       .ex .exs .heex                          .formatter.exs
  zig fmt          .zig .zon                               build.zig
  dart format      .dart                                   pubspec.yaml
  terraform fmt    .tf .tfvars                             .terraform.lock.hcl
  ===============  ======================================  ==========================

A project's own `node_modules/.bin` copy of prettier or biome is preferred to
one on the PATH. The tool's result says which files were formatted, so the
model knows the file on disk is not byte for byte what it wrote; the
checkpoint after the call records the formatted file, so the review pane shows
what is really there. A formatter that fails leaves the file as written and
says so in one line.
"""
from __future__ import annotations

import logging
import shlex
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

#: How long one call's formatting may take, all files together.
TIMEOUT_S = 30
#: The most files formatted after one call.
FILES_MAX = 40

# `$1` is the workspace; each argument after it is a file, written from / (so
# none can be read as an option, and no `--` is needed by tools that lack it). A line per file:
# `ok\t<formatter>\t<file>`, `failed\t<formatter>\t<file>\t<first line of
# its error>`, or nothing where no formatter fits.
SCRIPT = r'''
root=$1; shift
up() {  # up <file> <marker>...: a marker in the file's folder or one above it, to the root
  f=$1; shift; d=$(dirname -- "$f")
  while :; do
    for m in "$@"; do [ -e "$d/$m" ] && { found="$d/$m"; return 0; }; done
    [ "$d" = "$root" ] || [ "$d" = / ] || [ "$d" = . ] && return 1
    d=$(dirname -- "$d")
  done
}
upgrep() {  # upgrep <file> <name> <pattern>: a <name> above the file holding <pattern>
  f=$1; d=$(dirname -- "$f")
  while :; do
    [ -f "$d/$2" ] && grep -q -- "$3" "$d/$2" 2>/dev/null && { found="$d/$2"; return 0; }
    [ "$d" = "$root" ] || [ "$d" = / ] || [ "$d" = . ] && return 1
    d=$(dirname -- "$d")
  done
}
bin() {  # bin <name>: the project's node_modules copy, else the PATH's
  if up "$f" "node_modules/.bin/$1"; then printf '%s' "$found"; return 0; fi
  command -v "$1" 2>/dev/null
}
run() {  # run <label> <command...>
  label=$1; shift
  if out=$("$@" 2>&1); then printf 'ok\t%s\t%s\n' "$label" "$f"
  else printf 'failed\t%s\t%s\t%s\n' "$label" "$f" "$(printf '%s' "$out" | head -n 1 | tr '\t' ' ')"; fi
}
for f in "$@"; do
  [ -f "$f" ] || continue
  case "$f" in
    *.py|*.pyi)
      if (up "$f" ruff.toml .ruff.toml || upgrep "$f" pyproject.toml '^\[tool\.ruff') && command -v ruff >/dev/null; then run ruff ruff format -q "$f"
      elif upgrep "$f" pyproject.toml '^\[tool\.black' && command -v black >/dev/null; then run black black -q "$f"; fi ;;
    *.js|*.jsx|*.ts|*.tsx|*.mjs|*.cjs|*.json|*.jsonc|*.css|*.scss|*.less|*.html|*.vue|*.svelte|*.md|*.mdx|*.yaml|*.yml|*.graphql)
      if up "$f" biome.json biome.jsonc && b=$(bin biome) && [ -n "$b" ]; then
        case "$f" in *.scss|*.less|*.html|*.vue|*.svelte|*.md|*.mdx|*.yaml|*.yml) ;; *) run biome "$b" format --write "$f" ;; esac
      elif (up "$f" .prettierrc .prettierrc.json .prettierrc.yaml .prettierrc.yml .prettierrc.json5 .prettierrc.js .prettierrc.cjs .prettierrc.mjs .prettierrc.toml prettier.config.js prettier.config.cjs prettier.config.mjs prettier.config.ts || upgrep "$f" package.json '"prettier"[[:space:]]*:') && b=$(bin prettier) && [ -n "$b" ]; then
        run prettier "$b" --write "$f"; fi ;;
    *.go) up "$f" go.mod && command -v gofmt >/dev/null && run gofmt gofmt -w "$f" ;;
    *.rs)
      if up "$f" rustfmt.toml .rustfmt.toml Cargo.toml && command -v rustfmt >/dev/null; then
        ed=2021  # rustfmt alone reads 2015; the crate's own edition where it says one
        if upgrep "$f" Cargo.toml '^edition'; then
          e=$(sed -n 's/^edition *= *"\([0-9]*\)".*/\1/p' "$found" | head -n 1); [ -n "$e" ] && ed=$e
        fi
        run rustfmt rustfmt --edition "$ed" "$f"
      fi ;;
    *.c|*.h|*.cc|*.cpp|*.cxx|*.hpp|*.hh|*.m|*.mm|*.proto|*.java)
      up "$f" .clang-format _clang-format && command -v clang-format >/dev/null && run clang-format clang-format -i "$f" ;;
    *.sh|*.bash) up "$f" .editorconfig && command -v shfmt >/dev/null && run shfmt shfmt -w "$f" ;;
    *.ex|*.exs|*.heex) up "$f" .formatter.exs && command -v mix >/dev/null && run "mix format" sh -c 'cd "$1" && mix format "$2"' mix "$(dirname -- "$found")" "$f" ;;
    *.zig|*.zon) up "$f" build.zig && command -v zig >/dev/null && run "zig fmt" zig fmt "$f" ;;
    *.dart) up "$f" pubspec.yaml && command -v dart >/dev/null && run "dart format" dart format "$f" ;;
    *.tf|*.tfvars) up "$f" .terraform.lock.hcl && command -v terraform >/dev/null && run "terraform fmt" terraform fmt "$f" ;;
  esac
done
'''


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


async def format_written(client, account: str, workspace: str, paths: List[str]
                         ) -> Optional[Dict[str, List]]:
    """Run the project's formatters on `paths` (those inside `workspace`):
    `{"formatted": [(formatter, path)], "failed": [(formatter, path, why)]}`,
    or None when nothing ran. Never raises."""
    files = list(dict.fromkeys(p for p in paths if p and _within(p, workspace)))[:FILES_MAX]
    if not files:
        return None
    command = ("set -- " + " ".join(shlex.quote(a) for a in [workspace, *files]) + "\n" + SCRIPT)
    try:
        got = await client.exec(account, command, shell="bash", cwd=workspace, timeout_s=TIMEOUT_S)
    except Exception as e:  # noqa: BLE001 — formatting is a nicety; the write stands
        logger.warning("formatting after an edit did not run: %s", type(e).__name__)
        return None
    done: List = []
    failed: List = []
    for line in str(got.get("stdout") or "").splitlines():
        f = line.split("\t")
        if len(f) >= 3 and f[0] == "ok":
            done.append((f[1], f[2]))
        elif len(f) >= 3 and f[0] == "failed":
            failed.append((f[1], f[2], (f[3] if len(f) > 3 else "").strip()[:200]))
    if not done and not failed:
        return None
    return {"formatted": done, "failed": failed}


def note(outcome: Optional[Dict[str, List]]) -> Optional[str]:
    """The sentence the tool result carries, or None."""
    if not outcome:
        return None
    parts = []
    if outcome["formatted"]:
        parts.append("Formatted as the project formats it, so the file on disk may differ from "
                     "what was written: " + ", ".join(f"{p} ({how})" for how, p in outcome["formatted"]) + ".")
    for how, p, why in outcome["failed"]:
        parts.append(f"{how} could not format {p}, which is left as written" + (f": {why}" if why else "") + ".")
    return " ".join(parts)
