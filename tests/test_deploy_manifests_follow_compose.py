# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2457`: the Swarm stack and the Helm chart follow `docker-compose.yml`.

`.pantheon/check-deploy.py` is what holds them together, so this bends a copy
of the tree in each way they can drift and asserts the checker notices. A
checker that passes a good tree proves nothing on its own.

Where Helm is installed (the `Deploy manifests` CI job, or a workstation), the
chart is also rendered: the guards it carries must refuse what they say.
"""
from __future__ import annotations

import importlib.util
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
FILES = (
    "docker-compose.yml",
    "deploy/swarm/pantheon-stack.yml",
    "docker/swarm-vm-node.yml",
    "deploy/helm/pantheon/Chart.yaml",
    "deploy/helm/pantheon/values.yaml",
    "deploy/helm/pantheon/templates/app.yaml",
    "deploy/helm/pantheon/templates/workstation.yaml",
    "deploy/helm/pantheon/templates/_helpers.tpl",
    "deploy/helm/pantheon/files/searxng-settings.yml",
    "deploy/helm/pantheon/files/migrate-searxng-settings.py",
    "deploy/helm/pantheon/files/router.conf.template",
    "config/searxng/settings.yml",
    "scripts/migrate_searxng_settings.py",
    "src/constants.py",
)


def _checker():
    spec = importlib.util.spec_from_file_location("check_deploy", ROOT / ".pantheon/check-deploy.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    for rel in FILES:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, tmp_path / rel)
    return tmp_path


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, f"{old!r} is not in {path.name}; the test needs updating"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def _problems(root: Path) -> list[str]:
    return _checker().problems_in_tree(root)


def test_the_tree_as_it_is_passes():
    assert _problems(ROOT) == []


def test_a_compose_default_changed_alone_is_caught_in_both(tree):
    _edit(tree / "docker-compose.yml", "CLEANUP_INTERVAL_HOURS:-24", "CLEANUP_INTERVAL_HOURS:-12")
    found = _problems(tree)
    assert any("pantheon-stack.yml" in p and "environment" in p for p in found)
    assert any("app.env.CLEANUP_INTERVAL_HOURS" in p for p in found)


def test_a_setting_added_to_compose_must_reach_the_stack_and_chart(tree):
    _edit(tree / "docker-compose.yml", "      - PUID=${PUID:-1000}\n",
          "      - PUID=${PUID:-1000}\n      - PANTHEON_NEW_KNOB=${PANTHEON_NEW_KNOB:-7}\n")
    found = _problems(tree)
    assert any("PANTHEON_NEW_KNOB" in p and "pantheon-stack.yml" in p for p in found)
    assert any("app.env has no PANTHEON_NEW_KNOB" in p for p in found)


def test_a_chart_setting_compose_does_not_pass_is_caught(tree):
    _edit(tree / "deploy/helm/pantheon/values.yaml", '    LLM_HOST: "localhost"\n',
          '    LLM_HOST: "localhost"\n    LLM_HOTS: "x"\n')
    assert any("app.env.LLM_HOTS" in p for p in _problems(tree))


def test_wiring_the_chart_stops_setting_is_caught(tree):
    _edit(tree / "deploy/helm/pantheon/templates/app.yaml",
          "            - name: CHROMADB_HOST\n", "            - name: CHROMA_HOST\n")
    assert any("never sets CHROMADB_HOST" in p for p in _problems(tree))


def test_a_vm_service_default_changed_alone_is_caught(tree):
    _edit(tree / "docker-compose.yml", "PANTHEON_WORKSTATION_VM_CPUS:-2", "PANTHEON_WORKSTATION_VM_CPUS:-4")
    assert any("workstationVm.env" in p for p in _problems(tree))


def test_a_pinned_image_moved_in_compose_alone_is_caught(tree):
    _edit(tree / "docker-compose.yml", "chromadb/chroma:1.5.9", "chromadb/chroma:1.6.0")
    found = _problems(tree)
    assert any("pantheon-stack.yml: chromadb pulls" in p for p in found)
    assert any("chromadb.image" in p for p in found)


def test_a_new_release_must_move_the_chart_and_stack(tree):
    from src.constants import APP_VERSION
    _edit(tree / "src/constants.py", f'APP_VERSION = "{APP_VERSION}"', 'APP_VERSION = "9.9.9"')
    found = _problems(tree)
    assert any("appVersion" in p for p in found)
    assert any("pantheon-stack.yml: pantheon pulls" in p for p in found)


def test_a_pod_that_takes_service_variables_is_caught(tree):
    """`B2752`: PANTHEON_WORKSTATION_PORT became `tcp://10.43.251.57:7040` and
    the workstation crashed on it, on every install named `pantheon`."""
    _edit(tree / "deploy/helm/pantheon/templates/workstation.yaml",
          "      enableServiceLinks: false", "      # enableServiceLinks: false")
    assert any("workstation.yaml" in p and "enableServiceLinks" in p for p in _problems(tree))


def test_a_pairing_token_the_stack_forgets_is_caught(tree):
    stack = tree / "deploy/swarm/pantheon-stack.yml"
    _edit(stack, "        target: /android-pairing/token\n", "        target: /elsewhere/token\n")
    assert any("/android-pairing/token" in p for p in _problems(tree))


def test_a_daemon_left_on_its_named_volume_is_caught(tree):
    _edit(tree / "docker/swarm-vm-node.yml",
          "      - ${PANTHEON_PAIRING_DIR:-/srv/pantheon/pairing}/android-vm:/android-pairing\n", "")
    assert any("android-vm's pairing directory" in p for p in _problems(tree))


def test_a_stack_service_left_running_on_the_vm_node_is_caught(tree):
    _edit(tree / "docker/swarm-vm-node.yml", "  ntfy:\n    profiles: [swarm-stack]\n", "")
    assert any("ntfy runs here" in p for p in _problems(tree))


def test_the_chart_searxng_files_are_compose_s(tree):
    (tree / "config/searxng/settings.yml").write_text("changed: true\n", encoding="utf-8")
    assert any("searxng-settings.yml is not" in p for p in _problems(tree))


def test_more_than_one_app_copy_by_default_is_caught(tree):
    # `B2464`: more copies are a choice (PostgreSQL first), never the default.
    _edit(tree / "deploy/helm/pantheon/values.yaml", "  replicas: 1\n", "  replicas: 3\n")
    _edit(tree / "deploy/swarm/pantheon-stack.yml", "${PANTHEON_REPLICAS:-1}", "${PANTHEON_REPLICAS:-2}")
    found = _problems(tree)
    assert any("app.replicas is not 1" in p for p in found)
    assert any("PANTHEON_REPLICAS:-2" in p for p in found)


def test_the_stack_app_publishing_a_port_again_is_caught(tree):
    # A host-mode port on the app is one copy per node: the second could not
    # start beside the first.
    _edit(tree / "deploy/swarm/pantheon-stack.yml",
          "    # No published port: people reach the app through `router`, below.\n",
          "    ports:\n      - target: 7000\n        published: 7000\n        mode: host\n")
    assert any("pantheon publishes a port" in p for p in _problems(tree))


def test_a_router_the_stack_drops_or_routes_from_another_file_is_caught(tree):
    _edit(tree / "deploy/swarm/pantheon-stack.yml",
          "    file: ../helm/pantheon/files/router.conf.template\n",
          "    file: ./router.conf\n")
    assert any("one file routes both" in p for p in _problems(tree))
    (tree / "deploy/helm/pantheon/files/router.conf.template").unlink()
    assert any("router.conf.template is missing" in p for p in _problems(tree))


# ---- The chart itself, where Helm is installed. ----------------------------

HELM = shutil.which("helm")
needs_helm = pytest.mark.skipif(HELM is None, reason="helm is not installed here; CI's Deploy manifests job runs these")


def _render(*sets: str) -> subprocess.CompletedProcess:
    argv = [HELM, "template", "t", str(ROOT / "deploy/helm/pantheon")]
    for s in sets:
        argv += ["--set", s]
    return subprocess.run(argv, capture_output=True, text=True, timeout=120)


def _docs(out: str) -> list[dict]:
    return [d for d in yaml.safe_load_all(out) if d]


@needs_helm
def test_the_chart_renders_every_service_compose_runs_by_default():
    done = _render()
    assert done.returncode == 0, done.stderr
    kinds = {(d["kind"], d["metadata"]["name"]) for d in _docs(done.stdout)}
    for name in ("t-pantheon", "t-pantheon-chromadb", "t-pantheon-ntfy",
                 "t-pantheon-workstation", "t-pantheon-workstation-vm", "t-pantheon-android-vm"):
        assert ("StatefulSet", name) in kinds
    assert ("Deployment", "t-pantheon-searxng") in kinds


SHARED = ("persistence.data.accessModes={ReadWriteMany}",
          "persistence.projects.accessModes={ReadWriteMany}")


@needs_helm
def test_the_chart_refuses_a_second_copy_on_sqlite():
    done = _render("app.replicas=2", *SHARED)
    assert done.returncode != 0 and "needs PostgreSQL" in done.stderr


@needs_helm
def test_the_chart_refuses_a_second_copy_on_a_one_node_volume():
    done = _render("app.replicas=2", "app.env.DATABASE_URL=postgresql://p@db/pantheon")
    assert done.returncode != 0 and "ReadWriteMany" in done.stderr


@needs_helm
def test_the_chart_refuses_a_second_copy_with_no_database_named_anywhere():
    done = _render("app.replicas=2", "app.env.DATABASE_URL=null", *SHARED)
    assert done.returncode != 0 and "no app.existingSecret" in done.stderr


@needs_helm
def test_one_copy_is_reached_directly_and_makes_no_router():
    done = _render()
    assert done.returncode == 0, done.stderr
    docs = _docs(done.stdout)
    assert not [d for d in docs if d["metadata"]["name"] == "t-pantheon-router"]
    service = next(d for d in docs if d["kind"] == "Service" and d["metadata"]["name"] == "t-pantheon")
    assert service["spec"]["selector"]["app.kubernetes.io/component"] == "app"


@needs_helm
def test_more_copies_go_through_the_router_one_line_per_pod():
    done = _render("app.replicas=3", "app.env.DATABASE_URL=null", "app.existingSecret=pantheon-env",
                   *SHARED)
    assert done.returncode == 0, done.stderr
    docs = _docs(done.stdout)
    service = next(d for d in docs if d["kind"] == "Service" and d["metadata"]["name"] == "t-pantheon")
    assert service["spec"]["selector"]["app.kubernetes.io/component"] == "router"
    copies = next(d for d in docs if d["kind"] == "Service" and d["metadata"]["name"] == "t-pantheon-copies")
    assert copies["spec"]["clusterIP"] == "None"
    app = next(d for d in docs if d["kind"] == "StatefulSet" and d["metadata"]["name"] == "t-pantheon")
    assert app["spec"]["replicas"] == 3 and app["spec"]["serviceName"] == "t-pantheon-copies"
    env = {e["name"]: e for e in app["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert "DATABASE_URL" not in env  # from the Secret, not overridden here
    assert env["PANTHEON_REPLICA_ADDRESS"]["value"] == "http://$(POD_IP):7000"
    router = next(d for d in docs if d["kind"] == "Deployment" and d["metadata"]["name"] == "t-pantheon-router")
    renv = {e["name"]: e.get("value") for e in router["spec"]["template"]["spec"]["containers"][0]["env"]}
    assert renv["PANTHEON_HASH"] == "consistent"
    assert renv["PANTHEON_COPIES"].split(";")[:3] == [
        f"server t-pantheon-{i}.t-pantheon-copies.default.svc.cluster.local:7000 resolve"
        if i == 0 else
        f" server t-pantheon-{i}.t-pantheon-copies.default.svc.cluster.local:7000 resolve"
        for i in range(3)]
    config = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "t-pantheon-router")
    assert config["data"]["default.conf.template"] == (
        ROOT / "deploy/helm/pantheon/files/router.conf.template").read_text(encoding="utf-8")


@needs_helm
def test_the_chart_refuses_rocky_without_an_image():
    done = _render("workstation.systems.rocky.enabled=true")
    assert done.returncode != 0 and "rocky.image" in done.stderr


@needs_helm
def test_the_vms_ask_for_kvm_and_only_the_gate_holds_net_admin():
    docs = _docs(_render().stdout)
    sets = {d["metadata"]["name"]: d for d in docs if d["kind"] == "StatefulSet"}
    for name in ("t-pantheon-workstation-vm", "t-pantheon-android-vm"):
        container = sets[name]["spec"]["template"]["spec"]["containers"][0]
        assert container["resources"]["limits"]["devices.kubevirt.io/kvm"] == "1"
        assert sets[name]["spec"]["template"]["spec"]["terminationGracePeriodSeconds"] == 120
    pod = sets["t-pantheon-workstation"]["spec"]["template"]["spec"]
    caps = {c["name"]: c.get("securityContext", {}).get("capabilities", {}) for c in pod["containers"]}
    assert caps["gate"]["add"] == ["NET_ADMIN", "CHOWN"]
    assert caps["ubuntu"] == {"drop": ["NET_RAW"]}


@needs_helm
def test_the_app_reads_every_pairing_token_where_compose_mounts_it():
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    wanted = {v.split(":")[1] for v in compose["services"]["pantheon"]["volumes"]
              if "pairing" in v.split(":")[1]}
    docs = _docs(_render().stdout)
    app = next(d for d in docs if d["kind"] == "StatefulSet" and d["metadata"]["name"] == "t-pantheon")
    mounts = {m["mountPath"] for m in app["spec"]["template"]["spec"]["containers"][0]["volumeMounts"]}
    assert wanted <= mounts
