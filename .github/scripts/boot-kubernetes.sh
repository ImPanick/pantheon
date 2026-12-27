#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0-or-later
# `B2752`. Install the Helm chart on a real cluster and use it: one copy of the
# app with its container workstation, then two copies on PostgreSQL behind the
# router.
#
#     .github/scripts/boot-kubernetes.sh one
#     .github/scripts/boot-kubernetes.sh two
#
# CI's "Clean install boots (Kubernetes)" runs both in kind; any throwaway
# cluster your kubectl points at will do, with one node and this checkout's
# images already on it (`kind load docker-image`). Each run makes a namespace
# and takes it away. `scripts/deploy-smoke.py` does the asking, through
# `kubectl port-forward`, as a person following the chart's own notes would.
#
#   IMAGE_TAG    the images' tag, if not this checkout's version
#   LOCAL_PORT   the first of three local ports to use (7000)
#   KEEP=1       leave everything running to look at
set -euo pipefail

case "${1:-}" in
  one|two) ;;
  *) sed -n '3,20p' "$0"; exit 2 ;;
esac

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
CHART="$ROOT/deploy/helm/pantheon"
TAG="${IMAGE_TAG:-$(sed -n 's/^APP_VERSION = "\(.*\)"/\1/p' "$ROOT/src/constants.py")}"
NS="pantheon-smoke-$1"
PORT="${LOCAL_PORT:-7000}"
WORK="$(mktemp -d "${RUNNER_TEMP:-/tmp}/pantheon-kube.XXXXXX")"
STATE="$WORK/state.json"
forwards=()

k() { kubectl -n "$NS" "$@"; }
smoke() { python3 "$ROOT/scripts/deploy-smoke.py" "$@" --state "$STATE"; }
say() { printf '\n== %s\n' "$*"; }

stop_forwards() {
  [ "${#forwards[@]}" -eq 0 ] || kill "${forwards[@]}" 2>/dev/null || true
  forwards=()
}

# `forward svc/pantheon 7000`: a forward ends with the pod it reached, so each
# step that replaces pods asks for new ones.
forward() {
  kubectl -n "$NS" port-forward "$1" "$2:7000" >/dev/null 2>"$WORK/forward-$2.log" &
  forwards+=("$!")
}

finish() {
  code=$?
  stop_forwards
  if [ "$code" -ne 0 ]; then
    out="${BOOT_LOGS:-$WORK/diagnostics}"
    mkdir -p "$out"
    k get pods,pvc -o wide || true
    k describe pods > "$out/$NS-pods.txt" 2>&1 || true
    for pod in $(k get pods -o name); do
      k logs "$pod" --all-containers --prefix --timestamps > "$out/$NS-${pod#pod/}.log" 2>&1 || true
      k logs "$pod" --all-containers --prefix --tail 15 --previous 2>/dev/null || true
    done
    k logs pod/pantheon-0 --tail 40 || true
  fi
  if [ "${KEEP:-}" != 1 ]; then
    kubectl delete namespace "$NS" --wait=false >/dev/null 2>&1 || true
    [ "$NS" != pantheon-smoke-two ] \
      || kubectl delete pv pantheon-smoke-data pantheon-smoke-projects --wait=false >/dev/null 2>&1 || true
    rm -rf "$WORK"
  fi
  exit "$code"
}
trap finish EXIT

# A model that answers only whoever holds the key Pantheon saved, in the
# cluster, run from the app's own image.
start_model() {
  k create configmap smoke-script --from-file="$ROOT/scripts/deploy-smoke.py" >/dev/null
  k apply -f - >/dev/null <<YAML
apiVersion: v1
kind: Service
metadata: {name: smoke-model}
spec:
  selector: {app: smoke-model}
  ports: [{port: 8099}]
---
apiVersion: v1
kind: Pod
metadata: {name: smoke-model, labels: {app: smoke-model}}
spec:
  enableServiceLinks: false
  terminationGracePeriodSeconds: 1
  containers:
    - name: model
      image: ghcr.io/impanick/pantheon:$TAG
      imagePullPolicy: IfNotPresent
      command: [python3, /smoke/deploy-smoke.py, model, --port, "8099"]
      readinessProbe: {httpGet: {path: /health, port: 8099}, periodSeconds: 2}
      volumeMounts: [{name: script, mountPath: /smoke}]
  volumes: [{name: script, configMap: {name: smoke-script}}]
YAML
}
MODEL_URL="http://smoke-model:8099/v1"

install() {
  helm "$1" pantheon "$CHART" -n "$NS" --set "image.tag=$TAG" \
    -f "$CHART/ci/no-kvm-values.yaml" "${@:2}" >/dev/null
}

settle() {
  local set
  for set in $(k get statefulsets,deployments -o name); do
    k rollout status "$set" --timeout=420s | tail -1
  done
}

# Nothing got here by crashing until it worked.
nothing_restarted() {
  local restarted
  restarted="$(k get pods -o jsonpath='{range .items[*]}{range .status.containerStatuses[*]}{.name}={.restartCount}{"\n"}{end}{end}' \
    | grep -v '=0$' || true)"
  [ -z "$restarted" ] || { echo "containers restarted: $restarted" >&2; return 1; }
  echo "  ok      no container restarted"
}

one() {
  local url="http://127.0.0.1:$PORT"
  say "helm install, on a cluster with no KVM"
  kubectl create namespace "$NS" >/dev/null
  start_model
  install install
  settle
  forward svc/pantheon "$PORT"
  smoke seed --url "$url" --model-url "$MODEL_URL" --workstation
  nothing_restarted

  say "the app's pod is deleted"
  stop_forwards
  k delete pod pantheon-0 >/dev/null
  settle
  forward svc/pantheon "$PORT"
  smoke verify --url "$url" --workstation

  say "helm upgrade, with a setting changed, and the workstation's pod replaced"
  stop_forwards
  install upgrade --set-string app.env.PANTHEON_METRICS_ENABLED=1
  k delete pod pantheon-workstation-0 >/dev/null
  settle
  forward svc/pantheon "$PORT"
  smoke verify --url "$url" --workstation
  nothing_restarted
}

two() {
  local url="http://127.0.0.1:$PORT"
  local copies=(--copy "http://127.0.0.1:$((PORT + 1))" --copy "http://127.0.0.1:$((PORT + 2))")
  forward_all() {
    forward svc/pantheon "$PORT"
    forward pod/pantheon-0 "$((PORT + 1))"
    forward pod/pantheon-1 "$((PORT + 2))"
  }
  say "helm install, two copies on PostgreSQL behind the router"
  kubectl create namespace "$NS" >/dev/null
  k apply -f "$CHART/ci/two-copies-cluster.yaml" >/dev/null
  k wait --for=condition=available deployment/postgres --timeout=180s >/dev/null
  start_model
  install install -f "$CHART/ci/two-copies-values.yaml"
  settle
  forward_all
  smoke seed --url "$url" --model-url "$MODEL_URL" "${copies[@]}"

  say "both copies replaced, one after the other"
  stop_forwards
  k rollout restart statefulset/pantheon >/dev/null
  settle
  forward_all
  smoke verify --url "$url" "${copies[@]}"
  nothing_restarted
}

"$1"
