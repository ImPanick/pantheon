#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every third-party file we ship is attributed, and the summary still matches.

OpenMoji was the reason this exists. Its artwork was served through `/api/emoji/`
since before the fork -- CC BY-SA 4.0, credited in no file in the repository --
and it survived a fork, a licence audit and several weeks of work because nothing
ever compared what is *on disk* against what CREDITS.md *says*. A person found it
by accident while removing a CDN fetch for an unrelated reason.

That is not a mistake you fix once. The next vendored asset will arrive the same
way: as a byte-for-byte copy dropped into `static/` to remove a network call, in
a commit whose message is about the network call. So the inventory below is an
ALLOWLIST, and an unlisted file is a failure. Adding a vendored asset means
adding its licence here, which means having read it.

    python3 .pantheon/check-licences.py          # report
    python3 .pantheon/check-licences.py --quiet  # findings only

Nine rules, each one a way attribution has actually rotted somewhere:

  1. No undeclared file under a vendored root.        (OpenMoji, 2026-09-01)
  2. Every declared licence text exists in licenses/.
  3. Every declared licence text is linked from CREDITS.md -- a file nobody
     links is a file nobody reads.
  4. No orphan text in licenses/ that no entry claims.
  5. Every licenses/ link in CREDITS.md, NOTICE and README.md resolves.
  6. Every copyleft entry is named in the "Licence scope" section. That section
     summarises the obligations of the default install; a summary that omits one
     is worse than no summary, because it is read instead of the detail.
  7. Every package inside a shipped bundle is declared -- and both the list of
     bundles and their contents are read out of the tree, not out of a comment.
     (P0-21b, 2026-09-07: the html2pdf sidecar named four of fifteen and the
     other eleven had no notice anywhere. Deriving the bundle list rather than
     writing one down is what then found B46, three Microsoft `vscode-*`
     packages inside mermaid.min.js that nobody knew were there.)
  8. Every vendored script says HOW its contents are known, and the answer is
     checked. (B339, 2026-09-17: rule 7 had exactly one way of seeing inside a
     bundle -- `node_modules/` paths -- so a bundler that does not leave them
     made a bundle indistinguishable from a single-package file, and
     `dijkstrajs` shipped inside `qrcode.min.js` undeclared for as long as that
     file existed. There is no default: a vendored script whose entry does not
     say which answer applies fails, which is what stops the next esbuild,
     rollup or Vite artifact from arriving the same way.)
  9. The range CREDITS.md prints for each npm package is the one package.json
     declares, and every declared package has a row. (B623, 2026-09-18: the
     `^0.6.1` -> `^0.7.6` bump had to change both by hand.)

CONTENTS: how a vendored script's contents are known (rule 8). Four answers,
each one checkable against the bytes rather than taken on trust:

  "derived"  module paths survive in the shipped bytes -- webpack's
             `node_modules/<pkg>/`, pnpm's store layout. The claim FAILS if
             derivation finds fewer than `_BUNDLE_THRESHOLD` packages, which is
             the alarm B339 is about: a bundler that stopped leaving paths made
             a bundle look like a plain file and nothing noticed.
  "esbuild"  esbuild strips module paths but emits a `Bundled license
             information:` block naming each module it took a legal comment
             from. That block IS a record the build produced, so it is read the
             same way -- derived, not declared.
  "sidecar"  the bundler wrote the notices to a separate file and left
             `For license information please see <name>` in the bytes. The
             pointer is derived from the file; every notice block in the
             sidecar then has to be claimed by an Entry.
  "single"   upstream's own artifact for one package. Derivation must find
             nothing, AND every legal comment in the file must be claimed by
             some Entry -- a "this is just one library" claim is false the
             moment the file carries somebody else's notice.
  "build"    we built it, so the packages come from a build record under
             `.pantheon/vendored-builds/`. An absent, empty or unparseable
             record fails; a package in it with no Entry fails. This is the
             answer `qrcode.min.js` would have had to give.

