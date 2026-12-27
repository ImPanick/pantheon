#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""The version we say we ship and the bytes we actually ship cannot disagree.

`B330`. Until 2026-09-16 a vendored library's version lived in one place: the
prose of `CREDITS.md`. Nothing compared it to anything. `check-licences.py`
checks *attribution* -- that every shipped third-party file is credited and its
licence text is present and linked -- and it is deliberately silent about which
release those bytes are, because attribution does not change when a library is
upgraded.

So the versions drifted, silently, and the only reason anyone knew how far was
that a person ran a research pass by hand. On 2026-09-16 that pass found
`mammoth.js` 18 releases behind, `html2pdf.js` on a bundle carrying jsPDF 2.3.1
with twelve open advisories, `highlight.js` three minors behind two unnumbered
ReDoS fixes, and `node-qrcode` with no recorded version at all -- the file could
not even be identified without rebuilding candidate versions and comparing
hashes.

A one-time bump fixes none of that. It drifts again within a month. **This is
the mechanism**, and it makes two claims that a person cannot forget to make:

  1. Every file under `static/lib/` is fingerprinted against a recorded
     sha256. Replace a byte and this fails. Bump a library without recording
     the new version and this fails. There is no way to change the bytes and
     leave the record saying the old thing.
  2. Every recorded version is the version `CREDITS.md` prints on the row that
     links that library's licence. The prose is checked against the record
     rather than maintained beside it.

**Law 14 -- this does not own a second list of the vendored files.**
`.pantheon/check-licences.py` has that list, as `INVENTORY`, and it is imported
here. A `Vendored` record below is keyed by an `Entry`'s *name*, the files it
covers come from that entry's own globs, and rule 1 fails if either side names
something the other does not. Neither list can grow, shrink or be renamed
without the other following.

**Law 16 -- this never touches the network.** Developers run
`.pantheon/release-gate.py --fast` constantly and offline; a checker that
resolved a registry would make the gate depend on somebody else's uptime. It
reads the repository and fails on internal inconsistency. Asking npm and OSV
whether something *newer* exists is a different question with a different
failure mode, and it lives in `.github/workflows/vendored-freshness.yml`, which
is allowed to need the network because CI has it.

  python3 .pantheon/check-vendored-versions.py              # gate
  python3 .pantheon/check-vendored-versions.py --report     # the table
  python3 .pantheon/check-vendored-versions.py --max-age-days 180
  python3 .pantheon/check-vendored-versions.py --json       # for the workflow

**`checked` is not a ratchet by default.** It is the date somebody last
confirmed against upstream that this version is the current one. Failing the
offline gate because a calendar day passed would redden CI on a repository
nobody changed, which teaches people to ignore it. `--max-age-days` exists for
whoever wants that ratchet; the freshness workflow is what actually goes red
when a newer release exists, because that is a fact about the world and not
about the clock.

**Two entries delegate instead of re-pinning.** `static/lib/pyodide/` and
`static/lib/swagger-ui/` were vendored by `scripts/fetch-pyodide.py` and
`scripts/fetch-swagger-ui.py`, which already write a `MANIFEST.json` holding
each file's sha256 and the package version. Copying those hashes here would be
the same defect this file exists to prevent, one level up. So those records
carry `manifest=` instead of `files=`, the hashes are read out of the manifest,
and the manifest's own `version` has to agree with the one recorded here.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib.util
import json
import pathlib
import signal
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT / ".pantheon") not in sys.path:
    sys.path.insert(0, str(ROOT / ".pantheon"))
from ledger.source import tracked_files  # noqa: E402  (`B571`)

# The root this checker fingerprints. `check-licences.py` scans four roots for
# *attribution*; this one is about released library versions, and `static/lib/`
# is where a released third-party library lands. `static/fonts/` and
# `static/icons/` hold assets whose entries are font families and vendor marks
# rather than versioned releases, and `library/` holds prose. Widening this is
# one string plus the records to match, and rule 1 will say exactly which
# records are missing.
FINGERPRINTED_ROOT = "static/lib/"


