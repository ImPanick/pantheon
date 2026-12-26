#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2360` — an install pulls exactly what a release pushed, or this says why not.

Until this row only the app image was published, from every push to `main`, and
every workstation image was built on the machine that runs it. So an install
was a clone of `main` and a build, and "which version am I on" had no answer
but a commit. The owner's updater plan (2026-11-24) starts here: a version tag
builds every image and cuts a GitHub Release, and an install pulls those images
instead of cloning `main` and building.

That only holds if three files agree with one list, and nothing would notice
the day they stopped:

  * `.github/release-images.json` is the list of what a release publishes;
    `docker-publish.yml` builds from it and reads nothing else.
  * The three compose files (`docker-compose.yml` and the two standalone GPU
    files) name each image as `ghcr.io/impanick/<image>:${PANTHEON_VERSION:-X}`,
    where `X` must be `APP_VERSION`. A checkout of a release then pulls that
    release's images and no other, and a later release cannot change what an
    old checkout runs.
  * A service that builds on the host (`build:`) is either published, with the
    same context, Dockerfile and `WORKSTATION_OS` the workflow builds with, or
    named in the list's `local_only` with the reason. A new service that builds
    and is in neither fails here, rather than quietly making every install
    build again.

`B2750`, 2026-12-25. Everything above held and an install was still wrong: the
guide told people to clone `v0.3.0`, which nobody had cut, and `dev` still called
itself `0.2.0` 2,448 commits after `v0.2.0`, so `docker compose up -d` on it
pulled October's image over the one the person had just built. So three more
things are held, each against the tags git can see:

  * **The version moves on once it is released.** A commit past `v<APP_VERSION>`
    that still carries that version would name images that are not its code.
  * **The guide names what exists.** Every install line clones `dev` or a tag
    that has been cut; a line with no `--branch` takes whatever `main` holds.
  * **Compose never pulls over a build.** No service that builds says
    `pull_policy: always`: unset, `up` pulls the published image, builds where
    there is none, and leaves an image that is already there alone, and
    `docker compose pull` still fetches a newer one when asked (measured on
    Compose 2.20, 2.32, 2.40 and 5.8).

