#!/bin/sh
# SPDX-License-Identifier: AGPL-3.0-or-later
#
# Prepares a node for Pantheon on Docker Swarm (`B2457`). Run as root.
#
#   setup.sh data      on the node that keeps the data: makes the directories
#                      the stack bind-mounts, writes the pairing tokens, and
#                      labels this node `pantheon.data=true` and
#                      `pantheon.app=true` when it is a Swarm manager
#                      (otherwise prints the commands to run on one).
#   setup.sh app       on another node to run copies of the app (`B2464`,
#                      PostgreSQL only): checks that the data directory is
#                      mounted here from shared storage and labels this node
#                      `pantheon.app=true`.
#   setup.sh vm-node   on the KVM node that runs `docker/swarm-vm-node.yml`:
#                      checks the pairing tokens copied from the data node and
#                      makes the projects folder.
#
# Paths follow the same variables the stack and the overlay read:
#   APP_DATA_DIR          default /srv/pantheon/data
#   APP_LOGS_DIR          default /srv/pantheon/logs
#   PANTHEON_PAIRING_DIR  default /srv/pantheon/pairing
#   PGID                  default 1000 (the group the app reads tokens as)
#
# A token already there is kept, so running this twice changes nothing: the
# stack's secrets are made from these files and a secret cannot change.
set -eu

DATA_DIR=${APP_DATA_DIR:-/srv/pantheon/data}
LOGS_DIR=${APP_LOGS_DIR:-/srv/pantheon/logs}
PAIRING_DIR=${PANTHEON_PAIRING_DIR:-/srv/pantheon/pairing}
GID=${PGID:-1000}
DAEMONS="workstation workstation-net workstation-vm android-vm workstation-debian workstation-fedora workstation-rocky"

case "${DATA_DIR}${LOGS_DIR}${PAIRING_DIR}" in
  *..*) echo "setup.sh: paths may not contain '..'" >&2; exit 2 ;;
esac
for p in "$DATA_DIR" "$LOGS_DIR" "$PAIRING_DIR"; do
  case "$p" in
    /?*) ;;
    *) echo "setup.sh: $p is not an absolute path; Swarm mounts absolute paths only" >&2; exit 2 ;;
  esac
done

mint() {
  # The same shape the daemons mint (`workstation/agentd.py`): pws_ and 43
  # URL-safe characters from the kernel's random source.
  printf 'pws_%s\n' "$(head -c 32 /dev/urandom | base64 | tr '+/' '-_' | tr -d '=\n')"
}

tokens() {
  for d in $DAEMONS; do
    dir="$PAIRING_DIR/$d"
    mkdir -p "$dir"
    if [ ! -s "$dir/token" ]; then
      umask 077
      mint > "$dir/token.tmp"
      mv "$dir/token.tmp" "$dir/token"
      echo "  wrote $dir/token"
    else
      echo "  kept  $dir/token"
    fi
    chown 0:"$GID" "$dir" "$dir/token"
    chmod 0750 "$dir"
    chmod 0640 "$dir/token"
  done
}

data() {
  for d in "$DATA_DIR" "$DATA_DIR/ssh" "$DATA_DIR/huggingface" "$DATA_DIR/local" \
           "$DATA_DIR/projects" "$LOGS_DIR"; do
    mkdir -p "$d"
  done
  echo "Directories ready under $DATA_DIR and $LOGS_DIR."
  echo "Pairing tokens in $PAIRING_DIR:"
  tokens
  label pantheon.data pantheon.app
  echo "Copy $PAIRING_DIR to the KVM node (same path), then run 'setup.sh vm-node' there."
}

label() {
  if [ "$(docker info --format '{{.Swarm.ControlAvailable}}' 2>/dev/null || true)" = "true" ]; then
    node=$(docker info --format '{{.Swarm.NodeID}}')
    for l in "$@"; do
      docker node update --label-add "$l=true" "$node" >/dev/null
      echo "Labelled this node $l=true."
    done
  else
    echo "This node is not a Swarm manager. On a manager, run:"
    for l in "$@"; do
      echo "  docker node update --label-add $l=true <this node>"
    done
  fi
}

app() {
  # Every copy reads and writes the same accounts, sign-ins and files, so the
  # directory has to be the data node's own, mounted here: a local directory
  # of the same name would be a second Pantheon that shares only its database.
  for d in "$DATA_DIR" "$LOGS_DIR"; do
    if [ ! -d "$d" ]; then
      echo "setup.sh: $d is not here. Mount the data node's $d at the same path first." >&2
      exit 1
    fi
  done
  if ! mountpoint -q "$DATA_DIR" 2>/dev/null; then
    echo "setup.sh: $DATA_DIR is a plain directory on this node, not a mount of the" >&2
    echo "data node's. Mount the shared one there (NFS with locking, CephFS, ...) first." >&2
    exit 1
  fi
  for d in "$DATA_DIR/ssh" "$DATA_DIR/huggingface" "$DATA_DIR/local"; do
    if [ ! -d "$d" ]; then
      echo "setup.sh: $d is missing; run 'setup.sh data' on the data node first." >&2
      exit 1
    fi
  done
  label pantheon.app
  echo "Copies of the app may now run here. Set PANTHEON_REPLICAS and deploy the stack again."
}

vm_node() {
  missing=0
  for d in $DAEMONS; do
    if [ ! -s "$PAIRING_DIR/$d/token" ]; then
      echo "  missing $PAIRING_DIR/$d/token" >&2
      missing=1
    fi
  done
  if [ "$missing" -ne 0 ]; then
    echo "Copy the data node's $PAIRING_DIR here first: a token made on this node" >&2
    echo "is one the app never sees." >&2
    exit 1
  fi
  for d in $DAEMONS; do
    chown 0:"$GID" "$PAIRING_DIR/$d" "$PAIRING_DIR/$d/token"
    chmod 0750 "$PAIRING_DIR/$d"
    chmod 0640 "$PAIRING_DIR/$d/token"
  done
  mkdir -p "$DATA_DIR/projects"
  if [ ! -e /dev/kvm ]; then
    echo "Note: this node has no /dev/kvm; the VMs will run emulated and slowly."
  fi
  echo "Pairing tokens in place. Next, from the repository root:"
  echo "  COMPOSE_FILE=docker-compose.yml:docker/swarm-vm-node.yml docker compose up -d"
}

case "${1:-}" in
  data) data ;;
  app) app ;;
  vm-node) vm_node ;;
  *) sed -n '4,25p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
