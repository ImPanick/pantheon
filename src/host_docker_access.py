# SPDX-License-Identifier: AGPL-3.0-or-later
"""Policy checks for explicit host Docker access from a container."""

import os
import stat
from collections.abc import Mapping


HOST_DOCKER_ENV_VAR = "PANTHEON_ENABLE_HOST_DOCKER"
HOST_DOCKER_SOCKET_PATH = "/var/run/docker.sock"

HOST_DOCKER_ACCESS_HINT = (
    "Local Docker daemon access is disabled inside the Pantheon container; a "
    "Docker CLI alone is not enough. Default Docker Compose intentionally does "
    "not mount the host Docker socket. Raw socket access is high-trust and can "
    "grant broad control over the host Docker daemon. If you accept that risk, "
    "enable docker/host-docker.yml. Remote server Docker workflows over SSH "
    "remain preferred."
)


DOCKERENV_PATH = "/.dockerenv"
#: `B2472`. Podman (and other OCI runtimes) make no `/.dockerenv`; they mark a
#: container with this file and set `container=podman` in its environment.
CONTAINERENV_PATH = "/run/.containerenv"
CGROUP_PATH = "/proc/1/cgroup"


def running_in_container(
    dockerenv_path: str = DOCKERENV_PATH,
    cgroup_path: str = CGROUP_PATH,
    *,
    containerenv_path: str = CONTAINERENV_PATH,
    environ: Mapping[str, str] | None = None,
) -> bool:
    """Whether Pantheon runs inside a container: Docker's marker file,
    Podman's (`B2472`: a Podman container has no `/.dockerenv`, and on a
    cgroup v2 host `/proc/1/cgroup` is only `0::/`), or a v1 cgroup naming a
    runtime. The one test every reader asks (`Law 14`)."""
    env = os.environ if environ is None else environ
    if os.path.exists(dockerenv_path) or os.path.exists(containerenv_path):
        return True
    if (env.get("container") or "").strip().lower() in ("podman", "oci", "docker"):
        return True
    try:
        with open(cgroup_path, "r", encoding="utf-8") as handle:
            contents = handle.read()
    except OSError:
        return False
    return any(token in contents for token in ("docker", "containerd", "kubepods", "libpod"))


def host_docker_access_enabled(
    socket_path: str = HOST_DOCKER_SOCKET_PATH,
    *,
    environ: Mapping[str, str] | None = None,
) -> bool:
    env = os.environ if environ is None else environ
    # env-spelling: `.pantheon/FORBIDDEN.md` Part 2 names this control —
    # "Host-Docker flag off", against host root-equivalence. Widening it to the
    # shared vocabulary would grant host Docker to every machine already
    # carrying `PANTHEON_ENABLE_HOST_DOCKER=1`, which is the one direction this
    # switch must never move on its own. `B98` found it: the environment is
    # bound to a local name here rather than read as `os.environ.get(...)`, so
    # `B91`'s scan never saw the site and this hold is the first thing checking
    # its spelling.
    if env.get(HOST_DOCKER_ENV_VAR, "").strip().lower() != "true":
        return False
    try:
        mode = os.stat(socket_path).st_mode
    except OSError:
        return False
    return stat.S_ISSOCK(mode)


def local_docker_available(
    *,
    cli_available: bool,
    in_container: bool | None = None,
    environ: Mapping[str, str] | None = None,
    socket_path: str = HOST_DOCKER_SOCKET_PATH,
) -> bool:
    if not cli_available:
        return False
    containerized = running_in_container() if in_container is None else in_container
    if not containerized:
        return True
    return host_docker_access_enabled(socket_path, environ=environ)