def _load_licences():
    """`check-licences.py` has a hyphen in its name, so it is loaded by path."""
    spec = importlib.util.spec_from_file_location(
        "_pantheon_check_licences", ROOT / ".pantheon" / "check-licences.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Inside:
    """A package the bundle carries, at the version the shipped bytes say.

    `B336`. `check-licences.py` rule 7 answers *which* packages are inside a
    bundle; nothing answered *which release* each one is, so the fact that
    html2pdf.js 0.14.0 ships jsPDF 4.0.0 and DOMPurify 3.3.1 — neither of them
    its own project's current release — lived in a roadmap row and in nothing a
    machine read.

    `witness` is a literal string that has to be present in `where` (the
    bundle, or its extracted sidecar). That is the whole point: the version is
    not asserted, it is *read out of the artifact*, so replacing the bundle
    with one carrying a different jsPDF fails here until somebody re-measures.

    `osv_known` works exactly as it does on `Vendored`, and matters more: these
    are the advisories the freshness workflow counts every week against the
    versions actually inside the file, and each excuse is written beside the
    version it excuses, so a bump orphans them and somebody has to look again.
    """

    def __init__(self, package, version, witness, where=None, osv_known=None,
                 behind_ok=None, note=None):
        self.package = package
        self.version = version
        self.witness = witness
        self.where = where
        self.osv_known = dict(osv_known or {})
        self.behind_ok = behind_ok
        self.note = note


class Vendored:
    """What release a vendored library is, and the bytes that prove it.

    `entry` is the `name` of the `check-licences.py` INVENTORY entry this
    covers — the join that keeps one list of files rather than two.

    `files` maps a repository path to its sha256. `manifest` is the alternative:
    a `MANIFEST.json` already written by a fetch script, whose `files` map and
    `version` are read instead. Exactly one of the two is given.

    `credits` is the literal string `CREDITS.md` has to carry on the row that
    links this library's licence text — usually `v<version>`, but Pyodide's row
    has never used the `v` and reading the tree is better than reformatting it.

    `source` is where the bytes came from, written down because "it is on a CDN
    somewhere" is how `node-qrcode` became unidentifiable. `build` is set where
    upstream publishes no browser artifact and we produced one: it is the exact
    command, so the bytes are reproducible rather than merely present.

    `behind_ok` and `osv_known` are what keep the freshness workflow from being
    a light that is always on. `behind_ok` names the roadmap row that owns the
    decision not to bump this library yet; a library that is behind upstream and
    names no row fails that workflow. `osv_known` maps an advisory id to why a
    hit against *this* version is not a live vulnerability here — written beside
    the version it excuses, so that bumping the version leaves behind an excuse
    that no longer matches anything and somebody has to look again. Neither
    field can silence the offline check: bytes are bytes.
    """

    def __init__(self, entry, package, version, checked, source, credits,
                 files=None, manifest=None, registry="npm", build=None, note=None,
                 behind_ok=None, osv_known=None, contains=(), dist_tag="latest"):
        self.entry = entry
        self.package = package
        self.version = version
        self.checked = checked
        self.source = source
        self.credits = credits
        self.files = dict(files or {})
        self.manifest = manifest
        self.registry = registry
        self.build = build
        self.note = note
        self.behind_ok = behind_ok
        self.osv_known = dict(osv_known or {})
        # `B336`. What this bundle carries, at the version its bytes say.
        self.contains = tuple(contains)
        # `B335`. Which npm dist-tag is the right comparison. Pyodide is why
        # this is a field: `dist-tags.latest` is 314.x, a CPython-aligned line
        # that 0.27.x does not belong to, so asking for `latest` reports a
        # library on a maintained line as permanently behind — a light that is
        # always on. The 0.27 line's own tag is `stable-0.27`. `B2215`
        # (2026-11-24): Pyodide is on `latest` itself now (314.0.8) and no
        # record names another tag; the field stays for the next side line.
        self.dist_tag = dist_tag


# ---------------------------------------------------------------------------
# The record. Every sha256 below was computed from the bytes in this commit;
# `--report` recomputes them, so a hand-edited hash is a hash that fails.
# ---------------------------------------------------------------------------

VENDORED = [
    Vendored(
        "highlight.js", "@highlightjs/cdn-assets", "11.13.0", "2026-12-22",
        "https://registry.npmjs.org/@highlightjs/cdn-assets/-/cdn-assets-11.13.0.tgz",
        "v11.13.0",
        files={"static/lib/highlight.min.js":
               "06304a5de1d3fa5b5d4029e6036b083d061e9f023f27e1ee9cc03a504fa92aba"},
        note="Bumped from 11.12.0 on 2026-12-22 (B3202, the monthly dependency audit). "
             "No CVE at any version and no scanner will ever flag it. 11.12.0 "
             "carries unnumbered ReDoS fixes in the C/C++ and XML grammars, "
             "recorded only in the project's own CHANGES.md, and we highlight "
             "code the user did not write (B332).",
    ),
    Vendored(
        "SheetJS / xlsx", "xlsx", "0.20.3", "2026-09-16",
        "https://cdn.sheetjs.com/xlsx-0.20.3/",
        "v0.20.3",
        registry="sheetjs",
        osv_known={
            "GHSA-4r6h-8v6p-xvw6":
                "CVE-2023-30533, fixed upstream in 0.19.3. The npm advisory "
                "range is {introduced: 0} with no `fixed` event — 0.19.3 was "
                "never published to npm for a range to close against — so it "
                "matches 0.20.3 exactly as it matches 0.1.0. B333.",
            "GHSA-5pgg-2g8v-p4x9":
                "CVE-2024-22363, fixed upstream in 0.20.2. Same unbounded npm "
                "range, same reason. B333.",
        },
        files={"static/lib/xlsx.full.min.js":
               "cc015130aa8521e7f088f88898eba949ccdcbfb38df0bd129b44b7273c3a6f41"},
        note="NOT on npm and deliberately so. npm's `xlsx` dist-tags.latest is "
             "0.18.5 from 2022 — OLDER than this — so npm-based scanners report "
             "us vulnerable to CVE-2023-30533 and CVE-2024-22363 and are wrong, "
             "and `npm install xlsx` would downgrade us into both. See B333 and "
             "the SheetJS section of CREDITS.md before 'fixing' this.",
    ),
    Vendored(
        "docx", "docx", "9.21.0", "2026-12-27",
        "https://registry.npmjs.org/docx/-/docx-9.21.0.tgz",
        "v9.21.0",
        files={"static/lib/docx.umd.min.js":
               "9deccb1d8c097f1c97c4bb506ea87265a152fde5fc9e5799ceeef06b1d93a898"},
        note="Bumped from 9.16.0 on 2026-12-22 and to 9.21.0 on 2026-12-27 (B3202, the monthly dependency audit). "
             "Bumped from 9.7.1 on 2026-11-24 (B2219, D-2026-11-24-04, which "
             "overrides D-2026-10-29-02 §4's hold and closes B1673); 8.5.0 -> "
             "9.7.1 was B424. Upstream's `dist/index.umd.cjs` byte for byte, "
             "from the tarball the registry's `dist.integrity` vouched for. "
             "Between the two, docx dropped JSZip for `fflate`, its XML "
             "libraries and every Node polyfill: the build now names two "
             "packages (`fflate`, `nanoid`) where 9.7.1 named 45, and loaded as "
             "a script it adds `docx` to the page and nothing else (9.7.1 also "
             "installed JSZip's `setImmediate`). `exportAsDocx`'s "
             "`word/document.xml` body for Pantheon's shapes is still "
             "byte-identical to 8.5.0's, and the endnotes part and font-table "
             "relationship B424 gained are still there (tests/test_a_word_"
             "export_keeps_its_body_and_gains_the_parts_8_5_0_left_out.py). "
             "The `nanoid` inside is past GHSA-28wg-ghj8-5hjv's fix (its loop "
             "reads `i-- > 0`, read off the bytes), and with JSZip gone there "
             "is no inner version banner left for `contains=` to pin.",
    ),
    Vendored(
        "mammoth.js", "mammoth", "1.13.1", "2026-12-22",
        "https://registry.npmjs.org/mammoth/-/mammoth-1.13.1.tgz",
        "v1.13.1",
        files={"static/lib/mammoth.browser.min.js":
               "766d130ab1feed41391ca340ac880f04452688d435d696859b9e2f5c8bbbc10e"},
        note="Bumped from 1.13.0 on 2026-12-22 (B3202, the monthly dependency audit). "
             "Bumped from 1.12.3 on 2026-11-24 (B2216, D-2026-11-24-04); "
             "1.8.0 -> 1.12.3 was B331. Upstream's `mammoth.browser.min.js` "
             "byte for byte. 1.13.0 replaces bluebird with native promises "
             "(637 KB -> 405 KB; `bluebird` leaves the bundle and keeps its "
             "text, tests/test_bundled_package_notices.py), reads w:customXml "
             "children and moved-revision paragraphs, and escapes more in its "
             "Markdown writer. Pantheon awaits `convertToHtml`, which was only "
             "ever documented as a promise, so the change of promise type does "
             "not reach it (tests/test_vendored_libraries_still_work.py drives "
             "the shipped file).",
    ),
    # `B421`, 2026-10-29 (`D-2026-10-29-02` §2). The `html2pdf.js` record is
    # GONE with its bundle, and with it the twenty-seven advisory excuses
    # written for the jsPDF 4.0.0 and DOMPurify 3.3.1 inside it (`B336`): the
    # versions they excused are no longer shipped, so there is nothing left for
    # them to excuse. The attribution stays in check-licences.py with empty
    # patterns, as `B338`'s did. In its place, the three libraries the fallback
    # PDF now runs on, each upstream's own published file, each its own record,
    # each bumpable on its own.
    Vendored(
        "jsPDF", "jspdf", "4.2.1", "2026-10-29",
        "https://registry.npmjs.org/jspdf/-/jspdf-4.2.1.tgz",
        "v4.2.1",
        files={"static/lib/jspdf.umd.min.js":
               "e6551fcdc32f09d6853b2c5126d18d01d9447e0da618a41a11ebeee0f6c20d54"},
        note="B421. Upstream's `dist/jspdf.umd.min.js` byte for byte. Zero "
             "advisories (OSV, 2026-10-29), against the nine — one CRITICAL — "
             "that the 4.0.0 inside html2pdf.js 0.14.0 carried. Its own "
             "`html()` draws the fallback PDF; html2canvas and DOMPurify are "
             "looked up on `window` when it runs, which is why they are files "
             "of their own rather than inside it.",
    ),
    Vendored(
        "html2canvas", "html2canvas", "1.4.1", "2026-10-29",
        "https://registry.npmjs.org/html2canvas/-/html2canvas-1.4.1.tgz",
        "v1.4.1",
        files={"static/lib/html2canvas.min.js":
               "e87e550794322e574a1fda0c1549a3c70dae5a93d9113417a429016838eab8cb"},
        note="B421. Upstream's `dist/html2canvas.min.js` byte for byte — the "
             "same release html2pdf.js 0.14.0 bundled, now a file of its own. "
             "Current, and zero advisories (OSV, 2026-10-29).",
    ),
    Vendored(
        "DOMPurify", "dompurify", "3.5.2", "2026-12-22",
        "https://registry.npmjs.org/dompurify/-/dompurify-3.5.2.tgz",
        "v3.5.2",
        files={"static/lib/purify.min.js":
               "4393b00a2550753ce7ea2b54034f88d9a0759242af9d28c4315823ee52aaf4f9"},
        note="Bumped from 3.5.0 on 2026-12-22 (B3202, the monthly dependency audit). "
             "B421 took 3.4.17 as its own file; B2216 (2026-11-24, "
             "D-2026-11-24-04) moved it to 3.5.0, upstream's `dist/purify.min.js` "
             "byte for byte. On Pantheon's path: `_rasterisePdf` hands jsPDF's "
             "`html()` a string, and `html()` sanitises a string with this "
             "before it is put into the page (driven in tests/test_the_fallback_"
             "pdf_is_jspdfs_own_with_its_links_in_a_browser.py and "
             "tests/harness/jspdf_export_chain.js, which pin the version read "
             "from the shipped file).",
    ),
    # `B1674`, 2026-10-29 (`D-2026-10-29-03` §3, "Inter + a CJK font"). The
    # faces the fallback PDF embeds for what jsPDF's built-in fonts cannot
    # draw, fetched only by a document that needs them (`static/js/document.js`
    # `PDF_FONTS`). Neither is on npm: `registry="github"` puts each under the
    # freshness job's *Could not be asked*, to be checked by hand at `source`.
    Vendored(
        "Inter", "rsms/inter", "4.1", "2026-10-29",
        "https://github.com/rsms/inter/releases/download/v4.1/Inter-4.1.zip",
        "v4.1",
        registry="github",
        files={
            "static/lib/pdf-fonts/Inter-Regular.ttf":
                "40d692fce188e4471e2b3cba937be967878f631ad3ebbbdcd587687c7ebe0c82",
            "static/lib/pdf-fonts/Inter-Bold.ttf":
                "288316099b1e0a47a4716d159098005eef7c0066921f34e3200393dbdb01947f",
            "static/lib/pdf-fonts/Inter-Italic.ttf":
                "bbc051dd204b5019a1aa0bc0ae2aa8a05ab13e7a3f979fa357631dc7feb6833a",
            "static/lib/pdf-fonts/Inter-BoldItalic.ttf":
                "948405a16cdc62701da5f4005ed068ca5f4d27061d98f7974ccfc37831d9581d",
        },
        note="B1674. The v4.1 release zip's `extras/ttf/` faces byte for "
             "byte (the zip, 33,707,794 bytes, sha256 9883fdd4a49d4fb6"
             "6bd8177ba6625ef9a64aa45899767dde3d36aa425756b11e, downloaded "
             "2026-10-29; Inter publishes no checksum to hold it to). The same "
             "zip's `extras/woff-hinted/` holds static/fonts/Inter-{Regular,"
             "Medium,SemiBold}.woff2 byte for byte, which is how the UI's own "
             "faces were found to be this release too; they are outside this "
             "file's root, so only the four `.ttf`s are fingerprinted here. "
             "TrueType because jsPDF embeds `glyf` outlines and not WOFF2. "
             "B1687: static/js/pdfFontCoverage.js is read out of Regular "
             "(which characters it draws, decided before it is fetched) — "
             "a bump re-runs `node scripts/build-pdf-font-coverage.mjs`. "
             "B1691: and scripts/build-pdf-cjk-font.py, whose symbols face "
             "holds what Regular does not draw.",
    ),
    Vendored(
        "Noto Sans CJK", "notofonts/noto-cjk", "2.004", "2026-10-29",
        "https://raw.githubusercontent.com/notofonts/noto-cjk/Sans2.004/Sans/Variable/TTF/"
        "NotoSansCJKsc-VF.ttf",
        "v2.004",
        registry="github",
        # `B1691`: one command builds both faces, so both build records
        # carry it (rule 7 holds each file to this record's command).
        build="python3 scripts/build-pdf-cjk-font.py NotoSansCJKsc-VF.ttf "
              "static/lib/pdf-fonts",
        files={
            "static/lib/pdf-fonts/NotoSansCJKsc-Regular.subset.ttf":
                "5e89eb7fae7353b6760ca6de6daa04d548ffa2b76be35bdb069fad9908e98a9f",
            "static/lib/pdf-fonts/NotoSansCJKsc-Symbols.subset.ttf":
                "34522edadec558fa828a223237a33e91b1f39b58995676210e55b355ac131911",
        },
        note="B1674. Built, not upstream's bytes: Noto Sans CJK SC's "
             "variable TrueType at tag Sans2.004 (36,144,788 bytes, sha256 "
             "990c807e79c25662a5a9ecf7f971baeb2bf2eab9a559e5ecf15cdfdb8561d21f "
             "— the build refuses any other; the same bytes from `main` on "
             "2026-10-29, and Noto publishes no checksum), cut to the "
             "characters GB 2312, Big5, JIS X 0208 and KS X 1001 encode plus "
             "the kana, CJK punctuation and fullwidth blocks (20,340 glyphs), "
             "its weight fixed at 400 (the file's default instance is Thin), "
             "and named Regular. 6.4 MB, which with Inter's four faces is "
             "the 8 MB the owner's 5-10 MB allowed. The same bytes on every "
             "run with fontTools 4.66.1. What it leaves out: Hangul syllables "
             "outside KS X 1001's 2,350, ideographs outside the four sets "
             "(Extension A and beyond), and anything past U+FFFF, which "
             "jsPDF cannot address; the export names those it cannot draw. "
             "B1691: the same build cuts a second face from the same source, "
             "NotoSansCJKsc-Symbols.subset.ttf (73,336 bytes, 532 characters "
             "in 521 glyphs): what the source draws in the symbol and "
             "punctuation blocks (box drawing, blocks, maths, enclosed "
             "numbers, dingbats) and four small blocks outside the CJK "
             "face's, less what Windows-1252 and Inter-Regular.ttf draw — so "
             "a Latin document's `├──` fetches 73 KB, not 6.4 MB. The CJK "
             "face's bytes did not move.",
    ),
    # B338, 2026-09-17. The `node-qrcode` record is GONE, because the bytes
    # are: `static/lib/qrcode.min.js` was loaded by nothing and is no longer
    # shipped. This file fingerprints what we serve, so a record for a file
    # that is not there would be a hash over nothing — rule 1 says NO BYTES and
    # rule 3 says GHOST, and both are right. The *attribution* stays, with
    # empty patterns, in check-licences.py's INVENTORY; that is a different
    # question with a different answer (`Law 1`), and CREDITS.md says which
    # release was the last to carry the file.
    Vendored(
        "KaTeX", "katex", "0.19.3", "2026-12-27",
        "https://registry.npmjs.org/katex/-/katex-0.19.3.tgz",
        "v0.19.3",
        files={
            "static/lib/katex/katex.min.js":
                "77f0f3640297ee2311544427574bb0566b641b75a32fd5efc5aff8727cb3d73a",
            "static/lib/katex/katex.min.css":
                "ec8d7bb3a153f90c47853d8759e63cb60154ddb1f06f8d46b815c26e6a23da96",
        },
        note="Bumped from 0.19.1 on 2026-12-27 (B3202, the monthly dependency audit). "
             "Bumped from 0.16.22 on 2026-09-17 (B335), across two 0.x minors "
             "that are both semver-breaking. Zero advisories either side. "
             "0.17.0's break is the internal `__defineFunction` extension API "
             "and 0.18.0's is the CSS class prefix (`base` -> `katex-base`, "
             "`strut` -> `katex-strut`); Pantheon calls `renderToString` and "
             "its own stylesheet names only `.katex` and `.katex-display`, "
             "both unchanged. All twenty font faces are byte-identical between "
             "0.16.22 and 0.18.7, so the fonts moved version and not bytes. "
             "0.18.2 also carries an unnumbered prototype-pollution fix in "
             "settings, recorded because no scanner will ever flag it (B332's "
             "shape). Bumped 0.18.7 -> 0.19.1 on 2026-11-24 (B2217): 0.19.0's "
             "break routes a character with no font metrics through `strict` "
             "(code symbolNotInFont); the call site passes no `strict`, so it "
             "stays a console warning and the formula still typesets — "
             "tests/test_vendored_bumps_still_render.py drives both.",
    ),
    Vendored(
        "KaTeX fonts", "katex", "0.19.3", "2026-12-27",
        "https://registry.npmjs.org/katex/-/katex-0.19.3.tgz",
        "v0.19.3",
        files={
            "static/lib/katex/fonts/KaTeX_AMS-Regular.woff2":
                "0cdd387c9590a1a9f9794560022dbb59654a7d86f187aa0c81495ad42d3a7308",
            "static/lib/katex/fonts/KaTeX_Caligraphic-Bold.woff2":
                "de7701e42cf1f4cf0b766c03fb27977207eee2f4fd5d76fa82188406da43ea4c",
            "static/lib/katex/fonts/KaTeX_Caligraphic-Regular.woff2":
                "5d53e70ad607c2352162dec9e0923fb54ecdafaccbf604cd8dcf7d00facb989b",
            "static/lib/katex/fonts/KaTeX_Fraktur-Bold.woff2":
                "74444efd593c005e3f4573b44524704c0af0a937fe911cca9e94068d0d140d3f",
            "static/lib/katex/fonts/KaTeX_Fraktur-Regular.woff2":
                "51814d270d06ff0255dba0799994fa4d8c84d11f09951d47595f4abb1f3602dc",
            "static/lib/katex/fonts/KaTeX_Main-Bold.woff2":
                "0f60d1b897938ec918c8ce073092411baf9438f6739465693ff18b0f9d20b021",
            "static/lib/katex/fonts/KaTeX_Main-BoldItalic.woff2":
                "99cd42a3c072d918f2f44984a807cf7aa16e13545fd0875fc07c6c65f99e715b",
            "static/lib/katex/fonts/KaTeX_Main-Italic.woff2":
                "97479ca6cce906abc961ecac96faa5f9ca2e61b8e7670d475826bcdee9a7c267",
            "static/lib/katex/fonts/KaTeX_Main-Regular.woff2":
                "c2342cd8b869e01752a9321dc17213fc40d4d04c79688c1d43f2cf316abd7866",
            "static/lib/katex/fonts/KaTeX_Math-BoldItalic.woff2":
                "dc47344dbb6cb5b655c8460d561f4df5f501b90c804ad3c6cec65fe322351ab1",
            "static/lib/katex/fonts/KaTeX_Math-Italic.woff2":
                "7af58c5ec8f132a2ddde9027c6d7814decce4d3b822a11192a42a20e2e973264",
            "static/lib/katex/fonts/KaTeX_SansSerif-Bold.woff2":
                "e99ae51144bf1232efcc1bfe5add36262c6866b0faab24fa75740e1b98577a62",
            "static/lib/katex/fonts/KaTeX_SansSerif-Italic.woff2":
                "00b26ac825e2095056396e0553b8ac26d3f8ad158c3826e28b4c45b385c4714a",
            "static/lib/katex/fonts/KaTeX_SansSerif-Regular.woff2":
                "68e8c73ef42afd3ccec58bf0fba302cce448938e7fc020a5e31f8a952eee1342",
            "static/lib/katex/fonts/KaTeX_Script-Regular.woff2":
                "036d4e95149b69ff9bcc0cd55771efeb25ffa3947293e69acd78d5ac328c684b",
            "static/lib/katex/fonts/KaTeX_Size1-Regular.woff2":
                "6b47c40166b6dbe21a5dfca7718413f2147fd2399be1ba605d8ad39cedf25dfe",
            "static/lib/katex/fonts/KaTeX_Size2-Regular.woff2":
                "d04c54219f9eaec6d4d4fd42dfb28785975a4794d6b2fc71e566b9cd6db842dd",
            "static/lib/katex/fonts/KaTeX_Size3-Regular.woff2":
                "73d591271b1604960cb10bb90fee021670af7297017e0e98480b332d11f51995",
            "static/lib/katex/fonts/KaTeX_Size4-Regular.woff2":
                "a4af7d414440a1c1790825cfb700cf9cf43b0f2c4b04f0ebc523011ad9853ec0",
            "static/lib/katex/fonts/KaTeX_Typewriter-Regular.woff2":
                "71d517d67827787cfabdf186914cc3358eda539e37931941f2b2fd4a21f68c0b",
        },
        note="Bumped from 0.19.1 on 2026-12-27 (B3202, the monthly dependency audit). "
             "Shipped with KaTeX and versioned with it — the fonts are in the "
             "same npm tarball. The row CREDITS.md links the OFL text from is "
             "in the font table rather than the library table, and it carries "
             "the version now; before 2026-09-16 it carried none, so a font "
             "swap and a KaTeX bump looked the same from the credits file. "
             "Every one of the twenty is byte-identical at 0.16.22 and 0.18.7 "
             "— checked face by face on 2026-09-17 — so the 0.18.7 bump moved "
             "this record's version and not one byte under it, and the hashes "
             "below are unchanged on purpose. The same held at 0.19.1, checked "
             "face by face on 2026-11-24 (B2217).",
    ),
    Vendored(
        "Mermaid", "mermaid", "12.3.0", "2026-11-24",
        "https://registry.npmjs.org/mermaid/-/mermaid-12.3.0.tgz",
        "v12.3.0",
        files={"static/lib/mermaid.min.js":
               "336df803d87a38b70a01e736e666c8f7601d2ce42f5e47c8fafe5d721074b9a3"},
        note="Bumped from 11.17.2 on 2026-11-24 (B2220, D-2026-11-24-04, which "
             "overrides D-2026-10-29-02 §5 and closes B423); 11.16.1 -> 11.17.2 "
             "was B335. 12.0.0 made ELK the default layout for seven diagram "
             "types and redux-color/neo the default theme/look for ten. "
             "static/js/markdown/mermaidTheme.js now names `layout: 'dagre'` and "
             "`look: 'classic'` — 11.x's defaults — and Mermaid 12 resolves "
             "front matter, then initialize(), then a type's default, so every "
             "diagram resolves to dagre/classic unless its own front matter "
             "asks otherwise (measured after `parse()` for flowchart, sequence, "
             "ER, state and class, tests/test_vendored_bumps_still_render.py). "
             "12.0.0 also fixed B883's echo: an unknown theme name now reads "
             "back as `default`. The bundle grows 3.57 MB -> 5.54 MB, mostly "
             "elkjs (EPL-2.0 OR GPL-3.0-or-later, now inside it and declared "
             "in check-licences.py), and B423 measured the browser floor rising "
             "to Safari 17.4 / ES2024. The vscode-* packages inside moved to "
             "jsonrpc 9.0.3 and protocol/types 3.18.4, same MIT text. Not "
             "rendered in a browser here: run()/render() need a real SVG tree.",
        behind_ok="B3206 — Mermaid 13.0.0 is a major release; it waits for a "
                  "render check of every diagram type Pantheon draws, as 12.0.0 "
                  "did (B2220). Filed by the monthly dependency audit, 2026-12-22.",
        contains=(
            # `B2219` moved rule 6's subject here when docx stopped carrying
            # JSZip: Mermaid's esbuild bundle keeps DOMPurify's own banner.
            Inside(
                "dompurify", "3.4.17", "@license DOMPurify 3.4.17",
                behind_ok="B2220 — Mermaid 12.3.0 (npm latest, 2026-11-24) "
                          "bundles DOMPurify 3.4.17; 3.5.0 arrives with a "
                          "Mermaid built against it.",
                note="The sanitiser between a diagram's labels and the page. "
                     "Read out of DOMPurify's own `@license` banner, which "
                     "esbuild keeps. 3.4.12 inside 11.17.2.",
            ),
        ),
    ),
    Vendored(
        "CodeMirror", "@codemirror/view", "6.44.5", "2026-12-27",
        "https://registry.npmjs.org/@codemirror/view/-/view-6.44.5.tgz",
        "v6.44.5",
        build="cd scripts/codemirror && npm ci && npm run build",
        files={"static/lib/codemirror/codemirror.min.js":
               "4d71bae4b86f46978e1f338901c37819db8d209f6f7552b201ada684ac480788"},
        note="`code-ide` P2 (B2321), the Code surface's editor. Built, not "
             "upstream's bytes: CodeMirror 6 ships ES modules that import "
             "each other by package name, so esbuild bundles "
             "scripts/codemirror/entry.mjs into one ES module. Every package "
             "is pinned exactly in scripts/codemirror/package.json and its "
             "lockfile, all at npm `latest` on 2026-12-02 (state 6.7.6, "
             "commands 6.11.2, language 6.13.1, search 6.7.3, autocomplete "
             "6.20.4, lint 6.9.8, merge 6.13.0, lsp-client 6.3.1, the "
             "fourteen lang-* packs, legacy-modes 6.5.5, @replit vim 6.4.0 "
             "and emacs 6.1.0); the full list and versions are in "
             ".pantheon/vendored-builds/codemirror.json. lsp-client asks for "
             "marked ^15; the build overrides it to 18.4.0 (latest), whose "
             "`Marked` class and synchronous `parse` lsp-client calls are "
             "unchanged. The same bytes on every `npm ci && npm run build` "
             "(measured twice). No legal comment survives minification, so "
             "the record is the only witness of what is inside. `code-ide` "
             "P13 (B2333) added @codemirror/collab 6.1.1 (latest on "
             "2026-12-05), CodeMirror's own protocol for editing one "
             "document together. B2489 (2026-12-09) exports `gfm` (Table, "
             "TaskList, Strikethrough from @lezer/markdown 1.8.3, already "
             "bundled under lang-markdown) for the documents editor's Visual "
             "view; no package changed, and the new bytes are the same on "
             "every `npm ci && npm run build` (measured three times). "
             "`code-ide` P33 (B2640, 2026-12-22) adds the parsers for Vue "
             "(lang-vue 0.1.3), Angular (lang-angular 0.1.4), SCSS and Sass "
             "(lang-sass 6.0.2, @lezer/sass), Less (lang-less 6.0.2), Jinja "
             "(lang-jinja 6.0.1), Liquid (lang-liquid 6.3.4) and Svelte "
             "(@replit/codemirror-lang-svelte 6.0.0), every one MIT and at npm "
             "`latest` that day, and exports legacy-modes' F# and Visual "
             "Basic; one copy of state, language and the Lezer runtime still, "
             "and the same bytes on two builds. B3203 "
             "(2026-12-22, the monthly dependency audit) moved view to 6.44.4 (published that morning) and on 2026-12-27 to 6.44.5, "
             "lang-java 6.0.3, lang-yaml 6.1.4 and lsp-client 6.3.2, all npm "
             "`latest` that day; rebuilt on top of P33, the bytes are the same "
             "on every `npm ci && npm run build` (measured twice).",
    ),
    Vendored(
        "xterm.js", "@xterm/xterm", "6.0.0", "2026-12-02",
        "https://registry.npmjs.org/@xterm/xterm/-/xterm-6.0.0.tgz",
        "v6.0.0",
        build="cd scripts/xterm && npm ci && npm run build",
        files={"static/lib/xterm/xterm.min.js":
               "c298f0e7a3dfa69c47436690bd34f4608a3fccc6e7f27fddc66def72af54ee39",
               "static/lib/xterm/xterm.css":
               "854a7c0fb70e8b1a083c16797ab827299fb18744f5ad34f227b48337e33293c6"},
        note="`code-ide` P3 (B2322), the Code surface's terminal. Built, not "
             "upstream's bytes: the core and four addons (fit 0.11.0, search "
             "0.16.0, unicode11 0.9.0, webgl 0.19.0, all npm `latest` on "
             "2026-12-02) are bundled by esbuild from scripts/xterm/entry.mjs "
             "into one ES module, pinned exactly in scripts/xterm/package.json "
             "and its lockfile; xterm.css is the core's own stylesheet copied "
             "unchanged. The same bytes on every build (measured twice). "
             "addon-web-links and addon-clipboard are left out: one opens "
             "pages from terminal text, the other writes the clipboard from "
             "an escape sequence a program prints.",
    ),
    Vendored(
        "Pyodide", "pyodide", "314.0.8", "2026-11-24",
        "https://registry.npmjs.org/pyodide/-/pyodide-314.0.8.tgz",
        "314.0.8",
        manifest="static/lib/pyodide/MANIFEST.json",
        note="Hashes are not repeated here — scripts/fetch-pyodide.py owns "
             "them and writes MANIFEST.json. `B2215` (`D-2026-11-24-04`, the "
             "owner's *\"all dependencies at the newest version\"*) moved "
             "this from 0.27.5 on the `stable-0.27` line to 314.0.8, npm's "
             "`latest`: the CPython-aligned line Pyodide now releases on, "
             "Python 3.14.2 in place of 3.12.7. Two things changed under "
             "Pantheon and both are handled. The runtime's JavaScript is "
             "`pyodide.asm.mjs`, an ES module `pyodide.js` loads with "
             "`import()` (0.28 on), so the sandbox's classic Worker now "
             "imports a module from the opaque-origin frame: core/middleware.py "
             "already gives /static/lib/pyodide/ `Access-Control-Allow-Origin: "
             "*` and app.py serves `.mjs` as JavaScript, and both are pinned by "
             "tests now. And `enableRunUntilComplete` (on by default since "
             "0.27.7): measured under node with the sandbox's own wrapper, "
             "0.27.5 answered `loop.run_until_complete(f())` with a pending "
             "Task printed as if it were the result; 314.0.8 runs it where the "
             "browser has JS Promise Integration and otherwise raises "
             "*RuntimeError: WebAssembly stack switching not supported*, which "
             "the wrapper prints as the run's traceback "
             "(tests/test_the_python_sandbox_runs_on_the_vendored_pyodide.py). "
             "pythonSandbox.js passes the flag explicitly so a default that "
             "moves again does not move it. Not driven in a browser here.",
    ),
    Vendored(
        "Swagger UI", "swagger-ui-dist", "5.36.0", "2026-11-24",
        "https://registry.npmjs.org/swagger-ui-dist/-/swagger-ui-dist-5.36.0.tgz",
        "v5.36.0",
        manifest="static/lib/swagger-ui/MANIFEST.json",
        note="Bumped from 5.32.15 on 2026-09-17 (B335) through "
             "scripts/fetch-swagger-ui.py, which verified the registry's own "
             "dist.integrity before opening the tarball and re-pinned both "
             "hashes. Zero advisories either side. The extracted sidecar "
             "licenses/swagger-ui-bundle.js.LICENSE.txt is BYTE-IDENTICAL at "
             "5.32.15 and 5.33.0, which is how the bump was shown to add no "
             "undeclared package — and reading that sidecar at all is B339, "
             "which found React and ten others shipping in here with no notice "
             "anywhere. Hashes are not repeated here; the fetch script owns "
             "them and writes MANIFEST.json. Bumped 5.33.0 -> 5.36.0 on "
             "2026-11-24 (B2218) the same way; this time the sidecar moved "
             "(DOMPurify 3.4.13 -> 3.4.17 inside, regenerator-runtime's notice "
             "added), and both names were already claimed in check-licences.",
    ),
]


def sha256(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def tracked_lib_files() -> list[str]:
    return tracked_files(FINGERPRINTED_ROOT, root=ROOT)


def credit_lines(credits: str, licence_text: str) -> list[str]:
    """The CREDITS.md lines that link a given licence text."""
    return [ln for ln in credits.splitlines() if f"licenses/{licence_text}" in ln]


def _manifest_files(rec: Vendored, problems: list) -> dict:
    """The {repo path: sha256} a delegating record stands for.

    Returns {} and records a problem when the manifest cannot answer, so the
    caller never silently checks nothing — an empty expectation is how a hash
    check goes green over a file it never read.
    """
    path = ROOT / rec.manifest
    if not path.is_file():
        problems.append(
            f"NO MANIFEST  {rec.entry}: {rec.manifest} is named as the record "
            f"and is not on disk"
        )
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        problems.append(f"BAD MANIFEST {rec.manifest}: {exc}")
        return {}
    if data.get("version") != rec.version:
        problems.append(
            f"VERSION SPLIT {rec.entry}\n"
            f"             {rec.manifest} says {data.get('version')!r}, this "
            f"record says {rec.version!r}.\n"
            f"             One of the two was edited without the other."
        )
    files = data.get("files")
    if not isinstance(files, dict) or not files:
        problems.append(
            f"EMPTY MANIFEST {rec.manifest} records no files, so delegating to "
            f"it checks nothing"
        )
        return {}
    base = str(pathlib.PurePosixPath(rec.manifest).parent)
    return {f"{base}/{name}": digest for name, digest in files.items()}


def check(max_age_days=None, today=None):
    """Every problem found, as a list of printable strings."""
    lic = _load_licences()
    credits = (ROOT / "CREDITS.md").read_text(encoding="utf-8")
    problems: list[str] = []
    today = today or datetime.date.today()

    by_name = {e.name: e for e in lic.INVENTORY}
    records = {r.entry: r for r in VENDORED}

    if len(records) != len(VENDORED):
        seen, dupes = set(), set()
        for r in VENDORED:
            (dupes if r.entry in seen else seen).add(r.entry)
        problems.append(f"DUPLICATE   two VENDORED records for {sorted(dupes)}")

    files = tracked_lib_files()

    # 1 — coverage, both ways. The join with check-licences.py's INVENTORY is
    # what keeps this from being a second list of the same files: an entry that
    # ships bytes under static/lib/ must have a version record, and a version
    # record must name an entry that exists.
    needs_record = set()
    for path in files:
        owners = [e.name for e in lic.INVENTORY if e.matches(path)]
        if not owners:
            # check-licences.py rule 1 owns this failure and says it better.
            continue
        needs_record.update(owners)
    for name in sorted(needs_record):
        if name not in records:
            problems.append(
                f"NO VERSION  {name}\n"
                f"            Ships bytes under {FINGERPRINTED_ROOT} and no "
                f"VENDORED record says which release they are.\n"
                f"            Add one with its version, its source and each "
                f"file's sha256."
            )
    for name in sorted(records):
        if name not in by_name:
            problems.append(
                f"NO ENTRY    {name}\n"
                f"            A VENDORED record names an INVENTORY entry that "
                f"does not exist in check-licences.py.\n"
                f"            The two lists are joined on this name; one of "
                f"them was renamed alone."
            )
        elif name not in needs_record:
            problems.append(
                f"NO BYTES    {name}\n"
                f"            A VENDORED record for an entry that matches no "
                f"tracked file under {FINGERPRINTED_ROOT}.\n"
                f"            Either the files went away or the entry's "
                f"patterns changed."
            )

    # 2, 3 — the recorded bytes are the shipped bytes.
    for name in sorted(records):
        rec = records[name]
        entry = by_name.get(name)
        if entry is None:
            continue
        owned = sorted(p for p in files if entry.matches(p))
        expected = _manifest_files(rec, problems) if rec.manifest else dict(rec.files)
        if rec.manifest and rec.files:
            problems.append(
                f"TWO RECORDS {name} gives both `manifest` and `files`; the "
                f"point of delegating is that there is one record"
            )
        for path in owned:
            want = expected.pop(path, None)
            if want is None:
                # A manifest legitimately does not record itself.
                if rec.manifest and path == rec.manifest:
                    continue
                problems.append(
                    f"UNPINNED    {path}\n"
                    f"            Shipped under {name} and no sha256 is "
                    f"recorded for it. Its bytes can change\n"
                    f"            without anything failing, which is the whole "
                    f"defect this file exists for."
                )
                continue
            got = sha256(ROOT / path)
            if got != want:
                problems.append(
                    f"HASH        {path}\n"
                    f"            recorded {want}\n"
                    f"            shipped  {got}\n"
                    f"            The file was replaced. If that is a version "
                    f"bump, record the new version,\n"
                    f"            the new hash and today's date in "
                    f"`checked`, and say so in CREDITS.md."
                )
        for path in sorted(expected):
            problems.append(
                f"GHOST       {path}\n"
                f"            {name} records a hash for a file git does not "
                f"track under {FINGERPRINTED_ROOT}."
            )

    # 4 — the prose is driven off the record.
    for name in sorted(records):
        rec = records[name]
        entry = by_name.get(name)
        if entry is None or not entry.text:
            continue
        lines = credit_lines(credits, entry.text)
        if not lines:
            # check-licences.py rule 3 owns "linked from nowhere".
            continue
        if not any(rec.credits in ln for ln in lines):
            problems.append(
                f"UNVERSIONED {name}\n"
                f"            CREDITS.md links licenses/{entry.text} and the "
                f"row does not carry {rec.credits!r}.\n"
                f"            A version in prose that nothing checks is the "
                f"version that drifts."
            )

    # 6 — `B336`. A bundle's inner versions are read out of the shipped bytes.
    # `CREDITS.md` and the freshness workflow both said html2pdf.js 0.14.0
    # carried jsPDF 4.0.0 and DOMPurify 3.3.1; until this rule existed, nothing
    # checked that against the file, so a replacement bundle carrying a
    # different jsPDF would have gone in under a record that still said 4.0.0
    # and under twenty-seven advisory excuses that no longer applied to it.
    # (`B421` took that bundle out; `B424`'s docx carries JSZip, read the same
    # way.)
    for name in sorted(records):
        rec = records[name]
        if not rec.contains:
            continue
        entry = by_name.get(name)
        owned = sorted(p for p in files if entry and entry.matches(p))
        for inner in rec.contains:
            where = inner.where or (owned[0] if len(owned) == 1 else None)
            if where is None:
                problems.append(
                    f"NO WITNESS  {name}/{inner.package}: this record covers "
                    f"{len(owned)} files, so `where=` has to say which one "
                    f"carries the version string"
                )
                continue
            path = ROOT / where
            if not path.is_file():
                problems.append(
                    f"NO WITNESS  {name}/{inner.package}: {where} is named as "
                    f"the witness file and is not on disk"
                )
                continue
            blob = path.read_bytes().decode("utf-8", "replace")
            if inner.witness not in blob:
                problems.append(
                    f"INNER       {name}: {inner.package} is recorded as "
                    f"{inner.version}\n"
                    f"            and {where} does not contain "
                    f"{inner.witness!r}.\n"
                    f"            The bundle was replaced with one carrying a "
                    f"different release. Re-measure the\n"
                    f"            inner versions and re-check every "
                    f"`osv_known` reason against the new ones — an\n"
                    f"            excuse written for one version is not an "
                    f"excuse for another (B336)."
                )

    # 7 — `B339`. A self-built artifact's provenance lives in two files: the
    # command is here, the inputs are in `.pantheon/vendored-builds/`. Neither
    # is any use alone, so neither is allowed to exist without the other.
    builds = lic.build_records()
    for name in sorted(records):
        rec = records[name]
        if not rec.build:
            continue
        entry = by_name.get(name)
        owned = sorted(p for p in files if entry and entry.matches(p))
        for path in owned:
            record = builds.get(path)
            if record is None:
                problems.append(
                    f"NO INPUTS   {path}\n"
                    f"            {name} records a build command and no record "
                    f"under .pantheon/vendored-builds/\n"
                    f"            names this file. `check-licences.py` rule 8 "
                    f"cannot state its contents, which is\n"
                    f"            how `dijkstrajs` hid inside `qrcode.min.js` "
                    f"(B337, B339)."
                )
            elif record.get("command") != rec.build:
                problems.append(
                    f"BUILD SPLIT {path}\n"
                    f"            this record's command and "
                    f".pantheon/vendored-builds/{record.get('_record')} "
                    f"disagree.\n"
                    f"            One of the two was edited alone."
                )
    for path, record in sorted(builds.items()):
        owner = None
        for name, rec in records.items():
            entry = by_name.get(name)
            if entry and entry.matches(path):
                owner = rec
                break
        if owner is None or not owner.build:
            problems.append(
                f"ORPHAN BUILD .pantheon/vendored-builds/"
                f"{record.get('_record')} records {path}, and no VENDORED "
                f"record says we build it"
            )

    # 5 — the bookkeeping is a date.
    for name in sorted(records):
        rec = records[name]
        try:
            when = datetime.date.fromisoformat(rec.checked)
        except ValueError:
            problems.append(
                f"BAD DATE    {name}: checked={rec.checked!r} is not an ISO date"
            )
            continue
        if when > today:
            problems.append(
                f"FUTURE      {name}: checked={rec.checked} is in the future"
            )
        elif max_age_days is not None and (today - when).days > max_age_days:
            problems.append(
                f"STALE       {name}: last checked against upstream "
                f"{rec.checked}, {(today - when).days} days ago "
                f"(--max-age-days {max_age_days})"
            )

    return problems


def report() -> None:
    lic = _load_licences()
    by_name = {e.name: e for e in lic.INVENTORY}
    files = tracked_lib_files()
    print(f"{'library':<24} {'version':<12} {'checked':<12} {'files':>5} "
          f"{'bytes':>11}  source")
    print("-" * 110)
    total = 0
    for rec in VENDORED:
        entry = by_name.get(rec.entry)
        owned = sorted(p for p in files if entry and entry.matches(p))
        size = sum((ROOT / p).stat().st_size for p in owned)
        total += size
        print(f"{rec.entry:<24} {rec.version:<12} {rec.checked:<12} "
              f"{len(owned):>5} {size:>11,}  {rec.source}")
        for p in owned:
            print(f"    {sha256(ROOT / p)}  {p}")
        if rec.build:
            print(f"    built: {rec.build}")
        for inner in rec.contains:
            where = inner.where or (owned[0] if len(owned) == 1 else "?")
            print(f"    contains {inner.package}@{inner.version}"
                  f"  ({inner.witness!r} in {where})")
    print("-" * 110)
    print(f"{len(VENDORED)} libraries · {len(files)} files · {total:,} bytes")


def as_json() -> None:
    print(json.dumps([
        {"entry": r.entry, "package": r.package, "registry": r.registry,
         "version": r.version, "checked": r.checked, "source": r.source,
         "built": bool(r.build), "behind_ok": r.behind_ok,
         "dist_tag": r.dist_tag,
         "osv_known": r.osv_known,
         # `B426`. What we ship, by hash, so the freshness workflow can ask
         # whether upstream's own tarball holds these bytes.
         "files": _manifest_files(r, []) if r.manifest else dict(r.files),
         # `B336`. The packages inside the bundle, at the versions its bytes
         # carry. The freshness workflow asks OSV about these by name, which is
         # the difference between "a roadmap row says twenty-seven advisories"
         # and a machine counting them every week.
         "contains": [
             {"package": i.package, "version": i.version,
              "behind_ok": i.behind_ok, "osv_known": i.osv_known}
             for i in r.contains
         ]}
        for r in VENDORED
    ], indent=2))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--report", action="store_true",
                    help="print the table, hashes recomputed from the tree")
    ap.add_argument("--json", action="store_true",
                    help="the record as JSON, for the freshness workflow")
    ap.add_argument("--max-age-days", type=int, default=None,
                    help="also fail when a `checked` date is older than this")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    if args.json:
        as_json()
        return 0
    if args.report:
        report()
        return 0

    problems = check(max_age_days=args.max_age_days)
    if not args.quiet:
        files = tracked_lib_files()
        print(f"vendored libraries {len(VENDORED)}  ·  fingerprinted files "
              f"{len(files)}  ·  root {FINGERPRINTED_ROOT}")
    if problems:
        print()
        for p in problems:
            print(p)
        print(f"\nFAIL: {len(problems)} vendored-version problem(s).")
        return 1
    if not args.quiet:
        print("OK — every vendored file matches its recorded version and hash.")
    return 0


if __name__ == "__main__":
    try:
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    except (AttributeError, ValueError):
        pass
    sys.exit(main())
