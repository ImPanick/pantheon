# SPDX-License-Identifier: AGPL-3.0-or-later
"""The machines people run commands in are on a network of their own. The app is
the only service that is there and beside the stores as well, in every way
Pantheon is deployed."""
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
STORES = {"chromadb", "searxng", "ntfy"}
COMPOSE = ("docker-compose.yml", "docker-compose.gpu-nvidia.yml", "docker-compose.gpu-amd.yml")


def _services(path):
    return yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))["services"]


def _networks(services, name):
    """The networks a service is on, following one that borrows another's."""
    spec = services[name]
    mode = str(spec.get("network_mode") or "")
    if mode.startswith("service:"):
        return _networks(services, mode.split(":", 1)[1])
    return set(spec.get("networks") or ["default"])


def _machines(services):
    """The services people's commands run in: what is built from `workstation/`."""
    return {n for n, s in services.items() if n.startswith("workstation") or n.endswith("-vm")
            or "workstation" in str((s.get("build") or {}))}


@pytest.mark.parametrize("path", COMPOSE)
def test_in_compose_only_the_app_is_beside_both(path):
    services = _services(path)
    machines = _machines(services)
    assert {"workstation", "workstation-vm", "android-vm", "workstation-fedora"} <= machines
    theirs = set().union(*(_networks(services, m) for m in machines))
    others = {n for n in services if n not in machines and _networks(services, n) & theirs}
    assert others == {"pantheon", "tailscale"}   # the sidecar lives in the app's own network
    assert STORES <= {n for n in services if _networks(services, n) == {"default"}}
    assert "default" in _networks(services, "pantheon")
    assert theirs <= set(yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))["networks"])


def test_on_swarm_the_machines_join_the_network_the_stores_are_not_on():
    stack = yaml.safe_load((ROOT / "deploy/swarm/pantheon-stack.yml").read_text(encoding="utf-8"))
    node = yaml.safe_load((ROOT / "docker/swarm-vm-node.yml").read_text(encoding="utf-8"))
    joined = {node["networks"][n]["name"] for s in node["services"].values() for n in s.get("networks") or ()}
    assert len(joined) == 1
    on = {n: {stack["networks"][k]["name"] for k in s["networks"]} for n, s in stack["services"].items()}
    assert joined <= on["pantheon"] and len(on["pantheon"]) == 2
    assert {n for n in on if on[n] & joined} == {"pantheon"}
    assert next(n for n in stack["networks"].values() if n["name"] in joined)["attachable"] is True


def test_on_kubernetes_only_the_app_may_open_chroma():
    text = (ROOT / "deploy/helm/pantheon/templates/services.yaml").read_text(encoding="utf-8")
    policy = next(d for d in text.split("\n---\n") if "kind: NetworkPolicy" in d)
    components = re.findall(r'"component" "(\w+)"', policy)
    assert components == ["chromadb", "app"] and "policyTypes: [Ingress]" in policy
    assert re.search(r"ingress:\n\s+- from:\n\s+- podSelector:", policy)