**With `--tag vX.Y.Z` (or `vX.Y.Z-rc.1`)** it also checks what a release needs
before a minute of building is spent: the tag is a version, its `X.Y.Z` is
`APP_VERSION`, `docs/release-notes/X.Y.Z.md` exists (those notes are the
release's body), and for a full release the notes are no longer a draft and the
guide sends people to this tag rather than to `dev`. `.pantheon/cut-release.py`
makes both edits. `docker-publish.yml` runs it that way on every tag; CI runs it
without one on every change.

Offline, standard library only: compose is read line by line (two-space
services, four-space keys), which is the shape all three files have, and a file
that leaves that shape fails here loudly rather than being half read.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ".github/release-images.json"
CONSTANTS = "src/constants.py"
NOTES_DIR = "docs/release-notes"
COMPOSE_FILES = ("docker-compose.yml", "docker-compose.gpu-nvidia.yml",
                 "docker-compose.gpu-amd.yml")
# The compose files name the owner literally (they are read on a host with no
# git remote to derive it from); the workflow derives it from the repository.
REGISTRY_PREFIX = "ghcr.io/impanick/pantheon"
TAG = re.compile(r"^v(\d+\.\d+\.\d+)(-[0-9A-Za-z][0-9A-Za-z.-]*)?$")
APP_VERSION = re.compile(r'^APP_VERSION\s*=\s*"([^"]+)"', re.M)
# Every page that tells someone how to get Pantheon.
GUIDES = ("README.md", "CONTRIBUTING.md", "docs/setup.md", "docs/deployment.md",
          "docs/index.html")
CLONE = re.compile(r"git clone (?:--branch (?P<branch>\S+) )?https://github\.com/ImPanick/pantheon\b",
                   re.I)
SOURCE_BRANCH = "dev"
# The first line under the title of notes for a version that is not out yet.
DRAFT_MARK = "**Draft.**"
DEFAULT = re.compile(r"\$\{(\w+):-([^}]*)\}")


def app_version(root: Path = ROOT) -> str:
    m = APP_VERSION.search((root / CONSTANTS).read_text(encoding="utf-8"))
    if not m:
        raise SystemExit(f"{CONSTANTS} declares no APP_VERSION")
    return m.group(1)


def load_manifest(root: Path = ROOT) -> dict:
    return json.loads((root / MANIFEST).read_text(encoding="utf-8"))


def compose_services(text: str) -> dict[str, dict]:
    """`{service: {"image", "context", "dockerfile", "os"}}` for the top-level
    `services:` block. Only the keys this checker asks about are kept."""
    services: dict[str, dict] = {}
    in_services = False
    current: dict | None = None
    in_build = in_args = False
    for raw in text.splitlines():
        line = raw.split(" #", 1)[0].rstrip() if not raw.lstrip().startswith("#") else ""
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        stripped = line.strip()
        if indent == 0:
            in_services = stripped == "services:"
            current = None
            continue
        if not in_services:
            continue
        if indent == 2 and stripped.endswith(":"):
            current = services.setdefault(stripped[:-1], {})
            in_build = in_args = False
            continue
        if current is None:
            continue
        if indent == 4:
            in_build = stripped.startswith("build:")
            in_args = False
            key, _, value = stripped.partition(":")
            value = value.strip().strip('"').strip("'")
            if key == "image":
                current["image"] = value
            elif key == "pull_policy":
                current["pull_policy"] = value
            elif key == "build":
                current["build"] = True
                if value:
                    current["context"] = value
            continue
        if in_build and indent == 6:
            key, _, value = stripped.partition(":")
            value = value.strip().strip('"').strip("'")
            in_args = key == "args"
            if key in ("context", "dockerfile"):
                current[key] = value
            continue
        if in_build and in_args and indent == 8:
            key, _, value = stripped.partition(":")
            if key.strip() == "WORKSTATION_OS":
                current["os"] = value.strip().strip('"').strip("'")
    return services


def _norm_context(value: str) -> str:
    value = value.strip()
    if value in ("", ".", "./"):
        return "."
    return value[2:] if value.startswith("./") else value.rstrip("/")


def _with_defaults(text: str) -> str:
    """`${VAR:-x}` -> `x`: what a host with nothing set in `.env` resolves."""
    return DEFAULT.sub(lambda m: m.group(2), text)


def problems_in_tree(root: Path = ROOT) -> tuple[list[str], dict]:
    problems: list[str] = []
    version = app_version(root)
    manifest = load_manifest(root)
    images = manifest.get("images") or []
    local_only = manifest.get("local_only") or {}
    published: dict[str, tuple[dict, str]] = {}
    keys = set()
    for image in images:
        key = image.get("key", "?")
        if key in keys:
            problems.append(f"{MANIFEST}: two images share the key {key!r}")
        keys.add(key)
        for field in ("repo_suffix", "context", "file", "build_arg", "platforms",
                      "every_push", "tag_suffixes", "services"):
            if field not in image:
                problems.append(f"{MANIFEST}: image {key!r} has no {field!r}")
        if not (root / image.get("file", "")).is_file():
            problems.append(f"{MANIFEST}: image {key!r} builds {image.get('file')!r}, "
                            "which is not in the tree")
        bad = set(image.get("platforms") or []) - {"amd64", "arm64"}
        if bad or not image.get("platforms"):
            problems.append(f"{MANIFEST}: image {key!r} lists platforms "
                            f"{image.get('platforms')!r}; amd64 and arm64 are the runners there are")
        for service, suffix in (image.get("services") or {}).items():
            if service in published:
                problems.append(f"{MANIFEST}: service {service!r} is published by "
                                f"{published[service][0].get('key')!r} and {key!r}")
            published[service] = (image, suffix)
            if _with_defaults(suffix) not in (image.get("tag_suffixes") or []):
                problems.append(
                    f"{MANIFEST}: service {service!r} pulls the tag suffix "
                    f"{_with_defaults(suffix)!r} by default, and image {key!r} publishes "
                    f"only {image.get('tag_suffixes')!r} — a default install would "
                    "pull a tag no release has")
    every_push = [i.get("key") for i in images if i.get("every_push")]
    if every_push != ["pantheon"]:
        problems.append(f"{MANIFEST}: every_push is set on {every_push!r}; it is the "
                        "app image's alone (`main` publishes `:main`, nothing else)")

    for name in COMPOSE_FILES:
        path = root / name
        if not path.is_file():
            problems.append(f"{name} is missing")
            continue
        services = compose_services(path.read_text(encoding="utf-8"))
        if not services:
            problems.append(f"{name}: no services read — the file has left the "
                            "shape this checker reads (two-space services, four-space keys)")
            continue
        for service, (image, suffix) in published.items():
            spec = services.get(service)
            if spec is None:
                problems.append(f"{name}: {MANIFEST} publishes {service!r} and this "
                                "file has no such service")
                continue
            want = f"{REGISTRY_PREFIX}{image['repo_suffix']}:${{PANTHEON_VERSION:-{version}}}{suffix}"
            if spec.get("image") != want:
                problems.append(f"{name}: {service} has image {spec.get('image')!r}; "
                                f"a release of {version} pushes {want!r}")
            if not spec.get("build"):
                problems.append(f"{name}: {service} has no build:, so a checkout that is "
                                "not a release has no way to run its own code")
                continue
            if _norm_context(spec.get("context", "")) != _norm_context(image["context"]):
                problems.append(f"{name}: {service} builds context {spec.get('context')!r}; "
                                f"the release builds {image['context']!r}")
            want_file = Path(image["file"]).relative_to(_norm_context(image["context"])) \
                if _norm_context(image["context"]) != "." else Path(image["file"])
            if Path(spec.get("dockerfile", "Dockerfile")) != want_file:
                problems.append(f"{name}: {service} builds {spec.get('dockerfile', 'Dockerfile')!r}; "
                                f"the release builds {image['file']!r}")
            want_os = image["build_arg"].partition("WORKSTATION_OS=")[2] or None
            if spec.get("os") != want_os:
                problems.append(f"{name}: {service} builds WORKSTATION_OS={spec.get('os')!r}; "
                                f"the release builds {want_os!r}")
        for service, spec in services.items():
            if spec.get("build") and spec.get("pull_policy") == "always":
                problems.append(
                    f"{name}: {service} builds and says pull_policy: always, so a plain "
                    "`docker compose up -d` replaces what somebody built from this checkout "
                    "with the published image (`B2750`)")
            if spec.get("build") and service not in published and service not in local_only:
                problems.append(
                    f"{name}: {service} builds on the host and {MANIFEST} neither "
                    "publishes it nor names it in local_only — every install would "
                    "build it (`B2360`)")
            if "ghcr.io/impanick/" in spec.get("image", "") and service not in published:
                problems.append(f"{name}: {service} names this project's registry and "
                                f"{MANIFEST} does not publish it")
    return problems, {"version": version, "images": len(images),
                      "services": len(published)}


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)


