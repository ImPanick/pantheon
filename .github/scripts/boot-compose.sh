#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# `B2751`. Start Pantheon with Docker Compose for real, twice: a clean install,
# and an install of the last release upgraded in place to this checkout.
#
#     .github/scripts/boot-compose.sh clean
#     .github/scripts/boot-compose.sh upgrade v0.2.0
#
# CI's "Clean install boots (Docker Compose)" runs both; a person with Docker
# can too. The images are the ones this checkout's compose files name, already
# built or loaded (`docker compose build`), and nothing here builds or pulls
# them: `up` finding them and leaving them
# alone is part of what is proven. The projects, volumes and folders are made
# for the run and taken away after it. `scripts/deploy-smoke.py` does the
# asking.
#
#   APP_PORT          where the app is published (7000)
#   OLD_IMAGE         the old release's app image, if not the published one
#   KEEP=1            leave everything running to look at
set -euo pipefail

case "${1:-}" in
  clean) ;;
  upgrade) : "${2:?the release tag to upgrade from}" ;;
  *) sed -n '3,20p' "$0"; exit 2 ;;
esac

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
export APP_PORT="${APP_PORT:-7000}" COMPOSE_PROGRESS=quiet
URL="http://127.0.0.1:$APP_PORT"
MODEL_PORT="${MODEL_PORT:-8099}"
WORK="$(mktemp -d "${RUNNER_TEMP:-/tmp}/pantheon-boot.XXXXXX")"
STATE="$WORK/state.json"
export APP_DATA_DIR="$WORK/data" APP_LOGS_DIR="$WORK/logs"

smoke() { python3 "$ROOT/scripts/deploy-smoke.py" "$@"; }
say() { printf '\n== %s\n' "$*"; }

new() { docker compose -p "$PROJECT" --project-directory "$ROOT" -f "$ROOT/docker-compose.yml" "$@"; }

# The app image this checkout's compose file names.
app_image() {
  new config --format json \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["services"]["pantheon"]["image"])'
}

model_pid=""
finish() {
  code=$?
  [ -z "$model_pid" ] || kill "$model_pid" 2>/dev/null || true
  if [ "$code" -ne 0 ]; then
    mkdir -p "${BOOT_LOGS:-$WORK/diagnostics}"
    new ps -a || true
    new logs --no-color --timestamps > "${BOOT_LOGS:-$WORK/diagnostics}/$PROJECT.log" 2>&1 || true
    new logs --no-color --tail 60 pantheon || true
  fi
  if [ "${KEEP:-}" != 1 ]; then
    new down -v --remove-orphans >/dev/null 2>&1 || true
    # The containers wrote these as the app's own account and as root.
    docker run --rm -v "$WORK:/work" --entrypoint sh "$(app_image)" \
      -c 'rm -rf /work/data /work/logs' >/dev/null 2>&1 || true
    [ ! -d "$WORK/old" ] || git -C "$ROOT" worktree remove --force "$WORK/old" 2>/dev/null || true
    rm -rf "$WORK" 2>/dev/null || true
  fi
  exit "$code"
}
trap finish EXIT

# A model that answers only whoever holds the key Pantheon saved.
start_model() {
  python3 "$ROOT/scripts/deploy-smoke.py" model --port "$MODEL_PORT" >/dev/null &
  model_pid=$!
  sleep 1
  kill -0 "$model_pid" 2>/dev/null || { echo "port $MODEL_PORT is taken; set MODEL_PORT" >&2; return 1; }
}
MODEL_URL="http://host.docker.internal:$MODEL_PORT/v1"

# The container runs the image that was there before `up`, not another one.
same_image() {
  local want have
  want="$(docker image inspect --format '{{.Id}}' "$(app_image)")"
  have="$(docker inspect --format '{{.Image}}' "$(new ps -q pantheon)")"
  if [ "$want" != "$have" ] || [ "$want" != "$1" ]; then
    echo "up replaced the image that was built: built $1, now $want, running $have" >&2
    return 1
  fi
  echo "  ok      up runs the image that was here"
}

# Every service the stack starts, not only the ones the smoke talks to. The two
# VM services come up on a machine with no /dev/kvm too; a guest is made when a
# person asks for one, and none does here.
all_up() {
  local states deadline=$((SECONDS + 240))
  while :; do
    states="$(new ps -a --format '{{.Service}} {{.State}} {{.Health}}')"
    grep -qvE ' running (healthy)?$' <<<"$states" || break
    [ "$SECONDS" -lt "$deadline" ] || { echo "not every service came up:" >&2; echo "$states" >&2; return 1; }
    sleep 3
  done
  echo "  ok      $(wc -l <<<"$states") services running, none unhealthy"
}

clean() {
  PROJECT=pantheon-clean
  start_model
  built="$(docker image inspect --format '{{.Id}}' "$(app_image)")"

  say "a clean install: docker compose up -d"
  new up -d
  same_image "$built"
  smoke seed --url "$URL" --state "$STATE" --model-url "$MODEL_URL" --workstation
  all_up

  say "docker compose restart"
  new restart
  smoke verify --url "$URL" --state "$STATE" --workstation
  all_up

  say "docker compose down, then up: every container is new"
  new down
  new up -d
  same_image "$built"
  smoke verify --url "$URL" --state "$STATE" --workstation
  all_up

  # The app is what the logs are about; a traceback in a run that passed is
  # something the smoke does not ask about yet.
  if new logs --no-color pantheon | grep -n "Traceback (most recent call last)"; then
    echo "the app logged a traceback while everything it was asked worked" >&2
    return 1
  fi
}

upgrade() {
  local from="$1" version="${1#v}"
  PROJECT=pantheon-upgrade
  start_model
  git -C "$ROOT" worktree add --detach "$WORK/old" "$from" >/dev/null
  export PANTHEON_ADMIN_PASSWORD="smoke-$RANDOM-$RANDOM-$RANDOM"
  # The release's own compose file and settings. Its images were moving names
  # (`:latest`), so the ones it means are pinned here: the app at its version,
  # the helpers at the releases `latest` was then (`B445`).
  cat > "$WORK/old.yml" <<YML
services:
  pantheon:
    image: ${OLD_IMAGE:-ghcr.io/impanick/pantheon:$version}
    pull_policy: missing
  chromadb:
    image: docker.io/chromadb/chroma:1.5.9
  searxng:
    environment:
      - GRANIAN_HOST=0.0.0.0
  ntfy:
    image: docker.io/binwiederhier/ntfy:v2.38.2
YML
  old() {
    docker compose -p "$PROJECT" --project-directory "$WORK/old" \
      -f "$WORK/old/docker-compose.yml" -f "$WORK/old.yml" "$@"
  }

  say "an install of $from"
  old up -d --no-build
  smoke seed --url "$URL" --state "$STATE" --model-url "$MODEL_URL" \
    --admin-password "$PANTHEON_ADMIN_PASSWORD"

  say "the same install, upgraded in place to this checkout"
  new up -d
  smoke verify --url "$URL" --state "$STATE" --workstation \
    --expect-version "$(sed -n 's/^APP_VERSION = "\(.*\)"/\1/p' "$ROOT/src/constants.py")"
  all_up

  say "and restarted once more, on the migrated data"
  new restart pantheon
  smoke verify --url "$URL" --state "$STATE" --workstation
}

"$@"
