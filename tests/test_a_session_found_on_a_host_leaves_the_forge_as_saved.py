# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Forge looks on each host for model servers it doesn't know, which takes
seconds a host. What it finds is added to the Forge's state as it is then: a
token, a server or a task saved while it looked is still there."""
import asyncio
import json
import subprocess
import threading
from types import SimpleNamespace

import routes.cookbook_routes as cookbook


def test_what_was_saved_while_it_looked_is_kept(tmp_path, monkeypatch):
    state_file = tmp_path / "cookbook_state.json"
    monkeypatch.setattr(cookbook, "COOKBOOK_STATE_FILE", str(state_file))
    monkeypatch.setattr(cookbook, "require_operator", lambda request: None)
    monkeypatch.setattr(cookbook, "validate_remote_host", lambda host: host)
    server = {"name": "gpu", "host": "gpu", "port": "22"}
    state_file.write_text(json.dumps({"tasks": [], "env": {"servers": [server]}}), encoding="utf-8")

    router = cookbook.setup_cookbook_routes()
    routes = {(r.path, m): r.endpoint for r in router.routes for m in r.methods}
    request = SimpleNamespace(state=SimpleNamespace(current_user="ada"), headers={}, cookies={})

    def on_the_host(argv, *args, **kwargs):
        shown = ""
        if argv[0] == "ssh" and argv[-1].endswith("ls"):
            shown = "serve-1: 1 windows"
            if threading.current_thread().name == "orphan-sweep":
                routes["/api/cookbook/hf-token", "PUT"](request, {"token": "hf_saved_meanwhile"})
        elif "capture-pane" in str(argv[-1]):
            shown = "vllm serve org/model --port 8000"
        elif "list-panes" in argv:
            shown = "vllm"
        return SimpleNamespace(stdout=shown, stderr="", returncode=0)

    monkeypatch.setattr(subprocess, "run", on_the_host)
    asyncio.run(routes["/api/cookbook/tasks/status", "GET"](request))
    [t.join(10) for t in threading.enumerate() if t.name == "orphan-sweep"]
    state = json.loads(state_file.read_text(encoding="utf-8"))
    assert [t["sessionId"] for t in state["tasks"]] == ["serve-1"]
    assert state["env"]["servers"] == [server]
    assert state["env"].get("hfToken")