def released_tags(root: Path = ROOT) -> list[str]:
    """The release tags this clone can see. A clone without tags sees none, and
    then what was released is not something this can judge."""
    out = _git(root, "tag", "-l", "v*")
    return [t for t in out.stdout.split() if TAG.match(t)] if out.returncode == 0 else []


def problems_in_version(root: Path = ROOT, tags: list[str] | None = None) -> list[str]:
    """A commit after a release is not that release."""
    version = app_version(root)
    tag = f"v{version}"
    if tag not in (released_tags(root) if tags is None else tags):
        return []
    if _git(root, "merge-base", "--is-ancestor", "HEAD", f"{tag}^{{commit}}").returncode == 0:
        return []   # the released commit itself, or one before it
    return [f"{tag} is released and this commit comes after it, but {CONSTANTS} still says "
            f"{version}: a checkout would name {version}'s images for code they do not "
            "hold. Move the version on: python3 .pantheon/cut-release.py next X.Y.Z"]


def clone_lines(root: Path = ROOT) -> list[tuple[str, int, str]]:
    """`(page, line number, branch)` for every install line; "" is no branch."""
    found = []
    for rel in GUIDES:
        path = root / rel
        if not path.is_file():
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            found += [(rel, number, m.group("branch") or "") for m in CLONE.finditer(line)]
    return found


