#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2750` — the edits a release needs, made by a script instead of from memory.

A release touches the same facts in a dozen places: the version in the constant,
the CLIs, three compose files, the Swarm stack and the chart; the changelog's
heading; the notes; and what the install guide tells people to clone. By hand,
one was always missed: the guide named `v0.3.0` before it existed, and `dev`
kept calling itself `0.2.0` long after `v0.2.0`. `check-release.py` finds what
is missed; this makes the edits it asks for. It edits files and does nothing
else: no commit, no tag, no push.

    python3 .pantheon/cut-release.py prepare        the release commit
    python3 .pantheon/cut-release.py next 0.4.0     the first commit after it

`prepare` is for the owner's word to release the version the tree already
carries. It points every install line at `v<version>`, takes the draft mark off
the notes, and gives `[Unreleased]` in the changelog the version and today's
date with a fresh `[Unreleased]` above. Then: commit, merge to `main`, and

    git tag -a vX.Y.Z -m "Pantheon X.Y.Z" && git push origin vX.Y.Z

which builds, publishes and signs the images and cuts the GitHub Release.
`next` moves every copy of the version on and starts the next draft notes; the
guide keeps naming the release that was just cut.
"""
from __future__ import annotations

import argparse
import datetime
import importlib.util
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location(
    "check_release", Path(__file__).resolve().parent / "check-release.py")
CHECK = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(CHECK)

CHANGELOG = "CHANGELOG.md"
SECURITY = "SECURITY.md"
# Every place the version is written, as (file, the text around it).
VERSION_COPIES = (
    ("src/constants.py", 'APP_VERSION = "{}"'),
    ("scripts/_lib/cli.py", 'VERSION = "{}"'),
    ("deploy/helm/pantheon/Chart.yaml", 'appVersion: "{}"'),
    ("deploy/swarm/pantheon-stack.yml", "${{PANTHEON_VERSION:-{}}}"),
    *((name, "${{PANTHEON_VERSION:-{}}}") for name in CHECK.COMPOSE_FILES),
    (SECURITY, '`{{"version": "{}", "commit": null}}`'),
)
WHICH = ("<!-- which-checkout -->\n", "\n<!-- /which-checkout -->")
UNRELEASED = "## [Unreleased]\n"
NEXT_LINE = "**This becomes `{}`, which is not released yet.**\n"


def which_checkout(version: str) -> str:
    """What the guide says about the lines under it, once `version` is out.
    (Until then it says why they clone `dev`; that text is written by hand.)"""
    return (f"> **Install a release, not a branch.** `v{version}` is the newest, and the "
            "[Releases page](https://github.com/ImPanick/pantheon/releases) lists them all. "
            "`up` downloads that release's images, built for amd64 and arm64 and signed. "
            "`dev` is where work lands first; clone it only to work on the code.")


def _between_marks(text: str, said: str) -> str:
    """`text` with `said` between each pair of the guide's marks."""
    start, end = WHICH
    before, *parts = text.split(start)
    return before + "".join(
        start + said + end + part.split(end, 1)[1] if end in part else start + part for part in parts)


