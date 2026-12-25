#!/bin/sh
# SPDX-License-Identifier: AGPL-3.0-or-later
# Entrypoint that fixes the #1 self-host footgun: a Docker container
# that runs as root writes root-owned files into bind-mounted host
# volumes, and the host user (or a non-root service user) then can't
# update them — silently breaking skill extraction, prefs saves, mail
# attachments, etc.
#
# Standard PUID/PGID pattern: pick the UID/GID we should drop to,
# chown the writable bind-mounts so existing root-owned content gets
# repaired on every start (idempotent), then exec the real command
# as that user via gosu.
set -e

PUID="${PUID:-1000}"
PGID="${PGID:-1000}"
GOSU_BIN="$(command -v gosu)"
PYTHON_BIN="$(command -v python)"

# Reuse an existing matching group/user if the host's UID/GID already
# corresponds to one in /etc/passwd (e.g. when the image is rebuilt
# and "pantheon" already exists at the same id). Otherwise create.
if ! getent group "$PGID" >/dev/null 2>&1; then
    groupadd -g "$PGID" pantheon
fi
if ! getent passwd "$PUID" >/dev/null 2>&1; then
    useradd -u "$PUID" -g "$PGID" -M -s /bin/sh -d /app pantheon
fi

PANTHEON_USER="$(getent passwd "$PUID" | cut -d: -f1)"
[ -z "$PANTHEON_USER" ] && PANTHEON_USER=pantheon

# Docker-socket group plumbing for the explicit host-Docker overlay. When
# opted in, the socket is owned by root:<host docker gid>. Add the app user
# to that group and later call gosu by username so supplementary groups are
# retained.
DOCKER_SOCK="${DOCKER_SOCK:-/var/run/docker.sock}"
if [ "${PANTHEON_ENABLE_HOST_DOCKER:-}" = "true" ] && [ -S "$DOCKER_SOCK" ]; then
    SOCK_GID="$(stat -c '%g' "$DOCKER_SOCK" 2>/dev/null || echo '')"
    if [ -n "$SOCK_GID" ] && [ "$SOCK_GID" != "0" ]; then
        if ! getent group "$SOCK_GID" >/dev/null 2>&1; then
            groupadd -g "$SOCK_GID" docker_host || true
        fi
        SOCK_GROUP="$(getent group "$SOCK_GID" | cut -d: -f1)"
        if [ -n "$SOCK_GROUP" ]; then
            usermod -aG "$SOCK_GROUP" "$PANTHEON_USER" 2>/dev/null || true
        fi
    fi
fi

mount_root_for() {
    awk -v target="$1" '$5 == target { print $4; exit }' /proc/self/mountinfo 2>/dev/null || true
}

is_broad_mount_root() {
    case "$1" in
        /|/home|/srv|/var|/usr|/opt|/tmp|/mnt|/media)
            return 0
            ;;
    esac
    return 1
}

repair_tree_ownership() {
    dir="$1"
    if [ -d "$dir" ]; then
        # `B1424`. Not inside a person's projects folder: the workstation gives
        # each one to that person's account (in this group, setgid), and this
        # walk used to take every file back on every start — after which the
        # person could no longer change what they had built.
        find "$dir" -xdev -path "$dir/projects/*" -prune \
            -o -not -uid "$PUID" -print0 2>/dev/null \
            | xargs -0 -r chown "$PUID:$PGID" 2>/dev/null || true
    fi
}

repair_app_tree_ownership() {
    if [ -d /app ]; then
        find /app -xdev \
            \( -path /app/data -o -path /app/logs -o -path /app/backups -o -path /app/.ssh -o -path /app/.cache -o -path /app/.local \) -prune \
            -o -not -uid "$PUID" -print0 2>/dev/null \
            | xargs -0 -r chown "$PUID:$PGID" 2>/dev/null || true
    fi
}

repair_bind_mount_ownership() {
    dir="$1"
    if [ ! -d "$dir" ]; then
        return
    fi

    mount_root="$(mount_root_for "$dir")"
    if is_broad_mount_root "$mount_root"; then
        echo "Skipping recursive ownership repair for $dir because it maps to broad host path $mount_root" >&2
        chown "$PUID:$PGID" "$dir" 2>/dev/null || true
        return
    fi

    repair_tree_ownership "$dir"
}