Scope (Law 5, so the pass means something): files tracked by git under
static/lib/, static/fonts/, static/icons/ and library/. Python and JavaScript
package dependencies are NOT in scope -- they are declared in requirements*.txt
and package.json, resolved by a package manager, and their licences travel with
the wheels. This checks what THIS repository copies into itself -- and, rule 9,
the one thing CREDITS.md says about an npm package that package.json also says.
"""
import fnmatch
import json
import pathlib
import re
import signal
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT / ".pantheon") not in sys.path:
    sys.path.insert(0, str(ROOT / ".pantheon"))
from ledger.source import tracked_files  # noqa: E402  (`B571`)

# Roots scanned for undeclared files. A vendored asset that lands anywhere else
# is out of scope here and stays that way until someone adds its root.
ROOTS = ("static/lib/", "static/fonts/", "static/icons/", "library/")

# `node_modules/<package>/`, with the scoped form. Anchored on the separator so
# a bare mention of a package name in a string is not mistaken for a module
# path — the point is what the bundler recorded, not what the code talks about.
_MODULE_PATH = re.compile(r'node_modules/((?:@[^/"\\]+/)?[^/"\\]+)/')

# pnpm's store layout is `node_modules/.pnpm/<pkg>@<ver>/node_modules/<pkg>/`,
# so the naive match reports a package called `.pnpm`. Mermaid is built with
# pnpm and that is how a real bundle first looked like it shipped a package
# nobody could find on npm.
_NOT_A_PACKAGE = {".pnpm", ".bin", ".cache", ".store"}

# Suffixes worth reading. A `.woff2` will never carry a module path and reading
# 28 fonts as text on every CI run buys nothing.
_BUNDLE_SUFFIXES = {".js", ".mjs", ".cjs", ".css"}

# How many distinct packages make a file a bundle rather than a file that
# happens to mention `node_modules` once in a comment.
_BUNDLE_THRESHOLD = 3

# `B2219`. One comment per module, as Vite/rolldown write them: `//#region
# src/file/x.ts` up to docx 9.7.1, `// src/file/x.ts` from 9.16.0, and the
# same for `node_modules/<pkg>/...`. Counted for a file declared `derived`: a
# bundle that still marks its modules is one whose package list can still be
# read, however few packages it took. docx 9.16.0 marks 368 modules and takes
# two packages (`fflate`, `nanoid`), which the package count alone read as "the
# bundler changed and nothing can see inside".
_MODULE_MARKER = re.compile(
    r"^[ \t]*//(?:#region)?[ \t]+\S+\.(?:[cm]?[jt]sx?|json)[ \t]*$", re.M)


# `B339`. Rule 8's vocabulary. Kept as constants rather than bare strings so a
# typo in an entry is an AttributeError at import rather than a file that
# quietly matches no branch and is never checked.
CONTENTS_DERIVED = "derived"
CONTENTS_ESBUILD = "esbuild"
CONTENTS_SIDECAR = "sidecar"
CONTENTS_SINGLE = "single"
CONTENTS_BUILD = "build"
CONTENTS_ANSWERS = frozenset({
    CONTENTS_DERIVED, CONTENTS_ESBUILD, CONTENTS_SIDECAR, CONTENTS_SINGLE,
    CONTENTS_BUILD,
})

# Scripts only. A `.woff2` carries no packages and a stylesheet does not bundle
# npm modules in the sense attribution cares about; `katex.min.css` and
# `swagger-ui.css` are covered by the entry that covers the library.
_SCRIPT_SUFFIXES = {".js", ".mjs", ".cjs"}

# Where a self-built vendored artifact records what went into it. `B337` put
# the *command* in `check-vendored-versions.py`; this is the other half, the
# inputs, and it lives in a file both checkers can read without importing each
# other (`check-vendored-versions.py` imports this module, so the dependency
# cannot go the other way).
BUILD_RECORDS = ROOT / ".pantheon" / "vendored-builds"

# A legal comment, as every minifier defines one: `/*! ... */`, or a block
# carrying `@license` or `@preserve`. Terser's `comments: "some"` keeps exactly
# these, which is why they survive minification when everything else does not.
_COMMENT = re.compile(r"/\*.*?\*/", re.S)

# esbuild's own record of what it bundled. It strips `node_modules/` paths but
# appends
#
#     /*! Bundled license information:
#
#       lodash-es/lodash.js:
#         (** @license Lodash ... *)
#     */
#
# naming every module it lifted a legal comment from. `B339` is that this is a
# record produced by the build and rule 7 could not read it.
_ESBUILD_HEADER = "Bundled license information:"
_ESBUILD_MODULE = re.compile(
    r"^\s+((?:@[\w.-]+/)?[\w.-]+)/\S*:\s*$", re.M)

# webpack points at its extracted sidecar from inside the bundle, so which
# sidecar belongs to which file is derived rather than listed.
_SIDECAR_POINTER = re.compile(
    r"For license information please see ([\w.+-]+\.(?:txt|LICENSE\.txt))")


def legal_comments(text):
    """Every legal comment in a blob, as a minifier defines one."""
    out = []
    for block in _COMMENT.finditer(text):
        body = block.group(0)
        if len(body.strip()) <= 12:
            continue
        head = body[:400]
        if body.startswith("/*!") or "@license" in head or "@preserve" in head:
            out.append(body)
    return out


def esbuild_packages(text):
    """The packages esbuild says it bundled, read out of its own notice block."""
    found = set()
    for body in legal_comments(text):
        if _ESBUILD_HEADER not in body:
            continue
        # The block reaches here as it sits in the file. A bundle that embedded
        # it inside a string literal spells the newlines `\n`; normalising both
        # spellings costs nothing and a missed block is a missed package.
        for name in _ESBUILD_MODULE.findall(body.replace("\\n", "\n")):
            if name not in _NOT_A_PACKAGE:
                found.add(name)
    return found


def sidecar_name(text):
    """The extracted notice file this bundle points at, or None."""
    names = set(_SIDECAR_POINTER.findall(text))
    return sorted(names)[0] if len(names) == 1 else None


def notice_blocks(text):
    """The distinct notices in an extracted sidecar.

    webpack writes one block per module it kept a comment from, and most of
    them in a big bundle are its own `!*** ./node_modules/x/y.js ***!` banners
    rather than notices. Those are dropped: they carry no copyright line, and a
    rule that demanded an Entry per banner would be noise rather than a check.
    """
    out = []
    for body in legal_comments(text):
        flat = " ".join(body.split())
        stripped = flat.strip("/*! ")
        # webpack's module banner: a row of stars around a path, no notice.
        if "!*\\" in flat or "!***" in flat:
            continue
        # A bare `/*! ../internals/a-callable */` re-export marker.
        if len(stripped) < 40 and "(c)" not in flat.lower() \
                and "copyright" not in flat.lower():
            continue
        out.append(flat)
    return out


def bundled_packages(path):
    """The npm packages a bundle was built from, read out of the shipped bytes."""
    blob = path.read_bytes().decode("utf-8", "replace")
    return {m.group(1) for m in _MODULE_PATH.finditer(blob)} - _NOT_A_PACKAGE


def discover_bundles(files):
    """Which shipped files are bundles — derived, not listed.

    A hardcoded list can be emptied and nothing notices; mutation testing said
    so out loud, by deleting the list and watching every check stay green. So
    the tree decides: a vendored script carrying module paths for three or more
    packages *is* a bundle, and its contents have to be declared. That is also
    how `mermaid.min.js` turned out to ship three Microsoft `vscode-*` packages
    with no notice anywhere (`B46`) — nobody had listed it as a bundle, because
    nobody knew it was one.
    """
    out = {}
    for rel in files:
        path = ROOT / rel
        if path.suffix.lower() not in _BUNDLE_SUFFIXES:
            continue
        try:
            found = bundled_packages(path)
        except OSError:
            continue
        if len(found) >= _BUNDLE_THRESHOLD:
            out[rel] = found
    return out


def build_records():
    """What our own builds say they put into each self-built vendored file.

    `B339`. A file we built has no upstream package to point at, so its
    contents cannot come from a registry and must come from the build. The
    records live in `.pantheon/vendored-builds/*.json`:

        {"file": "static/lib/x.min.js", "entry": "...", "bundler": "esbuild",
         "command": "...", "packages": ["a", "b"]}

    Returned as {repo path: record}. A record that names no file is dropped
    here and reported by rule 8, which is the half that knows which files are
    supposed to have one.
    """
    out = {}
    if not BUILD_RECORDS.is_dir():
        return out
    for path in sorted(BUILD_RECORDS.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        rel = data.get("file")
        if isinstance(rel, str) and rel:
            data["_record"] = path.name
            out[rel] = data
    return out


def _claimed_by(notice, entries):
    """The entries whose markers appear in a legal notice."""
    low = notice.lower()
    return [e for e in entries
            if any(marker.lower() in low for marker in e.notices if marker)]


def check_contents(files):
    """Rule 8. Every vendored script says how its contents are known.

    The answers are checked, not believed:

      derived   derivation has to find packages. It finding none is the alarm
                — that is a bundler that stopped leaving module paths, which is
                the whole of `B339`.
      esbuild   esbuild's own notice block has to be there and name modules.
      sidecar   the pointer has to be in the bytes, the file has to exist, and
                every notice in it has to be claimed by an Entry.
      single    derivation has to find nothing AND every legal comment in the
                file has to be claimed. A file carrying somebody else's
                copyright notice is not one library.
      build     the record has to exist, name this file and list packages.

    Returns a list of printable problems.
    """
    problems = []
    records = build_records()
    scripts = [f for f in files
               if pathlib.Path(f).suffix.lower() in _SCRIPT_SUFFIXES]
    for rel in sorted(scripts):
        owners = [e for e in INVENTORY if e.matches(rel)]
        if not owners:
            continue                      # rule 1 owns "declared by nobody"
        entry = owners[0]
        answer = entry.contents
        if answer is None:
            problems.append(
                f"NO CONTENTS {rel}\n"
                f"            Shipped under {entry.name!r}, which does not say "
                f"how its contents are known.\n"
                f"            Set contents= to one of "
                f"{', '.join(sorted(CONTENTS_ANSWERS))} — there is no default, "
                f"because\n"
                f"            a bundle nobody classified is how `dijkstrajs` "
                f"shipped with no notice (B339)."
            )
            continue
        if answer not in CONTENTS_ANSWERS:
            problems.append(
                f"BAD CONTENTS {entry.name}: contents={answer!r} is not one of "
                f"{sorted(CONTENTS_ANSWERS)}"
            )
            continue
        try:
            blob = (ROOT / rel).read_bytes().decode("utf-8", "replace")
        except OSError as exc:
            problems.append(f"UNREADABLE  {rel}: {exc}")
            continue
        derived = bundled_packages(ROOT / rel)

        if answer == CONTENTS_DERIVED:
            markers = len(_MODULE_MARKER.findall(blob))
            if not derived or (len(derived) < _BUNDLE_THRESHOLD
                               and markers < _BUNDLE_THRESHOLD):
                problems.append(
                    f"NOT DERIVED {rel}\n"
                    f"            {entry.name!r} says its contents come from "
                    f"module paths in the bytes, and only\n"
                    f"            {len(derived)} package(s) are there. Either "
                    f"the build changed bundler — in which case\n"
                    f"            nothing can see inside this file any more — "
                    f"or this is not a bundle. B339."
                )
        elif answer == CONTENTS_ESBUILD:
            if not esbuild_packages(blob):
                problems.append(
                    f"NO ESBUILD  {rel}\n"
                    f"            {entry.name!r} says esbuild's "
                    f"`{_ESBUILD_HEADER}` block names what is inside,\n"
                    f"            and the file has no such block. Its contents "
                    f"are now unreadable. B339."
                )
        elif answer == CONTENTS_SIDECAR:
            name = sidecar_name(blob)
            if not name:
                problems.append(
                    f"NO SIDECAR  {rel}\n"
                    f"            {entry.name!r} says an extracted notice file "
                    f"records its contents, and the\n"
                    f"            bundle does not point at one. B339."
                )
                continue
            path = ROOT / "licenses" / name
            if not path.is_file():
                problems.append(
                    f"LOST SIDECAR {rel} points at licenses/{name}, which is "
                    f"not on disk"
                )
                continue
            blocks = notice_blocks(path.read_text(encoding="utf-8",
                                                  errors="replace"))
            if not blocks:
                problems.append(
                    f"EMPTY SIDECAR licenses/{name} records no notices, so "
                    f"standing on it checks nothing"
                )
            for notice in blocks:
                if not _claimed_by(notice, INVENTORY):
                    problems.append(
                        f"UNATTRIBUTED {rel}\n"
                        f"            licenses/{name} carries a notice no "
                        f"Entry claims:\n"
                        f"              {notice[:150]}\n"
                        f"            Add an Entry with its licence text and a "
                        f"`notices=` marker that matches."
                    )
        elif answer == CONTENTS_SINGLE:
            if derived:
                problems.append(
                    f"NOT SINGLE  {rel}\n"
                    f"            {entry.name!r} is declared to be one "
                    f"package's own artifact and carries module\n"
                    f"            paths for {sorted(derived)}. It is a bundle; "
                    f"say so and declare them."
                )
            for notice in notice_blocks(blob):
                if not _claimed_by(notice, INVENTORY):
                    problems.append(
                        f"UNATTRIBUTED {rel}\n"
                        f"            Declared as a single package and carries "
                        f"a notice no Entry claims:\n"
                        f"              {notice[:150]}\n"
                        f"            Somebody else's code is in this file. "
                        f"B339."
                    )
        elif answer == CONTENTS_BUILD:
            record = records.get(rel)
            if record is None:
                problems.append(
                    f"NO BUILD    {rel}\n"
                    f"            {entry.name!r} says we built it, and no "
                    f"record under\n"
                    f"            .pantheon/vendored-builds/ names this file. "
                    f"A self-built artifact that\n"
                    f"            cannot state its own contents does not ship. "
                    f"B339."
                )
                continue
            if entry.build and record.get("_record") != entry.build:
                problems.append(
                    f"BUILD SPLIT {rel}: the entry names {entry.build!r} and "
                    f"{record['_record']} claims the file"
                )
            if not record.get("packages"):
                problems.append(
                    f"EMPTY BUILD .pantheon/vendored-builds/"
                    f"{record.get('_record')} lists no packages for {rel},\n"
                    f"            so the record states nothing. B46 is what an "
                    f"emptiable list does."
                )
            if not record.get("command"):
                problems.append(
                    f"NO COMMAND  .pantheon/vendored-builds/"
                    f"{record.get('_record')} records no build command, so the "
                    f"bytes are not reproducible"
                )

    # The other direction: a record for a file nothing ships.
    tracked_set = set(files)
    for rel, record in sorted(records.items()):
        if rel not in tracked_set:
            problems.append(
                f"GHOST BUILD .pantheon/vendored-builds/"
                f"{record.get('_record')} records {rel}, which git does not "
                f"track"
            )
    return problems


class Entry:
    """One third-party thing we ship, and the paperwork it needs.

    `text` is the filename in licenses/, or None where the licence obligation is
    met without a distributed text (trademark use, for one). `copyleft` marks
    an entry that rule 6 requires the scope section to name.
    """

    def __init__(self, name, patterns, licence, text, credits, copyleft=False,
                 bundled=(), contents=None, notices=(), build=None):
        self.name = name
        self.patterns = patterns
        self.licence = licence
        self.text = text
        self.credits = credits
        self.copyleft = copyleft
        # npm package names this entry covers *inside* a bundle. Display names
        # and package names differ (`jsPDF` / `jspdf`, `DOMPurify` /
        # `dompurify`), so rule 7 needs the package name written down rather
        # than lowercased and hoped for.
        self.bundled = tuple(bundled)
        # `B339`. How rule 8 is to learn what is inside the scripts this entry
        # ships: one of CONTENTS_ANSWERS, or None for an entry that ships no
        # script (a bundled-package entry, a font, a mark). There is no default
        # answer -- a script whose entry says nothing fails rule 8.
        self.contents = contents
        # Strings that identify this project inside somebody else's legal
        # comment. The package name is usually enough (`repeat-string`,
        # `ieee754`), but a notice does not have to contain it: `deep-extend`
        # signs itself "Viacheslav Lotsmanov" and `immutable` "Lee Byron". The
        # marker is checked in both directions -- a notice nothing claims
        # fails, and rule 8 reads these out of the file rather than trusting
        # them -- so a marker that matches nothing is dead weight, not a hole.
        self.notices = tuple(notices) or tuple(bundled)
        # For CONTENTS_BUILD: the record under `.pantheon/vendored-builds/`
        # that this entry's build wrote.
        self.build = build

    def matches(self, path):
        return any(fnmatch.fnmatch(path, p) for p in self.patterns)


INVENTORY = [
    Entry("highlight.js", ["static/lib/highlight.min.js"], "BSD-3-Clause",
          "highlight.js-BSD-3-Clause.txt", "highlight.js",
          contents=CONTENTS_SINGLE, notices=("Highlight.js",)),
    Entry("SheetJS / xlsx", ["static/lib/xlsx.full.min.js"], "Apache-2.0",
          "SheetJS-Apache-2.0.txt", "SheetJS",
          contents=CONTENTS_SINGLE, notices=("SheetJS",)),
    # `B339`, 2026-09-17: `single` was right for docx 8.5.0's rollup UMD build,
    # which left no module paths, and rule 8's second half made the claim mean
    # something — the file carried three legal comments that are not docx's
    # (`ieee754`, `buffer`, `string.fromcodepoint`), each with an Entry.
    # `B424`, 2026-10-29 (`D-2026-10-29-02` §4): the file is docx **9.7.1**'s
    # published `dist/index.umd.cjs`, a Vite (rolldown) build that leaves a
    # `//#region node_modules/<pkg>/` marker for every module it took, so the
    # answer is `derived` and rule 7 reads the list out of the bytes: 45
    # packages, each declared below with its licence text. The same library and
    # the same dependencies as 8.5.0 — that build simply did not say so.
    # `B2219`, 2026-11-24 (`D-2026-11-24-04`): docx **9.16.0** dropped JSZip
    # for `fflate` and shed its XML libraries and Node polyfills; its build marks
    # modules as `// src/…` and names two packages, `fflate` and `nanoid`. The
    # 9.7.1 entries below keep their texts (every tag before it ships them).
    Entry("docx", ["static/lib/docx.umd.min.js"], "MIT",
          "docx-MIT-LICENSE.txt", "dolanmiu/docx",
          contents=CONTENTS_DERIVED, notices=("dolanmiu/docx",)),
    Entry("mammoth.js", ["static/lib/mammoth.browser.min.js"], "BSD-2-Clause",
          "mammoth.js-BSD-2-Clause.txt", "mammoth.js",
          contents=CONTENTS_SINGLE, notices=("mammoth",)),
    # `B421`, 2026-10-29 (`D-2026-10-29-02` §2): `html2pdf.bundle.min.js` is
    # GONE. The fallback PDF is jsPDF's own `html()`, and jsPDF, html2canvas and
    # DOMPurify ship as their own published files (their entries below now
    # carry the patterns). The paperwork stays, with empty patterns, for the
    # reason `B334` and `B338` give: those bytes ship in every tag of this
    # repository up to 2026-10-29, and deleting the notice for bytes somebody
    # can still check out is how attribution rots backwards.
    Entry("html2pdf.js", [], "MIT",
          "html2pdf.js-MIT-LICENSE.txt", "html2pdf.js", notices=("html2pdf.js",)),
    Entry("html2pdf bundle sidecar", [], "MIT (bundled deps)",
          "html2pdf.bundle.min.js.LICENSE.txt", "html2pdf.bundle.min.js.LICENSE.txt"),
    # `B421`. jsPDF 4.2.1's published `dist/jspdf.umd.min.js`: a rollup build,
    # no module paths, so `single` — and rule 8 then holds it to every legal
    # comment in the file, which is 28. Most are jsPDF's own: its plugins carry
    # per-file MIT notices in their authors' names, and three carry an
    # authorless one (the jpeg_support, setLanguage and ttfsupport plugins),
    # matched here by their whole text because there is no name to match. The
    # rest are code jsPDF ships in its own source from somebody else, and each
    # has its own Entry below (`omggif`, Adobe's JPEG encoder, the WebP
    # decoder, Joseph Myers' md5, FPDF's RC4, Stoyan Stefanov's RGBColor) or
    # an npm one (`pako`).
    Entry("jsPDF", ["static/lib/jspdf.umd.min.js"], "MIT", "jsPDF-MIT-LICENSE.txt",
          "jsPDF", bundled=("jspdf",), contents=CONTENTS_SINGLE,
          notices=("jsPDF", "Steven Spungin", "Aras Abbasi", "Youssef Beddad",
                   "Owen Leong", "Antti Palola", "Menezes de Morais",
                   "Jussi Utunen", "Unicode Bidi Engine",
                   "/** * @license * Licensed under the MIT License. * "
                   "http://opensource.org/licenses/mit-license */",
                   "/** * @license * * Licensed under the MIT License. * "
                   "http://opensource.org/licenses/mit-license */")),
    # `B421`. html2canvas 1.4.1's published `dist/html2canvas.min.js`, a rollup
    # build with its own four dependencies and tslib's helpers inside it (each
    # declared below; tslib's notice is the second legal comment in the file).
    Entry("html2canvas", ["static/lib/html2canvas.min.js"], "MIT",
          "html2canvas-MIT-LICENSE.txt", "html2canvas", bundled=("html2canvas",),
          contents=CONTENTS_SINGLE),
    Entry("es6-promise", [], "MIT", "es6-promise-MIT-LICENSE.txt", "es6-promise",
          bundled=("es6-promise",)),
    # P0-21b. `html2pdf.bundle.min.js` ships fifteen top-level packages and its
    # webpack-extracted sidecar carries a notice for four of them. These are the
    # other eleven plus DOMPurify, enumerated from upstream 0.10.2's own source
    # map (497 sources) rather than by reading the minified blob. Each has no
    # file of its own in static/lib/, so `patterns` is empty: the obligation is
    # attached to the bundle, and this is the paperwork it travels with.
    #
    # B334, 2026-09-16: the bundle moved to 0.14.0 and its contents changed.
    # Still fifteen packages, but not the same fifteen — `fast-png`, `iobuffer`,
    # `pako` and `@babel/runtime` arrived, and `@babel/runtime-corejs3`,
    # `core-js-pure`, `es6-promise` and `regenerator-runtime` left. The four
    # that left keep their entries and their licence texts: they ship in every
    # tag of this repository
    # up to 0.10.2, and deleting the paperwork for bytes somebody can still
    # check out is how attribution rots backwards.
    Entry("@babel/runtime", [], "MIT",
          "babel-runtime-MIT-LICENSE.txt", "@babel/runtime",
          bundled=("@babel/runtime",)),
    Entry("@babel/runtime-corejs3", [], "MIT",
          "babel-runtime-corejs3-MIT-LICENSE.txt", "@babel/runtime-corejs3",
          bundled=("@babel/runtime-corejs3",)),
    Entry("fast-png", [], "MIT", "fast-png-MIT-LICENSE.txt", "fast-png",
          bundled=("fast-png",)),
    Entry("iobuffer", [], "MIT", "iobuffer-MIT-LICENSE.txt", "iobuffer",
          bundled=("iobuffer",)),
    Entry("pako", [], "MIT", "pako-MIT-LICENSE.txt", "pako", bundled=("pako",)),
    Entry("canvg", [], "MIT", "canvg-MIT-LICENSE.txt", "canvg", bundled=("canvg",)),
    Entry("core-js", [], "MIT", "core-js-MIT-LICENSE.txt", "core-js",
          bundled=("core-js",)),
    Entry("core-js-pure", [], "MIT", "core-js-pure-MIT-LICENSE.txt", "core-js-pure",
          bundled=("core-js-pure",)),
    # Dual-licensed by Cure53, and the choice is ours to make as the recipient.
    # Apache-2.0 (D-2026-09-07-01): MPL-2.0 §3.2 would oblige us to make
    # DOMPurify's own Source Code Form available to anyone who receives the
    # minified bundle, which is a real obligation bought for nothing, and
    # Apache-2.0 carries a patent grant MPL's is narrower than. The upstream
    # LICENSE ships verbatim with BOTH texts, because misrepresenting what was
    # offered would be worse than stating which half we took.
    #
    # `B421`: DOMPurify 3.4.17's published `dist/purify.min.js` ships as a file
    # of its own now (it was inside the html2pdf bundle). Its tarball splits
    # the two offers into `LICENSE` (Apache-2.0) and `LICENSE-MPL`; the file
    # here is Cure53's combined statement of both from the release the choice
    # was made against, and it is still exactly what is offered. The second
    # legal comment in `purify.min.js` is Babel's helpers' `regenerator-runtime`
    # notice, claimed by that entry.
    Entry("DOMPurify", ["static/lib/purify.min.js"], "Apache-2.0 (dual, or MPL-2.0)",
          "DOMPurify-Apache-2.0-or-MPL-2.0.txt", "DOMPurify",
          bundled=("dompurify",), notices=("DOMPurify",), contents=CONTENTS_SINGLE),
    Entry("fflate", [], "MIT", "fflate-MIT-LICENSE.txt", "fflate", bundled=("fflate",)),
    Entry("performance-now", [], "MIT",
          "performance-now-MIT-LICENSE.txt", "performance-now",
          bundled=("performance-now",)),
    Entry("raf", [], "MIT", "raf-MIT-LICENSE.txt", "raf", bundled=("raf",)),
    Entry("regenerator-runtime", [], "MIT",
          "regenerator-runtime-MIT-LICENSE.txt", "regenerator-runtime",
          bundled=("regenerator-runtime",)),
    # `B421`: also Stoyan Stefanov's RGBColor as jsPDF carries it in its own
    # source (`@author Stoyan Stefanov`, "Use it if you like it"); the npm
    # `rgbcolor` is the same author's code under the MIT text here.
    Entry("rgbcolor", [], "MIT", "rgbcolor-MIT-LICENSE.txt", "rgbcolor",
          bundled=("rgbcolor",), notices=("rgbcolor", "Stoyan Stefanov")),
    Entry("stackblur-canvas", [], "MIT",
          "stackblur-canvas-MIT-LICENSE.txt", "stackblur-canvas",
          bundled=("stackblur-canvas",)),
    Entry("svg-pathdata", [], "MIT", "svg-pathdata-MIT-LICENSE.txt", "svg-pathdata",
          bundled=("svg-pathdata",)),
    # B338, 2026-09-17: `static/lib/qrcode.min.js` is GONE. Nothing in the
    # served frontend ever loaded it — no `<script>` in `static/index.html`, no
    # module import, not precached by `static/sw.js` — and the QR code a user
    # sees during 2FA setup is rasterised server-side by the Python
    # `qrcode[pil]` package. It was 24 KB of unreferenced third-party
    # JavaScript in the served surface with a CREDITS.md row describing a use
    # that had never existed.
    #
    # The PAPERWORK STAYS, with empty patterns, for the reason `B334` records
    # three entries above: these bytes ship in every tag of this repository up
    # to 2026-09-17, and deleting the notice for bytes somebody can still check
    # out is how attribution rots backwards. `CREDITS.md` says which release
    # was the last to carry them.
    Entry("node-qrcode", [], "MIT",
          "node-qrcode-MIT-LICENSE.txt", "node-qrcode"),
    # B337. `qrcode.min.js` was esbuild output, not a published artifact —
    # node-qrcode has shipped no browser build to npm since 1.5.1 — and the
    # bundle pulled `dijkstrajs` in with it. Rule 7 could not see it: esbuild
    # rewrites module paths away, so the blob carried no `node_modules/` string
    # for the derivation to find, and the package had no notice anywhere here
    # until the file was rebuilt and its inputs read off the build. `B339` is
    # the rule that would have caught it; rule 8 has no default answer, so that
    # file could not ship today without a build record naming both packages.
    Entry("dijkstrajs", [], "MIT", "dijkstrajs-MIT-LICENSE.txt", "dijkstrajs",
          bundled=("dijkstrajs",)),
    # ── B339, 2026-09-17 ──────────────────────────────────────────────────
    # Found by rule 8 the first time anything read a bundle's own notices
    # instead of only its module paths. Every entry below ships inside a
    # vendored bundle and had NO notice anywhere in this repository before
    # today. `patterns` is empty for the same reason the html2pdf set's is: the
    # obligation is attached to the bundle, and this is the paperwork it
    # travels with.
    #
    # Three are inside `docx.umd.min.js`, whose rollup build leaves no module
    # paths but does keep their legal comments:
    Entry("ieee754", [], "BSD-3-Clause", "ieee754-BSD-3-Clause.txt", "ieee754",
          bundled=("ieee754",), notices=("ieee754",)),
    Entry("buffer", [], "MIT", "buffer-MIT-LICENSE.txt", "buffer",
          bundled=("buffer",),
          notices=("buffer module from node.js",)),
    Entry("string.fromcodepoint", [], "MIT",
          "string.fromcodepoint-MIT-LICENSE.txt", "string.fromcodepoint",
          bundled=("string.fromcodepoint",),
          notices=("fromcodepoint",)),
    # Two are inside `mermaid.min.js`, named by esbuild's own
    # `Bundled license information:` block — the record `B339` is about:
    Entry("Lodash", [], "MIT", "lodash-MIT-LICENSE.txt", "Lodash",
          bundled=("lodash-es", "lodash"), notices=("Lodash",)),
    Entry("Cytoscape", [], "MIT", "cytoscape-MIT-LICENSE.txt", "Cytoscape",
          bundled=("cytoscape",), notices=("Cytoscape",)),
    # The rest are inside `swagger-ui-bundle.js`, named by the webpack sidecar
    # the bundle points at. React shipping unattributed in a repository about
    # to go public is the one that matters most here.
    Entry("React (react, react-dom, scheduler, use-sync-external-store)", [],
          "MIT", "react-MIT-LICENSE.txt", "React",
          bundled=("react", "react-dom", "scheduler",
                   "use-sync-external-store"),
          notices=("@license React",)),
    Entry("classnames", [], "MIT", "classnames-MIT-LICENSE.txt", "classnames",
          bundled=("classnames",), notices=("classnames",)),
    Entry("deep-extend", [], "MIT", "deep-extend-MIT-LICENSE.txt",
          "deep-extend", bundled=("deep-extend",),
          notices=("Lotsmanov",)),
    Entry("fast-json-patch", [], "MIT", "fast-json-patch-MIT-LICENSE.txt",
          "fast-json-patch", bundled=("fast-json-patch",),
          notices=("JSON-Patch",)),
    Entry("repeat-string", [], "MIT", "repeat-string-MIT-LICENSE.txt",
          "repeat-string", bundled=("repeat-string",),
          notices=("repeat-string",)),
    Entry("safe-buffer", [], "MIT", "safe-buffer-MIT-LICENSE.txt",
          "safe-buffer", bundled=("safe-buffer",), notices=("safe-buffer",)),
    Entry("Immutable.js", [], "MIT", "immutable-MIT-LICENSE.txt", "Immutable.js",
          bundled=("immutable",), notices=("Lee Byron",)),
    # ── B421, 2026-10-29 ──────────────────────────────────────────────────
    # What the three published PDF files carry that is not theirs. Inside
    # `html2canvas.min.js` (rollup, no module paths): its four dependencies,
    # all Niklas von Hertzen's, and Microsoft's `tslib` helpers, whose 0BSD
    # header is a legal comment in the file and is matched by its first
    # sentence (a bare "Microsoft Corporation" would claim any Microsoft
    # notice anywhere). Read off html2canvas 1.4.1's own `package.json`, each
    # text from that package's tarball.
    Entry("css-line-break", [], "MIT", "css-line-break-MIT-LICENSE.txt", "css-line-break",
          bundled=("css-line-break",)),
    Entry("text-segmentation", [], "MIT", "text-segmentation-MIT-LICENSE.txt", "text-segmentation",
          bundled=("text-segmentation",)),
    Entry("utrie", [], "MIT", "utrie-MIT-LICENSE.txt", "utrie",
          bundled=("utrie",)),
    Entry("base64-arraybuffer", [], "MIT", "base64-arraybuffer-MIT-LICENSE.txt", "base64-arraybuffer",
          bundled=("base64-arraybuffer",)),
    Entry("tslib", [], "0BSD", "tslib-0BSD-LICENSE.txt", "tslib", bundled=("tslib",),
          notices=("Copyright (c) Microsoft Corporation. Permission to use, copy, "
                   "modify, and/or distribute this software for any purpose with or "
                   "without fee is hereby granted.",)),
    # Inside `jspdf.umd.min.js`: code jsPDF ships in its own source from
    # somebody else, each found by its legal comment in the file (rule 8). No
    # npm package to fetch a text from, so the text is the notice the file
    # carries; two carry no licence at all, and say so in their own words.
    Entry("omggif", [], "MIT", "omggif-MIT-LICENSE.txt", "omggif",
          notices=("Dean McNamee",)),
    Entry("JPEGEncoder (Adobe)", [], "BSD-3-Clause", "JPEGEncoder-Adobe-BSD-3-Clause.txt",
          "JPEGEncoder", notices=("Adobe Systems Incorporated",)),
    Entry("WebP decoder (webpjs)", [], "MIT", "webp-js-MIT-LICENSE.txt", "webpjs",
          notices=("Dominik Homberger",)),
    Entry("md5 (Joseph Myers)", [], "none stated — \"does not specify a particular license\"",
          None, "Joseph Myers", notices=("Joseph Myers",)),
    Entry("FPDF protection script", [], "FPDF — \"no usage restriction\"",
          None, "FPDF", notices=("FPDF is released under a permissive license",)),
    # ── B424, 2026-10-29 ──────────────────────────────────────────────────
    # Inside `docx.umd.min.js`, docx 9.7.1's Vite build (`D-2026-10-29-02`
    # §4). Rule 7 derives 45 packages from its `//#region node_modules/<pkg>/`
    # markers; `buffer`, `ieee754` and `safe-buffer` were already declared (for
    # docx 8.5.0's notices and Swagger UI's sidecar), and the other 42 are
    # here. Four more are inside files the build took whole and rule 7 cannot
    # open: JSZip's own browserify `dist/jszip.min.js` carries `lie`,
    # `immediate` and `setimmediate` (its module map names them), and
    # vite-plugin-node-polyfills' prebuilt `process` shim is `process`'s
    # `browser.js`. Each text is the package's own, from the release the
    # registry resolves docx 9.7.1's ranges to as of its publication
    # (2026-05-27) — except `sax`, read off the code: 1.2.4 (1.3.0's
    # `parsedEntity` is absent), which matters because sax went ISC ->
    # BlueOak-1.0.0 at 1.4.2. `hash.js` ships no LICENSE file; its text is its
    # README's "LICENSE" section, verbatim. JSZip is offered under MIT or
    # GPLv3 and is taken under MIT; the file carries both offers.
    Entry("available-typed-arrays", [], "MIT", "available-typed-arrays-MIT-LICENSE.txt", "available-typed-arrays",
          bundled=("available-typed-arrays",)),
    Entry("base64-js", [], "MIT", "base64-js-MIT-LICENSE.txt", "base64-js",
          bundled=("base64-js",)),
    Entry("call-bind", [], "MIT", "call-bind-MIT-LICENSE.txt", "call-bind",
          bundled=("call-bind",)),
    Entry("call-bind-apply-helpers", [], "MIT", "call-bind-apply-helpers-MIT-LICENSE.txt", "call-bind-apply-helpers",
          bundled=("call-bind-apply-helpers",)),
    Entry("call-bound", [], "MIT", "call-bound-MIT-LICENSE.txt", "call-bound",
          bundled=("call-bound",)),
    Entry("define-data-property", [], "MIT", "define-data-property-MIT-LICENSE.txt", "define-data-property",
          bundled=("define-data-property",)),
    Entry("dunder-proto", [], "MIT", "dunder-proto-MIT-LICENSE.txt", "dunder-proto",
          bundled=("dunder-proto",)),
    Entry("es-define-property", [], "MIT", "es-define-property-MIT-LICENSE.txt", "es-define-property",
          bundled=("es-define-property",)),
    Entry("es-errors", [], "MIT", "es-errors-MIT-LICENSE.txt", "es-errors",
          bundled=("es-errors",)),
    Entry("es-object-atoms", [], "MIT", "es-object-atoms-MIT-LICENSE.txt", "es-object-atoms",
          bundled=("es-object-atoms",)),
    Entry("events", [], "MIT", "events-MIT-LICENSE.txt", "events",
          bundled=("events",)),
    Entry("for-each", [], "MIT", "for-each-MIT-LICENSE.txt", "for-each",
          bundled=("for-each",)),
    Entry("function-bind", [], "MIT", "function-bind-MIT-LICENSE.txt", "function-bind",
          bundled=("function-bind",)),
    Entry("get-intrinsic", [], "MIT", "get-intrinsic-MIT-LICENSE.txt", "get-intrinsic",
          bundled=("get-intrinsic",)),
    Entry("get-proto", [], "MIT", "get-proto-MIT-LICENSE.txt", "get-proto",
          bundled=("get-proto",)),
    Entry("gopd", [], "MIT", "gopd-MIT-LICENSE.txt", "gopd",
          bundled=("gopd",)),
    Entry("has-property-descriptors", [], "MIT", "has-property-descriptors-MIT-LICENSE.txt", "has-property-descriptors",
          bundled=("has-property-descriptors",)),
    Entry("has-symbols", [], "MIT", "has-symbols-MIT-LICENSE.txt", "has-symbols",
          bundled=("has-symbols",)),
    Entry("has-tostringtag", [], "MIT", "has-tostringtag-MIT-LICENSE.txt", "has-tostringtag",
          bundled=("has-tostringtag",)),
    Entry("hash.js", [], "MIT", "hash.js-MIT-LICENSE.txt", "hash.js",
          bundled=("hash.js",)),
    Entry("hasown", [], "MIT", "hasown-MIT-LICENSE.txt", "hasown",
          bundled=("hasown",)),
    Entry("inherits", [], "ISC", "inherits-ISC-LICENSE.txt", "inherits",
          bundled=("inherits",)),
    Entry("is-arguments", [], "MIT", "is-arguments-MIT-LICENSE.txt", "is-arguments",
          bundled=("is-arguments",)),
    Entry("is-callable", [], "MIT", "is-callable-MIT-LICENSE.txt", "is-callable",
          bundled=("is-callable",)),
    Entry("is-generator-function", [], "MIT", "is-generator-function-MIT-LICENSE.txt", "is-generator-function",
          bundled=("is-generator-function",)),
    Entry("is-typed-array", [], "MIT", "is-typed-array-MIT-LICENSE.txt", "is-typed-array",
          bundled=("is-typed-array",)),
    Entry("jszip", [], "MIT (dual, or GPL-3.0-or-later)", "jszip-MIT-or-GPL-3.0-LICENSE.txt", "jszip",
          bundled=("jszip",), notices=("JSZip",)),
    Entry("math-intrinsics", [], "MIT", "math-intrinsics-MIT-LICENSE.txt", "math-intrinsics",
          bundled=("math-intrinsics",)),
    Entry("minimalistic-assert", [], "ISC", "minimalistic-assert-ISC-LICENSE.txt", "minimalistic-assert",
          bundled=("minimalistic-assert",)),
    Entry("nanoid", [], "MIT", "nanoid-MIT-LICENSE.txt", "nanoid",
          bundled=("nanoid",)),
    Entry("possible-typed-array-names", [], "MIT", "possible-typed-array-names-MIT-LICENSE.txt", "possible-typed-array-names",
          bundled=("possible-typed-array-names",)),
    Entry("readable-stream", [], "MIT", "readable-stream-MIT-LICENSE.txt", "readable-stream",
          bundled=("readable-stream",)),
    Entry("sax", [], "ISC", "sax-ISC-LICENSE.txt", "sax",
          bundled=("sax",)),
    Entry("set-function-length", [], "MIT", "set-function-length-MIT-LICENSE.txt", "set-function-length",
          bundled=("set-function-length",)),
    Entry("stream-browserify", [], "MIT", "stream-browserify-MIT-LICENSE.txt", "stream-browserify",
          bundled=("stream-browserify",)),
    Entry("string_decoder", [], "MIT", "string-decoder-MIT-LICENSE.txt", "string_decoder",
          bundled=("string_decoder",)),
    Entry("util", [], "MIT", "util-MIT-LICENSE.txt", "util",
          bundled=("util",)),
    Entry("util-deprecate", [], "MIT", "util-deprecate-MIT-LICENSE.txt", "util-deprecate",
          bundled=("util-deprecate",)),
    Entry("vite-plugin-node-polyfills", [], "MIT", "vite-plugin-node-polyfills-MIT-LICENSE.txt", "vite-plugin-node-polyfills",
          bundled=("vite-plugin-node-polyfills",)),
    Entry("which-typed-array", [], "MIT", "which-typed-array-MIT-LICENSE.txt", "which-typed-array",
          bundled=("which-typed-array",)),
    Entry("xml", [], "MIT", "xml-MIT-LICENSE.txt", "xml",
          bundled=("xml",)),
    Entry("xml-js", [], "MIT", "xml-js-MIT-LICENSE.txt", "xml-js",
          bundled=("xml-js",)),
    Entry("lie", [], "MIT", "lie-MIT-LICENSE.txt", "lie",
          bundled=("lie",)),
    Entry("immediate", [], "MIT", "immediate-MIT-LICENSE.txt", "immediate",
          bundled=("immediate",)),
    Entry("setimmediate", [], "MIT", "setimmediate-MIT-LICENSE.txt", "setimmediate",
          bundled=("setimmediate",)),
    Entry("process", [], "MIT", "process-MIT-LICENSE.txt", "process",
          bundled=("process",)),
    # ── B1959, 2026-11-07 ─────────────────────────────────────────────────
    # Inside `mammoth.browser.min.js`, mammoth 1.12.3's own browserify build.
    # Browserify leaves no `node_modules/` paths for rule 7, and mammoth's
    # build strips every legal comment, so rule 8 sees one library (`single`)
    # and these are declared by hand, as B424's four are. What browserify does
    # leave is one map per module, from each `require` string to the module
    # that answers it; its package keys name eighteen packages, read out of
    # the bytes by `tests/test_bundled_package_notices.py`. Nine were declared
    # already (`base64-js`, `buffer`, `ieee754`, `immediate`, `jszip`, `lie`,
    # `pako`, `process`, `readable-stream`) and these are the other nine. Each
    # text is the package's own, at the release mammoth 1.12.3's lockfile
    # resolves. Three archives ship no LICENSE file: `isarray` 1.0.0's text is
    # its README's "License" section, verbatim; `set-immediate-shim` 1.0.1's is
    # the `license` file at its repository's v1.0.1 tag; `dingbat-to-unicode`
    # 1.0.1 declares BSD-2-Clause in its package.json, and its text is the
    # `js/LICENSE` its repository added later, the same author's. `lop` and
    # `option` are marked by repository: their bare names are inside "develop"
    # and "at your option", and a marker that matched a GPL header in a
    # `single` file would claim it for them.
    Entry("@xmldom/xmldom", [], "MIT", "xmldom-xmldom-MIT-LICENSE.txt", "@xmldom/xmldom",
          bundled=("@xmldom/xmldom",)),
    Entry("bluebird", [], "MIT", "bluebird-MIT-LICENSE.txt", "bluebird",
          bundled=("bluebird",)),
    Entry("dingbat-to-unicode", [], "BSD-2-Clause", "dingbat-to-unicode-BSD-2-Clause.txt",
          "dingbat-to-unicode", bundled=("dingbat-to-unicode",)),
    Entry("isarray", [], "MIT", "isarray-MIT-LICENSE.txt", "isarray",
          bundled=("isarray",)),
    Entry("lop", [], "BSD-2-Clause", "lop-BSD-2-Clause.txt", "lop",
          bundled=("lop",), notices=("mwilliamson/lop",)),
    Entry("option", [], "BSD-2-Clause", "option-BSD-2-Clause.txt", "option",
          bundled=("option",), notices=("mwilliamson/node-options",)),
    Entry("set-immediate-shim", [], "MIT", "set-immediate-shim-MIT-LICENSE.txt",
          "set-immediate-shim", bundled=("set-immediate-shim",)),
    Entry("underscore", [], "MIT", "underscore-MIT-LICENSE.txt", "underscore",
          bundled=("underscore",)),
    Entry("xmlbuilder", [], "MIT", "xmlbuilder-MIT-LICENSE.txt", "xmlbuilder",
          bundled=("xmlbuilder",)),
    Entry("KaTeX", ["static/lib/katex/katex.min.js", "static/lib/katex/katex.min.css"],
          "MIT", "KaTeX-MIT-LICENSE.txt", "KaTeX",
          contents=CONTENTS_SINGLE, notices=("KaTeX",)),
    Entry("KaTeX fonts", ["static/lib/katex/fonts/*.woff2"], "OFL-1.1",
          "KaTeX-fonts-OFL.txt", "KaTeX-fonts-OFL.txt"),
    # `CONTENTS_ESBUILD`, not `derived`: mermaid is built with esbuild over a
    # pnpm store, so the three `vscode-*` packages `B46` found survive as store
    # paths while everything else does not. esbuild's own
    # `Bundled license information:` block names the rest, and reading it is
    # `B339`'s fix — it is how `cytoscape` and `lodash-es` turned out to be in
    # here with no notice anywhere, on 2026-09-17, the same way `dijkstrajs`
    # was inside `qrcode.min.js`.
    Entry("Mermaid", ["static/lib/mermaid.min.js"], "MIT",
          "Mermaid-MIT-LICENSE.txt", "Mermaid",
          contents=CONTENTS_ESBUILD, notices=("Mermaid",)),
    # B46, found by rule 7 the first time it derived the bundle list instead of
    # reading one: mermaid.min.js is a bundle too, and it ships three Microsoft
    # packages nobody had noticed. All three carry the same MIT text byte for
    # byte, so one file covers them and the entry names all three.
    Entry("vscode-languageserver (jsonrpc, protocol, types)", [], "MIT",
          "vscode-languageserver-MIT-LICENSE.txt", "vscode-languageserver",
          bundled=("vscode-jsonrpc", "vscode-languageserver-protocol",
                   "vscode-languageserver-types")),
    # `code-ide` P2, 2026-12-02. The Code surface's editor. CodeMirror 6
    # publishes ES modules that import each other by package name, so we build
    # one file with esbuild (`scripts/codemirror/`); its packages come from the
    # build record, `.pantheon/vendored-builds/codemirror.json`. Every one is
    # Marijn Haverbeke's MIT text (the two `@replit` keymaps are forks of his
    # CodeMirror 5 code and carry his notice) but `@replit`'s Svelte parser
    # (`code-ide` P33), which is MIT under Replit's own notice; the
    # file holds each distinct text once, under the packages that ship it.
    Entry("CodeMirror", ["static/lib/codemirror/*"], "MIT",
          "codemirror-MIT-LICENSE.txt", "CodeMirror",
          contents=CONTENTS_BUILD, build="codemirror.json",
          bundled=(
                   "@codemirror/autocomplete",
                   "@codemirror/collab",
                   "@codemirror/commands",
                   "@codemirror/lang-angular",
                   "@codemirror/lang-cpp",
                   "@codemirror/lang-css",
                   "@codemirror/lang-go",
                   "@codemirror/lang-html",
                   "@codemirror/lang-java",
                   "@codemirror/lang-javascript",
                   "@codemirror/lang-jinja",
                   "@codemirror/lang-json",
                   "@codemirror/lang-less",
                   "@codemirror/lang-liquid",
                   "@codemirror/lang-markdown",
                   "@codemirror/lang-php",
                   "@codemirror/lang-python",
                   "@codemirror/lang-rust",
                   "@codemirror/lang-sass",
                   "@codemirror/lang-sql",
                   "@codemirror/lang-vue",
                   "@codemirror/lang-xml",
                   "@codemirror/lang-yaml",
                   "@codemirror/language",
                   "@codemirror/legacy-modes",
                   "@codemirror/lint",
                   "@codemirror/lsp-client",
                   "@codemirror/merge",
                   "@codemirror/search",
                   "@codemirror/state",
                   "@codemirror/streamparser",
                   "@codemirror/view",
                   "@lezer/common",
                   "@lezer/cpp",
                   "@lezer/css",
                   "@lezer/go",
                   "@lezer/highlight",
                   "@lezer/html",
                   "@lezer/java",
                   "@lezer/javascript",
                   "@lezer/json",
                   "@lezer/lr",
                   "@lezer/markdown",
                   "@lezer/php",
                   "@lezer/python",
                   "@lezer/rust",
                   "@lezer/sass",
                   "@lezer/xml",
                   "@lezer/yaml",
                   "@marijn/find-cluster-break",
                   "@replit/codemirror-emacs",
                   "@replit/codemirror-lang-svelte",
                   "@replit/codemirror-vim",
                   "@replit/codemirror-vim-core",
                   "crelt",
                   "style-mod",
                   "w3c-keyname",
          )),
    Entry("marked", [], "MIT", "marked-MIT-LICENSE.txt", "marked",
          bundled=("marked",)),
    # `code-ide` P3, 2026-12-02. The Code surface's terminal. xterm.js 6 ships
    # an ES module per package, and the four addons import the core by name,
    # so one file is built with esbuild (`scripts/xterm/`). esbuild keeps
    # xterm's `@license` comment and names all five packages in its
    # `Bundled license information:` block, which is what rule 8 reads. The
    # stylesheet is the core package's own `css/xterm.css`, copied unchanged.
    Entry("xterm.js", ["static/lib/xterm/*"], "MIT",
          "xterm-MIT-LICENSE.txt", "xterm.js",
          contents=CONTENTS_ESBUILD,
          bundled=("@xterm/xterm", "@xterm/addon-fit", "@xterm/addon-search",
                   "@xterm/addon-unicode11", "@xterm/addon-webgl")),
    # `B2220`, 2026-11-24. Mermaid 12 bundles ELK (`elkjs`, the Eclipse Layout
    # Kernel compiled to JavaScript) and registers it as a layout. It left no
    # module path and no legal comment, so neither rule 7 nor rule 8 can see it;
    # it was found by reading the 12.0.0 and 12.3.0 changelogs and confirmed in
    # the bytes (`org.eclipse.elk` appears 345 times). Offered as `EPL-2.0 OR
    # GPL-3.0-or-later` (its package.json); the text is its own LICENSE.md, the
    # EPL-2.0. Copyleft, so rule 6 holds the scope section to naming it.
    Entry("elkjs", [], "EPL-2.0 (or GPL-3.0-or-later)",
          "elkjs-EPL-2.0-LICENSE.txt", "elkjs", copyleft=True,
          bundled=("elkjs",)),
    Entry("Pyodide", ["static/lib/pyodide/*"], "MPL-2.0",
          "Pyodide-MPL-2.0.txt", "static/lib/pyodide", copyleft=True,
          contents=CONTENTS_SINGLE, notices=("Pyodide",)),
    # B212, 2026-09-16. FastAPI's `/docs` loaded these two from
    # cdn.jsdelivr.net; they are vendored by `scripts/fetch-swagger-ui.py`,
    # which pins each file's SHA-256 and checks the npm tarball's own
    # `dist.integrity` before opening it. The glob covers MANIFEST.json the
    # same way the Pyodide entry does — rule 1 fails on any undeclared file
    # under a vendored root and MANIFEST.json is a file.
    # `CONTENTS_SIDECAR`. The published dist carries no module paths at all,
    # so rule 7 derived **zero** packages from 1.5 MB of bundle and the file
    # looked like a plain script. The bundle points at its own extracted notice
    # file from inside its bytes, and rule 8 follows that pointer and requires
    # every notice in it to be claimed. That is how React, `classnames`,
    # `immutable`, `buffer` and seven more turned out to be shipping here with
    # no notice anywhere in this repository (`B339`, 2026-09-17) — the same
    # defect as `P0-21b`, in the one bundle whose sidecar nothing had read.
    Entry("Swagger UI", ["static/lib/swagger-ui/*"], "Apache-2.0",
          "SwaggerUI-Apache-2.0.txt", "static/lib/swagger-ui",
          contents=CONTENTS_SIDECAR, notices=("Swagger UI", "swagger-ui")),
    Entry("Swagger UI NOTICE", [], "Apache-2.0 (§4(d) notice)",
          "SwaggerUI-NOTICE.txt", "SwaggerUI-NOTICE.txt"),
    # Webpack's extracted notice for the MIT-licensed packages inside
    # `swagger-ui-bundle.js`, the same shape as the html2pdf sidecar. Rule 7
    # finds no `node_modules/` paths in this bundle — the published dist
    # carries no source-map comments — so the sidecar is the only record of
    # what is in there, which is exactly why it ships.
    Entry("Swagger UI bundle sidecar", [], "MIT (bundled deps)",
          "swagger-ui-bundle.js.LICENSE.txt", "swagger-ui-bundle.js.LICENSE.txt"),
    Entry("Fira Code", ["static/fonts/FiraCode-*.woff2"], "OFL-1.1",
          "FiraCode-OFL.txt", "Fira Code"),
    # The cockpit shell's type (`static/cockpit.css`): Geist for the interface,
    # Geist Mono for code and readouts, Instrument Serif for display words. The
    # latin subsets of the Fontsource 5.3.0 packages, byte for byte, so the
    # shell never asks a font CDN for anything (`Law 16`).
    Entry("Geist", ["static/fonts/Geist-*.woff2", "static/fonts/GeistMono-*.woff2"], "OFL-1.1",
          "Geist-OFL.txt", "Geist"),
    Entry("Instrument Serif", ["static/fonts/InstrumentSerif-*.woff2"], "OFL-1.1",
          "InstrumentSerif-OFL.txt", "Instrument Serif"),
    # `B1674`: the same release's static TrueType faces, which the fallback
    # PDF embeds (`static/js/document.js` `PDF_FONTS`) — jsPDF takes `glyf`
    # outlines and not WOFF2.
    Entry("Inter", ["static/fonts/Inter-*.woff2", "static/lib/pdf-fonts/Inter-*.ttf"], "OFL-1.1",
          "Inter-OFL.txt", "Inter"),
    # `B1674`. The fallback PDF's Chinese, Japanese and Korean face: a subset of
    # Noto Sans CJK SC built by `scripts/build-pdf-cjk-font.py`, so a Modified
    # Version — its Reserved Font Name, "Source", is not in its name. `B1691`:
    # and its symbols face, a second subset the same build cuts from the same
    # source (`NotoSansCJKsc-Symbols.subset.ttf`), under the same name.
    Entry("Noto Sans CJK", ["static/lib/pdf-fonts/NotoSansCJK*.ttf"], "OFL-1.1",
          "NotoSansCJK-OFL.txt", "Noto Sans CJK"),
    Entry("OpenDyslexic", ["static/fonts/OpenDyslexic-*.woff2"], "OFL-1.1",
          "OpenDyslexic-OFL.txt", "OpenDyslexic"),
    Entry("OpenMoji", ["library/emoji/*"], "CC-BY-SA-4.0",
          "OpenMoji-CC-BY-SA-4.0.txt", "OpenMoji", copyleft=True),
    Entry("ECC skill library", ["library/ecc/*", "library/ecc/skills/*"], "MIT",
          "ECC-MIT.txt", "ECC"),
    Entry("opencode", [], "MIT", "opencode-MIT-LICENSE.txt", "opencode"),
    Entry("llmfit", [], "MIT", "llmfit-MIT-LICENSE.txt", "llmfit"),
    Entry("Tongyi DeepResearch", [], "Apache-2.0",
          "DeepResearch-Apache-2.0.txt", "DeepResearch"),
    # Vendor marks. Used nominatively, to label the backend a row talks about --
    # the reason no licence text is distributed, and the reason the entry still
    # exists: an unattributed logo is how OpenMoji started.
    Entry("Ollama mark", ["static/icons/ollama-mark*.png"], "Trademark — nominative use",
          None, "static/icons/ollama-mark"),
    Entry("SGLang mark", ["static/icons/sglang-*.png"], "Trademark — nominative use",
          None, "static/icons/sglang-mark"),
    # Pantheon's own. Listed so rule 1 can stay an allowlist without exceptions.
    Entry("Pantheon app icons", ["static/icons/icon-*.png"], "AGPL-3.0-or-later (this project)",
          None, None),
    Entry("Pantheon library README", ["library/README.md"],
          "AGPL-3.0-or-later (this project)", None, None),
    # `B1419`. The first-party skill layer: written here, shipped beside ECC's.
    Entry("Pantheon skills", ["library/pantheon/*"],
          "AGPL-3.0-or-later (this project)", None, None),
]

SCOPE_HEADING = "## Licence scope — what applies to what"
LINK_RE = re.compile(r"licenses/([A-Za-z0-9._+-]+\.txt)")


def tracked():
    return tracked_files(*ROOTS, root=ROOT)


def scope_section(credits):
    start = credits.find(SCOPE_HEADING)
    if start < 0:
        return None
    end = credits.find("\n## ", start + 1)
    return credits[start:end if end > 0 else len(credits)]


# `B623`. The npm table's rows: a linked package name, then its range in
# backticks — `| [`@scope/pkg`](url) `^1.2.3` | …`.
NPM_HEADING = "## JavaScript dependencies"
_NPM_ROW = re.compile(r"^\|\s*\[`(?P<name>[^`]+)`\]\([^)]*\)\s*`(?P<range>[^`]+)`\s*\|", re.M)
_NPM_FIELDS = ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies")


def npm_version_problems(credits: str, package: dict) -> list:
    """`B623`. The range CREDITS.md prints for each npm package is package.json's.

    The two were copies of one fact with nothing holding them equal (`Law 7`),
    and the Dependabot npm entry opens pull requests that touch one side: the
    `^0.6.1` -> `^0.7.6` bump had to change both by hand. Rule 1's scope is the
    vendored roots and says package dependencies are out of it; this is the one
    claim about them CREDITS.md makes, so it is checked where it is made.
    """
    declared = {}
    for field in _NPM_FIELDS:
        declared.update((package or {}).get(field) or {})
    start = credits.find(NPM_HEADING)
    section = ""
    if start >= 0:
        end = credits.find("\n## ", start + 1)
        section = credits[start:end if end > 0 else len(credits)]
    printed = {m.group("name"): m.group("range") for m in _NPM_ROW.finditer(section)}
    problems = []
    for name, wanted in sorted(declared.items()):
        if name not in printed:
            problems.append(
                f"NPM UNCREDITED {name} {wanted}\n"
                f"            package.json declares it; CREDITS.md's "
                f"{NPM_HEADING!r} table has no row for it.")
        elif printed[name] != wanted:
            problems.append(
                f"NPM VERSION {name}: CREDITS.md prints {printed[name]!r}, "
                f"package.json declares {wanted!r}.\n"
                f"            A bump changes both, or the credit describes a "
                f"release nobody installs.")
    for name in sorted(set(printed) - set(declared)):
        problems.append(
            f"NPM STALE   {name}: CREDITS.md credits {printed[name]!r}; "
            f"package.json no longer declares it.")
    return problems


def main() -> int:
    quiet = "--quiet" in sys.argv
    credits = (ROOT / "CREDITS.md").read_text(encoding="utf-8")
    problems = []

    # 1 — no undeclared file under a vendored root.
    files = tracked()
    for path in files:
        if not any(e.matches(path) for e in INVENTORY):
            problems.append(
                f"UNDECLARED  {path}\n"
                f"            Shipped, attributed nowhere. Add an Entry to "
                f"INVENTORY with its licence,\n"
                f"            or move it out of {', '.join(ROOTS)}."
            )

    # 2, 3 — the text exists, and CREDITS.md links it.
    claimed = set()
    for e in INVENTORY:
        if e.text:
            claimed.add(e.text)
            if not (ROOT / "licenses" / e.text).is_file():
                problems.append(f"MISSING     licenses/{e.text}  ({e.name}, {e.licence})")
            elif f"licenses/{e.text}" not in credits:
                problems.append(
                    f"UNLINKED    licenses/{e.text}  ({e.name})\n"
                    f"            Present on disk, linked from no line of CREDITS.md."
                )
        if e.credits and e.credits not in credits:
            problems.append(f"UNCREDITED  {e.name}  — CREDITS.md never says {e.credits!r}")

    # 4 — no orphan text.
    for f in sorted((ROOT / "licenses").glob("*.txt")):
        if f.name not in claimed:
            problems.append(
                f"ORPHAN      licenses/{f.name}\n"
                f"            No INVENTORY entry claims it. Either it is dead "
                f"paperwork, or the\n            thing it covers is shipping "
                f"undeclared."
            )

    # 5 — every link resolves.
    for doc in ("CREDITS.md", "NOTICE", "README.md"):
        p = ROOT / doc
        if not p.is_file():
            continue
        for name in set(LINK_RE.findall(p.read_text(encoding="utf-8"))):
            if not (ROOT / "licenses" / name).is_file():
                problems.append(f"BROKEN LINK {doc} → licenses/{name}")

    # 6 — the scope summary names every copyleft obligation.
    scope = scope_section(credits)
    if scope is None:
        problems.append(f"NO SCOPE    CREDITS.md has no {SCOPE_HEADING!r} section")
    else:
        for e in INVENTORY:
            if e.copyleft and e.name not in scope:
                problems.append(
                    f"UNSUMMARISED {e.name} ({e.licence}) is copyleft and ships by "
                    f"default,\n            but the Licence scope section never "
                    f"names it. That section is what\n            a reader reaches "
                    f"for instead of the detail; leaving it out is worse\n"
                    f"            than having no summary at all."
                )

    # 7 — a bundle's own contents, re-derived from the bundle. P0-21b: the
    # html2pdf sidecar names four of the fifteen packages inside it, and the
    # other eleven had no notice anywhere for as long as the file has shipped,
    # because nothing could see past the minification. It can: webpack left
    # 1,736 `node_modules/<package>/` paths in the blob, so the list is
    # readable from the shipped bytes rather than carried in a comment. If the
    # bundle is ever replaced, this recomputes and the new contents have to be
    # declared before CI is green again.
    # No "and there must be at least one bundle" guard here. This checker is
    # also run against a stripped fixture repo (`tests/test_licence_alignment`)
    # where every `.min.js` is an empty stand-in, so a claim about *this* tree
    # would fail there and mean nothing. The claim lives where it is true:
    # `tests/test_bundled_package_notices.py` asserts, against the real tree,
    # that discovery returns exactly the two bundles it should.
    bundles = discover_bundles(files)
    declared = {pkg for e in INVENTORY for pkg in e.bundled}

    # `B339`. esbuild strips the module paths `discover_bundles` reads, and
    # emits its own `Bundled license information:` block instead. That block is
    # a record the build produced, so the packages in it go through the same
    # check — which is the difference between deriving contents and having one
    # bundler's habit be the only thing anybody can see.
    for rel in files:
        if pathlib.Path(rel).suffix.lower() not in _SCRIPT_SUFFIXES:
            continue
        try:
            blob = (ROOT / rel).read_bytes().decode("utf-8", "replace")
        except OSError:
            continue
        found = esbuild_packages(blob)
        if found:
            bundles.setdefault(rel, set()).update(found)

    # `B339`. And the packages we put into a file ourselves, from the record
    # our own build wrote. `check-vendored-versions.py` holds the command;
    # this holds the inputs.
    for rel, record in sorted(build_records().items()):
        bundles.setdefault(rel, set()).update(record.get("packages") or ())

    for bundle, found in sorted(bundles.items()):
        for pkg in sorted(found - declared):
            problems.append(
                f"UNBUNDLED   {pkg}  (inside {bundle})\n"
                f"            Shipped inside that bundle, declared by no Entry. "
                f"Add one with\n"
                f"            bundled=({pkg!r},) and its licence text."
            )

    # 8 — every vendored script says how its contents are known. `B339`: rule 7
    # had one way of looking inside a bundle and no opinion at all about a file
    # it could not look inside, so a bundler that leaves no module paths turned
    # a bundle into a plain file and `dijkstrajs` shipped undeclared for as
    # long as `qrcode.min.js` existed. There is no default answer here: a
    # vendored script whose entry does not say which of CONTENTS_ANSWERS
    # applies fails, and each answer is then checked against the bytes.
    problems.extend(check_contents(files))

    # 9 — `B623`. The npm range CREDITS.md prints is the one package.json
    # declares. No package.json declares nothing, so a row then is stale.
    package_json = ROOT / "package.json"
    package = (json.loads(package_json.read_text(encoding="utf-8"))
               if package_json.is_file() else {})
    problems.extend(npm_version_problems(credits, package))

    if not quiet:
        copyleft = [e.name for e in INVENTORY if e.copyleft]
        print(
            f"vendored files {len(files)}  ·  entries {len(INVENTORY)}  ·  "
            f"licence texts {len(claimed)}  ·  copyleft {len(copyleft)}"
        )
        if copyleft:
            print(f"    copyleft, shipped by default: {', '.join(copyleft)}")

    if problems:
        print()
        for p in problems:
            print(p)
        print(f"\nFAIL: {len(problems)} licence problem(s).")
        return 1
    if not quiet:
        print("OK — every shipped third-party file is attributed.")
    return 0


if __name__ == "__main__":
    try:
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    except (AttributeError, ValueError):
        pass
    sys.exit(main())
