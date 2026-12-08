# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P29 (`B2447`): stale build and test output in a project, found,
shown, and removed only on the person's say.

The owner, 2026-12-07: "optional clean-ups for stale files inside a project
folder from various test runs etc... Like Npm builds npx builds etc.. these
can results in THOUSANDS of additional files that are completely not needed
and re-added every rebuild."

`scan` lists the folders a build, a test run or a package manager makes again
on its own (`dist`, `coverage`, `__pycache__`, `node_modules` and the like),
each with its file count and size. Nothing is removed by a scan. `remove`
takes the paths the person ticked, scans again, and removes only those that
are still on the fresh list, so a path that was never offered, or that became
tracked meanwhile, is refused rather than removed.

What is never offered: anything git tracks, a folder that holds a tracked
file, anything reached through a symlink, and, in a git repository, a build
folder git does not ignore. Outside git a build folder is offered only beside
the manifest that makes it (`dist` beside `package.json` or `pyproject.toml`,
`target` beside `Cargo.toml`), so a folder the person named `build` by hand
is left alone. `node_modules` is offered but not ticked, because it comes
back only with an install.
"""
from __future__ import annotations

import posixpath
import shlex
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional

# Caches a tool remakes on its next run, wherever they are.
CACHES = frozenset({
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".parcel-cache",
    ".turbo", ".vite", ".nyc_output", ".svelte-kit",
})
# Build and test output, with the manifests that make it.
_NODE = ("package.json",)
_PY = ("pyproject.toml", "setup.py", "setup.cfg")
BUILDS: Dict[str, tuple] = {
    "dist": _NODE + _PY, "build": _NODE + _PY, "out": _NODE, ".next": _NODE,
    ".nuxt": _NODE, ".output": _NODE, ".angular": _NODE, "coverage": _NODE + _PY,
    "storybook-static": _NODE, "playwright-report": _NODE, "test-results": _NODE,
    ".docusaurus": _NODE, "htmlcov": _PY, ".tox": _PY, "target": ("Cargo.toml",),
}
# Dependencies: offered, never ticked by default.
DEPS: Dict[str, tuple] = {"node_modules": _NODE}

NAMES = sorted(CACHES | set(BUILDS) | set(DEPS))
MANIFESTS = sorted({m for v in list(BUILDS.values()) + list(DEPS.values()) for m in v})
SCAN_TIMEOUT_S = 90
REMOVE_TIMEOUT_S = 300
_SEP = "\x1f"


class CleanupError(Exception):
    pass


@dataclass
class Item:
    path: str
    kind: str        # "cache", "build" or "deps"
    files: int
    kb: int
    ticked: bool

    def as_dict(self) -> Dict:
        return {"path": self.path, "kind": self.kind, "files": self.files,
                "bytes": self.kb * 1024, "ticked": self.ticked}


def scan_script() -> str:
    """The bash the workstation runs in the project's folder: one record per
    candidate folder, `path US files US kb US tracked US ignored US git US
    manifests`, NUL-terminated. Candidates are pruned, so nothing inside one
    is walked twice; `.git` is skipped; find never follows a symlink."""
    names = " -o ".join(f"-name {shlex.quote(n)}" for n in NAMES)
    manifests = " ".join(shlex.quote(m) for m in MANIFESTS)
    return (
        "set -u; g=0; git rev-parse --is-inside-work-tree >/dev/null 2>&1 && g=1\n"
        f"find . -xdev -name .git -prune -o -type d \\( {names} \\) -print0 -prune 2>/dev/null |\n"
        "while IFS= read -r -d '' d; do\n"
        "  f=$(find \"$d\" -type f 2>/dev/null | wc -l)\n"
        "  k=$(du -sk \"$d\" 2>/dev/null | cut -f1)\n"
        "  t=0; i=0\n"
        "  if [ $g = 1 ]; then\n"
        "    [ -n \"$(git ls-files -- \"$d\" 2>/dev/null | head -n1)\" ] && t=1\n"
        "    git check-ignore -q -- \"$d\" 2>/dev/null && i=1\n"
        "  fi\n"
        "  p=$(dirname \"$d\"); m=''\n"
        f"  for x in {manifests}; do [ -f \"$p/$x\" ] && m=\"$m$x,\"; done\n"
        f"  printf '%s{_SEP}%s{_SEP}%s{_SEP}%s{_SEP}%s{_SEP}%s{_SEP}%s\\0' \"$f\" \"${{k:-0}}\" \"$t\" \"$i\" \"$g\" \"$m\" \"$d\"\n"
        "done\n"
    )


def _rel(raw: str) -> Optional[str]:
    p = posixpath.normpath(raw.strip())
    if p.startswith("./"):
        p = p[2:]
    if not p or p in (".", "..") or p.startswith("/") or p.startswith("../") or "/../" in f"/{p}/":
        return None
    return p


def classify(path: str, *, tracked: bool, ignored: bool, in_git: bool,
             manifests: Iterable[str], files: int = 0, kb: int = 0) -> Optional[Item]:
    """The candidate as an `Item`, or None when it must not be offered."""
    rel = _rel(path)
    if rel is None or tracked:
        return None
    name = posixpath.basename(rel)
    have = set(manifests)
    if name in CACHES:
        kind = "cache"
    elif name in BUILDS:
        kind = "build"
        if in_git and not ignored:
            return None
        if not in_git and not have.intersection(BUILDS[name]):
            return None
    elif name in DEPS:
        kind = "deps"
        if not have.intersection(DEPS[name]) or (in_git and not ignored):
            return None
    else:
        return None
    return Item(rel, kind, max(0, int(files)), max(0, int(kb)), kind != "deps")


def parse(out: str) -> List[Item]:
    items: List[Item] = []
    for rec in out.split("\0"):
        parts = rec.split(_SEP, 6)
        if len(parts) != 7:
            continue
        files, kb, t, i, g, m, path = parts
        try:
            item = classify(path, tracked=t == "1", ignored=i == "1", in_git=g == "1",
                            manifests=[x for x in m.split(",") if x],
                            files=int(files or 0), kb=int(kb or 0))
        except ValueError:
            continue
        if item:
            items.append(item)
    items.sort(key=lambda x: (-x.kb, x.path))
    return items


async def scan(client, account: str, root: str) -> Dict:
    got = await client.exec(account, scan_script(), shell="bash", cwd=root, timeout_s=SCAN_TIMEOUT_S)
    items = parse(str(got.get("stdout") or ""))
    return {"items": [x.as_dict() for x in items],
            "files": sum(x.files for x in items), "bytes": sum(x.kb for x in items) * 1024}


async def remove(client, account: str, root: str, paths: List[str]) -> Dict:
    """Remove `paths` that a fresh scan still offers; the rest are refused."""
    wanted = [p for p in (_rel(str(x)) for x in paths or []) if p]
    if not wanted:
        raise CleanupError("Tick at least one folder to remove.")
    fresh = {x["path"]: x for x in (await scan(client, account, root))["items"]}
    ok = [p for p in dict.fromkeys(wanted) if p in fresh]
    refused = [p for p in dict.fromkeys(wanted) if p not in fresh]
    if ok:
        command = "rm -rf -- " + " ".join(shlex.quote("./" + p) for p in ok)
        got = await client.exec(account, command, shell="bash", cwd=root, timeout_s=REMOVE_TIMEOUT_S)
        if got.get("exit_code") not in (0, None):
            raise CleanupError(str(got.get("stderr") or "The workstation could not remove them.").strip()[:400])
    return {"removed": ok, "refused": refused,
            "files": sum(fresh[p]["files"] for p in ok), "bytes": sum(fresh[p]["bytes"] for p in ok)}