# Repair image-owned writable paths without walking into bind-mounted host
# trees, then repair the app-owned mount roots separately.
repair_app_tree_ownership
# Docker creates the parent of the HuggingFace bind mount as root before this
# entrypoint runs. Repair only the parent directory itself so app-user caches
# such as /app/.cache/vllm and /app/.cache/flashinfer can be created without
# recursively walking the mounted model cache.
chown "$PUID:$PGID" /app/.cache 2>/dev/null || true
# The Hugging Face cache can contain hundreds of gigabytes and is a nested
# mount with its own ownership contract. Repair its mount root so new cache
# entries are writable, but never traverse or rewrite existing model files.
chown "$PUID:$PGID" /app/.cache/huggingface 2>/dev/null || true
# `B1417`. Where projects the agent builds live — `src.tool_execution.
# projects_base()`, one folder per person inside it (`B1424`) — made here, before the ownership repair below, so it
# exists with the app user's ownership before anything else touches it. With
# the workstation on it is also bind-mounted into the workstation at /projects
# (`docker/workstation.yml`), and if that container starts first Docker makes
# the missing host folder as root; the repair below walks /app/data and puts
# it back. Made in /app/data rather than beside it so it inherits that
# volume's persistence and its place in a backup.
mkdir -p /app/data/projects 2>/dev/null || true
# `B1712`. Models the image was built with (`Dockerfile`, `BAKE_MODELS`),
# copied into the app's own cache on the data volume when it holds none yet,
# so a fresh install has them without reaching anyone. Never overwrites: a
# cache with any model file in it is left exactly as it is. Before the
# ownership repair below, which hands the copy to the app user.
#   seed_model_cache SRC DEST PATTERN
seed_model_cache() {
    src="$1"; dest="$2"; pattern="$3"
    [ -d "$src" ] || return 0
    if [ -d "$dest" ] && [ -n "$(find "$dest" -name "$pattern" -print -quit 2>/dev/null)" ]; then
        return 0
    fi
    mkdir -p "$dest" && cp -a "$src/." "$dest/" && chown -R "$PUID:$PGID" "$dest" \
        && echo "Seeded $dest from the image's $src" >&2 \
        || echo "Could not seed $dest from $src; the app says what is missing" >&2
}
# The embedding cache counts any .onnx as the model being there
# (`embedding_lanes.fastembed_model_is_cached`), so a seed of a different
# model would let fastembed fetch the chosen one unasked. Seed only the model
# the app will load.
if [ "${FASTEMBED_MODEL:-sentence-transformers/all-MiniLM-L6-v2}" = "${PANTHEON_FASTEMBED_SEED_MODEL:-}" ]; then
    seed_model_cache "${PANTHEON_SEED_MODELS:-/opt/pantheon/seed-models}/fastembed" \
        "${FASTEMBED_CACHE_PATH:-/app/data/fastembed_cache}" '*.onnx'
fi
for dir in /app/data /app/logs /app/.ssh /app/.local; do
    repair_bind_mount_ownership "$dir"
done
# `B2451`. The app user writes its backups here (`scripts/pantheon-backup`).
# The folder only: what is in it may be somebody else's to own.
mkdir -p /app/backups 2>/dev/null && chown "$PUID:$PGID" /app/backups 2>/dev/null || true

# The Forge installs vllm/etc. via `pip install --user`, which pulls
# nvidia-cuda-* wheels into /app/.local but does not set CUDA_HOME or
# symlink /usr/local/cuda. vllm 0.22+ then crashes during engine init
# when FlashInfer tries to JIT a sampler kernel ("Could not find nvcc",
# then "CUDA compiler and toolkit headers are incompatible" on the
# mixed cuda-nvcc 13.3 / cuda-runtime 13.0 wheel combo).
#
# Auto-set CUDA_HOME if a pip-installed nvcc is present, and disable the
# FlashInfer JIT sampler — sampler only, no impact on attention path.
# No-op when vllm isn't installed.
#
# Checked layouts (all are real pip-wheel install paths):
#   nvidia/cu13        — nvidia-nvcc-cu13 (CUDA 13.x wheel style)
#   nvidia/cu12        — nvidia-nvcc-cu12 (CUDA 12.x wheel style)
#   nvidia/cuda_nvcc   — nvidia-cuda-nvcc-cu12 (older cu12 sub-package style)
for cu in \
    /app/.local/lib/python*/site-packages/nvidia/cu13 \
    /app/.local/lib/python*/site-packages/nvidia/cu12 \
    /app/.local/lib/python*/site-packages/nvidia/cuda_nvcc; do
    if [ -x "$cu/bin/nvcc" ]; then
        export CUDA_HOME="$cu"
        break
    fi
done

# Disable the FlashInfer JIT sampler unconditionally — it is sampler-only
# and has no impact on the attention path, but requires nvcc + matching
# CUDA headers at startup. Without this, vLLM crashes with "Could not find
# nvcc" even when the GPU itself is fully visible to the container.
export VLLM_USE_FLASHINFER_SAMPLER="${VLLM_USE_FLASHINFER_SAMPLER:-0}"

# Make Forge-installed Python CLIs visible after `pip install --user`.
# vLLM and helper scripts land here because /app is the non-root user's HOME.
export PATH="/app/.local/bin:$PATH"

# Run first-time setup as the app user so data/ files get the right ownership.
# setup.py is idempotent — skips auth.json / .env if they already exist.
# || true so a setup failure never prevents the container from starting.
"$GOSU_BIN" "$PANTHEON_USER" "$PYTHON_BIN" /app/setup.py || true

# Drop root and run the actual app. `gosu` is preferred over `su` /
# `sudo` because it cleans up the process tree (no extra shell layer)
# so signals (SIGTERM from `docker stop`) reach uvicorn directly.
exec "$GOSU_BIN" "$PANTHEON_USER" "$@"
