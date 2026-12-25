#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2457` — the Swarm stack and the Helm chart say what `docker-compose.yml` says.

Pantheon is deployed three ways now: compose on one host, a Swarm stack
(`deploy/swarm/pantheon-stack.yml`, with `docker/swarm-vm-node.yml` on a KVM
node) and a Helm chart (`deploy/helm/pantheon`). Compose is the one people run
every day, so it is the source (`Law 7`); the other two copy what they must
and this checks the copies (`Law 8`). A default changed in compose and not in
the chart is an install that behaves differently on Kubernetes for no reason
anyone chose, and nothing would say so.

The rules:

  1  The stack's app environment is compose's, entry for entry and in order.
     Its addresses are compose's too: the KVM node's services join the stack's
     network under compose's names.
  2  The chart's `app.env` carries every compose default that is a setting —
     `${NAME:-value}` with a value — at that value, and names nothing compose
     does not. Compose's wiring (a literal value, like `CHROMADB_HOST=chromadb`,
     or the Android address) is the chart's to rewrite, so each of those names
     must be set in `templates/app.yaml` instead.
  3  The VM services' and the workstation's settings in the chart are compose's
     for those services, name for name and default for default.
  4  Every image is the release's: this project's at
     `${PANTHEON_VERSION:-<APP_VERSION>}` in the stack and at the chart's
     appVersion, which is APP_VERSION; Chroma, SearXNG and ntfy at the tag
     compose pins.
  5  Every pairing token the app reads in compose reaches it on Swarm (a secret
     at that path) and on Kubernetes (`pantheon.pairingDirs`), and every
     workstation daemon's pairing directory on the KVM node is rebound to the
     token files the stack's secrets are made from.
  6  The chart's SearXNG files are byte for byte the ones compose mounts.
  7  One copy of the app by default in both: the stack's is
     `${PANTHEON_REPLICAS:-1}` and the chart's `app.replicas` is 1 (`docs/
     deployment.md`, "One replica of the app"). More are tier 2 (`B2464`) and
     reach people through the router: in the stack the app publishes no port,
     `router` publishes `APP_PORT` and reads the chart's
     `files/router.conf.template`, so one file routes both.
  8  Every pod in the chart says `enableServiceLinks: false` (`B2752`).
     Kubernetes otherwise writes a variable per Service into each container, and
     for a release called `pantheon` one of them is PANTHEON_WORKSTATION_PORT,
     a name the workstation reads: it never started on Kubernetes until a real
     cluster ran it.

Offline. PyYAML is installed by requirements.txt (chromadb-client and
huggingface_hub require it) and by requirements-dev.txt by name; the chart is
read as text and as its values file, never rendered, so Helm is not needed
here. Rendering and a server-side dry run are the `Deploy manifests` CI job's.
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
COMPOSE = "docker-compose.yml"
STACK = "deploy/swarm/pantheon-stack.yml"
VM_NODE = "docker/swarm-vm-node.yml"
CHART = "deploy/helm/pantheon"
CONSTANTS = "src/constants.py"
CHART_FILES = {
    "files/searxng-settings.yml": "config/searxng/settings.yml",
    "files/migrate-searxng-settings.py": "scripts/migrate_searxng_settings.py",
}
REGISTRY = "ghcr.io/impanick/"
APP_VERSION = re.compile(r'^APP_VERSION\s*=\s*"([^"]+)"', re.M)
DEFAULT = re.compile(r"^\$\{(\w+):-(.*)\}$")
# Compose settings whose default is an address of a service the chart runs
# under its own name, so the chart sets them in its template, not its values.
WIRING_WITH_DEFAULT = {"PANTHEON_ANDROID_URL"}
# Set by each chart template from the app's PGID rather than repeated.
PAIRING_GID = {"PANTHEON_WORKSTATION_PAIRING_GID", "PANTHEON_ANDROID_PAIRING_GID"}
STACK_SERVICES = ("pantheon", "chromadb", "searxng", "ntfy")
# The stack's own, with nothing in compose to follow: the router in front of
# the copies (`B2464`).
STACK_ONLY = ("router",)
ROUTER_FILE = "files/router.conf.template"
DEFAULT_REPLICAS = "${PANTHEON_REPLICAS:-1}"
THIRD_PARTY = {"chromadb": "chromadb", "searxng": "searxng", "ntfy": "ntfy"}


def _load(root: Path, rel: str) -> dict:
    return yaml.safe_load((root / rel).read_text(encoding="utf-8")) or {}


def app_version(root: Path) -> str:
    m = APP_VERSION.search((root / CONSTANTS).read_text(encoding="utf-8"))
    if not m:
        raise SystemExit(f"{CONSTANTS} declares no APP_VERSION")
    return m.group(1)


def env_entries(service: dict) -> list[str]:
    env = service.get("environment") or []
    if isinstance(env, dict):
        return [f"{k}={'' if v is None else v}" for k, v in env.items()]
    return [str(e) for e in env]


def env_defaults(service: dict) -> dict[str, tuple[str, bool]]:
    """`{NAME: (value, is_setting)}`: a setting is `${NAME:-value}`, anything
    else is a literal the file wires in."""
    out: dict[str, tuple[str, bool]] = {}
    for entry in env_entries(service):
        name, _, value = entry.partition("=")
        m = DEFAULT.match(value)
        out[name] = (m.group(2), True) if m else (value, False)
    return out


def pairing_targets(service: dict) -> dict[str, str]:
    """`{volume or source: target}` for each mount whose target names pairing."""
    out = {}
    for v in service.get("volumes") or []:
        if isinstance(v, dict):
            source, target = str(v.get("source", "")), str(v.get("target", ""))
        else:
            parts = re.sub(r"\$\{\w+:-([^}]*)\}", r"\1", str(v)).split(":")
            if len(parts) < 2:
                continue
            source, target = parts[0], parts[1]
        if "pairing" in target:
            out[source] = target
    return out


def stack_problems(root: Path, compose: dict, version: str) -> list[str]:
    problems: list[str] = []
    stack = _load(root, STACK)
    services = stack.get("services") or {}
    if set(services) != set(STACK_SERVICES) | set(STACK_ONLY):
        problems.append(f"{STACK}: runs {sorted(services)}; the stack is "
                        f"{list(STACK_SERVICES + STACK_ONLY)} and the workstations are {VM_NODE}'s")
    app, capp = services.get("pantheon") or {}, compose["services"]["pantheon"]
    if env_entries(app) != env_entries(capp):
        mine, theirs = env_entries(app), env_entries(capp)
        missing = [e for e in theirs if e not in mine]
        extra = [e for e in mine if e not in theirs]
        problems.append(f"{STACK}: pantheon's environment is not {COMPOSE}'s "
                        f"(missing {missing[:3]}, extra {extra[:3]}"
                        f"{', same entries in another order' if not missing and not extra else ''})")
    replicas = ((app.get("deploy") or {}).get("replicas"))
    if replicas != DEFAULT_REPLICAS:
        problems.append(f"{STACK}: pantheon runs {replicas!r} replicas; the default is "
                        f"one, as {DEFAULT_REPLICAS}")
    if app.get("ports"):
        problems.append(f"{STACK}: pantheon publishes a port; people reach it through "
                        "the router, or a second copy could not start beside the first")
    router = services.get("router") or {}
    published = [str(p.get("published")) for p in router.get("ports") or [] if isinstance(p, dict)]
    if "${APP_PORT:-7000}" not in published:
        problems.append(f"{STACK}: router does not publish ${{APP_PORT:-7000}}, the "
                        "address people open")
    files = {str(c.get("file")) for c in (stack.get("configs") or {}).values()
             if isinstance(c, dict)}
    if f"../helm/pantheon/{ROUTER_FILE}" not in files:
        problems.append(f"{STACK}: the router's config is not {CHART}/{ROUTER_FILE}; "
                        "one file routes both")
    want = f"{REGISTRY}pantheon:${{PANTHEON_VERSION:-{version}}}"
    if app.get("image") != want:
        problems.append(f"{STACK}: pantheon pulls {app.get('image')!r}; a release of "
                        f"{version} pushes {want!r}")
    for name in THIRD_PARTY:
        mine = (services.get(name) or {}).get("image")
        theirs = compose["services"][name].get("image")
        if mine != theirs:
            problems.append(f"{STACK}: {name} pulls {mine!r} and {COMPOSE} pins {theirs!r}")
    secret_targets = {str(s.get("target")) for s in app.get("secrets") or []
                      if isinstance(s, dict)}
    for target in pairing_targets(capp).values():
        if f"{target}/token" not in secret_targets:
            problems.append(f"{STACK}: the app reads {target}/token in {COMPOSE} "
                            "and no secret puts a token there")
    return problems


def vm_node_problems(root: Path, compose: dict) -> list[str]:
    problems: list[str] = []
    overlay = (_load(root, VM_NODE).get("services") or {})
    for name in STACK_SERVICES:
        if (overlay.get(name) or {}).get("profiles") is None:
            problems.append(f"{VM_NODE}: {name} runs here as well as in the stack; "
                            "give it a profile nobody enables")
    for name, spec in compose["services"].items():
        if name == "pantheon":
            continue
        targets = set(pairing_targets(spec).values())
        if not targets:
            continue
        rebound = set(pairing_targets(overlay.get(name) or {}).values())
        if targets - rebound:
            problems.append(f"{VM_NODE}: {name}'s pairing directory {sorted(targets - rebound)} "
                            "is still compose's named volume, so its token is not the one "
                            "the stack hands the app")
    return problems


def _template_sets(text: str, name: str) -> bool:
    return re.search(rf"^\s*- name: {re.escape(name)}\s*$", text, re.M) is not None


def chart_problems(root: Path, compose: dict, version: str) -> list[str]:
    problems: list[str] = []
    chart = root / CHART
    meta = _load(root, f"{CHART}/Chart.yaml")
    if str(meta.get("appVersion")) != version:
        problems.append(f"{CHART}/Chart.yaml: appVersion {meta.get('appVersion')!r}; "
                        f"{CONSTANTS} says {version!r}")
    values = _load(root, f"{CHART}/values.yaml")
    app_tpl = (chart / "templates/app.yaml").read_text(encoding="utf-8")
    app_env = (values.get("app") or {}).get("env") or {}
    cdefaults = env_defaults(compose["services"]["pantheon"])
    for name, (value, setting) in cdefaults.items():
        if setting and value and name not in WIRING_WITH_DEFAULT:
            if name not in app_env:
                problems.append(f"{CHART}/values.yaml: app.env has no {name}; "
                                f"{COMPOSE} defaults it to {value!r}")
            elif str(app_env[name]) != value:
                problems.append(f"{CHART}/values.yaml: app.env.{name} is "
                                f"{app_env[name]!r}; {COMPOSE} defaults it to {value!r}")
        elif (not setting or name in WIRING_WITH_DEFAULT) and not _template_sets(app_tpl, name):
            problems.append(f"{CHART}/templates/app.yaml: never sets {name}, which "
                            f"{COMPOSE} wires to {value!r}")
    for name in app_env:
        if name not in cdefaults:
            problems.append(f"{CHART}/values.yaml: app.env.{name} is no setting "
                            f"{COMPOSE} passes the app")
    for key, service in (("workstationVm", "workstation-vm"), ("androidVm", "android-vm"),
                         ("workstation", "workstation")):
        mine = {k: str(v) for k, v in ((values.get(key) or {}).get("env") or {}).items()}
        theirs = {k: v for k, (v, _) in env_defaults(compose["services"][service]).items()
                  if k not in PAIRING_GID}
        if mine != theirs:
            diff = sorted(set(mine.items()) ^ set(theirs.items()))
            problems.append(f"{CHART}/values.yaml: {key}.env differs from {COMPOSE}'s "
                            f"{service}: {diff[:4]}")
    for name, key in THIRD_PARTY.items():
        mine = (values.get(key) or {}).get("image")
        theirs = compose["services"][name].get("image")
        if mine != theirs:
            problems.append(f"{CHART}/values.yaml: {key}.image is {mine!r} and "
                            f"{COMPOSE} pins {theirs!r}")
    image = values.get("image") or {}
    if f"{image.get('registry')}/" != REGISTRY or image.get("tag") not in ("", None):
        problems.append(f"{CHART}/values.yaml: image is {image!r}; the release's is "
                        f"{REGISTRY.rstrip('/')} at the chart's appVersion (tag empty)")
    if (values.get("app") or {}).get("replicas") != 1:
        problems.append(f"{CHART}/values.yaml: app.replicas is not 1; one copy is the default")
    if not (chart / ROUTER_FILE).is_file():
        problems.append(f"{CHART}/{ROUTER_FILE} is missing; the router reads it")
    helpers = (chart / "templates/_helpers.tpl").read_text(encoding="utf-8")
    block = re.search(r'define "pantheon.pairingDirs" -}}(.*?){{- end', helpers, re.S)
    dirs = set(yaml.safe_load(block.group(1)).values()) if block else set()
    for target in pairing_targets(compose["services"]["pantheon"]).values():
        if target not in dirs:
            problems.append(f"{CHART}: the app reads {target}/token in {COMPOSE} and "
                            "pantheon.pairingDirs does not mount it")
    for template in sorted((chart / "templates").glob("*.yaml")):
        lines = template.read_text(encoding="utf-8").splitlines()
        for number, line in enumerate(lines):
            if line == "    spec:" and not lines[number + 1].startswith(
                    "      enableServiceLinks: false"):
                problems.append(f"{CHART}/templates/{template.name}:{number + 1}: a pod without "
                                "enableServiceLinks: false; Kubernetes would name its variables "
                                "like Pantheon's own settings")
    for mine, source in CHART_FILES.items():
        a, b = chart / mine, root / source
        if not a.is_file() or a.read_bytes() != b.read_bytes():
            problems.append(f"{CHART}/{mine} is not {source} byte for byte; copy it again")
    return problems


def problems_in_tree(root: Path = ROOT) -> list[str]:
    compose = _load(root, COMPOSE)
    version = app_version(root)
    return (stack_problems(root, compose, version) + vm_node_problems(root, compose)
            + chart_problems(root, compose, version))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", type=Path, default=ROOT)
    args = ap.parse_args(argv)
    problems = problems_in_tree(args.root)
    for p in problems:
        print(f"  ✗ {p}")
    print(f"deploy · stack, vm-node overlay and chart against {COMPOSE} · "
          f"PROBLEMS {len(problems)}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
