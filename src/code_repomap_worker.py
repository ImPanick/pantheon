#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The repo map's worker (`code-ide` P6, `B2326`), run in the person's
workstation as the person: `python3 -I -` with this file on stdin and its
input as one JSON argument (`src/code_repomap.py` sends it).

It does what Aider's repo map does, with the standard library only, so it runs
in any workstation image: every source file's definitions (functions,
classes, types, methods) and the names it uses; a graph where a file that uses
a name points at the files that define it; PageRank over that graph, leaning
towards the files the chat has read or written; and the best-ranked
definitions written out, file by file, until the budget is spent. The model
then knows where the project's important names live without reading it.

Each file's scan is cached under `~/.cache/pantheon/repomap`, keyed by its
size and modification time, so a turn rescans only what changed.

Input: `{"root": "/abs/project", "focus": ["rel/path.py", ...], "budget": 4000}`.
Output (one JSON line): `{"text", "files", "symbols", "scanned", "cached", "ms"}`.
Never imported by Pantheon; `tests/` import it to check it.
"""
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import time
from collections import Counter, defaultdict

VERSION = 2
MAX_FILES = 4000
MAX_BYTES = 400_000
MAX_IDENTS = 3000
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "env", "dist", "build", "target",
             ".next", ".nuxt", ".cache", ".tox", ".mypy_cache", ".pytest_cache", "vendor", "out",
             "coverage", ".gradle", ".idea", ".vscode", "bin", "obj", ".terraform", ".svelte-kit"}

FAMILY = {
    ".py": "py", ".pyi": "py",
    ".js": "js", ".jsx": "js", ".mjs": "js", ".cjs": "js", ".ts": "js", ".tsx": "js", ".mts": "js",
    ".cts": "js", ".vue": "js", ".svelte": "js",
    ".go": "go", ".rs": "rs",
    ".c": "c", ".h": "c", ".cc": "c", ".cpp": "c", ".cxx": "c", ".hpp": "c", ".hh": "c", ".hxx": "c",
    ".java": "jvm", ".kt": "jvm", ".kts": "jvm", ".scala": "jvm", ".cs": "jvm", ".swift": "jvm",
    ".rb": "rb", ".php": "php", ".lua": "lua", ".ex": "ex", ".exs": "ex", ".zig": "zig",
    ".sh": "sh", ".bash": "sh", ".dart": "jvm",
}

_KEYWORDS = {"import", "require", "super", "constructor", "if", "for", "while", "switch", "catch", "return", "function", "else", "new", "typeof",
             "await", "sizeof", "elif", "with", "match", "case", "do", "try", "throw", "delete"}

DEFS = {
    "py": [r"^\s*(?:async\s+)?def\s+([A-Za-z_]\w*)\s*\(", r"^\s*class\s+([A-Za-z_]\w*)\s*[:(]",
           r"^([A-Z][A-Z0-9_]{2,})\s*(?::[^=]*)?=(?!=)"],
    "js": [r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)",
           r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)",
           r"^\s*(?:export\s+)?(?:declare\s+)?(?:interface|type|enum)\s+([A-Za-z_$][\w$]*)",
           r"^(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*(?:async\s*)?"
           r"(?:function\b|\([^)]*\)\s*(?::[^=]+)?=>|[A-Za-z_$][\w$]*\s*=>)",
           r"^\s+(?:static\s+|async\s+|public\s+|private\s+|protected\s+|readonly\s+|get\s+|set\s+)*"
           r"(#?[A-Za-z_$][\w$]*)\s*\([^()]*\)\s*(?::[^{;()]+)?\{\s*$"],
    "go": [r"^func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)", r"^type\s+([A-Za-z_]\w*)",
           r"^\s+([A-Z]\w*)\s+(?:struct|interface)\b"],
    "rs": [r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(?:unsafe\s+)?(?:const\s+)?fn\s+([A-Za-z_]\w*)",
           r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:struct|enum|trait|type|union|mod)\s+([A-Za-z_]\w*)",
           r"^\s*macro_rules!\s*([A-Za-z_]\w*)"],
    "c": [r"^\s*(?:typedef\s+)?(?:struct|class|enum|union|namespace)\s+([A-Za-z_]\w*)\s*(?:[:{]|$)",
          r"^(?!\s)(?:[\w:*&<>,\s]+?[\s*&])([A-Za-z_]\w*(?:::~?[A-Za-z_]\w*)?)\s*\([^;]*$",
          r"^#define\s+([A-Za-z_]\w*)"],
    "jvm": [r"^\s*(?:[\w@]+\s+)*(?:class|interface|enum|record|object|struct|protocol|trait)\s+([A-Za-z_]\w*)",
            r"^\s*(?:[\w@]+\s+)*fun\s+(?:<[^>]*>\s*)?(?:[\w.]+\.)?([A-Za-z_]\w*)",
            r"^\s*(?:(?:public|private|protected|internal|static|final|abstract|override|virtual|async|"
            r"synchronized|func)\s+)+[\w<>\[\],.? ]*?\b([A-Za-z_]\w*)\s*\("],
    "rb": [r"^\s*def\s+(?:self\.)?([A-Za-z_]\w*[?!=]?)", r"^\s*(?:class|module)\s+([A-Z]\w*)"],
    "php": [r"^\s*(?:(?:public|private|protected|static|abstract|final)\s+)*function\s+&?([A-Za-z_]\w*)",
            r"^\s*(?:abstract\s+|final\s+)?(?:class|interface|trait|enum)\s+([A-Za-z_]\w*)"],
    "lua": [r"^\s*(?:local\s+)?function\s+([\w.:]*?)([A-Za-z_]\w*)\s*\("],
    "ex": [r"^\s*defmodule\s+([\w.]+)", r"^\s*defp?\s+([a-z_]\w*[?!]?)"],
    "zig": [r"^\s*(?:pub\s+)?fn\s+([A-Za-z_]\w*)", r"^\s*(?:pub\s+)?const\s+([A-Z]\w*)\s*=\s*(?:struct|enum|union)"],
    "sh": [r"^\s*(?:function\s+)?([A-Za-z_][\w-]*)\s*\(\)\s*\{?"],
}
_COMPILED = {k: [re.compile(p) for p in v] for k, v in DEFS.items()}
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")


def family_of(path):
    base = os.path.basename(path)
    _, ext = os.path.splitext(base)
    return FAMILY.get(ext.lower())


def list_files(root):
    """The project's source files, relative, as git sees them (ignored files
    left out) or by walking the folder when it is not a repository."""
    files = []
    try:
        out = subprocess.run(["git", "-c", "core.quotepath=off", "-c", "core.fsmonitor=false",
                              "ls-files", "-co", "--exclude-standard", "-z"],
                             cwd=root, capture_output=True, timeout=20)
        if out.returncode == 0:
            files = [p for p in out.stdout.decode("utf-8", "replace").split("\0") if p]
    except (OSError, subprocess.SubprocessError):
        files = []
    if not files:
        for here, dirs, names in os.walk(root):
            dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith("."))
            for n in names:
                files.append(os.path.relpath(os.path.join(here, n), root))
            if len(files) > MAX_FILES * 4:
                break
    picked = [f for f in files if family_of(f)
              and not any(part in SKIP_DIRS for part in f.split("/")[:-1])
              and not f.endswith((".min.js", ".bundle.js", ".d.ts"))]
    picked.sort(key=lambda f: (f.count("/"), f))
    return picked[:MAX_FILES]


def scan(text, family):
    """`(defs, refs)`: each definition as `[name, line, text]`, and how often
    each name of three letters or more is used."""
    defs = []
    pats = _COMPILED.get(family, [])
    for i, line in enumerate(text.split("\n")):
        if len(line) > 400 or not line.strip():
            continue
        for p in pats:
            m = p.search(line)
            if m:
                name = m.group(m.lastindex or 1)
                shown = line.rstrip().expandtabs(4)
                if name and name not in _KEYWORDS and shown.strip():
                    defs.append([name, i + 1, shown[:160]])
                break
    refs = Counter(_IDENT.findall(text))
    for name, _line, _t in defs:
        refs[name] -= 1          # the definition itself is not a use
    refs = {k: v for k, v in refs.most_common(MAX_IDENTS) if v > 0}
    return defs, refs


def _cache_path(root):
    base = os.path.join(os.path.expanduser("~"), ".cache", "pantheon", "repomap")
    return os.path.join(base, hashlib.sha1(root.encode("utf-8")).hexdigest()[:20] + ".json")


def load_scans(root, files):
    """Each file's scan, from the cache where its size and time still match."""
    path = _cache_path(root)
    try:
        with open(path, encoding="utf-8") as f:
            old = json.load(f)
        if old.get("version") != VERSION:
            old = {}
    except (OSError, ValueError):
        old = {}
    before = old.get("files") or {}
    now, scanned, cached = {}, 0, 0
    for rel in files:
        full = os.path.join(root, rel)
        try:
            st = os.stat(full)
        except OSError:
            continue
        if st.st_size > MAX_BYTES or not os.path.isfile(full):
            continue
        key = [st.st_size, int(st.st_mtime_ns)]
        hit = before.get(rel)
        if hit and hit.get("key") == key:
            now[rel] = hit
            cached += 1
            continue
        try:
            with open(full, "rb") as f:
                raw = f.read(MAX_BYTES + 1)
        except OSError:
            continue
        if b"\0" in raw[:8000]:
            continue
        defs, refs = scan(raw.decode("utf-8", "replace"), family_of(rel))
        now[rel] = {"key": key, "defs": defs, "refs": refs}
        scanned += 1
    if scanned or len(now) != len(before):
        try:
            os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
            tmp = f"{path}.{os.getpid()}"
            with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
                json.dump({"version": VERSION, "root": root, "files": now}, f)
            os.replace(tmp, path)
        except OSError:
            pass                 # a cache that cannot be written only costs the next turn a rescan
    return now, scanned, cached