def problems_in_guide(root: Path = ROOT, tags: list[str] | None = None,
                      tag: str = "") -> list[str]:
    known = released_tags(root) if tags is None else tags
    full_release = bool(tag) and "-" not in tag
    problems = []
    lines = clone_lines(root)
    if not lines:
        problems.append("no page tells anyone how to clone Pantheon; "
                        f"this looks in {', '.join(GUIDES)}")
    for rel, number, branch in lines:
        where = f"{rel}:{number}"
        if not branch:
            problems.append(f"{where} clones with no --branch, which takes whatever `main` holds; "
                            f"name a release or `{SOURCE_BRANCH}`")
        elif full_release and branch != tag and rel != "CONTRIBUTING.md":
            problems.append(f"{where} sends people to {branch!r} and this release is {tag}; "
                            "run python3 .pantheon/cut-release.py prepare")
        elif branch == SOURCE_BRANCH or branch == tag:
            continue
        elif not TAG.match(branch):
            problems.append(f"{where} clones {branch!r}, which is neither a release tag nor "
                            f"`{SOURCE_BRANCH}`")
        elif known and branch not in known:
            problems.append(f"{where} clones {branch}, and no such release has been cut "
                            f"(newest: {_newest(known)}); the command fails for whoever runs it")
    return problems


def _newest(tags: list[str]) -> str:
    full = [t for t in tags if "-" not in t] or tags
    return max(full, key=lambda t: tuple(int(n) for n in TAG.match(t).group(1).split(".")))


def is_draft(root: Path, version: str) -> bool:
    path = root / NOTES_DIR / f"{version}.md"
    head = path.read_text(encoding="utf-8").splitlines()[:6] if path.is_file() else []
    return any(DRAFT_MARK in line for line in head)


def problems_for_tag(tag: str, root: Path = ROOT) -> list[str]:
    m = TAG.match(tag)
    if not m:
        return [f"{tag!r} is not a release tag: vX.Y.Z, or vX.Y.Z-<pre> for a "
                "pre-release"]
    base, version = m.group(1), app_version(root)
    problems = []
    if base != version:
        problems.append(f"the tag says {base} and {CONSTANTS} says APP_VERSION = "
                        f"{version!r}; the image would report a version it is not")
    if not (root / NOTES_DIR / f"{base}.md").is_file():
        problems.append(f"{NOTES_DIR}/{base}.md does not exist; it is the release's "
                        "body, so a release without it says nothing")
    elif not m.group(2) and is_draft(root, base):
        problems.append(f"{NOTES_DIR}/{base}.md still says it is a draft; finish it, then "
                        "run python3 .pantheon/cut-release.py prepare")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tag", help="also check this tag as a release (vX.Y.Z[-pre])")
    args = ap.parse_args(argv)
    problems, facts = problems_in_tree()
    tags = released_tags()
    problems += problems_in_version(tags=tags)
    problems += problems_in_guide(tags=tags, tag=args.tag or "")
    if args.tag:
        problems += problems_for_tag(args.tag)
    for p in problems:
        print(f"  ✗ {p}")
    print(f"release · {facts['version']} · {facts['images']} images · "
          f"{facts['services']} services in {len(COMPOSE_FILES)} compose files · "
          f"{len(tags) or 'no'} release tag{'' if len(tags) == 1 else 's'} visible"
          f"{' · tag ' + args.tag if args.tag else ''} · PROBLEMS {len(problems)}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
