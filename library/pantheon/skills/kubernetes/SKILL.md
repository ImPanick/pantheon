---
name: kubernetes
description: Look at and change a Kubernetes cluster: nodes, pods, events; new image, restart, undo, scale, drain.
version: 1.0.0
category: gear
tags: [kubernetes, k8s, k3s, kubectl, containers, cluster, deployment, pods]
fits: [kubernetes, k8s, k3s, microk8s, kubeadm, kube apiserver]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

Kubernetes 1.36 to 1.38, through kubectl on a node Pantheon has access to, or the API server (port 6443). `shop` stands for a namespace, `web` for a deployment and its container, `node2` for a node.

## Procedure

1. **Login:** for kubectl on a node, nothing to link. For the API server, the token of a ServiceAccount in the secret field, user name empty. The ClusterRole view reads most things but not Secrets, and only inside namespaces: nodes need a role that lists nodes. Changing deployments needs edit in their namespace.
2. **Look:** `diagnose nodes`, `diagnose pods` (where each runs, its restarts), `diagnose cluster_events` (warnings). Through the API server: `GET /api/v1/nodes`, `GET /api/v1/namespaces/shop/pods`, `GET /apis/apps/v1/namespaces/shop/deployments`, `GET /api/v1/namespaces/shop/events?fieldSelector=type=Warning&limit=50`, `GET /api/v1/namespaces/shop/pods/web-7d4b9/log?tailLines=100` (a pod's log), `GET /readyz?verbose`, `GET /version`.
3. **Change,** as a `do` step on the node (k3s: write `k3s kubectl`):
   New image: `kubectl -n shop set image deployment/web web=registry.example.com/web:2.1`.
   Restart one by one: `kubectl -n shop rollout restart deployment/web`.
   Scale: `kubectl -n shop scale --replicas=3 deployment/web`.
   Empty a node for work: `kubectl drain node2 --ignore-daemonsets --timeout=240s`.
   The same scale through the API server, with `"headers": {"Content-Type": "application/merge-patch+json"}`: `PATCH /apis/apps/v1/namespaces/shop/deployments/web/scale {"spec": {"replicas": 3}}`.
4. **Back:** image: `kubectl -n shop rollout undo deployment/web`. Scale: the same command with the old number. Drain: `kubectl uncordon node2`.

## Pitfalls

- Every PATCH needs that Content-Type header; plain JSON is refused.
- `rollout undo` brings back the pod template only, not the number of replicas.
- An image that can't be pulled leaves the old pods running and the rollout stuck. Look before calling it done.
- Drain one node at a time. It waits as long as a PodDisruptionBudget says, and stops at pods with emptyDir data or without a controller. `--delete-emptydir-data` deletes that data and `--force` deletes those pods for good: only when the person says so.
- After a drain nothing new lands on the node until uncordon.
- Deleting a namespace deletes everything in it.

## Verification

- `kubectl -n shop rollout status deployment/web --timeout=240s` as the plan's check: it fails when the rollout does not finish. Then `diagnose pods`.

## Reference

Checked against Kubernetes 1.38, https://kubernetes.io/docs/reference/kubectl/quick-reference/, https://kubernetes.io/docs/concepts/workloads/controllers/deployment/, https://kubernetes.io/docs/tasks/administer-cluster/safely-drain-node/, https://kubernetes.io/docs/reference/kubectl/generated/kubectl_drain/, https://kubernetes.io/docs/reference/access-authn-authz/rbac/, https://kubernetes.io/docs/reference/using-api/health-checks/, 2026-12-26.