def _weight(name, defined_in, rel):
    w = 1.0
    if len(name) >= 8 and ("_" in name.strip("_") or re.search(r"[a-z][A-Z]", name)):
        w *= 10
    if name.startswith("_") or len(name) < 5:
        w *= 0.1
    if defined_in > 3:
        w *= 0.1
    return w


def _is_test(rel):
    parts = rel.split("/")
    base = parts[-1]
    return (any(p in ("test", "tests", "__tests__", "spec", "specs", "testdata", "fixtures") for p in parts[:-1])
            or base.startswith("test_") or ".test." in base or ".spec." in base or base.endswith("_test.go"))


def rank(scans, focus):
    """`(file_rank, def_rank)`: PageRank over the files, personalised to
    `focus`, and each definition's share of the rank of the files that use it.
    A name defined in more than twelve files, or used in more than a quarter
    of them, says nothing about where to look and is left out."""
    defined = defaultdict(set)
    for rel, s in scans.items():
        for name, _line, _t in s["defs"]:
            defined[name].add(rel)
    used_in = Counter()
    for s in scans.values():
        used_in.update(k for k in s["refs"] if k in defined)
    common = max(8, len(scans) // 4)
    names = {n: homes for n, homes in defined.items() if len(homes) <= 12 and used_in[n] <= common}
    nodes = list(scans)
    index = {n: i for i, n in enumerate(nodes)}
    tests = [_is_test(n) for n in nodes]
    edges = defaultdict(float)          # (src, dst) -> weight
    via = defaultdict(float)            # (src, dst, name) -> weight
    for src, s in scans.items():
        si = index[src]
        for name, n in s["refs"].items():
            homes = names.get(name)
            if not homes:
                continue
            w = _weight(name, len(homes), src) * math.sqrt(n)
            if tests[si]:
                w *= 0.3                # a test using a name says less than the code using it
            for dst in homes:
                if dst == src:
                    continue
                di = index[dst]
                edges[(si, di)] += w
                via[(si, di, name)] += w
    focus = {f for f in focus if f in index}
    p = [(100.0 if n in focus else (0.2 if tests[i] else 1.0)) for i, n in enumerate(nodes)]
    total = sum(p) or 1.0
    p = [v / total for v in p]
    out_w = [0.0] * len(nodes)
    for (si, _di), w in edges.items():
        out_w[si] += w
    flow = [(si, di, w / out_w[si]) for (si, di), w in edges.items()]
    r = list(p)
    d = 0.85
    for _ in range(25):
        dangling = sum(r[i] for i in range(len(nodes)) if out_w[i] == 0)
        nxt = [(1 - d) * p[i] + d * dangling * p[i] for i in range(len(nodes))]
        for si, di, f in flow:
            nxt[di] += d * r[si] * f
        r = nxt
    def_rank = defaultdict(float)
    for (si, di, name), w in via.items():
        def_rank[(nodes[di], name)] += r[si] * w / out_w[si] * (0.2 if tests[di] else 1.0)
    return {n: r[i] for i, n in enumerate(nodes)}, def_rank


def render(scans, file_rank, def_rank, budget):
    """The map as text, best definitions first, written file by file."""
    order = sorted(def_rank.items(), key=lambda kv: -kv[1])
    chosen = defaultdict(set)
    used = 0
    for (rel, name), _score in order:
        lines = [d for d in scans[rel]["defs"] if d[0] == name]
        if not lines:
            continue
        cost = sum(len(t) + 8 for _n, _l, t in lines[:3]) + (0 if rel in chosen else len(rel) + 2)
        if used + cost > budget:
            if used > budget * 0.9:
                break
            continue
        chosen[rel].update((n, ln, t) for n, ln, t in lines[:3])
        used += cost
    # Files no one points at still show by name while room remains (the
    # project's shape), ranked as PageRank put them.
    files = sorted(chosen, key=lambda f: -file_rank.get(f, 0))
    out = []
    for rel in files:
        out.append(f"{rel}:")
        for _n, ln, t in sorted(chosen[rel], key=lambda x: x[1]):
            out.append(f"{ln:>5}│ {t}")
    rest = [f for f in sorted(scans, key=lambda f: -file_rank.get(f, 0)) if f not in chosen]
    tail = []
    for rel in rest:
        if used + len(rel) + 1 > budget:
            break
        tail.append(rel)
        used += len(rel) + 1
    if tail:
        out.append("Other files: " + ", ".join(tail))
    return "\n".join(out), sum(len(v) for v in chosen.values())


def main():
    t0 = time.monotonic()
    args = json.loads(sys.argv[1] if len(sys.argv) > 1 else "{}")
    root = os.path.realpath(str(args.get("root") or "."))
    budget = max(500, min(int(args.get("budget") or 4000), 40_000))
    focus = [str(f) for f in (args.get("focus") or [])][:40]
    files = list_files(root)
    scans, scanned, cached = load_scans(root, files)
    if not scans:
        text, symbols = "", 0
    else:
        file_rank, def_rank = rank(scans, focus)
        text, symbols = render(scans, file_rank, def_rank, budget)
    print(json.dumps({"text": text, "files": len(scans), "symbols": symbols, "scanned": scanned,
                      "cached": cached, "ms": int((time.monotonic() - t0) * 1000)}))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001 — the turn goes on without a map; say why on stderr
        sys.stderr.write(f"repo map: {type(e).__name__}: {e}\n")
        sys.exit(1)
