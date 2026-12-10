# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2472`. Pantheon running under Podman did not know it was in a container.

Five places asked the question, each its own way, and every one looked only
for Docker's `/.dockerenv` and a cgroup line naming docker, containerd or
kubepods. Podman makes no `/.dockerenv`, and on a cgroup v2 host
`/proc/1/cgroup` is only `0::/`, so under podman-compose Pantheon took itself
for a native install: the model routes never rewrote a loopback endpoint to
the host gateway, `/api/runtime` named a loopback Ollama, the local browser
proxy did not count its compose network as its own, and the diagnostic
bundle said not in a container.

Now they all ask `src.host_docker_access.running_in_container`, which also
reads Podman's `/run/.containerenv`, the `container=` variable an OCI runtime
sets, and a v1 cgroup naming libpod. `workstation/machine.py` already knew
Podman's marker. Odysseus fixed its copy in `9ff572c7` (#6708).
"""
from src.host_docker_access import running_in_container


def _ask(tmp_path, *, containerenv=False, environ=None, cgroup="0::/\n"):
    cg = tmp_path / "cgroup"
    cg.write_text(cgroup)
    marker = tmp_path / ".containerenv"
    if containerenv:
        marker.write_text("engine=\"podman-5.2\"\n")
    return running_in_container(str(tmp_path / "no-dockerenv"), str(cg),
                                containerenv_path=str(marker), environ=environ or {})


def test_podmans_marker_file_is_a_container(tmp_path):
    assert _ask(tmp_path, containerenv=True) is True


def test_an_oci_runtimes_container_variable_is_a_container(tmp_path):
    assert _ask(tmp_path, environ={"container": "podman"}) is True


def test_a_v1_cgroup_naming_libpod_is_a_container(tmp_path):
    assert _ask(tmp_path, cgroup="1:name=systemd:/machine.slice/libpod-abc.scope\n") is True


def test_a_cgroup_v2_host_with_no_marker_is_not(tmp_path):
    assert _ask(tmp_path) is False
    assert _ask(tmp_path, environ={"container": ""}) is False


def test_every_reader_asks_the_one_test(monkeypatch):
    import ast
    import pathlib
    root = pathlib.Path(__file__).resolve().parent.parent
    readers = {"app.py": "runtime_info", "routes/model_routes.py": "_docker_host_gateway_reachable",
               "src/local_browser.py": "_own_networks", "src/diagnostic_bundle.py": "_in_container"}
    for rel, fn in readers.items():
        tree = ast.parse((root / rel).read_text(encoding="utf-8"))
        node = next(n for n in ast.walk(tree)
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == fn)
        names = {getattr(c.func, "id", getattr(c.func, "attr", None))
                 for c in ast.walk(node) if isinstance(c, ast.Call)}
        assert "running_in_container" in names, rel
        consts = {c.value for c in ast.walk(node) if isinstance(c, ast.Constant)}
        assert "/.dockerenv" not in consts, rel
