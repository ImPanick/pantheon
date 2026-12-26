---
name: portainer
description: Look at and change what Portainer manages: environments, stacks, containers and their logs, updates, restarts.
version: 1.0.0
category: gear
tags: [portainer, docker, containers, stacks, compose, swarm]
fits: [portainer, portainer ce, portainer be, portainer business]
requires_toolsets: [infra]
status: published
confidence: 0.9
source: pantheon
---

## When to Use

Portainer 2.39 to 2.45 and 3.0, Community or Business, port 9443. `1` in the paths stands for an environment's id, `5` for a stack's, `web01` for a container.

## Procedure

1. **Login:** an access token from My account, Access tokens (the user name at the top right opens it), made while signed in as the user Apollo should be. Leave the user name empty, put the token in the secret field. It can do exactly what that user can.
2. **Look:** `GET /api/endpoints?excludeSnapshots=true` (environments: Id, Name, Status 1 up or 2 down), `GET /api/stacks` (Id, Name, EndpointId, Status), `GET /api/stacks/5/file` (its Compose file), `GET /api/endpoints/1/docker/containers/json?all=true` (every container and its state), `GET /api/endpoints/1/docker/containers/web01/json` (health, restarts, exit code), `GET /api/endpoints/1/docker/containers/web01/logs?stdout=true&stderr=true&tail=100`, `GET /api/endpoints/1/docker/system/df` (space), `GET /api/system/status` (version). After `/docker/` comes any path of the Docker API.
3. **Change:**
   Restart: `POST /api/endpoints/1/docker/containers/web01/restart`.
   Newer image for a container that is in no stack: `POST /api/docker/1/containers/web01/recreate {"PullImage": true}`.
   Change a stack. Step one keeps the old file: `GET /api/stacks/5/file` with `"save": {"old": "StackFileContent"}`. Step two sends the whole new file and all its variables: `PUT /api/stacks/5?endpointId=1 {"StackFileContent": "services:\n  web:\n    image: nginx:1.29\n", "Env": [{"name": "TZ", "value": "UTC"}], "RepullImageAndRedeploy": true}`.
   A stack from Git: change it in Git, then `PUT /api/stacks/5/git/redeploy?endpointId=1 {"Env": [{"name": "TZ", "value": "UTC"}], "RepullImageAndRedeploy": true}`.
4. **Back:** a stack: the same PUT with `"StackFileContent": "{old}"` and the same Env. A recreated container has no undo through Portainer: note its old image first.

## Pitfalls

- The PUT replaces everything. A variable left out of Env is gone, so read them first with `GET /api/stacks/5`. If the file came back cut short, do not write it.
- Since 2.41 a stack change answers before it is done, and a second one meanwhile gets a 409. Wait until Status is no longer 3.
- A container made by a stack is changed through its stack, or the next deploy undoes it.
- DELETE on a stack removes its containers. Leave that to the person.

## Verification

- `GET /api/stacks/5`: Status 1 is deployed, 3 still deploying, 4 failed with the reason in the last DeploymentStatus. Then `GET /api/endpoints/1/docker/containers/web01/json` for its health.

## Reference

Checked against Portainer 2.45.6 LTS, 3.0 and 2.39, https://docs.portainer.io/api/access, https://docs.portainer.io/api/examples, https://docs.portainer.io/faqs/troubleshooting/stacks-deployments-and-updates/why-did-my-api-client-start-getting-409-errors-after-upgrading, https://api-docs.portainer.io/?edition=ce&version=2.45.6, https://github.com/portainer/portainer, 2026-12-26.