def _write(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


def prepare(root: Path, today: str) -> list[str]:
    version = CHECK.app_version(root)
    tag = f"v{version}"
    touched = []
    notes = root / CHECK.NOTES_DIR / f"{version}.md"
    if not notes.is_file():
        raise SystemExit(f"{CHECK.NOTES_DIR}/{version}.md does not exist; write it first")
    lines = notes.read_text(encoding="utf-8").split("\n")
    kept = [line for i, line in enumerate(lines) if not (i < 6 and CHECK.DRAFT_MARK in line)]
    _write(notes, "\n".join(kept).replace("\n\n\n", "\n\n", 1))
    touched.append(str(notes.relative_to(root)))

    for rel in CHECK.GUIDES:
        path = root / rel
        if rel == "CONTRIBUTING.md" or not path.is_file():
            continue   # someone changing the code works on `dev`
        text = path.read_text(encoding="utf-8")
        new = CHECK.CLONE.sub(
            lambda m: m.group(0) if not m.group("branch") else
            m.group(0).replace(f"--branch {m.group('branch')} ", f"--branch {tag} "), text)
        new = _between_marks(new, which_checkout(version))
        if new != text:
            _write(path, new)
            touched.append(rel)

    changelog = root / CHANGELOG
    text = changelog.read_text(encoding="utf-8")
    if f"## [{version}] " not in text:
        at = text.index(UNRELEASED)
        after = text.index("\n## [", at + 1)
        body = text[at + len(UNRELEASED):after].replace("\n" + NEXT_LINE.format(version), "", 1)
        # A released section carries its headings one level down, under the
        # credit to upstream (`tests/test_version_and_changelog_agree.py`).
        body = re.sub(r"^### (Added|Changed — read this before upgrading|Fixed)$",
                      r"#### \1", body, flags=re.M)
        body = body.replace("#### Added", "### Diverged from Odysseus\n\n#### Renamed\n\n"
                            "Nothing since 0.2.0, whose notes hold every rename.\n\n"
                            "#### Added", 1)
        text = (text[:at] + UNRELEASED + "\n" + f"## [{version}] — {today}\n" + body + text[after:])
        _write(changelog, text)
        touched.append(CHANGELOG)

    security = root / SECURITY
    if security.is_file():
        text = security.read_text(encoding="utf-8")
        row = re.search(r"^\| `v[\d.]+` \(tagged ", text, re.M)
        if row and f"| `{tag}` (tagged" not in text:
            _write(security, text[:row.start()] + f"| `{tag}` (tagged {today}) | Only as `main` "
                   "was that day — fixes land on `main` |\n" + text[row.start():])
            touched.append(SECURITY)
    return touched


def start_next(root: Path, version: str) -> list[str]:
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise SystemExit(f"{version!r} is not MAJOR.MINOR.PATCH")
    old, touched = CHECK.app_version(root), []
    if tuple(map(int, version.split("."))) <= tuple(map(int, old.split("."))):
        raise SystemExit(f"{version} does not come after {old}")
    for rel, shape in VERSION_COPIES:
        path = root / rel
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        if shape.format(old) not in text:
            raise SystemExit(f"{rel} does not carry {shape.format(old)}; nothing more was edited")
        _write(path, text.replace(shape.format(old), shape.format(version)))
        touched.append(rel)
    changelog = root / CHANGELOG
    text = changelog.read_text(encoding="utf-8")
    text = text.replace(UNRELEASED, UNRELEASED + "\n" + NEXT_LINE.format(version), 1)
    listed = text.index("- **[", text.index("\n## Release notes\n"))
    text = (text[:listed] + f"- **[{version}](docs/release-notes/{version}.md)**: a draft, not "
            "released yet.\n" + text[listed:])
    _write(changelog, text)
    notes = root / CHECK.NOTES_DIR / f"{version}.md"
    if not notes.exists():
        credit = (root / CHECK.NOTES_DIR / f"{old}.md").read_text(encoding="utf-8")
        start = credit.index("\n## ")
        _write(notes, f"# Pantheon {version} — release notes\n\n> {CHECK.DRAFT_MARK} {version} is "
                      "not released yet; these notes follow the work.\n"
                      + credit[start:credit.index("\n## ", start + 1)] + "\n## What changed since "
                      f"{old}\n\nNothing yet.\n")
        touched.append(str(notes.relative_to(root)))
    return [*touched, CHANGELOG]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("prepare", help="make the release commit's edits for the current version")
    p.add_argument("--date", default=datetime.date.today().isoformat())
    n = sub.add_parser("next", help="move the tree on to the version after a release")
    n.add_argument("version")
    args = ap.parse_args(argv)
    touched = (prepare(ROOT, args.date) if args.command == "prepare"
               else start_next(ROOT, args.version))
    print("edited " + ", ".join(touched))
    if args.command == "prepare":
        tag = f"v{CHECK.app_version(ROOT)}"
        print(f"check it: python3 .pantheon/check-release.py --tag {tag}\n"
              f"then commit, merge to main, and there: git tag -a {tag} -m \"Pantheon {tag[1:]}\" "
              f"&& git push origin {tag}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
