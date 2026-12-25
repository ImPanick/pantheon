#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# `B2754`. The tests that need what a CI runner does not have (OpenSSL 3.5 for
# ML-KEM and ML-DSA, a real sshd, root), run inside the app image that ships,
# with a skip counted as a failure.
#
#     .github/scripts/host-tools-tests.sh ghcr.io/impanick/pantheon:0.3.0
#
# sshd and the test runner go in a layer of their own that nothing publishes.
# The code tested is this checkout's, not the image's copy: the image is there
# for its OpenSSL, its Python and its OpenSSH.
set -euo pipefail

IMAGE="${1:?the app image to run them in}"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"

TESTS=(
  # Host access: the runner's TLS, SSH certificates, fixes over them, Tailscale
  # SSH, the playbooks and Autopilot.
  tests/test_a_host_dials_pantheon_with_its_runner.py
  tests/test_apollo_reaches_a_host_by_ssh_certificate.py
  tests/test_an_error_detected_on_a_host_is_fixed_once_approved.py
  tests/test_a_host_on_the_tailnet_is_reached_by_tailscale_ssh.py
  tests/test_a_host_is_fixed_by_its_own_playbook.py
  tests/test_autopilot_runs_a_hosts_playbooks_while_you_are_away.py
  # Hybrid key exchange on the app's own connections.
  tests/test_connections_offer_post_quantum_key_exchange.py
  # Whose files are whose, which only root can set up and the kernel judges.
  tests/test_a_vm_workstation_keeps_the_projects_folder_in_pantheons_group.py
  tests/test_an_admin_places_each_person_on_their_own_vm_or_the_shared_one.py
  tests/test_a_restart_leaves_each_persons_projects_theirs.py
  tests/test_each_person_has_their_own_projects.py
  tests/test_a_code_project_is_shared_with_people.py
)

# Built from the image under test, so there is no base to pin: it is the
# caller's. BUILD_ARGS: extra options for `docker build`, for a machine behind
# a proxy.
# shellcheck disable=SC2086  # several options, split on purpose
docker build ${BUILD_ARGS:-} -t pantheon-host-tools -f - "$ROOT" <<DOCKERFILE
FROM $IMAGE
RUN apt-get update \\
    && apt-get install -y --no-install-recommends openssh-server \\
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt requirements-dev.txt /tmp/
RUN pip install --no-cache-dir -r /tmp/requirements.txt -r /tmp/requirements-dev.txt
ENTRYPOINT []
WORKDIR /work
DOCKERFILE
# A copy, so root in the container writes nothing into the checkout.
docker run --rm -v "$ROOT:/src:ro" -e PANTHEON_REQUIRE_EVERY_TEST=1 pantheon-host-tools sh -euc '
  git config --global --add safe.directory "*"
  tar -C /src --exclude=./node_modules --exclude=./data -cf - . | tar -xf - -C /work
  mkdir -p data
  python -c "import ssl; print(ssl.OPENSSL_VERSION)"; sshd -V
  exec python -m pytest -q -rs "$@"' -- "${TESTS[@]}"
